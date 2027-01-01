import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore, Thread

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import operations
from . import turns as harness_turns
from .access import (
    SENSITIVITY_RANK,
    ReadScope,
    WorkspaceAccess,
    audit_access,
    ensure_default_workspace,
    grant_workspace,
    read_actor,
    require_any_scope,
    require_in_workspace,
    require_scope,
    resolve_request_access,
    token_preview,
)
from .agents_api import router as agents_router
from .auth_api import router as auth_router
from .chat_imports import (
    MAX_UPLOAD_BYTES,
    ImportedConversation,
    ImportFormatError,
    UnreadableConversation,
    conversation_sources,
    conversation_title,
    read_export,
)
from .checkup import (
    build_checkup,
    build_cleanup_report,
    cleanup_report_view,
    list_retired,
    restore_knowledge,
    retire_knowledge,
)
from .config import get_settings
from .connections_api import router as connections_router
from .connectors import ConnectorError, ingest_fetched
from .database import Base, SessionLocal, engine, get_db
from .deploy_guard import (
    LoopbackOnlyMiddleware,
    check_owner_token,
    report_or_retire_stale_owner_grants,
    serves_loopback_only,
    should_seed_demo,
    trusted_hosts,
)
from .embeddings import EmbeddingProvider, get_embedder
from .entities import (
    clean_refs,
    co_mentioned,
    create_entity,
    entities_for_items,
    entity_items,
    item_counts,
    list_entities,
    merge_entities,
    parse_aliases,
    readable_entity,
    update_entity,
)
from .harness import Turn as TurnRow
from .jobs_api import router as jobs_router
from .laptop_bridge_api import router as laptop_bridge_router
from .mcp_catalog_api import router as mcp_catalog_router
from .mcp_hosted import install_hosted_mcp_routes
from .mcp_http import router as mcp_http_router
from .mcp_oauth import (  # noqa: F401 — register OAuth tables on Base.metadata
    McpConnection,
    McpOAuthClient,
    McpOAuthCode,
    McpOAuthPending,
    McpOAuthTokenRow,
    delete_oauth_rows_for_grant,
)
from .mcp_plugins_api import router as mcp_plugins_router
from .middleware import (
    AccessLogMiddleware,
    RateLimitMiddleware,
    RequestIdMiddleware,
    SecurityHeadersMiddleware,
)
from .migrate import (
    add_agent_access_columns,
    add_agent_run_fence_columns,
    add_audit_actor_columns,
    add_capture_approval_mode_schema,
    add_content_screening_columns,
    add_engine_link_columns,
    add_grant_scope_and_expiry,
    add_knowledge_embedding,
    add_knowledge_search_text,
    add_knowledge_summary_tags,
    add_knowledge_timeframe,
    add_legacy_read_access_column,
    add_memory_relation_schema,
    add_nullable_evidence_span,
    add_oauth_state_binding_columns,
    add_proposal_expiry_fields,
    add_proposal_relation,
    add_proposal_summary_tags,
    add_staged_action_plugin_columns,
    add_staged_action_request_columns,
    add_sync_job_columns,
    add_temporal_knowledge_and_conflict_columns,
    add_tool_call_rate_index,
    add_user_picture_url_column,
    add_vault_envelope_columns,
    add_workspace_columns,
    apply_workspace_rls,
    backfill_mcp_oauth_credential_links,
    backfill_mcp_oauth_grant_links,
    ensure_agent_tables,
    ensure_dream_runs_table,
    ensure_job_tables,
    ensure_model_usage_events_table,
    ensure_plugin_oauth_apps_table,
    ensure_timeline_schema,
    ensure_workspace_policies_table,
    retire_identifier_grants,
)
from .model_metering_api import router as model_metering_router
from .model_providers_api import router as model_providers_router
from .model_routing_api import router as model_routing_router
from .models import (
    ApiCredential,
    AuditEvent,
    DreamRun,
    Entity,
    EvalQuestion,
    EvalRun,
    Knowledge,
    KnowledgeEdge,
    KnowledgeRevision,
    Proposal,
    ProposalEvidence,
    Source,
    SourceSpan,
    SourceVersion,
    UnansweredQuestion,
    Workspace,
    WorkspaceGrant,
    new_id,
)
from .plugin_oauth_apps_api import router as plugin_oauth_apps_router
from .plugins.registry import backfill_enablement, get_manifest, service_enabled, sync_tools
from .plugins.runtime import fetch_document, owned_connection
from .plugins_api import router as plugins_router

# Imported at module level on purpose: OwnerProfile and UsageEvent must be
# registered on Base before lifespan's create_all runs, and OwnerProfile's
# session listeners must be active for automatic rebuilds. Do not make lazy.
from .profile import (
    OwnerProfileRead,
    get_owner_profile,
    rebuild_owner_profile,
    resolve_owner_key,
)
from .retrieval import SEARCH_INDEX_VERSION, dialect_name, ensure_fts, rebuild_fts
from .schemas import (
    AgentActivityRead,
    AgentNoteRead,
    ApprovalRequest,
    BatchApprovalRequest,
    BatchApprovalResponse,
    BatchRejectRequest,
    BatchRejectResponse,
    BatchReviewRequest,
    BatchReviewResult,
    BatchReviewSkip,
    CaptureRequest,
    ChatRequest,
    ChatResponse,
    CheckupItemRead,
    CheckupRead,
    CleanupReportRead,
    ConnectorIngestRequest,
    DeletionPreview,
    DeletionResult,
    DerivedProposalCreate,
    DismissSourceResult,
    DreamRunRead,
    EntityChip,
    EntityCreate,
    EntityDetail,
    EntityMerge,
    EntityRead,
    EntityUpdate,
    EvalQuestionCreate,
    EvalQuestionRead,
    EvalReport,
    EvalRunRead,
    EvalRunRequest,
    EventCreate,
    EventIntake,
    EventRead,
    ExportRequest,
    IntegrityRead,
    KnowledgeRead,
    KnowledgeRevisionRead,
    LegacyReadAccessUpdate,
    LocalClaimRequest,
    McpConnectionRead,
    OverviewRead,
    ProactivityRead,
    ProactivityUpdate,
    PromoteNoteRequest,
    ProposalRead,
    RejectRequest,
    RestorePreview,
    RestoreRequest,
    ResumeRequest,
    RetireRequest,
    ReviewedRequest,
    SourceCreate,
    SourceHitRead,
    SourceRead,
    SourceVersionCreate,
    SourceVersionRead,
    SteerRequest,
    StepRequest,
    StepResponse,
    StopRequest,
    SupersedeRequest,
    SuspendRequest,
    TimeframeUpdate,
    TodayRead,
    TokenCreate,
    TokenListRead,
    TokenRead,
    TokenTrustUpdate,
    TransferPreview,
    TransferRequest,
    TriageRead,
    TurnDetail,
    TurnRead,
    TurnStepRead,
    UnansweredRead,
    WorkspaceCreate,
    WorkspaceCreated,
    WorkspacePolicyRead,
    WorkspacePolicyUpdate,
    WorkspaceRead,
)
from .scratchpad import (
    ScratchpadError,
    list_notes,
    promote_note,
    readable_note,
    search_sources,
)
from .services import (
    add_source_version,
    answer_question,
    approve_proposal,
    audit,
    backfill_knowledge_embeddings,
    backfill_provenance,
    conflict_map,
    content_hash,
    create_derived_proposal,
    create_source_with_proposals,
    decrypt_backup_data,
    encrypt_backup_data,
    execute_source_deletion,
    export_workspace_data,
    get_or_create_workspace_policy,
    integrity_snapshot,
    is_due_for_review,
    is_expired,
    knowledge_revision_counts,
    latest_source_version,
    latest_source_versions,
    mark_reviewed,
    overview,
    record_review_with_engine,
    reindex_knowledge_embeddings,
    reject_proposal,
    restore_preview,
    restore_workspace,
    search_knowledge,
    search_provenance,
    seed_demo,
    set_timeframe,
    stale_knowledge_ids,
    supersede_knowledge,
    sync_derived_proposals,
    transfer_preview,
    transfer_workspace,
    update_workspace_policy,
)
from .studio_api import router as studio_router
from .timeline_api import router as timeline_router
from .tool_policies_api import router as tool_policies_router
from .transcripts import normalize_transcript
from .triggers_api import router as triggers_router
from .unanswered import build_today, list_unanswered, record_answer
from .usage import UsageEvent, top_used, track_batch, unused_knowledge, usage_summary
from .vault_admin_api import router as vault_admin_router
from .vectors import ensure_pgvector

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_owner_token(settings)
    issues = get_settings().validate_for_production()
    if issues:
        error_msg = "Production configuration failed:\n- " + "\n- ".join(issues)
        logging.getLogger(__name__).critical(error_msg)
        raise RuntimeError(error_msg)

    Base.metadata.create_all(engine)
    ensure_job_tables()
    ensure_agent_tables()
    add_agent_run_fence_columns()
    ensure_timeline_schema()
    oauth_app_tables = ensure_plugin_oauth_apps_table()
    if oauth_app_tables:
        logging.getLogger(__name__).info(
            "Ensured plugin OAuth app tables: %s", ", ".join(oauth_app_tables)
        )
    vault_columns = add_vault_envelope_columns()
    if vault_columns:
        logging.getLogger(__name__).info(
            "Added vault envelope columns: %s", ", ".join(vault_columns)
        )
    screening_columns = add_content_screening_columns()
    if screening_columns:
        logging.getLogger(__name__).info(
            "Added content-screening columns: %s", ", ".join(screening_columns)
        )
    rate_index = add_tool_call_rate_index()
    if rate_index:
        logging.getLogger(__name__).info("Ensured tool-call rate index: %s", ", ".join(rate_index))
    agent_access_columns = add_agent_access_columns()
    if agent_access_columns:
        logging.getLogger(__name__).info(
            "Added agent access columns: %s", ", ".join(agent_access_columns)
        )
    legacy_read_columns = add_legacy_read_access_column()
    if legacy_read_columns:
        logging.getLogger(__name__).info(
            "Added legacy read access column: %s", ", ".join(legacy_read_columns)
        )
    policies = ensure_workspace_policies_table()
    if policies:
        logging.getLogger(__name__).info("Ensured tables: %s", ", ".join(policies))
    approval_modes = add_capture_approval_mode_schema()
    if approval_modes:
        logging.getLogger(__name__).info(
            "Added capture approval schema: %s", ", ".join(approval_modes)
        )
    retired_grants = retire_identifier_grants()
    if retired_grants:
        logging.getLogger(__name__).warning(
            "Removed %d workspace grant(s) keyed on a key prefix or user id", retired_grants
        )
    oauth_links = backfill_mcp_oauth_credential_links()
    if oauth_links:
        logging.getLogger(__name__).info(
            "Linked %d existing OAuth rows to API credentials", oauth_links
        )
    oauth_grant_links = backfill_mcp_oauth_grant_links()
    if oauth_grant_links:
        logging.getLogger(__name__).info(
            "Linked %d existing OAuth rows to legacy workspace grants", oauth_grant_links
        )
    # create_all does not alter existing tables, so an existing deployment needs
    # the columns added before any query that selects them.
    migrated = add_workspace_columns()
    if migrated:
        logging.getLogger(__name__).info("Added workspace_id to: %s", ", ".join(migrated))
    # Runs after the workspace columns, and only relaxes a NOT NULL, so it is
    # safe against a database that already carries provenance.
    relaxed = add_nullable_evidence_span()
    if relaxed:
        logging.getLogger(__name__).info("Relaxed NOT NULL on: %s", ", ".join(relaxed))
    # Adds the engine document/memory ids. Additive with defaults, so an
    # existing deployment keeps every row and merely gains the link columns.
    linked = add_engine_link_columns()
    if linked:
        logging.getLogger(__name__).info("Added engine link columns to: %s", ", ".join(linked))
    # Adds scope and expires_at to workspace_grants for expiring/scoped tokens.
    granted = add_grant_scope_and_expiry()
    if granted:
        logging.getLogger(__name__).info("Added grant columns: %s", ", ".join(granted))
    # Attributes audit events to a caller. Additive with a 'system' default, so
    # an existing audit trail keeps working and never claims a human it cannot
    # name. Defined here rather than only in create_all because create_all does
    # not add columns to a table that already exists.
    attributed = add_audit_actor_columns()
    if attributed:
        logging.getLogger(__name__).info("Added audit actor columns: %s", ", ".join(attributed))
    user_picture_columns = add_user_picture_url_column()
    if user_picture_columns:
        logging.getLogger(__name__).info(
            "Added user profile columns: %s", ", ".join(user_picture_columns)
        )
    # Adds vector embedding columns to knowledge for hybrid retrieval. Nullable
    # and additive, so existing rows are untouched (re-embedded on next rebuild).
    embedded = add_knowledge_embedding()
    if embedded:
        logging.getLogger(__name__).info("Added embedding columns: %s", ", ".join(embedded))
    # Adds richer-extraction metadata (summary/tags) to proposals. Additive and
    # idempotent: existing proposals are untouched and gain the columns only.
    enriched = add_proposal_summary_tags()
    if enriched:
        logging.getLogger(__name__).info(
            "Added proposal summary/tags columns: %s", ", ".join(enriched)
        )
    # Adds temporal valid_from/valid_to/superseded_by and proposal conflict radar columns
    temporal = add_temporal_knowledge_and_conflict_columns()
    if temporal:
        logging.getLogger(__name__).info(
            "Added temporal and conflict radar columns: %s", ", ".join(temporal)
        )
    # Records each staged action's plugin, risk class and payload digest.
    staged = add_staged_action_plugin_columns()
    if staged:
        logging.getLogger(__name__).info("Added staged action columns: %s", ", ".join(staged))
    staged_requests = add_staged_action_request_columns()
    if staged_requests:
        logging.getLogger(__name__).info(
            "Added staged action request columns: %s", ", ".join(staged_requests)
        )
    sync_columns = add_sync_job_columns()
    if sync_columns:
        logging.getLogger(__name__).info("Added sync job columns: %s", ", ".join(sync_columns))
    oauth_binding = add_oauth_state_binding_columns()
    if oauth_binding:
        logging.getLogger(__name__).info("Added OAuth state columns: %s", ", ".join(oauth_binding))
    # Records how each proposal relates to approved knowledge (new/update/contradiction).
    related = add_proposal_relation()
    if related:
        logging.getLogger(__name__).info("Added proposal relation columns: %s", ", ".join(related))
    expiry_fields = add_proposal_expiry_fields()
    if expiry_fields:
        logging.getLogger(__name__).info(
            "Added proposal expiry fields: %s", ", ".join(expiry_fields)
        )
    timeframe = add_knowledge_timeframe()
    if timeframe:
        logging.getLogger(__name__).info(
            "Added knowledge time frame columns: %s", ", ".join(timeframe)
        )
    # Carries proposal summary/tags onto approved knowledge for topic filters.
    tagged = add_knowledge_summary_tags()
    search_columns = add_knowledge_search_text()
    if search_columns:
        logging.getLogger(__name__).info("Added search columns: %s", ", ".join(search_columns))
    if tagged:
        logging.getLogger(__name__).info(
            "Added knowledge summary/tags columns: %s", ", ".join(tagged)
        )
    memory_relations = add_memory_relation_schema()
    if memory_relations:
        logging.getLogger(__name__).info(
            "Added memory relation schema: %s", ", ".join(memory_relations)
        )
    dream_tables = ensure_dream_runs_table()
    if dream_tables:
        logging.getLogger(__name__).info(
            "Ensured dreaming queue table: %s", ", ".join(dream_tables)
        )
    ensure_model_usage_events_table()
    rls_tables = apply_workspace_rls()
    if rls_tables:
        logging.getLogger(__name__).info(
            "Enabled workspace row-level security on: %s", ", ".join(rls_tables)
        )
    # Build the ranked full-text index for canonical knowledge. The backend
    # depends on the dialect: FTS5 on SQLite, a tsvector GIN index on
    # PostgreSQL. `ensure_fts` picks; we only log which one answered.
    with SessionLocal() as db:
        legacy_read_count = (
            db.scalar(
                select(func.count(ApiCredential.id)).where(
                    ApiCredential.revoked_at.is_(None),
                    ApiCredential.legacy_read_access.is_(True),
                )
            )
            or 0
        )
        logging.getLogger(__name__).info(
            "%d API keys keep legacy broad read access", legacy_read_count
        )
        ranked = ensure_fts(db)
        count = rebuild_fts(db, ranked=ranked)
        if ranked:
            logging.getLogger(__name__).info(
                "Full-text index v%d ready (%s): %d canonical items",
                SEARCH_INDEX_VERSION,
                dialect_name(db),
                count,
            )
        else:
            logging.getLogger(__name__).info(
                "No ranked full-text index on %s; using ILIKE fallback", dialect_name(db)
            )
        # PostgreSQL with the vector extension searches embeddings in SQL.
        if ensure_pgvector(db):
            logging.getLogger(__name__).info("pgvector ready for embedding search")
    # Every deployment starts with a real workspace and a grant for the configured
    # token, so a single-company Brain works with no extra setup.
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        # Unconditional: authentication has to work whether or not demo data is
        # seeded, otherwise a non-demo deployment could not authenticate at all.
        grant_workspace(db, workspace, settings.owner_token, role="owner")
        report_or_retire_stale_owner_grants(db, settings)
        # Plugins stay off by default; the registry mirrors the manifests, and
        # only a workspace that already used a plugin's tools gets it enabled.
        sync_tools(db)
        backfilled = backfill_enablement(db)
        if backfilled:
            logging.getLogger(__name__).info(
                "Enabled plugins already in use: %s", ", ".join(backfilled)
            )
        db.commit()
    for workspace_row in _workspaces():
        with SessionLocal() as db:
            backfill_provenance(db, workspace_row)
    if should_seed_demo(settings):
        with SessionLocal() as db:
            workspace = ensure_default_workspace(db)
            seed_demo(db, workspace.id)
    if (
        settings.embedding_backfill_on_startup
        and settings.env.lower() != "test"
        and (embedder := get_embedder()) is not None
    ):
        Thread(
            target=_backfill_embeddings,
            args=(embedder,),
            name="knowledge-embedding-backfill",
            daemon=True,
        ).start()
    mcp_manager = getattr(app.state, "mcp_session_manager", None)
    # Hosted Streamable HTTP MCP needs the session manager task group for the
    # life of the process. When hosting is disabled, skip it.
    if mcp_manager is not None:
        from .mcp_hosted import run_mcp_session_manager

        async with run_mcp_session_manager(mcp_manager):
            yield
    else:
        yield


