"""Workspace resolution and scoping.

A principal arrives as the `X-Brain-Token` header, a workspace arrives as the
optional `X-Brain-Workspace` header, and every read and write is filtered by the
resolved pair. A principal with no grant sees nothing.

The scoping rule is deliberately narrow: root records and stored knowledge
relations carry `workspace_id`; provenance child tables are reached through
their parent so a row cannot disagree with its parent after a bad write.
"""

import hmac
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from .config import get_settings
from .models import (
    DEFAULT_WORKSPACE_ID,
    AuditEvent,
    Knowledge,
    Proposal,
    Source,
    Workspace,
    WorkspaceGrant,
    new_id,
)

# Imported lazily inside resolve_workspace to avoid a cycle with credentials.py.


class AccessDenied(Exception):
    """The principal may not act on this workspace."""


# Sensitivity is an ordered ladder: a role that may read `internal` may also read
# `public`. It is stored on the source, so knowledge and proposals reach it
# through `source_id` — the same rule the provenance chain already uses, which
# keeps a child row from disagreeing with its parent about how private it is.
SENSITIVITY_RANK = {"public": 0, "internal": 1, "private": 2}

# A member does not administer the workspace, so private material stays out of
# reach. Owners and admins review that material by design — the approval gate
# cannot function if the reviewer cannot read the excerpt being approved.
_MEMBER_CEILING = "internal"
_ADMIN_CEILING = "private"


def allowed_sensitivities(role: str, max_sensitivity: str | None = None) -> set[str]:
    """The sensitivity values a role and credential may read inside a workspace."""
    role_ceiling = _ADMIN_CEILING if role in ("owner", "admin") else _MEMBER_CEILING
    if max_sensitivity is not None and max_sensitivity not in SENSITIVITY_RANK:
        return set()
    rank = SENSITIVITY_RANK[role_ceiling]
    if max_sensitivity is not None:
        rank = min(rank, SENSITIVITY_RANK[max_sensitivity])
    return {
        value for value, sensitivity_rank in SENSITIVITY_RANK.items() if sensitivity_rank <= rank
    }


def visible_source_ids(role: str, max_sensitivity: str | None = None):
    """A subquery of source ids this role and credential may read."""
    return select(Source.id).where(
        Source.sensitivity.in_(allowed_sensitivities(role, max_sensitivity))
    )


class ReadScope:
    """The workspace a caller may read plus the sensitivities their role allows.

    Collection reads cannot go through `require_in_workspace`, which is keyed on
    a single record id. This carries the same decision into a `WHERE` clause so
    a list can never surface a row the single-record path would have refused.
    It is deliberately the only way services read rows: passing a bare
    `workspace_id` string is what let `sensitivity` sit unenforced.
    """

    def __init__(
        self,
        workspace_id: str,
        role: str,
        max_sensitivity: str | None = None,
        *,
        operation_scopes: frozenset[str] | None = None,
        legacy_read_access: bool = False,
    ) -> None:
        self.workspace_id = workspace_id
        self.role = role
        self.max_sensitivity = max_sensitivity
        self.permitted = allowed_sensitivities(role, max_sensitivity)
        # The caller's operation scopes travel with the read scope so every
        # transport that reaches a shared read function is held to the same
        # scope the REST route checks. None = unrestricted, as on WorkspaceAccess.
        self.operation_scopes = (
            frozenset(operation_scopes) if operation_scopes is not None else None
        )
        self.legacy_read_access = legacy_read_access

    @classmethod
    def of(cls, access: "WorkspaceAccess") -> "ReadScope":
        return cls(
            access.workspace_id,
            access.role,
            access.max_sensitivity,
            operation_scopes=access.scopes,
            legacy_read_access=access.legacy_read_access,
        )

    def require_any_scope(self, *needed: str) -> None:
        """Refuse a scoped credential without any listed read operation.

        Mirrors `require_any_scope` for callers that hold only a ReadScope.
        """
        if not needed:
            raise ValueError("At least one scope is required")
        ops = self.operation_scopes
        if (
            ops is None
            or self.legacy_read_access
            or "admin" in ops
            or any(scope in ops for scope in needed)
        ):
            return
        raise PermissionError(f"This credential lacks scope {' or '.join(needed)}")

    def require_scope(self, needed: str) -> None:
        """Refuse a scoped credential without `needed`; mirrors `require_scope`."""
        ops = self.operation_scopes
        if ops is None or "admin" in ops or needed in ops:
            return
        raise PermissionError(f"This credential lacks scope {needed}")

    def may_read(self, sensitivity: str) -> bool:
        return sensitivity in self.permitted

    def source_ids(self):
        """Subquery of readable source ids. Joins against the source table."""
        return self.apply(select(Source.id), Source)

    def apply(self, stmt, model):
        """Narrow a select to the rows this scope may read.

        `Source` carries `sensitivity` directly. `Knowledge` and `Proposal` reach
        it through `source_id`; the child tables (`SourceVersion`, `SourceSpan`,
        `KnowledgeRevision`) are reached through their own parent, so the caller
        must scope those by an id list that came from a scoped parent rather than
        from this method.
        """
        if model is Source:
            return stmt.where(
                Source.workspace_id == self.workspace_id,
                Source.sensitivity.in_(self.permitted),
                *source_available(),
            )
        if model is Knowledge:
            return stmt.where(
                Knowledge.workspace_id == self.workspace_id,
                Knowledge.source_id.in_(self.source_ids()),
            )
        if model is Proposal:
            return stmt.where(
                Proposal.workspace_id == self.workspace_id,
                Proposal.source_id.in_(self.source_ids()),
            )
        return stmt.where(model.workspace_id == self.workspace_id)


