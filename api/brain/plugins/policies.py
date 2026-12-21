"""Workspace-scoped rules for deciding which plugin tools may run."""

from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import WorkspaceAccess
from .models import ToolPolicy


@dataclass(frozen=True)
class PolicyCheck:
    matched: tuple[ToolPolicy, ...] = ()
    hidden: bool = False

    @property
    def notes(self) -> list[str]:
        notes = []
        for policy in self.matched:
            if policy.effect == "owner_admin_approval":
                note = "Owner or admin approval required"
            else:
                note = "Recipient domain restriction" if policy.recipient_domains else "Denied"
            if policy.recipient_domains:
                domains = ", ".join(json.loads(policy.recipient_domains))
                note = f"{note}: allowed domains {domains}"
            notes.append(f"{policy.name} — {note}")
        return notes


def _recipient_addresses(args: dict) -> tuple[bool, list[str]]:
    values = args
    if isinstance(args.get("arguments"), dict):
        values = args["arguments"]
    present = False
    addresses: list[str] = []
    for field in ("to", "cc", "bcc"):
        recipients = values.get(field)
        if isinstance(recipients, list):
            present = True
            addresses.extend(value for value in recipients if isinstance(value, str))
    return present, addresses


def _recipient_domain(address: str) -> str:
    _, separator, domain = address.rpartition("@")
    return domain.lower().rstrip(".") if separator else ""


def _record_block(
    db: Session,
    access: WorkspaceAccess,
    resolved,
    args: dict,
    policy: ToolPolicy,
    *,
    connection_id: str,
    staged_action_id: str,
) -> None:
    from .tools import _call_row

    db.add(
        _call_row(
            access,
            plugin_id=resolved.manifest.id,
            tool_name=resolved.spec.name,
            risk=resolved.spec.risk,
            connection_id=connection_id,
            staged_action_id=staged_action_id,
            args=args,
            status="blocked",
            duration_ms=0,
            error=policy.id,
        )
    )
    db.commit()


def check_policy(
    db: Session,
    access: WorkspaceAccess,
    resolved,
    args: dict,
    phase: str,
    *,
    connection_id: str = "",
    staged_action_id: str = "",
) -> PolicyCheck:
    """Evaluate matching rules; discovery returns visibility and safe notes."""
    if phase not in {"run", "stage", "approve", "discover"}:
        raise ValueError("unknown tool-policy phase")
    rows = db.scalars(
        select(ToolPolicy).where(
            ToolPolicy.workspace_id == access.workspace_id,
            ToolPolicy.enabled.is_(True),
        )
    ).all()
    matched: list[ToolPolicy] = []
    hidden = False
    has_recipient_arrays, addresses = _recipient_addresses(args)
    for policy in rows:
        if policy.applies_to == "agent_keys" and not access.credential_id:
            continue
        if not fnmatch.fnmatchcase(resolved.spec.name, policy.tool_pattern):
            continue
        domains = json.loads(policy.recipient_domains or "[]")
        if domains:
            if phase != "discover" and not has_recipient_arrays:
                continue
            matched.append(policy)
            if phase != "discover" and any(
                _recipient_domain(address) not in domains for address in addresses
            ):
                _record_block(
                    db,
                    access,
                    resolved,
                    args,
                    policy,
                    connection_id=connection_id,
                    staged_action_id=staged_action_id,
                )
                raise HTTPException(403, f"blocked_by_policy:{policy.id}")
        else:
            matched.append(policy)
            if policy.effect == "deny":
                if phase == "discover":
                    hidden = True
                else:
                    _record_block(
                        db,
                        access,
                        resolved,
                        args,
                        policy,
                        connection_id=connection_id,
                        staged_action_id=staged_action_id,
                    )
                    raise HTTPException(403, f"blocked_by_policy:{policy.id}")
        if (
            phase == "approve"
            and policy.effect == "owner_admin_approval"
            and not access.can_administer
        ):
            _record_block(
                db,
                access,
                resolved,
                args,
                policy,
                connection_id=connection_id,
                staged_action_id=staged_action_id,
            )
            raise HTTPException(403, f"owner_admin_approval_required:{policy.id}")
    return PolicyCheck(tuple(matched), hidden)