from .mem0_shim import router as mem0_router


def _workspaces() -> list[str]:
    with SessionLocal() as db:
        return [row.id for row in db.scalars(select(Workspace)).all()]


def _backfill_embeddings(embedder: EmbeddingProvider) -> None:
    logger = logging.getLogger(__name__)
    try:
        with SessionLocal() as db:
            count = backfill_knowledge_embeddings(db, embedder)
        logger.info("Backfilled %d knowledge embeddings", count)
    except Exception as exc:  # noqa: BLE001 — lexical reads do not depend on backfill
        logger.warning("Knowledge embedding backfill failed: %s", type(exc).__name__)


app = FastAPI(
    title="Open Intelligence Brain API",
    description="A local-first governed knowledge workspace.",
    version="2.20.1",
    lifespan=lifespan,
)
app.include_router(mcp_http_router)
app.include_router(studio_router)
app.include_router(auth_router)
app.include_router(connections_router)
app.include_router(plugins_router)
app.include_router(plugin_oauth_apps_router)
app.include_router(model_metering_router)
app.include_router(model_providers_router)
app.include_router(laptop_bridge_router)
app.include_router(model_routing_router)
app.include_router(mcp_plugins_router)
app.include_router(mcp_catalog_router)
app.include_router(triggers_router)
app.include_router(tool_policies_router)
app.include_router(vault_admin_router)
app.include_router(mem0_router)
app.include_router(jobs_router)
app.include_router(agents_router)
app.include_router(timeline_router)

# Hosted Streamable HTTP MCP at /mcp (+ OAuth authorize/token/register). Must
# install before the SPA catch-all so /.well-known and /mcp are not HTML.
if settings.mcp_hosted:
    app.state.mcp_session_manager = install_hosted_mcp_routes(app)

_is_prod = settings.env.lower() == "production"
app.add_middleware(SecurityHeadersMiddleware, is_production=_is_prod)
if settings.rate_limit_enabled and settings.env.lower() != "test":
    app.add_middleware(
        RateLimitMiddleware,
        auth_limit=settings.rate_limit_auth_per_minute,
        write_limit=settings.rate_limit_write_per_minute,
        read_limit=settings.rate_limit_read_per_minute,
    )
app.add_middleware(AccessLogMiddleware)
app.add_middleware(RequestIdMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_origin_regex=settings.cors_origin_regex or None,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=[
        "Content-Type",
        "Authorization",
        "X-Brain-Token",
        "X-Brain-Workspace",
        "X-Brain-Session",
        "X-Request-ID",
        "Mcp-Session-Id",
        "Last-Event-ID",
        "MCP-Protocol-Version",
    ],
)
if serves_loopback_only(settings):
    app.add_middleware(LoopbackOnlyMiddleware)
# Outermost: a request whose Host is not ours (DNS rebinding) never reaches a route.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=trusted_hosts(settings), www_redirect=False)


def resolve_access(
    x_brain_token: str = Header(default=""),
    x_brain_session: str = Header(default=""),
    x_brain_workspace: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> WorkspaceAccess:
    """Authenticate the caller and pin every request to one workspace.

    Two credential classes, deliberately in two different headers:

    - `X-Brain-Token`   a machine credential from `workspace_grants`
    - `X-Brain-Session` a human session from `user_sessions`

    Neither is accepted where the other is expected, so an audit row can always
    say which class acted. Sending both is refused rather than silently picking
    one — a request whose actor is ambiguous is exactly what the separation
    exists to prevent.

    This replaces the old single `require_owner` check. A credential that is
    not granted the named workspace gets 401 and reads nothing; a record that
    exists in another workspace is reported as 404 so its existence is not
    confirmed.
    """
    if x_brain_token and x_brain_session:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Send exactly one credential"
        )
    return resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)


def read_scope(access: WorkspaceAccess = Depends(resolve_access)) -> ReadScope:
    """The read authority for a request: one workspace, one role's sensitivities.

    Handed to services so every collection query is narrowed by the same rule
    `require_in_workspace` applies to a single record. Passing a bare
    `workspace_id` around is what allowed `sensitivity` to go unenforced.
    """
    return ReadScope.of(access)


def proposal_view(
    proposal: Proposal,
    source_title: str,
    targets: dict[str, str] | None = None,
    premises: dict[str, str] | None = None,
) -> ProposalRead:
    """`targets` maps knowledge ids the caller may read to their wording.

    A target outside the caller's scope is reported as a plain `new` proposal
    with no id, so an update proposal never reveals private knowledge.
    """
    view = ProposalRead.model_validate(proposal).model_copy(update={"source_title": source_title})
    target = proposal.target_knowledge_id
    updates = {}
    if target and targets is not None and target in targets:
        updates["target_statement"] = targets[target]
    elif target:
        updates.update(relation="new", target_knowledge_id=None)
    if proposal.conflict_with_id and (targets is None or proposal.conflict_with_id not in targets):
        updates.update(conflict_with_id=None, conflict_note=None)
    if premises is not None:
        updates["premises"] = [
            {"id": premise_id, "statement": premises[premise_id]}
            for premise_id in view.derived_from
            if premise_id in premises
        ]
    return view.model_copy(update=updates) if updates else view


def dream_run_view(run: DreamRun) -> DreamRunRead:
    try:
        stats = json.loads(run.stats or "{}")
    except (TypeError, ValueError):
        stats = {}
    if not isinstance(stats, dict):
        stats = {}
    return DreamRunRead(
        id=run.id,
        status=run.status,
        requested_at=run.requested_at,
        not_before=run.not_before,
        started_at=run.started_at,
        finished_at=run.finished_at,
        stats=stats,
        error=run.error or "",
    )


def readable_targets(db: Session, scope: ReadScope, proposals: list[Proposal]) -> dict[str, str]:
    ids = {p.target_knowledge_id for p in proposals if p.target_knowledge_id}
    ids.update(p.conflict_with_id for p in proposals if p.conflict_with_id)
    for proposal in proposals:
        try:
            ids.update(json.loads(proposal.derived_from or "[]"))
        except (TypeError, ValueError):
            pass
    if not ids:
        return {}
    rows = db.execute(
        scope.apply(
            select(Knowledge.id, Knowledge.statement).where(
                Knowledge.id.in_(ids), Knowledge.status == "canonical"
            ),
            Knowledge,
        )
    ).all()
    return dict(rows)


def readable_premises(db: Session, scope: ReadScope, proposals: list[Proposal]) -> dict[str, str]:
    ids: set[str] = set()
    for proposal in proposals:
        try:
            ids.update(json.loads(proposal.derived_from or "[]"))
        except (TypeError, ValueError):
            continue
    if not ids:
        return {}
    rows = db.execute(
        scope.apply(
            select(Knowledge.id, Knowledge.statement).where(
                Knowledge.id.in_(ids), Knowledge.status.in_(("canonical", "superseded"))
            ),
            Knowledge,
        )
    ).all()
    return dict(rows)


def update_target_for(
    db: Session, access: WorkspaceAccess, proposal: Proposal, as_new: bool
) -> Knowledge | None:
    """The approved item this proposal should revise, or None to add it as new."""
    if as_new or proposal.relation not in ("update", "contradiction"):
        return None
    if not proposal.target_knowledge_id:
        return None
    try:
        return require_in_workspace(db, access, Knowledge, proposal.target_knowledge_id)
    except HTTPException:
        # Not readable by this reviewer (or gone): they cannot judge the
        # change, so the proposal is approved as a separate item.
        return None


def approval_target_for(
    db: Session, access: WorkspaceAccess, proposal: Proposal, as_new: bool
) -> Knowledge | None:
    target = update_target_for(db, access, proposal, as_new)
    if target is not None or as_new or proposal.relation != "extends":
        return target
    if not proposal.target_knowledge_id:
        return None
    try:
        return require_in_workspace(db, access, Knowledge, proposal.target_knowledge_id)
    except HTTPException:
        return None


def source_view(db: Session, source: Source, proposal_count: int = 0) -> SourceRead:
    return source_read(source, latest_source_version(db, source.id), proposal_count)


def source_read(source: Source, version: SourceVersion | None, proposal_count: int) -> SourceRead:
    return SourceRead.model_validate(source).model_copy(
        update={
            "content": version.content if version else source.content,
            "proposal_count": proposal_count,
            "current_version": version.version if version else 1,
            "content_hash": version.content_hash if version else "",
        }
    )