def source_available():
    return (
        Source.redacted_at.is_(None),
        or_(Source.expires_at.is_(None), Source.expires_at > datetime.now(UTC)),
    )


@dataclass(frozen=True)
class WorkspaceAccess:
    """A resolved principal/workspace pair and the role it holds there."""

    workspace: Workspace
    principal: str
    role: str
    scope: str | None = None
    # Which class of credential answered: "token" (a machine credential from
    # workspace_grants / api_credentials) or "user" (a person from
    # users/workspace_members). Recorded so an audit row can say who acted
    # rather than that a token did. `principal` alone is ambiguous — it holds
    # a raw legacy token, a key prefix, or a user id depending on the class.
    actor_kind: str = "token"
    actor_id: str | None = None
    # Operation scopes for hashed API credentials. None = unrestricted
    # (humans, bootstrap owner token, legacy grants, or credentials minted
    # without an explicit scope list). A frozenset means only those ops.
    scopes: frozenset[str] | None = None
    max_sensitivity: str | None = None
    credential_id: str | None = None
    legacy_read_access: bool = False
    # The `workspace_grants` row that answered for a legacy plaintext token.
    grant_id: str | None = None

    @property
    def workspace_id(self) -> str:
        return self.workspace.id

    @property
    def can_administer(self) -> bool:
        if self.scopes is not None and "admin" not in self.scopes and self.scopes:
            # A narrowly scoped machine key cannot administer even if role says admin.
            if self.role in ("owner", "admin") and "admin" not in self.scopes:
                return False
        return self.role in ("owner", "admin")

    @property
    def permitted(self) -> set[str]:
        return allowed_sensitivities(self.role, self.max_sensitivity)

    def can_read_source(self, source_id: str, sensitivity: str) -> bool:
        return sensitivity in self.permitted

    def has_scope(self, needed: str) -> bool:
        """Whether this caller may perform an operation gated by `needed`."""
        if self.scopes is None:
            return True
        if "admin" in self.scopes:
            return True
        return needed in self.scopes


def require_scope(access: WorkspaceAccess, needed: str) -> None:
    """Refuse when a scoped machine credential lacks an operation.

    Humans and unrestricted tokens (scopes is None) always pass. Centralising
    the check here keeps endpoint code from inventing ad-hoc role shortcuts
    that would silently ignore a minted scope list.
    """
    if access.has_scope(needed):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"This credential lacks scope {needed}",
    )


def operator_user_ids() -> frozenset[str]:
    raw = get_settings().operator_user_ids
    return frozenset(value.strip() for value in raw.split(",") if value.strip())


