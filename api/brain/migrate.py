"""Additive schema migration for workspaces.

`Base.metadata.create_all` creates missing tables but never adds a column to a
table that already exists, so an existing Brain would boot against a schema
without `workspace_id` and fail on the first query. This module adds the columns
in place with a default, which keeps every existing row and never rewrites
provenance-bearing data.

Migrations are additive and idempotent: running one twice is a no-op.
"""

from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from .config import get_settings
from .database import engine

# Tables that gain a workspace_id, in dependency order. Child tables
# (source_versions, source_spans, proposal_evidence, knowledge_revisions)
# deliberately do not: they are reached through their parent.
_SCOPED_TABLES = (
    "sources",
    "proposals",
    "knowledge",
    "knowledge_edges",
    "audit_events",
    "dream_runs",
)

_DEFAULT = "ws_default"


def _existing_columns(connection) -> dict[str, set[str]]:
    inspector = inspect(connection)
    return {
        table: {column["name"] for column in inspector.get_columns(table)}
        for table in inspector.get_table_names()
    }


def add_engine_link_columns() -> list[str]:
    """Store the engine's own ids so the derivation bridge can round-trip.

    Additive and idempotent: two new columns with defaults, no existing row is
    read, rewritten, or dropped.

    The engine does not echo ingest metadata on `/inferred`, so linking a
    derived fact back to its source cannot be done from the queue. It is done
    from the document instead — which means the capture must remember the
    engine's document id, and a derived proposal must remember the engine's
    memory id so an approval can be echoed back to the index.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    wanted = {
        "sources": ("engine_document_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
        "proposals": ("engine_memory_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
    }
    with engine.begin() as connection:
        for table, (column, definition) in wanted.items():
            if table not in columns:
                continue
            if column in columns[table]:
                continue
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
            added.append(f"{table}.{column}")
    return added


def add_knowledge_embedding() -> list[str]:
    """Store a vector embedding on canonical knowledge for hybrid retrieval.

    Additive and idempotent: nullable columns, no existing row read or rewritten.
    `embedding` is a JSON array of floats; `embedding_model` records the provider
    so a model change can trigger re-embedding on the next index rebuild.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    wanted: dict[str, list[tuple[str, str]]] = {
        "knowledge": [
            ("embedding", "TEXT"),
            ("embedding_model", "VARCHAR(64)"),
            ("embedding_version", "INTEGER"),
        ],
    }
    with engine.begin() as connection:
        for table, cols in wanted.items():
            if table not in columns:
                continue
            for column, definition in cols:
                if column in columns[table]:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
                added.append(f"{table}.{column}")
    return added


def add_vault_envelope_columns() -> list[str]:
    """Add envelope metadata without rewriting existing encrypted values."""
    columns = _existing_columns(engine)
    wanted = {
        "vault_entries": (
            ("wrapped_dek", "TEXT"),
            ("kek_id", "VARCHAR(16)"),
            ("format", "INTEGER NOT NULL DEFAULT 1"),
        ),
        "webhook_triggers": (
            ("secret_wrapped_dek", "TEXT"),
            ("secret_kek_id", "VARCHAR(16)"),
            ("secret_format", "INTEGER NOT NULL DEFAULT 1"),
        ),
    }
    added: list[str] = []
    with engine.begin() as connection:
        for table, table_columns in wanted.items():
            if table not in columns:
                continue
            for column, definition in table_columns:
                if column in columns[table]:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
                added.append(f"{table}.{column}")
    return added


def ensure_plugin_oauth_apps_table() -> list[str]:
    """Create the workspace OAuth-app table on existing and fresh databases."""
    from .plugins.models import PluginOAuthApp

    existed = "plugin_oauth_apps" in _existing_columns(engine)
    PluginOAuthApp.__table__.create(engine, checkfirst=True)
    return [] if existed else ["plugin_oauth_apps"]


def add_content_screening_columns() -> list[str]:
    """Store only content-screening flag codes for tool calls and MCP tools."""
    columns = _existing_columns(engine)
    wanted = {
        "tool_calls": (("screening_flags", "TEXT"),),
        "mcp_server_tools": (("screening_flags", "TEXT"),),
    }
    added: list[str] = []
    with engine.begin() as connection:
        for table, table_columns in wanted.items():
            if table not in columns:
                continue
            for column, definition in table_columns:
                if column in columns[table]:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
                added.append(f"{table}.{column}")
    return added