def knowledge_view(
    item: Knowledge,
    source_title: str,
    *,
    revision_count: int,
    stale: bool,
    conflicts: dict[str, list[str]] | None = None,
    entities: list[Entity] | None = None,
) -> KnowledgeRead:
    return KnowledgeRead.model_validate(item).model_copy(
        update={
            "source_title": source_title,
            "revision_count": revision_count,
            "stale": stale,
            "conflict_ids": (conflicts or {}).get(item.id, []),
            "entities": [
                EntityChip(id=entity.id, name=entity.name, kind=entity.kind)
                for entity in entities or []
            ],
            "due_for_review": is_due_for_review(item),
            "expired": is_expired(item),
        }
    )


def entity_view(entity: Entity, count: int) -> EntityRead:
    return EntityRead(
        id=entity.id,
        name=entity.name,
        kind=entity.kind,
        aliases=parse_aliases(entity.aliases),
        item_count=count,
    )


def knowledge_views(db: Session, scope: ReadScope, items: list[Knowledge]) -> list[KnowledgeRead]:
    """Readable items with source titles, conflicts and entities, in order."""
    titles = {
        source_id: title
        for source_id, title in db.execute(
            scope.apply(
                select(Source.id, Source.title).where(
                    Source.id.in_({item.source_id for item in items})
                ),
                Source,
            )
        ).all()
    }
    conflicts = conflict_map(items)
    linked = entities_for_items(db, scope, [item.id for item in items])
    revisions = knowledge_revision_counts(db, [item.id for item in items])
    stale = stale_knowledge_ids(db, items)
    evidence = search_provenance(db, scope, items)
    return [
        knowledge_view(
            item,
            titles[item.source_id],
            revision_count=revisions.get(item.id, 0),
            stale=item.id in stale,
            conflicts=conflicts,
            entities=linked.get(item.id),
        ).model_copy(update=evidence.get(item.id, {}))
        for item in items
        if item.source_id in titles
    ]


@app.post("/api/v1/local/claim")
def claim_local_owner_token(payload: LocalClaimRequest):
    from .local_claim import consume_claim_code

    if not consume_claim_code(payload.code):
        raise HTTPException(status_code=404, detail="Local claim code not found or expired")
    return {"token": settings.owner_token}


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready(db: Session = Depends(get_db)):
    db.scalar(select(func.count(Source.id)))
    return {"status": "ready"}


@app.get("/api/v1/workspaces", response_model=list[WorkspaceRead])
def list_workspaces(
    access: WorkspaceAccess = Depends(resolve_access), db: Session = Depends(get_db)
):
    """Every workspace the caller's credential reaches. Never a global list."""
    if access.actor_kind == "user":
        from .models import WorkspaceMember

        rows = (
            db.execute(
                select(Workspace)
                .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
                .where(WorkspaceMember.user_id == access.actor_id)
                .order_by(Workspace.created_at)
            )
            .scalars()
            .all()
        )
        return list(rows)

    # Hashed API credentials bind to exactly one workspace (access.workspace).
    # Legacy grants may span several; look those up by raw principal only when
    # the principal still matches a grant row (bootstrap / test tokens).
    if access.credential_id is not None:
        return [access.workspace]

    grant_rows = (
        db.execute(
            select(Workspace)
            .join(
                WorkspaceGrant,
                WorkspaceGrant.workspace_id == Workspace.id,
            )
            .where(WorkspaceGrant.principal == access.principal)
            .order_by(Workspace.created_at)
        )
        .scalars()
        .all()
    )
    if grant_rows:
        return list(grant_rows)
    return [access.workspace]


@app.post("/api/v1/workspaces", response_model=WorkspaceCreated, status_code=201)
def create_workspace(
    payload: WorkspaceCreate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Give the caller a second company's Brain.

    Creating a workspace is an owner action and always makes the creator an
    owner, so the new workspace is reachable without a second setup step. A
    person becomes an owner member; an API key gets a new hashed owner key for
    the new workspace (returned once in `owner_token`); the legacy bootstrap
    token gets a grant for its own secret. A public identifier (key prefix or
    user id) is never stored as a grant.
    """
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can create a workspace",
        )
    if access.actor_kind not in ("user", "token"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This caller cannot create a workspace",
        )
    if db.scalar(select(Workspace.id).where(Workspace.slug == payload.slug)) is not None:
        raise HTTPException(status_code=409, detail="That workspace slug is already in use")
    workspace = Workspace(id=new_id("ws"), slug=payload.slug, name=payload.name)
    db.add(workspace)
    db.flush()
    owner_token: str | None = None
    if access.actor_kind == "user":
        from .identity import add_member
        from .models import User

        user = db.get(User, access.actor_id)
        if user is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unknown user")
        add_member(db, workspace, user, role="owner")
    elif access.credential_id is not None:
        from .credentials import capped_expiry, create_api_credential

        creator = db.get(ApiCredential, access.credential_id)
        owner_token, _ = create_api_credential(
            db,
            workspace,
            name=f"Owner key for {workspace.slug}",
            role="owner",
            scopes=sorted(access.scopes) if access.scopes else None,
            max_sensitivity=access.max_sensitivity,
            owner_user_id=creator.owner_user_id if creator is not None else None,
            expires_at=capped_expiry(db, None, credential_id=access.credential_id),
        )
    else:
        # Legacy plaintext grant: here the principal is the caller's raw secret.
        from .credentials import capped_expiry

        try:
            grant_workspace(
                db,
                workspace,
                access.principal,
                role="owner",
                expires_at=capped_expiry(db, None, grant_id=access.grant_id),
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This caller cannot create a workspace",
            ) from exc
    audit_access(db, access, "workspace.created", f"Created {workspace.name} ({workspace.slug})")
    db.commit()
    db.refresh(workspace)
    return WorkspaceCreated.model_validate(workspace).model_copy(
        update={"owner_token": owner_token}
    )


@app.post("/api/v1/workspaces/{workspace_slug}/tokens", response_model=TokenRead, status_code=201)
def create_workspace_token(
    workspace_slug: str,
    payload: TokenCreate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Mint a hashed API credential for a workspace.

    Only owners and admins can create tokens. The raw secret is returned exactly
    once in `principal`. Scopes, when provided, are enforced on every later
    request; omit them for an unrestricted machine key (still bound to role).
    """
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can create access tokens",
        )
    workspace = db.scalar(select(Workspace).where(Workspace.slug == workspace_slug))
    if workspace is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    if workspace.id != access.workspace_id:
        raise HTTPException(status_code=404, detail="Workspace not found")

    from .credentials import capped_expiry, create_api_credential, validate_scopes

    scopes = payload.scopes
    if scopes is None and payload.scope:
        scopes = [s.strip() for s in payload.scope.split(",") if s.strip()]
    try:
        normalised = validate_scopes(scopes)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    role_rank = {"member": 0, "admin": 1, "owner": 2}
    if role_rank[payload.role] > role_rank[access.role]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Requested role exceeds your role",
        )

    effective_rank = max(
        (SENSITIVITY_RANK[value] for value in access.permitted),
        default=-1,
    )
    if (
        payload.max_sensitivity is not None
        and SENSITIVITY_RANK[payload.max_sensitivity] > effective_rank
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Requested sensitivity exceeds your effective ceiling",
        )

    if access.scopes is not None and (
        normalised is None or not set(normalised).issubset(access.scopes)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Requested scopes must be a non-null subset of your credential scopes",
        )

    max_sensitivity = payload.max_sensitivity
    if max_sensitivity is None and access.max_sensitivity is not None:
        max_sensitivity = access.max_sensitivity

    expires_at = None
    if payload.expires_in_hours is not None:
        expires_at = datetime.now(UTC) + timedelta(hours=payload.expires_in_hours)
    expires_at = capped_expiry(
        db, expires_at, credential_id=access.credential_id, grant_id=access.grant_id
    )
    owner_user_id = access.actor_id if access.actor_kind == "user" else None
    raw, cred = create_api_credential(
        db,
        workspace,
        name=payload.name,
        role=payload.role,
        scopes=normalised,
        max_sensitivity=max_sensitivity,
        expires_at=expires_at,
        owner_user_id=owner_user_id,
    )
    scope_label = ",".join(normalised) if normalised else None
    audit_access(
        db,
        access,
        "token.created",
        f"Created {payload.role} credential"
        + (f" scoped to {scope_label}" if scope_label else "")
        + f" (max sensitivity: {payload.max_sensitivity or 'role default'})"
        + (f" ({payload.name})" if payload.name else ""),
    )
    db.commit()
    db.refresh(cred)
    return TokenRead(
        id=cred.id,
        workspace_id=cred.workspace_id,
        principal=raw,
        role=cred.role,
        name=cred.name,
        max_sensitivity=cred.max_sensitivity,
        scope=scope_label,
        scopes=list(normalised or []),
        expires_at=cred.expires_at,
        created_at=cred.created_at,
    )


@app.get("/api/v1/workspaces/{workspace_slug}/tokens", response_model=list[TokenListRead])
def list_workspace_tokens(
    workspace_slug: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """List credentials for a workspace. Only owners and admins.

    Returns previews only — never raw secrets. Includes hashed API keys and
    legacy workspace_grants (bootstrap owner token shown as a preview).
    """
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can list tokens",
        )
    workspace = db.scalar(select(Workspace).where(Workspace.slug == workspace_slug))
    if workspace is None or workspace.id != access.workspace_id:
        raise HTTPException(status_code=404, detail="Workspace not found")

    from .credentials import list_api_credentials, scopes_for_credential

    rows: list[TokenListRead] = []
    for cred in list_api_credentials(db, workspace.id):
        scopes = scopes_for_credential(db, cred)
        rows.append(
            TokenListRead(
                id=cred.id,
                workspace_id=cred.workspace_id,
                principal_preview=token_preview(cred.key_prefix),
                role=cred.role,
                name=cred.name,
                max_sensitivity=cred.max_sensitivity,
                scope=",".join(scopes) if scopes else None,
                scopes=scopes,
                expires_at=cred.expires_at,
                created_at=cred.created_at,
                last_used_at=cred.last_used_at,
                revoked_at=cred.revoked_at,
                legacy_read_access=cred.legacy_read_access,
                kind="api_key",
                trusted=cred.trusted,
            )
        )
    grants = db.scalars(
        select(WorkspaceGrant).where(WorkspaceGrant.workspace_id == workspace.id)
    ).all()
    for grant in grants:
        rows.append(
            TokenListRead(
                id=grant.id,
                workspace_id=grant.workspace_id,
                principal_preview=token_preview(grant.principal),
                role=grant.role,
                name="",
                scope=grant.scope,
                scopes=[grant.scope] if grant.scope else [],
                expires_at=grant.expires_at,
                created_at=grant.created_at,
                legacy_read_access=False,
                kind="legacy_grant",
            )
        )
    return rows


@app.patch(
    "/api/v1/workspaces/{workspace_slug}/tokens/{token_id}/trust",
    response_model=TokenListRead,
)
def update_workspace_token_trust(
    workspace_slug: str,
    token_id: str,
    payload: TokenTrustUpdate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Set whether an API key is trusted for workspace capture approval."""
    require_scope(access, "admin")
    if access.actor_kind != "user" or access.role not in {"owner", "admin"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a human owner or admin can change key trust",
        )
    workspace = db.scalar(select(Workspace).where(Workspace.slug == workspace_slug))
    if workspace is None or workspace.id != access.workspace_id:
        raise HTTPException(status_code=404, detail="Workspace not found")

    from .credentials import scopes_for_credential
    from .models import ApiCredential

    credential = db.get(ApiCredential, token_id)
    if credential is None or credential.workspace_id != workspace.id:
        raise HTTPException(status_code=404, detail="API credential not found")
    credential.trusted = payload.trusted
    audit_access(
        db,
        access,
        "token.trust_updated",
        f"Set API credential {token_id} trusted={payload.trusted}",
    )
    db.commit()
    db.refresh(credential)
    scopes = scopes_for_credential(db, credential)
    return TokenListRead(
        id=credential.id,
        workspace_id=credential.workspace_id,
        principal_preview=token_preview(credential.key_prefix),
        role=credential.role,
        name=credential.name,
        max_sensitivity=credential.max_sensitivity,
        scope=",".join(scopes) if scopes else None,
        scopes=scopes,
        expires_at=credential.expires_at,
        created_at=credential.created_at,
        last_used_at=credential.last_used_at,
        revoked_at=credential.revoked_at,
        kind="api_key",
        trusted=credential.trusted,
    )


@app.delete("/api/v1/workspaces/{workspace_slug}/tokens/{token_id}", status_code=204)
def revoke_workspace_token(
    workspace_slug: str,
    token_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Revoke an access token. Only owners and admins."""
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can revoke tokens",
        )
    workspace = db.scalar(select(Workspace).where(Workspace.slug == workspace_slug))
    if workspace is None or workspace.id != access.workspace_id:
        raise HTTPException(status_code=404, detail="Workspace not found")

    from .credentials import revoke_api_credential
    from .models import ApiCredential

    if revoke_api_credential(db, token_id, workspace.id):
        audit_access(db, access, "token.revoked", f"Revoked API credential {token_id}")
        db.commit()
        return None

    grant = db.get(WorkspaceGrant, token_id)
    if grant is None or grant.workspace_id != workspace.id:
        # Also accept api credential id that was already revoked — 404 either way.
        cred = db.get(ApiCredential, token_id)
        if cred is None or cred.workspace_id != workspace.id:
            raise HTTPException(status_code=404, detail="Token not found")
        raise HTTPException(status_code=404, detail="Token not found")
    delete_oauth_rows_for_grant(db, grant.id)
    db.delete(grant)
    audit_access(db, access, "token.revoked", f"Revoked token {token_id}")
    db.commit()
    return None