def is_deployment_operator(access: WorkspaceAccess) -> bool:
    """Whether the caller operates the whole deployment, not one workspace.

    A workspace owner or admin runs one company's Brain. Server-wide actions
    reach every workspace, so they need the bootstrap owner token (the legacy
    grant whose secret is `BRAIN_OWNER_TOKEN`) or a person listed in
    `BRAIN_OPERATOR_USER_IDS`. Hashed API keys never qualify: any workspace
    owner can mint one.
    """
    if access.actor_kind == "user":
        return bool(access.actor_id) and access.actor_id in operator_user_ids()
    if access.actor_kind != "token" or access.credential_id is not None:
        return False
    if access.grant_id is None or access.role != "owner":
        return False
    token = get_settings().owner_token
    return bool(token) and hmac.compare_digest(access.principal.encode(), token.encode())


def require_deployment_operator(access: WorkspaceAccess, detail: str) -> None:
    if not is_deployment_operator(access):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def require_any_scope(access: WorkspaceAccess, *needed: str) -> None:
    """Refuse a scoped credential without any listed read operation.

    Unrestricted credentials, admin-scoped credentials, and existing keys
    explicitly marked for legacy broad read access retain their prior reads.
    """
    if not needed:
        raise ValueError("At least one scope is required")
    if (
        access.scopes is None
        or access.legacy_read_access
        or "admin" in access.scopes
        or any(scope in access.scopes for scope in needed)
    ):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"This credential lacks scope {' or '.join(needed)}",
    )


def require_in_workspace(
    db: Session, access: WorkspaceAccess, model, record_id: str, *, include_unavailable=False
):
    """Load a record only if the caller may both see its workspace and read it.

    Two independent checks, because workspace membership is not permission. A
    record in another workspace is reported as 404 rather than 403, because
    confirming its existence would leak it. A record inside the caller's own
    workspace but above the caller's sensitivity ceiling is also 404, so a
    member cannot distinguish "no such record" from "not yours to read" — which
    is what makes the check worth having at all.
    """
    record = db.get(model, record_id)
    if record is None or record.workspace_id != access.workspace_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    if model is Source and include_unavailable:
        readable = access.can_read_source(record.id, record.sensitivity)
    else:
        readable = _readable(access, db, model, record)
    if not readable:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return record


def _readable(access: WorkspaceAccess, db: Session, model, record) -> bool:
    """Whether the caller may read a record they already own in their workspace.

    `sensitivity` is stored only on the source, so every other record reaches it
    through `source_id`. A record with no reachable source cannot be proven
    visible, and is refused.
    """
    if model is Source:
        return (
            access.can_read_source(record.id, record.sensitivity)
            and db.scalar(select(Source.id).where(Source.id == record.id, *source_available()))
            is not None
        )
    source_id = getattr(record, "source_id", None)
    if source_id is None:
        return False
    sensitivity = db.scalar(
        select(Source.sensitivity).where(
            Source.id == source_id, Source.workspace_id == access.workspace_id, *source_available()
        )
    )
    if sensitivity is None:
        return False
    return access.can_read_source(source_id, sensitivity)


def ensure_default_workspace(db: Session) -> Workspace:
    """Create the single-workspace landing zone if it is missing.

    A Brain that is never configured for multiple companies must keep working
    exactly as it did before workspaces existed, so every record created without
    an explicit workspace lands here.
    """
    workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
    if workspace is None:
        workspace = Workspace(id=DEFAULT_WORKSPACE_ID, slug="default", name="My workspace")
        db.add(workspace)
        db.flush()
    return workspace


def set_workspace_context(db: Session, workspace_id: str) -> None:
    if get_settings().db_rls and db.get_bind().dialect.name == "postgresql":
        db.info["brain.workspace_id"] = workspace_id
        db.execute(
            text("SELECT set_config('brain.workspace_id', :workspace_id, false)"),
            {"workspace_id": workspace_id},
        )


def resolve_request_access(
    db: Session,
    x_brain_token: str,
    x_brain_session: str,
    x_brain_workspace: str | None,
) -> WorkspaceAccess:
    """Authenticate a request carrying exactly one credential class.

    The single source of truth for the FastAPI surfaces (`main`, `studio_api`,
    `mcp_http`): `X-Brain-Token` resolves a machine grant, `X-Brain-Session` a
    human session. Neither is accepted where the other is expected, and sending
    both is refused rather than silently picking one — a request whose actor is
    ambiguous is exactly what the separation exists to prevent.

    Routers that once kept token-only copies of this logic 401'd every valid
    human session on their routes, and the console (which loads its whole
    workspace in one batch) turned any such 401 into a logout.
    """
    if x_brain_token and x_brain_session:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Send exactly one credential"
        )
    if x_brain_session:
        from .sessions import resolve_session_access

        try:
            access = resolve_session_access(db, x_brain_session, x_brain_workspace)
        except AccessDenied as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    else:
        try:
            access = resolve_workspace(db, x_brain_token, x_brain_workspace)
        except AccessDenied as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    set_workspace_context(db, access.workspace_id)
    return access