def add_tool_call_rate_index() -> list[str]:
    """Index the workspace/actor time windows used by DB-backed tool limits."""
    if "tool_calls" not in _existing_columns(engine):
        return []
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_tool_calls_workspace_user_created "
                "ON tool_calls (workspace_id, user_id, created_at)"
            )
        )
    return ["tool_calls.ix_tool_calls_workspace_user_created"]


def ensure_model_usage_events_table() -> None:
    from .model_metering import ModelUsageEvent

    with engine.begin() as connection:
        ModelUsageEvent.__table__.create(connection, checkfirst=True)
        for index in ModelUsageEvent.__table__.indexes:
            index.create(connection, checkfirst=True)


def apply_workspace_rls() -> list[str]:
    """Enable workspace RLS only on PostgreSQL when explicitly configured."""
    if not get_settings().db_rls or engine.dialect.name != "postgresql":
        return []
    tables = (
        "knowledge_edges",
        "dream_runs",
        "connections",
        "vault_entries",
        "tool_calls",
        "tool_grants",
        "staged_actions",
        "sync_jobs",
        "watch_channels",
        "webhook_triggers",
        "mcp_servers",
        "mcp_server_tools",
        "tool_policies",
        "plugin_oauth_apps",
        "model_providers",
        "model_provider_keys",
        "model_usage_events",
    )
    applied: list[str] = []
    with engine.begin() as connection:
        columns = _existing_columns(connection)
        for table in tables:
            if table not in columns or "workspace_id" not in columns[table]:
                raise RuntimeError(f"cannot enable workspace RLS: {table}.workspace_id is missing")
            connection.execute(text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
            connection.execute(text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
            connection.execute(
                text(
                    f"""
                    DO $brain_rls$
                    BEGIN
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_policies
                            WHERE schemaname = current_schema()
                              AND tablename = '{table}'
                              AND policyname = 'brain_ws'
                        ) THEN
                            CREATE POLICY brain_ws ON "{table}"
                            USING (
                                current_setting('brain.workspace_id', true) IS NULL
                                OR current_setting('brain.workspace_id', true) = ''
                                OR workspace_id = current_setting('brain.workspace_id', true)
                            )
                            WITH CHECK (
                                current_setting('brain.workspace_id', true) IS NULL
                                OR current_setting('brain.workspace_id', true) = ''
                                OR workspace_id = current_setting('brain.workspace_id', true)
                            );
                        END IF;
                    END;
                    $brain_rls$
                    """
                )
            )
            applied.append(table)
    return applied


def add_proposal_summary_tags() -> list[str]:
    """Store richer extraction (summarize/tag) on proposals.

    Additive and idempotent: no existing row is read or rewritten. `summary` is
    the engine-style one-liner; `tags` is a JSON list of salient key terms. Both
    are proposal metadata for the human reviewer — never canonical truth.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    wanted: dict[str, list[tuple[str, str]]] = {
        "proposals": [
            ("summary", "TEXT"),
            ("tags", "TEXT"),
        ],
    }
    with engine.begin() as connection:
        for table, cols in wanted.items():
            if table not in columns:
                continue
            for column, definition in cols:
                if column in columns[table]:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
                added.append(f"{table}.{column}")
    return added


def add_knowledge_summary_tags() -> list[str]:
    """Store summary and tags on approved knowledge.

    Additive and idempotent. Existing rows get an empty summary and an empty
    tag list rather than a guess; nothing canonical is read or rewritten.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    if "knowledge" not in columns:
        return added
    wanted = (
        ("summary", "TEXT NOT NULL DEFAULT ''"),
        ("tags", "TEXT NOT NULL DEFAULT '[]'"),
    )
    with engine.begin() as connection:
        for column, definition in wanted:
            if column in columns["knowledge"]:
                continue
            connection.execute(text(f"ALTER TABLE knowledge ADD COLUMN {column} {definition}"))
            added.append(f"knowledge.{column}")
    return added


def add_knowledge_search_text() -> list[str]:
    """Add derived search text; the search index rebuild backfills it."""
    columns = _existing_columns(engine)
    if "knowledge" not in columns or "search_text" in columns["knowledge"]:
        return []
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE knowledge ADD COLUMN search_text TEXT NOT NULL DEFAULT ''")
        )
    return ["knowledge.search_text"]


def add_proposal_relation() -> list[str]:
    """Store how a proposal relates to approved knowledge, model confidence and
    suggested entities.

    Additive and idempotent. Existing proposals read as `new` with no target
    and no entities, which is what they were treated as before. The entity
    tables themselves are new, so `create_all` makes them.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    if "proposals" not in columns:
        return added
    wanted = (
        ("relation", "VARCHAR(20) NOT NULL DEFAULT 'new'"),
        ("target_knowledge_id", "VARCHAR(32)"),
        ("confidence", "FLOAT"),
        ("entities", "TEXT NOT NULL DEFAULT '[]'"),
        ("time_sensitive", "BOOLEAN NOT NULL DEFAULT false"),
    )
    with engine.begin() as connection:
        for column, definition in wanted:
            if column in columns["proposals"]:
                continue
            connection.execute(text(f"ALTER TABLE proposals ADD COLUMN {column} {definition}"))
            added.append(f"proposals.{column}")
    return added


def add_proposal_expiry_fields() -> list[str]:
    """Store deterministic expiry suggestions on review proposals."""
    added: list[str] = []
    columns = _existing_columns(engine)
    if "proposals" not in columns:
        return added
    kind = "TIMESTAMP WITH TIME ZONE" if engine.dialect.name == "postgresql" else "DATETIME"
    wanted = (
        ("suggested_expires_at", kind),
        ("expiry_phrase", "VARCHAR(80) NOT NULL DEFAULT ''"),
    )
    with engine.begin() as connection:
        for column, definition in wanted:
            if column in columns["proposals"]:
                continue
            connection.execute(text(f"ALTER TABLE proposals ADD COLUMN {column} {definition}"))
            added.append(f"proposals.{column}")
    return added


def add_nullable_evidence_span() -> list[str]:
    """Make `proposal_evidence.source_span_id` nullable for derived proposals.

    Additive and idempotent, and it only relaxes a constraint: it never drops,
    rewrites, or re-points a provenance-bearing row. An existing database has
    this column NOT NULL from schema v2, which would make every engine-derived
    proposal permanently unapprovable, because a derived fact has no single
    excerpt to point at.

    PostgreSQL supports `ALTER COLUMN ... DROP NOT NULL` natively, so it takes
    that one-statement path: the table, its rows, its primary key and all three
    of its foreign keys are left exactly as they are.

    SQLite cannot drop a NOT NULL in place, so there the table is rebuilt from
    its own rows. The rebuild must re-declare every foreign key the model
    carries — `proposal_id -> proposals.id` included. An earlier version copied
    only two of the three, so a legacy SQLite database silently lost the
    constraint that keeps an evidence edge pointing at a real proposal. Verify
    the rebuilt table's FK count against the model when touching this DDL.
    """
    with engine.begin() as connection:
        inspector = inspect(connection)
        if "proposal_evidence" not in inspector.get_table_names():
            return []
        column = next(
            (
                c
                for c in inspector.get_columns("proposal_evidence")
                if c["name"] == "source_span_id"
            ),
            None,
        )
        if column is None or column.get("nullable", True):
            return []

        if engine.dialect.name.startswith("postgres"):
            # Native, metadata-only change: no row is read or rewritten.
            connection.execute(
                text("ALTER TABLE proposal_evidence ALTER COLUMN source_span_id DROP NOT NULL")
            )
            return ["proposal_evidence.source_span_id"]

        # Rebuild, because SQLite has no ALTER COLUMN ... DROP NOT NULL.
        connection.execute(
            text(
                """
                CREATE TABLE proposal_evidence_relaxed (
                    proposal_id VARCHAR(32) NOT NULL,
                    source_version_id VARCHAR(32) NOT NULL,
                    source_span_id VARCHAR(32),
                    PRIMARY KEY (proposal_id),
                    FOREIGN KEY(proposal_id) REFERENCES proposals (id),
                    FOREIGN KEY(source_version_id) REFERENCES source_versions (id),
                    FOREIGN KEY(source_span_id) REFERENCES source_spans (id)
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO proposal_evidence_relaxed
                    (proposal_id, source_version_id, source_span_id)
                SELECT proposal_id, source_version_id, source_span_id
                FROM proposal_evidence
                """
            )
        )
        connection.execute(text("DROP TABLE proposal_evidence"))
        connection.execute(
            text("ALTER TABLE proposal_evidence_relaxed RENAME TO proposal_evidence")
        )
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_proposal_evidence_source_version_id "
                "ON proposal_evidence (source_version_id)"
            )
        )
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_proposal_evidence_source_span_id "
                "ON proposal_evidence (source_span_id)"
            )
        )
    return ["proposal_evidence.source_span_id"]


def add_workspace_columns() -> list[str]:
    """Add `workspace_id` to existing tables where it is missing.

    Returns the tables that were migrated, which is empty for a fresh database
    where `create_all` already made the columns.
    """
    applied: list[str] = []
    with engine.begin() as connection:
        tables = _existing_columns(connection)
        if "workspaces" not in tables:
            return []
        for table in _SCOPED_TABLES:
            if table not in tables or "workspace_id" in tables[table]:
                continue
            # SQLite cannot add a NOT NULL column without a default, so the
            # default is what assigns every pre-existing row to the one
            # workspace those rows already belonged to.
            connection.execute(
                text(
                    f"ALTER TABLE {table} ADD COLUMN workspace_id "
                    f"VARCHAR(32) NOT NULL DEFAULT '{_DEFAULT}'"
                )
            )
            applied.append(table)
        for table in _SCOPED_TABLES:
            if table in tables:
                connection.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS ix_{table}_workspace_id "
                        f"ON {table} (workspace_id)"
                    )
                )
        connection.execute(
            text("CREATE INDEX IF NOT EXISTS ix_workspaces_slug ON workspaces (slug)")
        )
    return applied


def ensure_job_tables() -> None:
    """Add shared working state without altering existing tables."""
    from .models import Job, JobArtifact, JobCheckpoint

    Job.metadata.create_all(
        engine, tables=[Job.__table__, JobCheckpoint.__table__, JobArtifact.__table__]
    )


def ensure_agent_tables() -> None:
    """Add the agent registry and run tables without altering existing tables."""
    from .models import AgentDefinition, AgentRun, RunAttempt

    AgentRun.metadata.create_all(
        engine,
        tables=[AgentDefinition.__table__, AgentRun.__table__, RunAttempt.__table__],
    )
    # External worker protocol and parallel sub-runs. Additive and idempotent.
    columns = _existing_columns(engine)
    with engine.begin() as connection:
        for table, column, sql_type in (
            ("agent_definitions", "external_allowed", "BOOLEAN NOT NULL DEFAULT true"),
            ("agent_runs", "executor", "VARCHAR(16) NOT NULL DEFAULT 'builtin'"),
            ("agent_runs", "assigned_client", "VARCHAR(80)"),
            ("agent_runs", "offered_at", "TIMESTAMP WITH TIME ZONE"),
            ("agent_runs", "lease_token_hash", "VARCHAR(64)"),
            ("agent_runs", "heartbeat_at", "TIMESTAMP WITH TIME ZONE"),
            ("agent_runs", "progress", "VARCHAR(400) NOT NULL DEFAULT ''"),
            ("agent_runs", "parallelism", "INTEGER NOT NULL DEFAULT 4"),
        ):
            if table in columns and column not in columns[table]:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_agent_runs_work "
                "ON agent_runs (workspace_id, executor, status)"
            )
        )


def add_agent_run_fence_columns() -> list[str]:
    """Add external lease and dispatch authority metadata to existing runs."""
    added = []
    with engine.begin() as connection:
        inspector = inspect(connection)
        if not inspector.has_table("agent_runs"):
            return added
        existing = {column["name"] for column in inspector.get_columns("agent_runs")}
        for name, definition in (
            ("lease_fence_token", "INTEGER NOT NULL DEFAULT 0"),
            ("lease_principal", "VARCHAR(80)"),
            ("lease_max_sensitivity", "VARCHAR(16)"),
            ("result_idempotency_key", "VARCHAR(80)"),
            ("dispatch_grant_id", "VARCHAR(32)"),
        ):
            if name in existing:
                continue
            if_not_exists = "IF NOT EXISTS " if connection.dialect.name == "postgresql" else ""
            connection.execute(
                text(f"ALTER TABLE agent_runs ADD COLUMN {if_not_exists}{name} {definition}")
            )
            added.append(f"agent_runs.{name}")
    return added


def ensure_timeline_schema() -> None:
    from .models import EpisodicEvent

    EpisodicEvent.__table__.create(engine, checkfirst=True)
    columns = _existing_columns(engine)
    with engine.begin() as connection:
        for table, column, sql_type in (
            ("jobs", "capture_transcripts", "BOOLEAN NOT NULL DEFAULT false"),
            ("sources", "redacted_at", "TIMESTAMP WITH TIME ZONE"),
            ("sources", "expires_at", "TIMESTAMP WITH TIME ZONE"),
        ):
            if table in columns and column not in columns[table]:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))


def ensure_dream_runs_table() -> list[str]:
    """Create the workspace-scoped dreaming queue and its pending-work index."""
    from .models import DreamRun

    existed = "dream_runs" in _existing_columns(engine)
    DreamRun.__table__.create(engine, checkfirst=True)
    for index in DreamRun.__table__.indexes:
        index.create(engine, checkfirst=True)
    return [] if existed else ["dream_runs"]


def add_memory_relation_schema() -> list[str]:
    """Add inference metadata, create stored edges, and backfill updates."""
    from .models import KnowledgeEdge, new_id

    added: list[str] = []
    columns = _existing_columns(engine)
    wanted = {
        "proposals": [
            ("inferred", "BOOLEAN NOT NULL DEFAULT false"),
            ("derived_from", "TEXT NOT NULL DEFAULT '[]'"),
        ],
        "knowledge": [("inferred", "BOOLEAN NOT NULL DEFAULT false")],
    }
    with engine.begin() as connection:
        for table, fields in wanted.items():
            if table not in columns:
                continue
            for column, definition in fields:
                if column in columns[table]:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
                added.append(f"{table}.{column}")
    existed = "knowledge_edges" in _existing_columns(engine)
    KnowledgeEdge.__table__.create(bind=engine, checkfirst=True)
    if not existed:
        added.append("knowledge_edges")
    with engine.begin() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT k.id AS old_id, k.superseded_by AS new_id, k.workspace_id "
                    "FROM knowledge k JOIN knowledge n ON n.id = k.superseded_by "
                    "WHERE k.superseded_by IS NOT NULL AND NOT EXISTS ("
                    "SELECT 1 FROM knowledge_edges e "
                    "WHERE e.from_knowledge_id = k.superseded_by "
                    "AND e.to_knowledge_id = k.id AND e.relation = 'updates')"
                )
            )
            .mappings()
            .all()
        )
        for row in rows:
            connection.execute(
                text(
                    "INSERT INTO knowledge_edges "
                    "(id, workspace_id, from_knowledge_id, to_knowledge_id, relation, proposal_id, created_at) "
                    "VALUES (:id, :workspace_id, :from_id, :to_id, 'updates', NULL, CURRENT_TIMESTAMP)"
                ),
                {
                    "id": new_id("edge"),
                    "workspace_id": row["workspace_id"],
                    "from_id": row["new_id"],
                    "to_id": row["old_id"],
                },
            )
    return added


def add_grant_scope_and_expiry() -> list[str]:
    """Add `scope` and `expires_at` columns to workspace_grants.

    Additive and idempotent: two new nullable columns with no default needed,
    since NULL means 'full access, no expiry' which is the existing behavior.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    if "workspace_grants" not in columns:
        return []
    wanted = {
        "workspace_grants": [
            ("scope", "VARCHAR(80)"),
            ("expires_at", "TIMESTAMP"),
        ]
    }
    with engine.begin() as connection:
        for table, cols in wanted.items():
            for column, definition in cols:
                if column in columns[table]:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
                added.append(f"{table}.{column}")
    return added


def retire_identifier_grants() -> int:
    """Delete workspace grants whose principal is a public identifier.

    Workspace creation once stored the creator's key prefix (`brn_live_<id>`) or
    user id as a plaintext owner grant, which turned that non-secret value into
    an owner password. Idempotent: returns how many rows it removed.
    """
    tables = set(inspect(engine).get_table_names())
    if "workspace_grants" not in tables:
        return 0
    condition = "principal LIKE 'brn\\_%' ESCAPE '\\' OR principal LIKE 'usr\\_%' ESCAPE '\\'"
    if "users" in tables:
        condition += " OR principal IN (SELECT id FROM users)"
    with engine.begin() as connection:
        result = connection.execute(text(f"DELETE FROM workspace_grants WHERE {condition}"))
    return result.rowcount or 0


def add_agent_access_columns() -> list[str]:
    """Add credential ceilings, OAuth credential links, and usage actors."""
    added: list[str] = []
    columns = _existing_columns(engine)
    wanted = {
        "api_credentials": [("max_sensitivity", "VARCHAR(20)")],
        "mcp_oauth_pending": [
            ("credential_id", "VARCHAR(32)"),
            ("max_sensitivity", "VARCHAR(20)"),
        ],
        "mcp_oauth_codes": [
            ("credential_id", "VARCHAR(32)"),
            ("grant_id", "VARCHAR(32)"),
            ("max_sensitivity", "VARCHAR(20)"),
        ],
        "mcp_oauth_tokens": [
            ("credential_id", "VARCHAR(32)"),
            ("grant_id", "VARCHAR(32)"),
            ("max_sensitivity", "VARCHAR(20)"),
        ],
        "usage_events": [("actor", "VARCHAR(80)")],
    }
    with engine.begin() as connection:
        for table, cols in wanted.items():
            if table not in columns:
                continue
            for column, definition in cols:
                if column in columns[table]:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
                added.append(f"{table}.{column}")
    return added


def add_legacy_read_access_column() -> list[str]:
    """Preserve existing scoped API-key reads once, without widening new keys."""
    columns = _existing_columns(engine)
    credential_columns = columns.get("api_credentials", set())
    if not credential_columns or "legacy_read_access" in credential_columns:
        return []

    with engine.begin() as connection:
        connection.execute(
            text(
                "ALTER TABLE api_credentials ADD COLUMN legacy_read_access "
                "BOOLEAN NOT NULL DEFAULT false"
            )
        )
        if "api_credential_scopes" in columns and "revoked_at" in credential_columns:
            connection.execute(
                text(
                    """
                    UPDATE api_credentials
                    SET legacy_read_access = true
                    WHERE revoked_at IS NULL
                      AND EXISTS (
                          SELECT 1 FROM api_credential_scopes s
                          WHERE s.credential_id = api_credentials.id
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM api_credential_scopes s
                          WHERE s.credential_id = api_credentials.id
                            AND s.scope = 'admin'
                      )
                    """
                )
            )
    return ["api_credentials.legacy_read_access"]


def backfill_mcp_oauth_credential_links() -> int:
    """Link unique OAuth matches and discard rows with ambiguous credentials."""
    from .access import token_preview
    from .mcp_oauth import McpOAuthCode, McpOAuthTokenRow
    from .models import ApiCredential

    columns = _existing_columns(engine)
    required = {
        "api_credentials": {"workspace_id", "key_prefix", "max_sensitivity"},
        "mcp_oauth_codes": {
            "workspace_id",
            "principal_preview",
            "credential_id",
            "max_sensitivity",
        },
        "mcp_oauth_tokens": {
            "workspace_id",
            "principal_preview",
            "credential_id",
            "max_sensitivity",
        },
    }
    if any(
        table not in columns or not expected.issubset(columns[table])
        for table, expected in required.items()
    ):
        return 0

    linked = 0
    changed = False
    with Session(engine) as db:
        credentials_by_preview: dict[tuple[str, str], list[ApiCredential]] = {}
        for credential in db.scalars(select(ApiCredential)).all():
            key = (credential.workspace_id, token_preview(credential.key_prefix))
            credentials_by_preview.setdefault(key, []).append(credential)

        for model in (McpOAuthTokenRow, McpOAuthCode):
            rows = db.scalars(select(model).where(model.credential_id.is_(None))).all()
            for row in rows:
                matches = credentials_by_preview.get((row.workspace_id, row.principal_preview), [])
                if len(matches) == 1:
                    row.credential_id = matches[0].id
                    row.max_sensitivity = matches[0].max_sensitivity
                    linked += 1
                    changed = True
                elif len(matches) > 1:
                    db.delete(row)
                    changed = True

        if changed:
            db.commit()
    return linked


def backfill_mcp_oauth_grant_links() -> int:
    """Link OAuth rows minted from a legacy grant to that grant.

    Rows matching exactly one live grant by workspace and principal preview are
    linked; the rest stay unlinked, which the OAuth verifier refuses.
    """
    from .access import is_identifier_principal, token_preview
    from .mcp_oauth import McpOAuthCode, McpOAuthTokenRow
    from .models import WorkspaceGrant

    columns = _existing_columns(engine)
    required = {"workspace_id", "principal_preview", "credential_id", "grant_id"}
    if any(
        table not in columns or not required.issubset(columns[table])
        for table in ("mcp_oauth_codes", "mcp_oauth_tokens")
    ):
        return 0

    linked = 0
    with Session(engine) as db:
        grants_by_preview: dict[tuple[str, str], list[WorkspaceGrant]] = {}
        for grant in db.scalars(select(WorkspaceGrant)).all():
            if is_identifier_principal(grant.principal):
                continue
            key = (grant.workspace_id, token_preview(grant.principal))
            grants_by_preview.setdefault(key, []).append(grant)

        for model in (McpOAuthTokenRow, McpOAuthCode):
            rows = db.scalars(
                select(model).where(model.credential_id.is_(None), model.grant_id.is_(None))
            ).all()
            for row in rows:
                matches = grants_by_preview.get((row.workspace_id, row.principal_preview), [])
                if len(matches) == 1:
                    row.grant_id = matches[0].id
                    linked += 1

        if linked:
            db.commit()
    return linked


def add_turn_lease_columns() -> list[str]:
    """Add `leased_by` and `lease_expires_at` columns to turns.

    Additive and idempotent: two new nullable columns with no default needed,
    since NULL means 'not leased' which is the existing behavior.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    if "turns" not in columns:
        return []
    wanted = {
        "turns": [
            ("leased_by", "VARCHAR(60)"),
            ("lease_expires_at", "TIMESTAMP"),
        ]
    }
    with engine.begin() as connection:
        for table, cols in wanted.items():
            for column, definition in cols:
                if column in columns[table]:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
                added.append(f"{table}.{column}")
    return added


def add_audit_actor_columns() -> list[str]:
    """Add `actor_kind` and `actor_id` to audit_events.

    Additive and idempotent: two new columns with defaults, and no existing row
    is read, rewritten, or dropped. A pre-existing row keeps `system`, which is
    the truthful answer — before this migration nothing recorded who acted, so
    no row may claim a human.

    `NOT NULL DEFAULT` is accepted by both SQLite and PostgreSQL, so this
    needs no rebuild on either dialect.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    if "audit_events" not in columns:
        return []
    wanted = {
        "audit_events": [
            ("actor_kind", "VARCHAR(20) NOT NULL DEFAULT 'system'"),
            ("actor_id", "VARCHAR(64)"),
        ]
    }
    with engine.begin() as connection:
        for table, cols in wanted.items():
            for column, definition in cols:
                if column in columns[table]:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
                added.append(f"{table}.{column}")
    return added


def add_user_picture_url_column() -> list[str]:
    """Add the optional identity-provider picture URL to existing user tables."""
    added: list[str] = []
    columns = _existing_columns(engine)
    if "users" not in columns or "picture_url" in columns["users"]:
        return []
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE users ADD COLUMN picture_url VARCHAR(512) NOT NULL DEFAULT ''")
        )
        added.append("users.picture_url")
    return added


def add_proposal_critic_notes() -> list[str]:
    """Add `critic_notes` column to proposals.

    Additive and idempotent: stores the critic assessment as JSON text.
    Empty means no critic pass has run yet.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    if "proposals" not in columns:
        return []
    if "critic_notes" in columns.get("proposals", set()):
        return []
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE proposals ADD COLUMN critic_notes TEXT NOT NULL DEFAULT ''")
        )
        added.append("proposals.critic_notes")
    return added


def add_temporal_knowledge_and_conflict_columns() -> list[str]:
    """Add temporal columns to knowledge and conflict columns to proposals.

    Additive and idempotent:
    - knowledge: valid_from, valid_to, superseded_by
    - proposals: conflict_with_id, conflict_note
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    wanted: dict[str, list[tuple[str, str]]] = {
        "knowledge": [
            ("valid_from", "TIMESTAMP WITH TIME ZONE"),
            ("valid_to", "TIMESTAMP WITH TIME ZONE"),
            ("superseded_by", "VARCHAR(32)"),
        ],
        "proposals": [
            ("conflict_with_id", "VARCHAR(32)"),
            ("conflict_note", "TEXT"),
        ],
    }
    with engine.begin() as connection:
        for table, cols in wanted.items():
            if table not in columns:
                continue
            for column, definition in cols:
                if column in columns[table]:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
                added.append(f"{table}.{column}")
    return added


def ensure_workspace_policies_table() -> list[str]:
    """Ensure workspace_policies table exists for auto-governance.

    Additive and idempotent: creates the table if missing, safe to call repeatedly.
    """
    from .models import WorkspacePolicy

    inspector = inspect(engine)
    if "workspace_policies" not in inspector.get_table_names():
        WorkspacePolicy.__table__.create(bind=engine, checkfirst=True)
        return ["workspace_policies"]
    return []


def add_capture_approval_mode_schema() -> list[str]:
    """Add capture modes and trusted API credentials, backfilling old policies."""
    columns = _existing_columns(engine)
    added: list[str] = []
    with engine.begin() as connection:
        if (
            "workspace_policies" in columns
            and "capture_approval_mode" not in columns["workspace_policies"]
        ):
            connection.execute(
                text("ALTER TABLE workspace_policies ADD COLUMN capture_approval_mode VARCHAR(30)")
            )
            added.append("workspace_policies.capture_approval_mode")
        if "workspace_policies" in columns:
            connection.execute(
                text(
                    "UPDATE workspace_policies SET capture_approval_mode = "
                    "CASE WHEN auto_approve_enabled THEN 'auto_approve_all' "
                    "ELSE 'always_review' END WHERE capture_approval_mode IS NULL"
                )
            )
        if "api_credentials" in columns and "trusted" not in columns["api_credentials"]:
            connection.execute(
                text(
                    "ALTER TABLE api_credentials ADD COLUMN trusted BOOLEAN NOT NULL DEFAULT false"
                )
            )
            added.append("api_credentials.trusted")
    return added


def add_knowledge_timeframe() -> list[str]:
    """Optional as-of, review-by, expiry and last-reviewed dates on knowledge.

    Additive and idempotent. Existing items get no dates, which reads as
    "true as of approval, no review scheduled", the old behaviour.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    if "knowledge" not in columns:
        return added
    kind = "TIMESTAMP WITH TIME ZONE" if engine.dialect.name == "postgresql" else "DATETIME"
    with engine.begin() as connection:
        for column in ("as_of", "review_by", "expires_at", "last_reviewed_at"):
            if column in columns["knowledge"]:
                continue
            connection.execute(text(f"ALTER TABLE knowledge ADD COLUMN {column} {kind}"))
            added.append(f"knowledge.{column}")
    return added


def add_staged_action_plugin_columns() -> list[str]:
    """Record each staged action's plugin, risk class and payload digest.

    Additive and idempotent. Existing rows keep empty values; approval looks
    the tool up in the registry again, so an old row is never approved on a
    risk class it did not record.
    """
    added: list[str] = []
    columns = _existing_columns(engine)
    if "staged_actions" not in columns:
        return []
    wanted = [
        ("plugin_id", "VARCHAR(40) NOT NULL DEFAULT ''"),
        ("risk", "VARCHAR(20) NOT NULL DEFAULT ''"),
        ("payload_sha256", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ]
    with engine.begin() as connection:
        for column, definition in wanted:
            if column in columns["staged_actions"]:
                continue
            connection.execute(text(f"ALTER TABLE staged_actions ADD COLUMN {column} {definition}"))
            added.append(f"staged_actions.{column}")
    return added


def add_sync_job_columns() -> list[str]:
    """Scheduling columns for sync jobs. Additive and idempotent."""
    added: list[str] = []
    columns = _existing_columns(engine)
    if "sync_jobs" not in columns:
        return []
    stamp = "TIMESTAMP WITH TIME ZONE" if engine.dialect.name == "postgresql" else "DATETIME"
    wanted = [
        ("interval_minutes", "INTEGER NOT NULL DEFAULT 60"),
        ("items_synced", "INTEGER NOT NULL DEFAULT 0"),
        ("claimed_by", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("claimed_at", f"{stamp} NULL"),
        ("pause_reason", "VARCHAR(32) NOT NULL DEFAULT ''"),
    ]
    with engine.begin() as connection:
        for column, definition in wanted:
            if column in columns["sync_jobs"]:
                continue
            connection.execute(text(f"ALTER TABLE sync_jobs ADD COLUMN {column} {definition}"))
            added.append(f"sync_jobs.{column}")
    return added


def add_staged_action_request_columns() -> list[str]:
    """Add request identity columns for staged HTTP tool calls."""
    added: list[str] = []
    columns = _existing_columns(engine)
    if "staged_actions" not in columns:
        return []
    wanted = (
        ("connection_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("request_sha256", "VARCHAR(64) NOT NULL DEFAULT ''"),
    )
    with engine.begin() as connection:
        for column, definition in wanted:
            if column in columns["staged_actions"]:
                continue
            connection.execute(text(f"ALTER TABLE staged_actions ADD COLUMN {column} {definition}"))
            added.append(f"staged_actions.{column}")
    return added


def add_oauth_state_binding_columns() -> list[str]:
    """Bind pending plugin OAuth states to the starting browser or CLI. Additive and
    idempotent. Rows from before the columns have no binding, which the callback refuses.
    """
    columns = _existing_columns(engine)
    if "oauth_states" not in columns:
        return []
    wanted = (
        ("browser_binding_hash", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("cli_port", "INTEGER NOT NULL DEFAULT 0"),
        ("confirmation_hash", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("authorization_code", "TEXT NOT NULL DEFAULT ''"),
    )
    added: list[str] = []
    with engine.begin() as connection:
        for column, definition in wanted:
            if column in columns["oauth_states"]:
                continue
            connection.execute(text(f"ALTER TABLE oauth_states ADD COLUMN {column} {definition}"))
            added.append(f"oauth_states.{column}")
    return added