@app.patch(
    "/api/v1/workspaces/{workspace_slug}/tokens/{token_id}/read-access",
    status_code=204,
)
def restrict_legacy_read_access(
    workspace_slug: str,
    token_id: str,
    payload: LegacyReadAccessUpdate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "admin")
    if access.actor_kind != "user" or not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a human owner or admin can restrict legacy read access",
        )
    workspace = db.scalar(select(Workspace).where(Workspace.slug == workspace_slug))
    if workspace is None or workspace.id != access.workspace_id:
        raise HTTPException(status_code=404, detail="Workspace not found")
    credential = db.scalar(
        select(ApiCredential).where(
            ApiCredential.id == token_id,
            ApiCredential.workspace_id == workspace.id,
        )
    )
    if credential is None:
        raise HTTPException(status_code=404, detail="Token not found")
    if credential.legacy_read_access and payload.legacy_read_access is False:
        credential.legacy_read_access = False
        audit_access(
            db,
            access,
            "token.legacy_read_restricted",
            f"Restricted API credential {token_id} to its scopes",
        )
        db.commit()
    return None


@app.get("/api/v1/workspaces/{workspace_slug}/policy", response_model=WorkspacePolicyRead)
def get_workspace_policy(
    workspace_slug: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Retrieve auto-governance policy for a workspace. Only owners and admins."""
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can view workspace policy",
        )
    workspace = db.scalar(
        select(Workspace).where(
            or_(Workspace.slug == workspace_slug, Workspace.id == workspace_slug)
        )
    )
    if workspace is None or workspace.id != access.workspace_id:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return get_or_create_workspace_policy(db, workspace.id)


@app.put("/api/v1/workspaces/{workspace_slug}/policy", response_model=WorkspacePolicyRead)
def update_workspace_policy_endpoint(
    workspace_slug: str,
    payload: WorkspacePolicyUpdate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Update auto-governance policy for a workspace. Only owners and admins."""
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can update workspace policy",
        )
    if (payload.capture_approval_mode is not None or payload.auto_approve_enabled is not None) and (
        access.actor_kind != "user" or access.role not in {"owner", "admin"}
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a human owner or admin can change capture approval mode",
        )
    workspace = db.scalar(
        select(Workspace).where(
            or_(Workspace.slug == workspace_slug, Workspace.id == workspace_slug)
        )
    )
    if workspace is None or workspace.id != access.workspace_id:
        raise HTTPException(status_code=404, detail="Workspace not found")
    updated = update_workspace_policy(db, workspace.id, payload)
    audit_access(
        db,
        access,
        "workspace.policy_updated",
        f"Updated policy: capture_approval_mode={updated.capture_approval_mode}, "
        f"auto_approve={updated.auto_approve_enabled}, types={updated.auto_approve_types}",
    )
    db.commit()
    return updated