def resolve_workspace(
    db: Session, token: str, requested_slug: str | None = None
) -> WorkspaceAccess:
    """Turn a token plus an optional workspace slug into a scoped access object.

    Resolution order:

    1. Hashed `brn_live_…` API credentials (`api_credentials`) — preferred path.
    2. Legacy plaintext `workspace_grants.principal` (bootstrap owner token).

    With a single grant the workspace is implied and the header is optional. With
    several grants the caller must say which workspace it means, so a request
    can never silently act on the wrong company's Brain.
    """
    if not token:
        raise AccessDenied("Invalid Brain token")

    from .credentials import (
        credential_scopes,
        resolve_api_credential,
        touch_last_used,
    )

    hashed = resolve_api_credential(db, token)
    if hashed is not None:
        workspace = db.get(Workspace, hashed.workspace_id)
        if workspace is None:
            raise AccessDenied("Unknown workspace")
        if requested_slug and workspace.slug != requested_slug and workspace.id != requested_slug:
            raise AccessDenied("This Brain token has no access to that workspace")
        scopes = credential_scopes(db, hashed.id)
        touch_last_used(db, hashed)
        # principal is the non-secret prefix so list/audit paths never see the raw key.
        return WorkspaceAccess(
            workspace=workspace,
            principal=hashed.key_prefix,
            role=hashed.role,
            scope=",".join(sorted(scopes)) if scopes else None,
            actor_kind="token",
            actor_id=token_preview(hashed.key_prefix),
            scopes=scopes,
            max_sensitivity=hashed.max_sensitivity,
            credential_id=hashed.id,
            legacy_read_access=hashed.legacy_read_access,
        )

    if is_identifier_principal(token):
        # Key prefixes and user ids are public identifiers, never secrets; a grant
        # row naming one must not turn it into a password.
        raise AccessDenied("Invalid Brain token")
    grants = list(db.scalars(select(WorkspaceGrant).where(WorkspaceGrant.principal == token)).all())
    if not grants:
        raise AccessDenied("Invalid Brain token")
    if requested_slug:
        # The header names a slug or id; grants key on the workspace id, so resolve one
        # to the other before comparing.
        workspace = db.scalar(
            select(Workspace).where(
                or_(Workspace.slug == requested_slug, Workspace.id == requested_slug)
            )
        )
        if workspace is None:
            raise AccessDenied("Unknown workspace")
        target = next((grant for grant in grants if grant.workspace_id == workspace.id), None)
        if target is None:
            raise AccessDenied("This Brain token has no access to that workspace")
    elif len(grants) == 1:
        target = grants[0]
    else:
        raise AccessDenied(
            "This token reaches several workspaces; send the X-Brain-Workspace header"
        )
    workspace = db.get(Workspace, target.workspace_id)
    if workspace is None:
        raise AccessDenied("Unknown workspace")
    # Check token expiration — SQLite stores naive datetimes, so compare
    # after stripping timezone info from both sides.
    if target.expires_at is not None:
        expiry = (
            target.expires_at.replace(tzinfo=None)
            if target.expires_at.tzinfo is None
            else target.expires_at
        )
        now = datetime.now(UTC).replace(tzinfo=None) if expiry.tzinfo is None else datetime.now(UTC)
        if expiry < now:
            raise AccessDenied("This Brain token has expired")
    # Legacy grants stay operation-unrestricted (scopes=None). Their free-form
    # `scope` column was never enforced; only hashed api_credentials pin scopes.
    # Role still drives the sensitivity ceiling.
    return WorkspaceAccess(
        workspace=workspace,
        principal=token,
        role=target.role,
        scope=target.scope,
        scopes=None,
        grant_id=target.id,
    )


# Prefixes of non-secret identifiers: hashed-key prefixes (`brn_live_<id>`) and
# user ids (`usr_<id>`). They appear in listings and audit rows, so they can never
# act as a legacy plaintext grant principal.
IDENTIFIER_PRINCIPAL_PREFIXES = ("brn_", "usr_")


