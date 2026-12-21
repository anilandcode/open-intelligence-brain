"""Owner controls for vault key status and rotation."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from .access import WorkspaceAccess, audit_access, require_scope, resolve_request_access
from .database import get_db
from .plugins import vault

router = APIRouter(prefix="/api/v1/admin/vault", tags=["Vault"])


def _resolve_access(
    db: Session = Depends(get_db),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
    x_brain_workspace: str | None = Header(None),
) -> WorkspaceAccess:
    return resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)


def _require_admin(access: WorkspaceAccess) -> None:
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(403, "Only an owner or admin can manage vault keys")


@router.get("/status")
def vault_status(
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> dict:
    _require_admin(access)
    return vault.key_status(db)


@router.post("/rotate")
def rotate_vault(
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> dict:
    _require_admin(access)
    if access.role != "owner":
        raise HTTPException(403, "Only the workspace owner can rotate vault keys")
    try:
        counts = vault.rewrap_all(db)
    except vault.VaultUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    audit_access(
        db,
        access,
        "vault.rotated",
        f"rotated={counts['rotated']} conflicts={counts['conflicts']} "
        f"unreadable={counts['unreadable']}",
    )
    db.commit()
    return counts