@app.get("/api/v1/mcp/connections", response_model=list[McpConnectionRead])
def list_mcp_connections(
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Which MCP clients have reached this workspace. Owner/admin only.

    Telemetry only — never a credential. Covers BOTH auth shapes: OAuth-issued
    clients (named) and direct-bearer agents such as Antigravity. `status`
    reflects last-seen recency: active (<5m), idle (<24h), else stale.
    """
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can view MCP connections",
        )
    rows = db.scalars(
        select(McpConnection)
        .where(McpConnection.workspace_id == access.workspace_id)
        .order_by(McpConnection.last_seen.desc())
    ).all()
    now = datetime.now(UTC)
    out: list[McpConnectionRead] = []
    for r in rows:
        last = r.last_seen.replace(tzinfo=UTC) if r.last_seen.tzinfo is None else r.last_seen
        age = (now - last).total_seconds()
        conn_status = "active" if age < 300 else ("idle" if age < 86400 else "expired")
        out.append(
            McpConnectionRead(
                id=r.id,
                client_id=r.client_id,
                client_name=r.client_name,
                source_kind=r.source_kind,
                principal_preview=r.principal_preview,
                role=r.role,
                user_agent=r.user_agent,
                access_count=r.access_count,
                first_seen=r.first_seen,
                last_seen=r.last_seen,
                status=conn_status,
            )
        )
    return out


@app.get("/api/v1/overview", response_model=OverviewRead)
def get_overview(
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "brain:read")
    result = overview(db, scope)
    if access.can_administer:
        result["legacy_read_access_count"] = (
            db.scalar(
                select(func.count(ApiCredential.id)).where(
                    ApiCredential.workspace_id == scope.workspace_id,
                    ApiCredential.revoked_at.is_(None),
                    ApiCredential.legacy_read_access.is_(True),
                )
            )
            or 0
        )
    return result


@app.get("/api/v1/graph")
def get_graph(
    include_superseded: bool = False,
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    """Knowledge graph: sources + approved knowledge + edges. Read-only.

    Node/edge shape follows the Supermemory memory-graph contract so a client can
    render it (and later drop in their force engine). Scope-narrowed like every
    other read; never returns proposals or anything above the caller's ceiling.
    """
    require_any_scope(access, "brain:read", "graph:read")
    from .graph import build_graph

    return build_graph(db, scope, include_superseded=include_superseded)


@app.get("/api/v1/sources", response_model=list[SourceRead])
def list_sources(
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "sources:read")
    rows = db.execute(
        scope.apply(
            select(Source, func.count(Proposal.id)).outerjoin(
                Proposal, Proposal.source_id == Source.id
            ),
            Source,
        )
        .group_by(Source.id)
        .order_by(Source.created_at.desc())
    ).all()
    versions = latest_source_versions(db, [source.id for source, _ in rows])
    return [source_read(source, versions.get(source.id), count) for source, count in rows]


@app.post("/api/v1/connectors/{provider}/ingest", response_model=SourceRead, status_code=201)
def connector_ingest(
    provider: str,
    payload: ConnectorIngestRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Fetch one document through a content plugin and ingest it for human review.

    External content becomes a source + candidate proposals — never canonical.
    The plugin and its service must be enabled for the workspace. A one-time
    token is used for the read only and never stored; a saved connection's
    token stays in the vault. A provider failure is a clean 502 and never
    blocks reads, review, or export.
    """
    require_scope(access, "connectors:manage")
    manifest = get_manifest(provider)
    tool = manifest.ingest_tool if manifest is not None else None
    if manifest is None or tool is None:
        raise HTTPException(status_code=404, detail="Unknown connector")
    if not service_enabled(db, access.workspace_id, manifest.id, tool.service):
        raise HTTPException(status_code=409, detail="plugin_not_enabled")
    connection = None
    if payload.connection_id:
        connection = owned_connection(db, access, manifest.id, payload.connection_id)
        if connection is None:
            raise HTTPException(status_code=404, detail="Connection not found")
    try:
        fetched = fetch_document(
            db,
            manifest,
            payload.document_id,
            token=payload.access_token,
            connection=connection,
        )
        source = ingest_fetched(
            db, access.workspace_id, fetched, sensitivity=payload.sensitivity, actor=access
        )
    except ConnectorError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return source


def capture_content(payload: CaptureRequest) -> tuple[str, str]:
    text = (payload.text or "").strip()
    url = (payload.url or "").strip()
    content = f"{text}\n\nSource: {url}" if text and url else text or url
    title = (payload.title or "").strip()
    if len(title) < 3:
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
        if first_line and payload.kind != "transcript":
            title = first_line if len(first_line) <= 80 else first_line[:79].rstrip() + "…"
        elif url:
            from urllib.parse import urlsplit

            parts = urlsplit(url)
            title = (parts.netloc + parts.path).rstrip("/")[:120]
    if len(title) < 3:
        label = "Meeting transcript" if payload.kind == "transcript" else "Quick capture"
        title = f"{label} {datetime.now(UTC).date().isoformat()}"
    return content, title


@app.post("/api/v1/capture", response_model=SourceRead, status_code=201)
def quick_capture(
    payload: CaptureRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Capture a note, clipped page, shared link or voice note as a source.

    The text is kept as given (a link is appended as "Source: <url>"), so the
    capture is an ordinary source. Eligible proposals may be auto-approved by
    workspace policy.
    """
    require_scope(access, "sources:write")
    content, title = capture_content(payload)
    if len(content) < 20:
        raise HTTPException(status_code=422, detail="Too short to capture: add a few words.")
    source = create_source_with_proposals(
        db,
        SourceCreate(
            title=title, kind=payload.kind, sensitivity=payload.sensitivity, content=content
        ),
        access.workspace_id,
        actor=access,
    )
    audit(
        db,
        access.workspace_id,
        "source.captured",
        "source",
        source.id,
        f"via {payload.via}",
        actor=access,
    )
    db.commit()
    count = (
        db.scalar(
            select(func.count(Proposal.id)).where(
                Proposal.source_id == source.id, Proposal.workspace_id == access.workspace_id
            )
        )
        or 0
    )
    return source_view(db, source, count)


@app.get("/api/v1/scratchpad", response_model=list[AgentNoteRead])
def list_scratchpad(
    topic: str = Query(default="", max_length=160),
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Agents' live working notes in this workspace, at sensitivities the caller may read."""
    require_any_scope(access, "memory:read")
    return list_notes(db, ReadScope.of(access), author=None, topic=topic, limit=200)


@app.delete("/api/v1/scratchpad/{note_id}", status_code=204)
def delete_scratch_note(
    note_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "memory:write")
    author = (
        None if access.can_administer and access.scopes is None else token_preview(access.principal)
    )
    try:
        note = readable_note(db, ReadScope.of(access), note_id, author=author)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    db.delete(note)
    db.commit()


@app.post("/api/v1/scratchpad/{note_id}/promote", response_model=SourceRead, status_code=201)
def promote_scratch_note(
    note_id: str,
    payload: PromoteNoteRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """File a note as a source; its sentences go to the review queue."""
    require_scope(access, "sources:write")
    try:
        note = readable_note(db, ReadScope.of(access), note_id, author=None)
        source = promote_note(db, note, title=payload.title, actor=access)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ScratchpadError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    count = (
        db.scalar(
            select(func.count(Proposal.id)).where(
                Proposal.source_id == source.id, Proposal.workspace_id == access.workspace_id
            )
        )
        or 0
    )
    return source_view(db, source, count)


@app.get("/api/v1/search/sources", response_model=list[SourceHitRead])
def search_source_text(
    q: str = Query(min_length=2, max_length=500),
    limit: int = Query(default=10, ge=1, le=30),
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Sentences in readable sources, each labelled unreviewed or approved."""
    require_any_scope(access, "sources:read")
    return [hit.__dict__ for hit in search_sources(db, ReadScope.of(access), q, limit=limit)]


MAX_CONCURRENT_CHAT_IMPORTS = 2
CHAT_IMPORT_WAIT_SECONDS = 30.0
_chat_import_slots = BoundedSemaphore(MAX_CONCURRENT_CHAT_IMPORTS)


async def read_chat_export_upload(
    file: UploadFile,
) -> tuple[str, list[ImportedConversation], list[UnreadableConversation]]:
    acquired = await run_in_threadpool(_chat_import_slots.acquire, timeout=CHAT_IMPORT_WAIT_SECONDS)
    if not acquired:
        raise HTTPException(
            status_code=429, detail="Too many chat imports in progress; retry shortly."
        )
    try:
        raw = bytearray()
        while chunk := await file.read(64 * 1024):
            if len(raw) + len(chunk) > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=413, detail="Chat export exceeds the 50 MB upload limit."
                )
            raw.extend(chunk)
        try:
            return await run_in_threadpool(read_export, bytes(raw))
        except ImportFormatError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        _chat_import_slots.release()


def chat_preview_row(
    conversation: ImportedConversation, provider: str
) -> dict[str, str | int | None]:
    return {
        "external_id": conversation.external_id,
        "title": conversation_title(conversation, provider),
        "created_at": conversation.created_at.isoformat() if conversation.created_at else None,
        "user_turns": sum(role == "user" for role, _ in conversation.turns),
        "assistant_turns": sum(role == "assistant" for role, _ in conversation.turns),
        "chars": sum(len(text) for _, text in conversation.turns),
    }


def unreadable_chat_row(conversation: UnreadableConversation) -> dict[str, str | None]:
    return {
        "external_id": conversation.external_id,
        "title": conversation.title,
        "reason": conversation.reason,
    }


@app.post("/api/v1/import/chats/preview")
async def preview_chat_import(
    file: UploadFile = File(...),
    access: WorkspaceAccess = Depends(resolve_access),
):
    require_scope(access, "imports:create")
    provider, conversations, unreadable = await read_chat_export_upload(file)
    if not conversations:
        raise HTTPException(status_code=400, detail="No readable conversations in this export.")
    return {
        "provider": provider,
        "conversations": [
            chat_preview_row(conversation, provider) for conversation in conversations
        ],
        "unreadable": [unreadable_chat_row(conversation) for conversation in unreadable],
        "total": len(conversations),
    }


@app.post("/api/v1/import/chats")
async def import_chats(
    file: UploadFile = File(...),
    conversation_ids: str | None = Form(default=None),
    all: bool = Form(default=False),
    include_assistant: bool = Form(default=False),
    sensitivity: str = Form(default="private"),
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "imports:create")
    if sensitivity not in {"private", "internal", "public"}:
        raise HTTPException(
            status_code=422, detail="Sensitivity must be private, internal, or public."
        )
    provider, conversations, unreadable = await read_chat_export_upload(file)
    if not conversations:
        raise HTTPException(status_code=400, detail="No readable conversations in this export.")

    if all:
        if len(conversations) + len(unreadable) > 500:
            raise HTTPException(
                status_code=400, detail="A chat import is limited to 500 conversations."
            )
        selected = conversations
        skipped: list[dict[str, str | None]] = [
            {
                "external_id": conversation.external_id,
                "title": conversation.title,
                "reason": "unreadable",
            }
            for conversation in unreadable
        ]
    else:
        if conversation_ids is None:
            raise HTTPException(
                status_code=400,
                detail="Provide conversation_ids or set all=true to import conversations.",
            )
        try:
            requested_ids = json.loads(conversation_ids)
        except (json.JSONDecodeError, TypeError) as exc:
            raise HTTPException(
                status_code=400, detail="conversation_ids must be a JSON list."
            ) from exc
        if not isinstance(requested_ids, list) or any(
            not isinstance(item, str) for item in requested_ids
        ):
            raise HTTPException(
                status_code=400, detail="conversation_ids must be a JSON list of strings."
            )
        if len(requested_ids) > 500:
            raise HTTPException(
                status_code=400, detail="A chat import is limited to 500 conversations."
            )
        by_id = {conversation.external_id: conversation for conversation in conversations}
        unreadable_by_id = {
            conversation.external_id: conversation
            for conversation in unreadable
            if conversation.external_id is not None
        }
        selected = []
        skipped = []
        for external_id in requested_ids:
            conversation = by_id.get(external_id)
            if conversation is None:
                unreadable_conversation = unreadable_by_id.get(external_id)
                skipped.append(
                    {
                        "external_id": external_id,
                        "title": (unreadable_conversation.title if unreadable_conversation else ""),
                        "reason": ("unreadable" if unreadable_conversation else "not in file"),
                    }
                )
            else:
                selected.append(conversation)

    created: list[dict[str, int | str]] = []
    for conversation in selected:
        sources = conversation_sources(
            conversation,
            provider,
            include_assistant=include_assistant,
            sensitivity=sensitivity,
        )
        if not sources:
            skipped.append(
                {
                    "external_id": conversation.external_id,
                    "title": conversation_title(conversation, provider),
                    "reason": "too short",
                }
            )
            continue

        for source_payload in sources:
            digest = content_hash(normalize_transcript(source_payload.content))
            already_imported = db.scalar(
                select(SourceVersion.id)
                .join(Source, Source.id == SourceVersion.source_id)
                .where(Source.workspace_id == access.workspace_id)
                .where(SourceVersion.content_hash == digest)
            )
            if already_imported is not None:
                skipped.append(
                    {
                        "external_id": conversation.external_id,
                        "title": source_payload.title,
                        "reason": "already imported",
                    }
                )
                continue

            source = create_source_with_proposals(
                db,
                source_payload,
                access.workspace_id,
                actor=access,
                allow_auto_approval=False,
            )
            proposals = (
                db.scalar(select(func.count(Proposal.id)).where(Proposal.source_id == source.id))
                or 0
            )
            created.append({"source_id": source.id, "title": source.title, "proposals": proposals})

    audit(
        db,
        access.workspace_id,
        "source.imported_chats",
        "chat_import",
        new_id("imp"),
        f"Imported {provider} chats: {len(created)} source parts created, {len(skipped)} skipped",
        actor=access,
    )
    db.commit()
    return {"provider": provider, "created": created, "skipped": skipped}


@app.post("/api/v1/sources", response_model=SourceRead, status_code=201)
def create_source(
    payload: SourceCreate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "sources:write")
    source = create_source_with_proposals(db, payload, access.workspace_id, actor=access)
    count = (
        db.scalar(
            select(func.count(Proposal.id)).where(
                Proposal.source_id == source.id,
                Proposal.workspace_id == access.workspace_id,
            )
        )
        or 0
    )
    return source_view(db, source, count)


@app.post("/api/v1/proposals/derived", response_model=ProposalRead, status_code=201)
def create_derived(
    payload: DerivedProposalCreate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "sources:write")
    try:
        proposal = create_derived_proposal(
            db,
            access,
            payload.statement,
            payload.rationale,
            payload.premise_ids,
            payload.type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    source = db.get(Source, proposal.source_id)
    targets = readable_targets(db, ReadScope.of(access), [proposal])
    premises = readable_premises(db, ReadScope.of(access), [proposal])
    return proposal_view(proposal, source.title if source else "", targets, premises)


@app.post("/api/v1/sources/{source_id}/sync-derived")
def sync_derived(
    source_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    """Pull this source's engine-derived facts into the review queue.

    Explicit and human-triggered, never automatic: derivation is asynchronous
    on the engine side, so pulling at capture time would find an empty queue
    and teach users that the feature does nothing. Sync creates proposals
    only — approval stays the sole path to canonical knowledge.

    Refuses a source outside the caller's workspace with 404 like every other
    record route, rather than returning a quiet zero that a caller cannot tell
    apart from "nothing to derive".
    """
    require_scope(access, "sources:write")
    require_in_workspace(db, access, Source, source_id)
    created = sync_derived_proposals(db, scope, source_id)
    return {"created": created}


@app.get("/api/v1/sources/{source_id}/versions", response_model=list[SourceVersionRead])
def list_source_versions(
    source_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "sources:read")
    require_in_workspace(db, access, Source, source_id)
    versions = list(
        db.scalars(
            select(SourceVersion)
            .where(SourceVersion.source_id == source_id)
            .order_by(SourceVersion.version.desc())
        ).all()
    )
    result = []
    for version in versions:
        span_count = (
            db.scalar(
                select(func.count(SourceSpan.id)).where(SourceSpan.source_version_id == version.id)
            )
            or 0
        )
        proposal_count = (
            db.scalar(
                select(func.count(ProposalEvidence.proposal_id)).where(
                    ProposalEvidence.source_version_id == version.id
                )
            )
            or 0
        )
        result.append(
            SourceVersionRead.model_validate(version).model_copy(
                update={"span_count": span_count, "proposal_count": proposal_count}
            )
        )
    return result


@app.post("/api/v1/sources/{source_id}/versions", response_model=SourceVersionRead, status_code=201)
def create_source_version(
    source_id: str,
    payload: SourceVersionCreate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "sources:write")
    source = require_in_workspace(db, access, Source, source_id)
    try:
        version = add_source_version(
            db,
            source,
            payload.content,
            payload.change_note,
            actor=access,
            allow_auto_approval=source.expires_at is None,
            use_model=source.expires_at is None,
        )
        db.commit()
        db.refresh(version)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    span_count = (
        db.scalar(
            select(func.count(SourceSpan.id)).where(SourceSpan.source_version_id == version.id)
        )
        or 0
    )
    proposal_count = (
        db.scalar(
            select(func.count(ProposalEvidence.proposal_id)).where(
                ProposalEvidence.source_version_id == version.id
            )
        )
        or 0
    )
    return SourceVersionRead.model_validate(version).model_copy(
        update={"span_count": span_count, "proposal_count": proposal_count}
    )


@app.get("/api/v1/sources/{source_id}/deletion-preview", response_model=DeletionPreview)
def preview_source_deletion(
    source_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "sources:read")
    require_in_workspace(db, access, Source, source_id, include_unavailable=access.can_administer)
    versions = (
        db.scalar(select(func.count(SourceVersion.id)).where(SourceVersion.source_id == source_id))
        or 0
    )
    spans = (
        db.scalar(
            select(func.count(SourceSpan.id))
            .join(SourceVersion, SourceSpan.source_version_id == SourceVersion.id)
            .where(SourceVersion.source_id == source_id)
        )
        or 0
    )
    proposals = (
        db.scalar(select(func.count(Proposal.id)).where(Proposal.source_id == source_id)) or 0
    )
    canonical = (
        db.scalar(
            select(func.count(func.distinct(KnowledgeRevision.knowledge_id))).where(
                KnowledgeRevision.source_id == source_id
            )
        )
        or 0
    )
    events = (
        db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.resource_type == "source",
                AuditEvent.resource_id == source_id,
            )
        )
        or 0
    )
    return DeletionPreview(
        source_id=source_id,
        versions=versions,
        spans=spans,
        proposals=proposals,
        canonical_items=canonical,
        audit_events=events,
        blocked=canonical > 0,
        reason=(
            "Deletion is blocked while approved knowledge depends on this source."
            if canonical
            else "Preview only. No data has been deleted."
        ),
    )


@app.delete("/api/v1/sources/{source_id}", response_model=DeletionResult)
def delete_source(
    source_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Execute reviewed deletion of a source when no canonical knowledge depends on it."""
    require_scope(access, "sources:write")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can delete sources",
        )
    source = require_in_workspace(db, access, Source, source_id, include_unavailable=True)
    try:
        result = execute_source_deletion(db, source, actor=access)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return DeletionResult(**result)


@app.get("/api/v1/proposals", response_model=list[ProposalRead])
def list_proposals(
    proposal_status: str = Query(default="proposed", alias="status"),
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "reviews:read")
    rows = db.execute(
        scope.apply(
            select(Proposal, Source.title)
            .join(Source, Source.id == Proposal.source_id)
            .where(Proposal.status == proposal_status),
            Proposal,
        ).order_by(Proposal.created_at.desc())
    ).all()
    targets = readable_targets(db, scope, [proposal for proposal, _ in rows])
    premises = readable_premises(db, scope, [proposal for proposal, _ in rows])
    return [proposal_view(proposal, title, targets, premises) for proposal, title in rows]


@app.get("/api/v1/dreaming", response_model=list[DreamRunRead])
def list_dreaming_runs(
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "reviews:read")
    runs = db.scalars(
        select(DreamRun)
        .where(DreamRun.workspace_id == access.workspace_id)
        .order_by(DreamRun.requested_at.desc(), DreamRun.id.desc())
        .limit(10)
    ).all()
    return [dream_run_view(run) for run in runs]


@app.post("/api/v1/dreaming/run", response_model=DreamRunRead, status_code=202)
def request_dreaming_run(
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    if access.actor_kind != "user" or access.role not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only human owners and admins can run dreaming",
        )
    from .dreaming import enqueue

    run = enqueue(db, access.workspace_id, immediate=True)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Dreaming is disabled",
        )
    db.commit()
    db.refresh(run)
    return dream_run_view(run)


@app.post("/api/v1/proposals/{proposal_id}/approve", response_model=KnowledgeRead)
def approve(
    proposal_id: str,
    payload: ApprovalRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "reviews:write")
    proposal = require_in_workspace(db, access, Proposal, proposal_id)
    try:
        item = approve_proposal(
            db,
            proposal,
            payload.statement,
            payload.rationale,
            actor=access,
            valid_from=payload.valid_from,
            supersedes_knowledge_id=payload.supersedes_knowledge_id,
            tags=payload.tags,
            update_target=approval_target_for(db, access, proposal, payload.as_new),
            as_new=payload.as_new,
            entities=(
                clean_refs([ref.model_dump() for ref in payload.entities])
                if payload.entities is not None
                else None
            ),
            timeframe=payload.timeframe(),
            confirmed=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # Engine-derived facts: tell the engine so its index agrees with our
    # canonical state. Best effort — our table is the system of record and a
    # failing notification must not undo a human's stored decision.
    record_review_with_engine(proposal, "approve", proposal.engine_memory_id)
    return knowledge_views(db, ReadScope.of(access), [item])[0]


@app.post("/api/v1/proposals/{proposal_id}/reject", response_model=ProposalRead)
def reject(
    proposal_id: str,
    payload: RejectRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "reviews:write")
    proposal = require_in_workspace(db, access, Proposal, proposal_id)
    try:
        reject_proposal(db, proposal, payload.reason, actor=access)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    source = db.get(Source, proposal.source_id)
    targets = readable_targets(db, ReadScope.of(access), [proposal])
    premises = readable_premises(db, ReadScope.of(access), [proposal])
    return proposal_view(proposal, source.title if source else "", targets, premises)


@app.post("/api/v1/proposals/batch-approve", response_model=BatchApprovalResponse)
def batch_approve(
    payload: BatchApprovalRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Bulk review: approve multiple candidate proposals in one request."""
    require_scope(access, "reviews:write")
    approved_ids: list[str] = []
    failed_ids: list[str] = []

    for prop_id in payload.proposal_ids:
        try:
            proposal = require_in_workspace(db, access, Proposal, prop_id)
        except HTTPException:
            failed_ids.append(prop_id)
            continue
        if proposal.status != "proposed":
            failed_ids.append(prop_id)
            continue
        try:
            item = approve_proposal(
                db,
                proposal,
                None,
                None,
                actor=access,
                update_target=approval_target_for(db, access, proposal, as_new=False),
                as_new=False,
                confirmed=False,
            )
            record_review_with_engine(proposal, "approve", proposal.engine_memory_id)
            approved_ids.append(item.id)
        except Exception as exc:
            logging.getLogger(__name__).warning("Batch approval failed on %s: %s", prop_id, exc)
            failed_ids.append(prop_id)

    return BatchApprovalResponse(
        approved_count=len(approved_ids),
        knowledge_ids=approved_ids,
        failed_ids=failed_ids,
    )


@app.post("/api/v1/proposals/batch-reject", response_model=BatchRejectResponse)
def batch_reject(
    payload: BatchRejectRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Bulk review: decline multiple candidate proposals with an audit reason."""
    require_scope(access, "reviews:write")
    declined: list[str] = []

    for prop_id in payload.proposal_ids:
        try:
            proposal = require_in_workspace(db, access, Proposal, prop_id)
        except HTTPException:
            continue
        if proposal.status != "proposed":
            continue
        proposal.status = "rejected"
        record_review_with_engine(proposal, "decline", proposal.engine_memory_id)
        audit(
            db,
            access.workspace_id,
            "proposal.rejected",
            "proposal",
            proposal.id,
            payload.reason,
            actor=access,
        )
        declined.append(prop_id)

    db.commit()
    return BatchRejectResponse(declined_count=len(declined), declined_ids=declined)


@app.post("/api/v1/proposals/review", response_model=BatchReviewResult)
def review_batch(
    payload: BatchReviewRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Approve or reject a reviewer's selection in one request.

    Each id is loaded through the same scope check as the single-item routes, so
    an id the caller cannot see is skipped as "Not found" rather than revealed.
    Approval uses the proposed wording unchanged. Items are decided one at a
    time, so one bad id never undoes the others.
    """
    require_scope(access, "reviews:write")
    result = BatchReviewResult()
    for proposal_id in dict.fromkeys(payload.proposal_ids):
        try:
            proposal = require_in_workspace(db, access, Proposal, proposal_id)
        except HTTPException:
            result.skipped.append(BatchReviewSkip(proposal_id=proposal_id, reason="Not found"))
            continue
        try:
            if payload.action == "approve":
                item = approve_proposal(
                    db,
                    proposal,
                    None,
                    None,
                    actor=access,
                    update_target=approval_target_for(db, access, proposal, as_new=False),
                    as_new=False,
                    confirmed=False,
                )
                record_review_with_engine(proposal, "approve", proposal.engine_memory_id)
                result.approved.append(item.id)
            else:
                reject_proposal(db, proposal, payload.reason, actor=access)
                result.rejected.append(proposal.id)
        except ValueError as exc:
            db.rollback()
            result.skipped.append(BatchReviewSkip(proposal_id=proposal_id, reason=str(exc)))
    return result


@app.post("/api/v1/sources/{source_id}/proposals/dismiss", response_model=DismissSourceResult)
def dismiss_source_proposals(
    source_id: str,
    payload: RejectRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Reject every proposal still pending for one source.

    For the moment a reviewer has taken what matters from a note and wants the
    rest out of the queue. Approved and already-rejected items are untouched,
    and the source keeps every span as evidence.
    """
    require_scope(access, "reviews:write")
    source = require_in_workspace(db, access, Source, source_id)
    pending = list(
        db.scalars(
            select(Proposal).where(
                Proposal.source_id == source.id,
                Proposal.workspace_id == access.workspace_id,
                Proposal.status == "proposed",
            )
        ).all()
    )
    for proposal in pending:
        reject_proposal(db, proposal, payload.reason, actor=access, commit=False)
    db.commit()
    return DismissSourceResult(source_id=source.id, rejected=len(pending))


@app.get("/api/v1/knowledge", response_model=list[KnowledgeRead])
@app.get("/api/v1/search", response_model=list[KnowledgeRead])
@app.get("/api/v1/knowledge/search", response_model=list[KnowledgeRead])
def list_knowledge(
    q: str = "",
    limit: int = Query(default=50, ge=1, le=500),
    as_of: datetime | None = None,
    known_at: datetime | None = None,
    include_superseded: bool = False,
    knowledge_type: str | None = Query(default=None, alias="type", max_length=40),
    tag: str | None = Query(default=None, max_length=40),
    entity: str | None = Query(default=None, max_length=32),
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "brain:read")
    if entity and readable_entity(db, scope, entity) is None:
        return []
    items = search_knowledge(
        db,
        scope,
        q,
        limit=limit,
        as_of=as_of,
        known_at=known_at,
        include_superseded=include_superseded,
        knowledge_type=knowledge_type,
        tag=tag,
        entity_id=entity,
    )
    if q.strip() and items:
        track_batch(
            db,
            scope.workspace_id,
            [item.id for item in items],
            context="search",
            query=q,
            actor=read_actor(access),
        )
    return knowledge_views(db, scope, items)


@app.get("/api/v1/knowledge/checkup", response_model=CheckupRead)
def knowledge_checkup(
    limit: int = Query(default=20, ge=1, le=500),
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    """Approved items no person has confirmed one by one, worst wording first."""
    require_any_scope(access, "brain:read")
    report = build_checkup(db, scope, limit)
    views = knowledge_views(db, scope, [row.item for row in report.items])
    return CheckupRead(
        remaining=report.remaining,
        kept=report.kept,
        retired=report.retired,
        items=[
            CheckupItemRead(knowledge=view, problems=row.problems, suggestion=row.suggestion)
            for view, row in zip(views, report.items, strict=True)
        ],
    )


@app.get("/api/v1/knowledge/cleanup-report", response_model=CleanupReportRead)
def knowledge_cleanup_report(
    limit: int = Query(default=100, ge=1, le=500),
    include_reviewed: bool = Query(default=True),
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    """Report legacy cleanup candidates for human review without making changes."""
    require_any_scope(access, "brain:read")
    return cleanup_report_view(
        build_cleanup_report(db, scope, limit, include_reviewed=include_reviewed)
    )


@app.get("/api/v1/knowledge/retired", response_model=list[KnowledgeRead])
def retired_knowledge(
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    """Items taken out of answers, kept with their history so they can be restored."""
    require_any_scope(access, "brain:read")
    return knowledge_views(db, scope, list_retired(db, scope))


@app.get("/api/v1/knowledge/{knowledge_id}", response_model=KnowledgeRead)
def get_knowledge_record(
    knowledge_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "brain:read")
    item = db.scalar(
        scope.apply(
            select(Knowledge).where(
                Knowledge.id == knowledge_id,
                Knowledge.status.in_(["canonical", "superseded", "retired"]),
            ),
            Knowledge,
        )
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Not found")
    return knowledge_views(db, scope, [item])[0]


@app.get("/api/v1/knowledge/{knowledge_id}/revisions", response_model=list[KnowledgeRevisionRead])
def list_knowledge_revisions(
    knowledge_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "brain:read")
    require_in_workspace(db, access, Knowledge, knowledge_id)
    scope = ReadScope.of(access)
    return list(
        db.scalars(
            select(KnowledgeRevision)
            .join(Source, Source.id == KnowledgeRevision.source_id)
            .where(
                KnowledgeRevision.knowledge_id == knowledge_id,
                Source.id.in_(scope.source_ids()),
            )
            .order_by(KnowledgeRevision.revision.desc())
        ).all()
    )


@app.get("/api/v1/knowledge/{knowledge_id}/edges")
def list_knowledge_edges(
    knowledge_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "brain:read")
    require_in_workspace(db, access, Knowledge, knowledge_id)
    rows = list(
        db.scalars(
            select(KnowledgeEdge)
            .where(
                KnowledgeEdge.workspace_id == scope.workspace_id,
                or_(
                    KnowledgeEdge.from_knowledge_id == knowledge_id,
                    KnowledgeEdge.to_knowledge_id == knowledge_id,
                ),
            )
            .order_by(KnowledgeEdge.created_at.desc(), KnowledgeEdge.id.desc())
        )
    )
    other_ids = {
        edge.to_knowledge_id if edge.from_knowledge_id == knowledge_id else edge.from_knowledge_id
        for edge in rows
    }
    readable = (
        {
            item.id: item
            for item in db.scalars(
                scope.apply(
                    select(Knowledge).where(
                        Knowledge.id.in_(other_ids),
                        Knowledge.status.in_(("canonical", "superseded")),
                    ),
                    Knowledge,
                )
            ).all()
        }
        if other_ids
        else {}
    )
    result = []
    for edge in rows:
        outgoing = edge.from_knowledge_id == knowledge_id
        other_id = edge.to_knowledge_id if outgoing else edge.from_knowledge_id
        other = readable.get(other_id)
        if other is not None:
            result.append(
                {
                    "id": edge.id,
                    "relation": edge.relation,
                    "direction": "outgoing" if outgoing else "incoming",
                    "other_id": other.id,
                    "other_statement": other.statement,
                    "other_status": other.status,
                    "proposal_id": edge.proposal_id,
                    "created_at": edge.created_at,
                }
            )
    return result


@app.post("/api/v1/knowledge/{knowledge_id}/supersede", response_model=KnowledgeRead)
def supersede(
    knowledge_id: str,
    payload: SupersedeRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "reviews:write")
    item = require_in_workspace(db, access, Knowledge, knowledge_id)
    try:
        item = supersede_knowledge(
            db, item, payload.statement, payload.rationale, payload.change_note, actor=access
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return knowledge_views(db, ReadScope.of(access), [item])[0]


@app.patch("/api/v1/knowledge/{knowledge_id}/timeframe", response_model=KnowledgeRead)
def patch_timeframe(
    knowledge_id: str,
    payload: TimeframeUpdate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Set or clear an item's as-of, review-by and expiry dates (audited)."""
    require_scope(access, "reviews:write")
    item = require_in_workspace(db, access, Knowledge, knowledge_id)
    try:
        item = set_timeframe(db, item, payload.changes(), actor=access)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return knowledge_views(db, ReadScope.of(access), [item])[0]


@app.post("/api/v1/knowledge/{knowledge_id}/reviewed", response_model=KnowledgeRead)
def post_reviewed(
    knowledge_id: str,
    payload: ReviewedRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """A person confirms the item still holds; schedules the next check."""
    require_scope(access, "reviews:write")
    item = require_in_workspace(db, access, Knowledge, knowledge_id)
    try:
        item = mark_reviewed(db, item, payload.next_review_days, actor=access)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return knowledge_views(db, ReadScope.of(access), [item])[0]


@app.post("/api/v1/knowledge/{knowledge_id}/retire", response_model=KnowledgeRead)
def retire_item(
    knowledge_id: str,
    payload: RetireRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Take an item out of search, answers and agent context. Its history stays."""
    require_scope(access, "reviews:write")
    item = require_in_workspace(db, access, Knowledge, knowledge_id)
    try:
        item = retire_knowledge(db, item, payload.reason, actor=access)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return knowledge_views(db, ReadScope.of(access), [item])[0]


@app.post("/api/v1/knowledge/{knowledge_id}/restore", response_model=KnowledgeRead)
def restore_retired(
    knowledge_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Put a retired item back into approved knowledge."""
    require_scope(access, "reviews:write")
    item = require_in_workspace(db, access, Knowledge, knowledge_id)
    try:
        item = restore_knowledge(db, item, actor=access)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return knowledge_views(db, ReadScope.of(access), [item])[0]


# --- entities: people, companies, projects, topics ----------------------------


def _entity_or_404(db: Session, scope: ReadScope, entity_id: str) -> Entity:
    entity = readable_entity(db, scope, entity_id)
    if entity is None:
        raise HTTPException(status_code=404, detail="Not found")
    return entity


@app.get("/api/v1/entities", response_model=list[EntityRead])
def get_entities(
    kind: str | None = Query(default=None, pattern="^(person|company|project|topic)$"),
    q: str = Query(default="", max_length=80),
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "brain:read")
    return [
        entity_view(entity, count) for entity, count in list_entities(db, scope, kind=kind, q=q)
    ]


@app.get("/api/v1/entities/{entity_id}", response_model=EntityDetail)
def get_entity(
    entity_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "brain:read")
    entity = _entity_or_404(db, scope, entity_id)
    items = entity_items(db, scope, entity.id)
    related = co_mentioned(db, scope, entity.id, [item.id for item in items])
    views = knowledge_views(db, scope, items)
    return EntityDetail(
        **entity_view(entity, len(views)).model_dump(),
        items=views,
        related=[entity_view(other, count) for other, count in related],
    )


@app.post("/api/v1/entities", response_model=EntityRead, status_code=201)
def post_entity(
    payload: EntityCreate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """A reviewer adds a person, company, project or topic by hand.

    With `link_existing`, approved items whose wording names it (or one of its
    aliases) are linked now; later intake suggests it automatically.
    """
    require_scope(access, "reviews:write")
    try:
        entity, _ = create_entity(
            db,
            access.workspace_id,
            payload.name,
            payload.kind,
            payload.aliases,
            link_existing=payload.link_existing,
            actor=access,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    scope = ReadScope.of(access)
    return entity_view(entity, item_counts(db, scope, [entity.id])[entity.id])


@app.patch("/api/v1/entities/{entity_id}", response_model=EntityRead)
def patch_entity(
    entity_id: str,
    payload: EntityUpdate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "reviews:write")
    scope = ReadScope.of(access)
    entity = _entity_or_404(db, scope, entity_id)
    try:
        entity = update_entity(
            db,
            entity,
            name=payload.name,
            kind=payload.kind,
            aliases=payload.aliases,
            actor=access,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return entity_view(entity, item_counts(db, scope, [entity.id])[entity.id])


@app.post("/api/v1/entities/{entity_id}/merge", response_model=EntityRead)
def merge_entity(
    entity_id: str,
    payload: EntityMerge,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Fold a duplicate into another entity. Both must be visible to the caller."""
    require_scope(access, "reviews:write")
    scope = ReadScope.of(access)
    duplicate = _entity_or_404(db, scope, entity_id)
    keep = _entity_or_404(db, scope, payload.into_id)
    try:
        keep = merge_entities(db, duplicate, keep, actor=access)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return entity_view(keep, item_counts(db, scope, [keep.id])[keep.id])


@app.get("/api/v1/profile", response_model=OwnerProfileRead)
def read_owner_profile(
    limit: int = Query(default=25, ge=1, le=100),
    user_id: str | None = Query(default=None, max_length=64),
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Read the maintained owner profile (static + dynamic) from approved canonical knowledge."""
    require_scope(access, "brain:read")
    if user_id and not access.can_administer:
        if not (access.actor_kind == "user" and access.actor_id == user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only an owner or admin can read another user's profile",
            )
    scope = ReadScope.of(access)
    profile = get_owner_profile(db, scope, user_id=user_id, limit=limit)
    cited_ids = [item.knowledge_id for item in (*profile.static, *profile.dynamic)]
    if cited_ids:
        track_batch(db, scope.workspace_id, cited_ids, "profile", "", read_actor(access))
    return profile


@app.post("/api/v1/profile/rebuild", response_model=OwnerProfileRead)
def rebuild_profile_endpoint(
    limit: int = Query(default=25, ge=1, le=100),
    user_id: str | None = Query(default=None, max_length=64),
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Rebuild the workspace's maintained owner profile from active approved canonical knowledge."""
    require_scope(access, "reviews:write")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can rebuild the owner profile",
        )
    owner_key = resolve_owner_key(user_id)
    rebuilt = rebuild_owner_profile(
        db,
        access.workspace_id,
        owner_key=owner_key,
        user_id=user_id,
        commit=False,
    )
    audit(
        db,
        access.workspace_id,
        "profile.rebuilt",
        "owner_profile",
        rebuilt.id,
        f"Rebuilt profile v{rebuilt.version} from {rebuilt.knowledge_count} canonical items",
        actor=access,
    )
    db.commit()
    return get_owner_profile(db, ReadScope.of(access), user_id=user_id, limit=limit)


@app.post("/api/v1/knowledge/reindex")
def reindex_knowledge(
    force: bool = False,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Recompute vector embeddings and full-text index for workspace knowledge. Admin/owner only."""
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can trigger reindexing",
        )
    return reindex_knowledge_embeddings(db, access.workspace_id, force=force)


@app.get("/api/v1/integrity", response_model=IntegrityRead)
def get_integrity(
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "reviews:read")
    return integrity_snapshot(db, scope)


@app.post("/api/v1/chat", response_model=ChatResponse)
def chat(
    payload: ChatRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_scope(access, "brain:ask")
    result = answer_question(db, scope, payload.question)
    record_answer(db, scope.workspace_id, payload.question, result, via="console")
    # Track which knowledge atoms were cited
    if result.citations:
        track_batch(
            db,
            scope.workspace_id,
            [c.knowledge_id for c in result.citations],
            context="answer",
            query=payload.question,
            actor=read_actor(access),
        )
    return result


def _resolve_backup_payload(payload: RestoreRequest) -> dict:
    if payload.passphrase:
        import base64

        try:
            if isinstance(payload.backup, str):
                raw = base64.b64decode(payload.backup)
                return decrypt_backup_data(raw, payload.passphrase)
            if isinstance(payload.backup, dict) and "encrypted_data" in payload.backup:
                raw = base64.b64decode(payload.backup["encrypted_data"])
                return decrypt_backup_data(raw, payload.passphrase)
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Decryption failed: {exc}",
            ) from exc
    if isinstance(payload.backup, dict):
        return payload.backup
    raise HTTPException(status_code=400, detail="Invalid backup payload format")


@app.get("/api/v1/export")
def export_workspace(
    passphrase: str | None = Query(default=None),
    x_brain_encryption_passphrase: str | None = Header(default=None),
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "admin")
    _reject_url_passphrase(passphrase)
    return _workspace_export(x_brain_encryption_passphrase, access, scope, db)


@app.post("/api/v1/export")
def export_workspace_post(
    payload: ExportRequest,
    passphrase: str | None = Query(default=None, include_in_schema=False),
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "admin")
    _reject_url_passphrase(passphrase)
    if payload.passphrase is not None and not 1 <= len(payload.passphrase) <= 1024:
        # Validated here rather than with Field limits: a 422 from Pydantic
        # would echo the rejected passphrase back to the caller.
        raise HTTPException(
            status_code=422, detail="The backup passphrase must be 1 to 1024 characters."
        )
    return _workspace_export(payload.passphrase, access, scope, db)


def _reject_url_passphrase(passphrase: str | None) -> None:
    if passphrase is not None:
        raise HTTPException(
            status_code=400,
            detail="Send the backup passphrase in the request body (POST /api/v1/export) or the X-Brain-Encryption-Passphrase header, not the URL.",
        )


def _workspace_export(
    passphrase: str | None,
    access: WorkspaceAccess,
    scope: ReadScope,
    db: Session,
):
    require_any_scope(access, "admin")
    # Scoped read: a member's export excludes private material exactly like
    # every list endpoint does. Passing a bare workspace_id here is what let
    # a member export sources above their ceiling.
    data = export_workspace_data(db, scope)
    if passphrase:
        import base64

        encrypted_bytes = encrypt_backup_data(data, passphrase)
        return {
            "schema_version": 4,
            "format": "encrypted_v4",
            "workspace_id": scope.workspace_id,
            "encrypted_data": base64.b64encode(encrypted_bytes).decode("ascii"),
        }
    return data


@app.post("/api/v1/restore/preview", response_model=RestorePreview)
def preview_restore(
    payload: RestoreRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    # Restore is a destructive admin-class operation; preview is gated the
    # same way so a member cannot probe backup validity either.
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can preview a restore",
        )
    backup_dict = _resolve_backup_payload(payload)
    return restore_preview(db, backup_dict, access.workspace_id)


@app.post("/api/v1/restore", response_model=RestorePreview)
def restore(
    payload: RestoreRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can restore a workspace",
        )
    if not payload.confirm_empty_workspace:
        raise HTTPException(
            status_code=400,
            detail="Set confirm_empty_workspace=true after reviewing the restore preview",
        )
    backup_dict = _resolve_backup_payload(payload)
    try:
        return restore_workspace(db, backup_dict, access.workspace_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/v1/transfer/preview", response_model=TransferPreview)
def preview_transfer(
    payload: TransferRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can preview a transfer",
        )
    backup_dict = _resolve_backup_payload(payload)
    return transfer_preview(db, backup_dict, access.workspace_id)


@app.post("/api/v1/transfer", response_model=TransferPreview)
def transfer(
    payload: TransferRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Import another workspace's backup into this empty workspace.

    Restore keeps refusing a backup from another workspace; this is the one
    path that accepts one, and only after an owner or admin confirms both the
    empty target and the source workspace id shown by the preview.
    """
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can transfer a backup into a workspace",
        )
    if not payload.confirm_empty_workspace:
        raise HTTPException(
            status_code=400,
            detail="Set confirm_empty_workspace=true after reviewing the transfer preview",
        )
    backup_dict = _resolve_backup_payload(payload)
    source_workspace = (backup_dict.get("workspace") or {}).get("id")
    if not payload.confirm_source_workspace or payload.confirm_source_workspace != source_workspace:
        raise HTTPException(
            status_code=400,
            detail="Set confirm_source_workspace to the source workspace id shown by the preview",
        )
    try:
        return transfer_workspace(db, backup_dict, access.workspace_id, actor=access)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _turn_access_allowed(access: WorkspaceAccess | ReadScope) -> bool:
    return not (access.max_sensitivity is not None and "private" not in access.permitted)


@app.post("/api/v1/events", response_model=EventIntake, status_code=201)
def intake_event(
    payload: EventCreate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Record an inbound message and open the turn triage decides it deserves.

    The response carries the decision and the rule behind it, not just the turn.
    A user who asks why the Brain stayed quiet gets the answer from the same
    call that recorded the message.
    """
    require_scope(access, "turns:execute")
    if not _turn_access_allowed(access):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This credential is not permitted to create harness turns",
        )
    try:
        outcome = harness_turns.handle_event(
            db,
            access,
            channel=payload.channel,
            text=payload.text,
            author=payload.author,
            addressed=payload.addressed,
            is_bot=payload.is_bot,
            external_id=payload.external_id,
            raw_output=payload.model_output,
            evidence_strength=payload.evidence_strength,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return EventIntake(
        event=EventRead.model_validate(outcome.event),
        turn=TurnRead.model_validate(outcome.turn),
        triage=TriageRead(
            action=outcome.decision.action,
            confidence=outcome.decision.confidence,
            reason=outcome.decision.reason,
            source=outcome.decision.source,
            kind=outcome.decision.kind,
            react=outcome.decision.react,
        ),
        superseded=list(outcome.superseded),
    )


def turn_detail(db: Session, turn: TurnRow, access: WorkspaceAccess) -> TurnDetail:
    return operations.turn_detail(turn, access, harness_turns.turn_steps(db, turn))


def load_turn_or_404(db: Session, access: WorkspaceAccess, turn_id: str) -> TurnRow:
    """A turn outside the caller's workspace is 404, like every other record."""
    if not _turn_access_allowed(access):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    try:
        return harness_turns.load_turn(db, access, turn_id)
    except harness_turns.TurnNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found") from exc


def turn_conflict(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@app.get("/api/v1/operations")
def operations_overview(
    bucket: operations.Bucket | None = None,
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
) -> operations.Operations:
    require_any_scope(access, "turns:read")
    return operations.overview(db, access, bucket, limit, offset)


@app.get("/api/v1/operations/{turn_id}")
def operation_detail(
    turn_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
) -> operations.RunDetail:
    require_any_scope(access, "turns:read")
    return operations.describe_run(db, access, turn_id)


@app.post("/api/v1/work-items", status_code=201)
def assign_goal(
    payload: operations.Assignment,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    return {"turn_id": operations.assign(db, access, payload)}


@app.post("/api/v1/work-items/{turn_id}/verify", status_code=204)
def verify_goal(
    turn_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    operations.verify(db, access, turn_id)


@app.get("/api/v1/turns", response_model=list[TurnRead])
def list_turns(
    status_filter: str | None = Query(default=None, alias="status"),
    channel: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "turns:read")
    if not _turn_access_allowed(scope):
        return []
    return harness_turns.list_turns(
        db, scope, status_filter=status_filter, channel=channel, limit=limit
    )


@app.get("/api/v1/turns/{turn_id}", response_model=TurnDetail)
def get_turn(
    turn_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "turns:read")
    return turn_detail(db, load_turn_or_404(db, access, turn_id), access)


@app.post("/api/v1/turns/{turn_id}/step", response_model=StepResponse)
def step_turn(
    turn_id: str,
    payload: StepRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Record one executed step. The caller observes, the server decides.

    An exhausted turn answers with itself and `exhausted: true` rather than an
    error, because running out of budget is a legitimate ending that the client
    has to render, not a failure it should retry.
    """
    require_scope(access, "turns:execute")
    turn = load_turn_or_404(db, access, turn_id)
    try:
        outcome = harness_turns.advance_turn(
            db, access, turn, tool=payload.tool, summary=payload.summary
        )
    except harness_turns.TurnConflict as exc:
        raise turn_conflict(exc) from exc
    return StepResponse(
        turn=TurnRead.model_validate(outcome.turn),
        step=TurnStepRead.model_validate(outcome.step),
        exhausted=outcome.exhausted,
    )


@app.post("/api/v1/turns/{turn_id}/steer", response_model=TurnDetail)
def steer_turn(
    turn_id: str,
    payload: SteerRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "turns:execute")
    turn = load_turn_or_404(db, access, turn_id)
    try:
        harness_turns.steer_turn(db, access, turn, note=payload.note)
    except harness_turns.TurnConflict as exc:
        raise turn_conflict(exc) from exc
    return turn_detail(db, turn, access)


@app.post("/api/v1/turns/{turn_id}/suspend", response_model=TurnDetail)
def suspend_turn(
    turn_id: str,
    payload: SuspendRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "turns:execute")
    turn = load_turn_or_404(db, access, turn_id)
    try:
        harness_turns.suspend_turn(
            db, access, turn, proposal_id=payload.proposal_id, question=payload.question
        )
    except harness_turns.TurnConflict as exc:
        raise turn_conflict(exc) from exc
    return turn_detail(db, turn, access)


@app.post("/api/v1/turns/{turn_id}/resume", response_model=TurnDetail)
def resume_turn(
    turn_id: str,
    payload: ResumeRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "turns:execute")
    turn = load_turn_or_404(db, access, turn_id)
    try:
        harness_turns.resume_turn(db, access, turn, approved=payload.approved, note=payload.note)
    except harness_turns.TurnConflict as exc:
        raise turn_conflict(exc) from exc
    return turn_detail(db, turn, access)


@app.post("/api/v1/turns/{turn_id}/stop", response_model=TurnDetail)
def stop_turn(
    turn_id: str,
    payload: StopRequest | None = None,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "turns:execute")
    turn = load_turn_or_404(db, access, turn_id)
    stopped = harness_turns.stop_turn(db, access, turn, reason=(payload.reason if payload else ""))
    return turn_detail(db, stopped, access)


@app.get("/api/v1/proactivity", response_model=list[ProactivityRead])
def list_proactivity(
    access: WorkspaceAccess = Depends(resolve_access), db: Session = Depends(get_db)
):
    """Only channels with an explicit policy. Unset channels follow the default."""
    require_any_scope(access, "brain:read")
    return harness_turns.list_policies(db, access)


@app.put("/api/v1/proactivity", response_model=ProactivityRead)
def put_proactivity(
    payload: ProactivityUpdate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can change how a channel interrupts",
        )
    try:
        return harness_turns.set_policy(
            db,
            access,
            channel=payload.channel,
            expected_updated_at=payload.expected_updated_at,
            mode=payload.mode,
            min_confidence=payload.min_confidence,
            answer_threshold=payload.answer_threshold,
            allow_investigate=payload.allow_investigate,
            react=payload.react,
        )
    except harness_turns.TurnConflict as exc:
        raise turn_conflict(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --- Routines and Usage ---


@app.get("/api/v1/routines/digest")
def get_routine_digest(
    hours: int = 24,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "brain:read")
    from .access import ReadScope
    from .routines import build_digest, format_digest

    scope = ReadScope.of(access)
    digest = build_digest(db, scope, since_hours=hours)
    return {
        "pending_proposals": digest.pending_proposals,
        "stale_knowledge": digest.stale_knowledge,
        "conflict_count": digest.conflict_count,
        "recent_approvals": digest.recent_approvals,
        "recent_sources": digest.recent_sources,
        "top_proposals": digest.top_proposals,
        "warnings": digest.warnings,
        "summary": digest.summary,
        "formatted": format_digest(digest),
    }


@app.get("/api/v1/gardening")
def get_gardening(
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    """Approved knowledge that needs a person: due, expired, changed, conflicting,
    duplicated or unused. Scoped like every read."""
    require_any_scope(access, "reviews:read")
    from .gardening import build_gardening

    return build_gardening(db, scope).to_dict()


@app.post("/api/v1/routines/gardening/send")
def send_gardening_digest(
    force: bool = False,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Send the gardening report through Hermes (owners and admins).

    Not re-sent within `BRAIN_GARDENING_MIN_DAYS` unless `force`, so a weekly
    cron that fires twice does not message twice.
    """
    from .gardening import send_gardening

    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can send the gardening digest",
        )
    return send_gardening(
        db,
        ReadScope.of(access),
        workspace_name=access.workspace.name,
        force=force,
        actor=access,
    )


@app.get("/api/v1/usage")
def get_usage_summary(
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "admin")
    return usage_summary(db, scope)


@app.get("/api/v1/usage/top")
def get_usage_top(
    limit: int = 10,
    days: int = 30,
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "admin")
    return top_used(db, scope, limit=limit, since_days=days)


@app.get("/api/v1/usage/unused")
def get_usage_unused(
    limit: int = 10,
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    require_any_scope(access, "admin")
    return unused_knowledge(db, scope, limit=limit)


@app.get("/api/v1/agents/activity", response_model=list[AgentActivityRead])
def agent_activity(
    actor: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=100, ge=1, le=500),
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can view agent activity",
        )
    stmt = (
        select(
            UsageEvent.actor,
            UsageEvent.context,
            UsageEvent.query,
            UsageEvent.knowledge_id,
            Knowledge.statement,
            UsageEvent.created_at,
        )
        .join(Knowledge, Knowledge.id == UsageEvent.knowledge_id)
        .where(
            UsageEvent.workspace_id == access.workspace_id,
            Knowledge.workspace_id == access.workspace_id,
        )
    )
    if actor is not None:
        stmt = stmt.where(UsageEvent.actor == actor)
    scope = ReadScope.of(access)
    rows = db.execute(
        scope.apply(stmt, Knowledge)
        .order_by(UsageEvent.created_at.desc(), UsageEvent.id.desc())
        .limit(limit)
    ).all()
    return [
        AgentActivityRead(
            actor=row.actor,
            context=row.context,
            query=row.query if "private" in scope.permitted else None,
            knowledge_id=row.knowledge_id,
            statement=row.statement,
            created_at=row.created_at,
        )
        for row in rows
    ]


@app.get("/api/v1/evaluation")
def run_jev_evaluation(
    access: WorkspaceAccess = Depends(resolve_access),
):
    """Run the held-out evaluation against the CONFIGURED Jev shadow URL.

    The URL comes from settings (BRAIN_JEV_URL), never from a query param:
    a caller-named URL would let any token make the server POST to arbitrary
    internal hosts or cloud metadata (SSRF). Admin-only, like proactivity.
    """
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can run the evaluation",
        )
    from .evaluation import run_evaluation

    report = run_evaluation(jev_url=settings.jev_url or None)
    return report.to_dict()


# --- answer evaluation: the person's own questions with known answers ----------


def _require_admin(access: WorkspaceAccess, needed_scope: str = "admin") -> None:
    # Questions name approved items and the runner reads with its own scope,
    # so the set is managed by those who can read everything it may cite.
    require_scope(access, needed_scope)
    if not access.can_administer:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or admin can manage the question set",
        )
    if "private" not in access.permitted:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The credential sensitivity ceiling does not allow private evaluation data",
        )


def _eval_question_view(row: EvalQuestion) -> EvalQuestionRead:
    from .answer_eval import parse_ids

    return EvalQuestionRead(
        id=row.id,
        question=row.question,
        expected_ids=parse_ids(row.expected_ids),
        expect_abstain=row.expect_abstain,
        note=row.note or "",
        created_at=row.created_at,
    )


def _unanswered_view(row: UnansweredQuestion) -> UnansweredRead:
    return UnansweredRead(
        id=row.id,
        question=row.question,
        times_asked=row.times_asked,
        via=row.via,
        near_ids=json.loads(row.near_ids or "[]"),
        status=row.status,
        first_asked_at=row.first_asked_at,
        last_asked_at=row.last_asked_at,
        resolved_at=row.resolved_at,
    )


@app.get("/api/v1/unanswered", response_model=list[UnansweredRead])
def list_unanswered_questions(
    status: str = Query(default="open", pattern="^(open|answered|dismissed|all)$"),
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Questions the Brain declined, most asked first. Owners and admins only."""
    _require_admin(access)
    return [
        _unanswered_view(row)
        for row in list_unanswered(db, access.workspace_id, status=status, limit=200)
    ]


@app.post("/api/v1/unanswered/{question_id}/dismiss", response_model=UnansweredRead)
def dismiss_unanswered_question(
    question_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Take a question off the list (it reopens if someone asks it again)."""
    _require_admin(access, "reviews:write")
    row = db.get(UnansweredQuestion, question_id)
    if row is None or row.workspace_id != access.workspace_id:
        raise HTTPException(status_code=404, detail="Question not found")
    row.status = "dismissed"
    row.resolved_at = datetime.now(UTC)
    db.commit()
    return _unanswered_view(row)


@app.get("/api/v1/today", response_model=TodayRead)
def today_summary(
    access: WorkspaceAccess = Depends(resolve_access),
    scope: ReadScope = Depends(read_scope),
    db: Session = Depends(get_db),
):
    """What needs a person today, each item naming the console view that handles it."""
    require_any_scope(access, "brain:read")
    return build_today(db, scope, can_administer=access.can_administer).to_dict()


@app.get("/api/v1/eval/questions", response_model=list[EvalQuestionRead])
def list_eval_questions(
    access: WorkspaceAccess = Depends(resolve_access), db: Session = Depends(get_db)
):
    _require_admin(access)
    rows = db.scalars(
        select(EvalQuestion)
        .where(EvalQuestion.workspace_id == access.workspace_id)
        .order_by(EvalQuestion.created_at)
    )
    return [_eval_question_view(row) for row in rows]


@app.post("/api/v1/eval/questions", response_model=EvalQuestionRead, status_code=201)
def add_eval_question(
    payload: EvalQuestionCreate,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    _require_admin(access)
    from .answer_eval import readable_ids

    expected = list(dict.fromkeys(payload.expected_ids))
    if payload.expect_abstain and expected:
        raise HTTPException(status_code=422, detail="An abstain question has no expected items")
    if not payload.expect_abstain and not expected:
        raise HTTPException(
            status_code=422, detail="Name at least one expected item, or mark it as abstain"
        )
    unknown = set(expected) - readable_ids(db, ReadScope.of(access), expected)
    if unknown:
        raise HTTPException(status_code=409, detail="Expected items must be approved knowledge")
    row = EvalQuestion(
        id=new_id("evq"),
        workspace_id=access.workspace_id,
        question=payload.question.strip(),
        expected_ids=json.dumps(expected),
        expect_abstain=payload.expect_abstain,
        note=payload.note.strip(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _eval_question_view(row)


@app.delete("/api/v1/eval/questions/{question_id}", status_code=204)
def delete_eval_question(
    question_id: str,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    _require_admin(access)
    row = db.get(EvalQuestion, question_id)
    if row is None or row.workspace_id != access.workspace_id:
        raise HTTPException(status_code=404, detail="Not found")
    db.delete(row)
    db.commit()


@app.post("/api/v1/eval/run", response_model=EvalReport)
def run_answer_eval(
    payload: EvalRunRequest,
    access: WorkspaceAccess = Depends(resolve_access),
    db: Session = Depends(get_db),
):
    """Ask every question in the set and score the answers. The run is kept."""
    _require_admin(access)
    from dataclasses import asdict

    from .answer_eval import run_eval

    summary, results = run_eval(db, ReadScope.of(access), write=payload.write_answers)
    summary["write_answers"] = payload.write_answers
    run = EvalRun(
        id=new_id("evr"),
        workspace_id=access.workspace_id,
        label=payload.label.strip(),
        summary=json.dumps(summary),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return EvalReport(
        id=run.id,
        label=run.label,
        summary=summary,
        created_at=run.created_at,
        results=[asdict(result) for result in results],
    )


@app.get("/api/v1/eval/runs", response_model=list[EvalRunRead])
def list_eval_runs(
    access: WorkspaceAccess = Depends(resolve_access), db: Session = Depends(get_db)
):
    _require_admin(access)
    rows = db.scalars(
        select(EvalRun)
        .where(EvalRun.workspace_id == access.workspace_id)
        .order_by(EvalRun.created_at.desc())
        .limit(20)
    )
    return [
        EvalRunRead(
            id=row.id,
            label=row.label,
            summary=json.loads(row.summary or "{}"),
            created_at=row.created_at,
        )
        for row in rows
    ]


@app.get("/api/v1/messaging/status")
def messaging_status(
    access: WorkspaceAccess = Depends(resolve_access),
):
    require_any_scope(access, "admin")
    from .messaging import HermesMessenger

    messenger = HermesMessenger()
    return {
        "configured": messenger.config.configured,
        "api_url": messenger.config.api_url or None,
        "channel": messenger.config.channel,
        "reachable": messenger.test_connection(),
    }


def resolve_frontend_dir() -> Path | None:
    candidates: list[Path] = []
    configured = os.environ.get("BRAIN_FRONTEND_DIR")
    if configured:
        candidates.append(Path(configured))
    candidates.extend(
        [
            Path(__file__).resolve().parent / "_console",
            Path(__file__).resolve().parents[2] / "web" / "dist",
        ]
    )
    for candidate in candidates:
        frontend_dir = candidate.expanduser().resolve()
        if (frontend_dir / "index.html").is_file():
            return frontend_dir
    return None


# The console serves its own scripts and fonts and calls only this origin. Inline
# style attributes are used for layout values, so styles alone allow them.
CONSOLE_CSP = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)


def mount_frontend(target: FastAPI, frontend: Path) -> None:
    """Serve the built console, and only the built console, from `frontend`."""

    @target.get("/{path:path}", include_in_schema=False)
    def serve_frontend(path: str):
        # Every API has its own router; a path that reached here and still looks
        # like one is an unknown endpoint, not a client route. Returning
        # index.html for it would answer a typo with 200 HTML and hide the
        # mistake from every client, and every uptime check, that trusts
        # status codes.
        if path.split("/", 1)[0] in {"api", "v1", "health"}:
            raise HTTPException(status_code=404, detail="Unknown endpoint")
        # Hosted MCP + OAuth must never fall through to index.html.
        if path.startswith(
            (
                "mcp",
                "authorize",
                "token",
                "register",
                "revoke",
                ".well-known",
            )
        ):
            raise HTTPException(status_code=404, detail="Unknown endpoint")
        requested = frontend / path
        # Starlette unquotes %2f AFTER routing, so `path` can contain ../
        # segments that were invisible to the router. Without this containment
        # check the fallback serves arbitrary files — the project's .env
        # (owner token), the live SQLite database, anything the process can
        # read. Resolve first, then require the result to stay inside dist.
        try:
            resolved = requested.resolve()
            resolved.relative_to(frontend.resolve())
        except (OSError, ValueError):
            raise HTTPException(status_code=404, detail="Not found") from None
        if path and resolved.is_file() and resolved.name != "index.html":
            # Vite puts a content hash in every asset name, so those never change.
            hashed = path.startswith("assets/")
            return FileResponse(
                resolved,
                headers={
                    "Cache-Control": "public, max-age=31536000, immutable"
                    if hashed
                    else "public, max-age=3600"
                },
            )
        # A page left open across a release asks for scripts that are gone.
        # HTML with status 200 would show it as a blank screen.
        if path.startswith("assets/"):
            raise HTTPException(status_code=404, detail="Not found")
        # The page names the current assets, so it is checked on every load.
        return FileResponse(
            frontend / "index.html",
            headers={"Cache-Control": "no-cache", "Content-Security-Policy": CONSOLE_CSP},
        )


_frontend_dir = resolve_frontend_dir()
if _frontend_dir is not None:
    mount_frontend(app, _frontend_dir)