def is_identifier_principal(principal: str) -> bool:
    return principal.startswith(IDENTIFIER_PRINCIPAL_PREFIXES)


def grant_workspace(
    db: Session,
    workspace: Workspace | None,
    principal: str,
    role: str = "member",
    scope: str | None = None,
    expires_at: datetime | None = None,
) -> WorkspaceGrant:
    """Give a principal access to a workspace, replacing any existing grant."""
    if workspace is None:
        raise ValueError("Cannot grant access to a workspace that does not exist")
    if is_identifier_principal(principal):
        raise ValueError("A key prefix or user id is not a secret and cannot be a grant principal")
    existing = db.scalar(
        select(WorkspaceGrant).where(
            WorkspaceGrant.workspace_id == workspace.id,
            WorkspaceGrant.principal == principal,
        )
    )
    if existing is not None:
        existing.role = role
        existing.scope = scope
        existing.expires_at = expires_at
        return existing
    grant = WorkspaceGrant(
        id=new_id("wsg"),
        workspace_id=workspace.id,
        principal=principal,
        role=role,
        scope=scope,
        expires_at=expires_at,
    )
    db.add(grant)
    db.flush()
    return grant


def token_preview(principal: str) -> str:
    """A recognisable, non-recoverable preview of a credential.

    Listings must never carry live tokens: enough of the string to tell two
    grants apart, never enough to use one. Long tokens keep a head and a
    tail; short ones (which are not recoverable to begin with, but must not
    leak either) keep only a head.
    """
    if len(principal) <= 12:
        return principal[:4] + "…"
    return f"{principal[:8]}…{principal[-4:]}"


def read_actor(access: WorkspaceAccess) -> str:
    """Return a safe activity label for the resolved caller."""
    if access.actor_kind == "user":
        return (access.actor_id or access.principal)[:80]
    if access.actor_id:
        return access.actor_id[:80]
    if access.role == "owner":
        return "owner"
    return token_preview(access.principal)[:80]


def actor_ref(access: "WorkspaceAccess | None") -> tuple[str, str | None]:
    """The (kind, id) an audit row should record for a caller.

    A human is identified by `users.id`. A machine credential is identified only
    by a NON-RECOVERABLE preview — writing the raw token into an audit row would
    turn the audit log into a store of live credentials, which is the opposite of
    what an audit trail is for. No resolved caller at all means `system`.
    """
    if access is None:
        return "system", None
    if access.actor_kind == "user":
        return "user", access.actor_id
    return "token", token_preview(access.principal)


def audit_access(db: Session, access: WorkspaceAccess, action: str, detail: str = "") -> None:
    """Record a workspace-level event in the same stream as record events."""
    actor_kind, actor_id = actor_ref(access)
    db.add(
        AuditEvent(
            id=new_id("evt"),
            workspace_id=access.workspace_id,
            action=action,
            resource_type="workspace",
            resource_id=access.workspace_id,
            detail=detail,
            actor_kind=actor_kind,
            actor_id=actor_id,
        )
    )


def workspace_counts(db: Session, scope: ReadScope) -> dict[str, int | dict[str, int]]:
    """Per-workspace totals, filtered by what this scope may read.

    Every count is scoped, never global, and a member's totals exclude private
    material — a count is a read, and leaking the existence of private rows
    through the number alone would defeat the check.
    """
    proposals = {
        status: count
        for status, count in db.execute(
            scope.apply(
                select(Proposal.status, func.count(Proposal.id)).group_by(Proposal.status),
                Proposal,
            )
        )
    }
    knowledge = {
        status: count
        for status, count in db.execute(
            scope.apply(
                select(Knowledge.status, func.count(Knowledge.id)).group_by(Knowledge.status),
                Knowledge,
            )
        )
    }
    return {
        "sources": db.scalar(scope.apply(select(func.count(Source.id)), Source)) or 0,
        "proposals": sum(proposals.values()),
        "canonical": sum(knowledge.values()),
        "pending_reviews": proposals.get("proposed", 0),
        "active_canonical": knowledge.get("canonical", 0),
        "proposals_by_status": {
            status: proposals.get(status, 0) for status in ("proposed", "approved", "rejected")
        },
    }
