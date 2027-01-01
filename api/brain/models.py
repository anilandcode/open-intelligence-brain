from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


def now_utc() -> datetime:
    return datetime.now(UTC)


# Single-workspace deployments address their data by this id, so a Brain that
# was never configured for multiple companies keeps working unchanged.
DEFAULT_WORKSPACE_ID = "ws_default"


class Workspace(Base):
    """A company's Brain. Every other record belongs to exactly one.

    This is the multi-tenancy boundary: sources, proposals and canonical
    knowledge are all scoped to a workspace, and no query may read a row
    without naming the workspace it is allowed to see.
    """

    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class WorkspacePolicy(Base):
    """Deterministic auto-governance policy for a workspace.

    Defines when a low-risk, verified proposal can be automatically approved
    into canonical knowledge without human review. Gated on zero conflicts,
    zero critic notes, allowed proposal types, and allowed sensitivity ceiling.
    Approval is NEVER decided by model output.
    """

    __tablename__ = "workspace_policies"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), unique=True, index=True)
    capture_approval_mode: Mapped[str] = mapped_column(
        String(30), nullable=False, default="always_review", server_default=text("'always_review'")
    )
    auto_approve_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_approve_types: Mapped[str] = mapped_column(
        String(200), default="note,lesson,evidence,fact"
    )
    auto_approve_max_sensitivity: Mapped[str] = mapped_column(String(40), default="internal")
    require_clean_critic: Mapped[bool] = mapped_column(Boolean, default=True)
    require_zero_conflicts: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class WorkspaceGrant(Base):
    """One principal's access to one workspace.

    A principal is currently an opaque token, not a person: the local demo has
    no identity provider, so this records which shared secret reaches which
    workspace and with which role. Roles are `owner`, `admin` or `member`.
    Read scope inside a workspace is not granted here — it comes from the
    record's own `sensitivity`.
    """

    __tablename__ = "workspace_grants"
    __table_args__ = (
        UniqueConstraint("workspace_id", "principal", name="uq_workspace_grant_principal"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    principal: Mapped[str] = mapped_column(String(120), index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")
    # Scoped grants: a grant can be limited to a specific purpose.
    # None means full access; a string limits what the principal can do.
    scope: Mapped[str | None] = mapped_column(String(80), nullable=True, default=None)
    # Expiring grants: after this time the grant is no longer valid.
    # None means no expiry (the default for local development).
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class User(Base):
    """A human with an account in one or more Brains.

    Identity is an assertion from an identity provider, verified at the boundary
    (`identity.py`) before it becomes a row here. `provider` + `provider_subject`
    is the stable external identity and is the only unique key: an email address
    is display metadata that a provider may reassign, so keying on it would let
    a new person inherit the old person's memberships.

    A `User` is never a credential. It cannot be sent in a header and it cannot
    reach a workspace except through `workspace_members`. That separation from
    `workspace_grants` (machine credentials) is deliberate and is pinned by
    tests: neither class may be substituted for the other.
    """

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("provider", "provider_subject", name="uq_user_provider_subject"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    provider: Mapped[str] = mapped_column(String(40), index=True)
    provider_subject: Mapped[str] = mapped_column(String(120), index=True)
    email: Mapped[str] = mapped_column(String(240), default="")
    display_name: Mapped[str] = mapped_column(String(120), default="")
    picture_url: Mapped[str] = mapped_column(String(512), default="")
    # Deactivating a person must revoke access immediately and without hunting
    # through memberships, so the flag is consulted on every membership read.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )


class WorkspaceMember(Base):
    """A person's access to one workspace, and the role they hold there.

    The human counterpart to `workspace_grants`, which records a machine
    credential. Kept as a separate table on purpose: a token is not a person and
    a person is not a token, so an audit trail that conflated them could never
    say who acted. Roles are `owner`, `admin` or `member`, and the sensitivity
    ceiling for each is the same rule `workspace_grants` uses.
    """

    __tablename__ = "workspace_members"
    __table_args__ = (UniqueConstraint("workspace_id", "user_id", name="uq_workspace_member_user"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    title: Mapped[str] = mapped_column(String(240))
    kind: Mapped[str] = mapped_column(String(40), default="note")
    sensitivity: Mapped[str] = mapped_column(String(40), default="private")
    content: Mapped[str] = mapped_column(Text)
    # The engine's own document id for this source's latest content. Facts are
    # pulled per document, so the link has to be stored, not guessed: matching
    # a derived claim to the wrong source would corrupt the provenance chain.
    engine_document_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    redacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    proposals: Mapped[list["Proposal"]] = relationship(back_populates="source")


class SourceVersion(Base):
    __tablename__ = "source_versions"
    __table_args__ = (
        UniqueConstraint("source_id", "version", name="uq_source_version_number"),
        UniqueConstraint("source_id", "content_hash", name="uq_source_version_hash"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    content: Mapped[str] = mapped_column(Text)
    parser_version: Mapped[str] = mapped_column(String(40), default="deterministic-v1")
    change_note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class SourceSpan(Base):
    __tablename__ = "source_spans"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    source_version_id: Mapped[str] = mapped_column(ForeignKey("source_versions.id"), index=True)
    start_offset: Mapped[int] = mapped_column(Integer)
    end_offset: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    span_hash: Mapped[str] = mapped_column(String(64), index=True)
    speaker: Mapped[str | None] = mapped_column(String(160), nullable=True)


class Proposal(Base):
    __tablename__ = "proposals"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), index=True)
    type: Mapped[str] = mapped_column(String(40))
    statement: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str] = mapped_column(Text, default="")
    source_excerpt: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="proposed", index=True)
    # Set only on engine-derived proposals: the review decision is echoed back
    # to the engine by memory id so its ranking agrees with ours.
    engine_memory_id: Mapped[str] = mapped_column(String(64), default="")
    critic_notes: Mapped[str] = mapped_column(Text, default="")
    # Richer extraction (summarize/tag) — the engine's derived shape kept locally so
    # the review queue is useful with no provider. `tags` is a JSON string list.
    summary: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[str] = mapped_column(Text, default="[]")
    # Conflict Radar: link to conflicting canonical knowledge item if detected
    conflict_with_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge.id", use_alter=True, name="fk_proposals_conflict_knowledge"),
        nullable=True,
        index=True,
    )
    conflict_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # How this candidate relates to approved knowledge, decided at intake:
    # `new`, `update` (same subject, changed content) or `contradiction`
    # (opposite polarity). For the latter two `target_knowledge_id` names the
    # item; approving revises that item with this proposal's evidence instead
    # of adding a near-copy. Advisory only: the reviewer can approve as new.
    relation: Mapped[str] = mapped_column(String(20), default="new", server_default="new")
    target_knowledge_id: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    inferred: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    derived_from: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    # The extractor's own 0..1 confidence, when a model produced the claim.
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    # Suggested people, companies, projects and topics, as a JSON list of
    # {"name", "kind"}. Proposal metadata only: approval (with the reviewer's
    # edits) is what links an approved item to entities.
    entities: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    # Whether the claim is the kind that changes (a price, a role, a plan, a
    # current state). Approval then sets a review-by date unless the reviewer
    # chooses one.
    time_sensitive: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    suggested_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    expiry_phrase: Mapped[str] = mapped_column(String(80), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)

    source: Mapped[Source] = relationship(back_populates="proposals")


class ProposalEvidence(Base):
    """The edge that makes a proposal checkable.

    `source_span_id` is nullable because a derived proposal has no single
    excerpt: the engine inferred a fact across memories rather than quoting one.
    The version edge is still mandatory, so a proposal always points at the
    exact immutable bytes it came from — evidence is required, a span is not.
    """

    __tablename__ = "proposal_evidence"
    __table_args__ = ()

    proposal_id: Mapped[str] = mapped_column(ForeignKey("proposals.id"), primary_key=True)
    source_version_id: Mapped[str] = mapped_column(ForeignKey("source_versions.id"), index=True)
    source_span_id: Mapped[str | None] = mapped_column(
        ForeignKey("source_spans.id"), nullable=True, index=True
    )


class Knowledge(Base):
    __tablename__ = "knowledge"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    proposal_id: Mapped[str] = mapped_column(ForeignKey("proposals.id"), unique=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), index=True)
    type: Mapped[str] = mapped_column(String(40), index=True)
    statement: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str] = mapped_column(Text, default="")
    source_excerpt: Mapped[str] = mapped_column(Text)
    search_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    status: Mapped[str] = mapped_column(String(30), default="canonical", index=True)
    # Vector embedding of the statement (+ rationale) for hybrid retrieval, stored
    # as a JSON list of floats. Nullable: rows approved before embeddings existed
    # are re-embedded by the search-index rebuild or lazily on read.
    embedding: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    embedding_version: Mapped[int | None] = mapped_column(Integer)

    # Carried over from the proposal at approval (and editable there), so
    # approved knowledge can be browsed and filtered by topic. `tags` is a JSON
    # string list, the same shape proposals use. Descriptive metadata only:
    # the statement remains the canonical wording.
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    tags: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    version: Mapped[int] = mapped_column(Integer, default=1)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    # Bi-temporal knowledge: valid interval in the world and historical audit chain
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, index=True
    )
    valid_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    superseded_by: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge.id", use_alter=True, name="fk_knowledge_superseded_by"),
        nullable=True,
        index=True,
    )
    inferred: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # Time frame, all optional metadata set by a reviewer (never by a model):
    # `as_of` is when the statement was true; `review_by` is when someone
    # should check it again; after `expires_at` it is no longer cited as an
    # answer. `last_reviewed_at` records the last "still true" check.
    as_of: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_by: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    @property
    def current_embedding(self) -> str | None:
        # Unversioned vectors predate revision tracking. Only the original
        # wording is known to match them. Keep pgvector_search in sync.
        version = self.embedding_version if self.embedding_version is not None else 1
        return self.embedding if version == self.version else None


class KnowledgeEdge(Base):
    __tablename__ = "knowledge_edges"
    __table_args__ = (
        UniqueConstraint(
            "from_knowledge_id", "to_knowledge_id", "relation", name="uq_knowledge_edge_relation"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    from_knowledge_id: Mapped[str] = mapped_column(ForeignKey("knowledge.id"), index=True)
    to_knowledge_id: Mapped[str] = mapped_column(ForeignKey("knowledge.id"), index=True)
    relation: Mapped[str] = mapped_column(String(20))
    proposal_id: Mapped[str | None] = mapped_column(ForeignKey("proposals.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class Entity(Base):
    """A person, company, project or topic that approved knowledge is about.

    See `entities.py`: an entity is visible only through readable knowledge
    linked to it, and links are created by approval.
    """

    __tablename__ = "entities"
    __table_args__ = (UniqueConstraint("workspace_id", "key", name="uq_entity_workspace_key"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    kind: Mapped[str] = mapped_column(String(20), index=True)
    name: Mapped[str] = mapped_column(String(80))
    # Lowercased, whitespace-collapsed name: what uniqueness and lookups use.
    key: Mapped[str] = mapped_column(String(80))
    # Other names for the same thing, as a JSON string list.
    aliases: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class KnowledgeEntity(Base):
    __tablename__ = "knowledge_entities"

    knowledge_id: Mapped[str] = mapped_column(ForeignKey("knowledge.id"), primary_key=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), primary_key=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class EvalQuestion(Base):
    """A question with a known answer, used to score retrieval and answers.

    `expected_ids` lists approved items a correct answer cites (any one is
    enough); `expect_abstain` marks a question the brain should not answer.
    """

    __tablename__ = "eval_questions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    question: Mapped[str] = mapped_column(Text)
    expected_ids: Mapped[str] = mapped_column(Text, default="[]")
    expect_abstain: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class EvalRun(Base):
    """One scored run of the question set, kept so changes can be compared."""

    __tablename__ = "eval_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    label: Mapped[str] = mapped_column(String(120), default="")
    # The run's summary metrics as JSON (see `answer_eval.summarize`).
    summary: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_workspace_updated", "workspace_id", "updated_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    title: Mapped[str] = mapped_column(String(240))
    goal: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="active")
    sensitivity: Mapped[str] = mapped_column(String(16), default="internal")
    capture_transcripts: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_by_client: Mapped[str] = mapped_column(String(80))
    created_by_actor: Mapped[str] = mapped_column(String(80))
    last_client: Mapped[str] = mapped_column(String(80))
    last_actor: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class EpisodicEvent(Base):
    __tablename__ = "episodic_events"
    __table_args__ = (Index("ix_episodes_workspace_job", "workspace_id", "job_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    event_type: Mapped[str] = mapped_column(String(24))
    sensitivity: Mapped[str] = mapped_column(String(16))
    actor: Mapped[str] = mapped_column(String(80))
    client: Mapped[str | None] = mapped_column(String(80))
    summary: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id"), index=True)
    source_excerpt: Mapped[str | None] = mapped_column(Text)
    knowledge_id: Mapped[str | None] = mapped_column(ForeignKey("knowledge.id"))
    revision_id: Mapped[str | None] = mapped_column(ForeignKey("knowledge_revisions.id"))
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    redacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobCheckpoint(Base):
    __tablename__ = "job_checkpoints"
    __table_args__ = (UniqueConstraint("job_id", "version"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    version: Mapped[int] = mapped_column(Integer)
    client: Mapped[str] = mapped_column(String(80))
    actor: Mapped[str] = mapped_column(String(80))
    summary: Mapped[str] = mapped_column(Text)
    state_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class JobArtifact(Base):
    __tablename__ = "job_artifacts"
    __table_args__ = (Index("ix_job_artifacts_job_created", "job_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    checkpoint_version: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(240))
    content: Mapped[str] = mapped_column(Text)
    uri: Mapped[str | None] = mapped_column(Text)
    sensitivity: Mapped[str] = mapped_column(String(16), default="internal")
    client: Mapped[str] = mapped_column(String(80))
    actor: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class AgentDefinition(Base):
    """One version of a dispatchable agent in a workspace.

    Built-in agents are declared in code and mirrored here, so a run names the
    exact version that executed it and an admin can disable or narrow an agent
    without a deploy. A definition never carries an approval capability.
    """

    __tablename__ = "agent_definitions"
    __table_args__ = (UniqueConstraint("workspace_id", "key", "version"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    key: Mapped[str] = mapped_column(String(40))
    version: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text, default="")
    builtin: Mapped[bool] = mapped_column(Boolean, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    capabilities_json: Mapped[str] = mapped_column(Text, default="[]")
    tool_classes_json: Mapped[str] = mapped_column(Text, default="[]")
    max_sensitivity: Mapped[str] = mapped_column(String(16), default="private")
    step_budget: Mapped[int] = mapped_column(Integer, default=6)
    # Whether an admin lets this agent's step be handed to an outside worker.
    external_allowed: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class AgentRun(Base):
    """One agent's unit of work for a job. State is the row, not a process."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "idempotency_key"),
        UniqueConstraint("parent_run_id", "ordinal"),
        Index("ix_agent_runs_job_created", "job_id", "created_at"),
        Index("ix_agent_runs_queue", "status", "lease_expires_at"),
        Index("ix_agent_runs_work", "workspace_id", "executor", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    parent_run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"), index=True)
    root_run_id: Mapped[str | None] = mapped_column(String(32), index=True)
    ordinal: Mapped[int] = mapped_column(Integer, default=0)
    depth: Mapped[int] = mapped_column(Integer, default=0)
    agent_key: Mapped[str] = mapped_column(String(40))
    agent_version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    stop_reason: Mapped[str] = mapped_column(String(40), default="")
    question: Mapped[str] = mapped_column(Text, default="")
    input_json: Mapped[str] = mapped_column(Text, default="{}")
    output_json: Mapped[str] = mapped_column(Text, default="{}")
    routing_json: Mapped[str] = mapped_column(Text, default="{}")
    # Delegated authority, fixed at dispatch and re-narrowed at execution.
    role: Mapped[str] = mapped_column(String(16), default="member")
    max_sensitivity: Mapped[str] = mapped_column(String(16), default="internal")
    credential_id: Mapped[str | None] = mapped_column(String(64))
    user_id: Mapped[str | None] = mapped_column(String(64))
    dispatch_grant_id: Mapped[str | None] = mapped_column(String(32))
    requested_by: Mapped[str] = mapped_column(String(160), default="")
    client: Mapped[str] = mapped_column(String(80), default="api")
    idempotency_key: Mapped[str | None] = mapped_column(String(80))
    step_budget: Mapped[int] = mapped_column(Integer, default=6)
    steps_used: Mapped[int] = mapped_column(Integer, default=0)
    time_budget_seconds: Mapped[int] = mapped_column(Integer, default=120)
    spend_budget: Mapped[int] = mapped_column(Integer, default=20_000)
    spend_used: Mapped[int] = mapped_column(Integer, default=0)
    fanout_budget: Mapped[int] = mapped_column(Integer, default=6)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    leased_by: Mapped[str | None] = mapped_column(String(60))
    lease_fence_token: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    lease_principal: Mapped[str | None] = mapped_column(String(80))
    lease_max_sensitivity: Mapped[str | None] = mapped_column(String(16))
    result_idempotency_key: Mapped[str | None] = mapped_column(String(80), default=None)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Who executes this step: the built-in worker, or an outside tool that
    # claims it over the worker protocol. An outside worker's lease is fenced
    # by a token only it holds; only the digest is stored.
    executor: Mapped[str] = mapped_column(String(16), default="builtin")
    assigned_client: Mapped[str | None] = mapped_column(String(80))
    offered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token_hash: Mapped[str | None] = mapped_column(String(64))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    progress: Mapped[str] = mapped_column(String(400), default="")
    # How many independent sub-runs of this run may execute at once.
    parallelism: Mapped[int] = mapped_column(Integer, default=4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class RunAttempt(Base):
    """One delivery of a run to a worker. Redelivery adds a row, never edits one."""

    __tablename__ = "run_attempts"
    __table_args__ = (UniqueConstraint("run_id", "number"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    worker_id: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(16), default="running")
    detail: Mapped[str] = mapped_column(Text, default="")
    steps_json: Mapped[str] = mapped_column(Text, default="[]")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentNote(Base):
    """An agent's short-lived working note. Never knowledge, never cited as an answer.

    A note expires on its own. Promoting one files it as an ordinary source,
    so anything worth keeping still goes through review.
    """

    __tablename__ = "agent_notes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    # Who wrote it: the credential's non-secret preview, so an agent reads its own notes.
    author: Mapped[str] = mapped_column(String(120), index=True)
    topic: Mapped[str] = mapped_column(String(160), default="", index=True)
    content: Mapped[str] = mapped_column(Text)
    sensitivity: Mapped[str] = mapped_column(String(40), default="private")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    promoted_source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id"), nullable=True)
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UnansweredQuestion(Base):
    """A question the Brain could not answer from approved knowledge.

    Repeats of the same question (same significant words) add to one row, so
    the log shows what people keep asking. Asking again after the answer is
    approved closes the row on its own.
    """

    __tablename__ = "unanswered_questions"
    __table_args__ = (UniqueConstraint("workspace_id", "key", name="uq_unanswered_key"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    key: Mapped[str] = mapped_column(String(240))
    question: Mapped[str] = mapped_column(Text)
    times_asked: Mapped[int] = mapped_column(Integer, default=1)
    via: Mapped[str] = mapped_column(String(20), default="console")
    # JSON list of approved item ids that came close but did not answer it.
    near_ids: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    first_asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    last_asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ConnectorWatch(Base):
    """A provider folder whose documents are pulled in as sources, then kept current.

    No provider token is stored here: each sync is handed a token by the caller
    (the console, or a cron that reads one from its own environment).
    """

    __tablename__ = "connector_watches"
    __table_args__ = (
        UniqueConstraint("workspace_id", "provider", "folder_id", name="uq_connector_watch"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    provider: Mapped[str] = mapped_column(String(40))
    folder_id: Mapped[str] = mapped_column(String(500))
    label: Mapped[str] = mapped_column(String(160), default="")
    kind: Mapped[str] = mapped_column(String(40), default="research")
    sensitivity: Mapped[str] = mapped_column(String(40), default="private")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_result: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class WatchedDocument(Base):
    """One provider document a watch has brought in, and the version it last saw."""

    __tablename__ = "watched_documents"
    __table_args__ = (UniqueConstraint("watch_id", "external_id", name="uq_watched_document"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    watch_id: Mapped[str] = mapped_column(ForeignKey("connector_watches.id"), index=True)
    external_id: Mapped[str] = mapped_column(String(500))
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), index=True)
    # The provider's modified time as it reported it; a different value means
    # the document changed and is fetched again.
    modified: Mapped[str] = mapped_column(String(64), default="")
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class KnowledgeRevision(Base):
    __tablename__ = "knowledge_revisions"
    __table_args__ = (
        UniqueConstraint("knowledge_id", "revision", name="uq_knowledge_revision_number"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    knowledge_id: Mapped[str] = mapped_column(ForeignKey("knowledge.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    statement: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str] = mapped_column(Text, default="")
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), index=True)
    source_version_id: Mapped[str] = mapped_column(ForeignKey("source_versions.id"), index=True)
    source_span_id: Mapped[str | None] = mapped_column(ForeignKey("source_spans.id"), nullable=True)
    source_excerpt: Mapped[str] = mapped_column(Text)
    change_note: Mapped[str] = mapped_column(Text, default="")
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    action: Mapped[str] = mapped_column(String(80), index=True)
    resource_type: Mapped[str] = mapped_column(String(40))
    resource_id: Mapped[str] = mapped_column(String(32))
    detail: Mapped[str] = mapped_column(Text, default="")
    # WHO acted. `user` carries a users.id; `token` carries only a
    # non-recoverable preview of the machine credential (never the raw value —
    # an audit table must not become a token store); `system` means no caller
    # was resolved, e.g. engine derivation or startup backfill.
    actor_kind: Mapped[str] = mapped_column(String(20), default="system", index=True)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class DreamRun(Base):
    __tablename__ = "dream_runs"
    __table_args__ = (
        Index(
            "uq_dream_runs_pending_workspace",
            "workspace_id",
            unique=True,
            sqlite_where=text("status = 'pending'"),
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_owner: Mapped[str] = mapped_column(String(128), default="", server_default="")
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    stats: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")
    error: Mapped[str] = mapped_column(String(240), default="", server_default="")


class UserSession(Base):
    """One human sign-in. The credential it hands back is never stored.

    Only `token_hash` is kept, so a database leak or an export yields no usable
    session: the raw secret exists solely in the login response and the
    caller's own storage. Lookup is by hash, so there is no comparison step to
    get wrong.

    A session proves WHO is asking. It never grants reach on its own — that
    still comes from `workspace_members`, resolved per request, so revoking a
    membership or deactivating the person takes effect immediately without
    touching any open session.
    """

    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    # SHA-256 hex of the session secret. Indexed and unique so a lookup is a
    # single indexed read and a replayed secret cannot collide.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Best-effort provenance for the sign-in itself, never an authz input.
    user_agent: Mapped[str] = mapped_column(String(240), default="")


class LoginNonce(Base):
    """A server-issued, single-use OpenID Connect nonce for one sign-in attempt.

    The console asks for one before redirecting to the identity provider and
    the provider embeds it in the ID token's `nonce` claim. Login consumes the
    row, so a captured ID token cannot be replayed once its sign-in has run,
    and a token minted for a nonce this server never issued is refused. Only
    the SHA-256 hash is stored.
    """

    __tablename__ = "login_nonces"

    nonce_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ApiCredential(Base):
    """A machine API key for one workspace.

    The raw `brn_live_…` secret is never stored — only `key_hash`. Listings and
    audit rows carry `key_prefix` only. Soft-revoke via `revoked_at` so history
    remains inspectable without resurrecting the secret.

    Distinct from `workspace_grants`, which still holds the bootstrap owner
    token (and any legacy plaintext principals) during the v1.1 transition.
    """

    __tablename__ = "api_credentials"
    __table_args__ = (UniqueConstraint("key_hash", name="uq_api_credential_key_hash"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    owner_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id"), nullable=True, default=None
    )
    name: Mapped[str] = mapped_column(String(120), default="")
    key_prefix: Mapped[str] = mapped_column(String(40), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")
    max_sensitivity: Mapped[str | None] = mapped_column(String(20), nullable=True, default=None)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    legacy_read_access: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    trusted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class ApiCredentialScope(Base):
    """One operation scope attached to one machine credential.

    No rows means unrestricted (owner/bootstrap equivalent). Presence of any
    row means the credential may only perform the listed operations, unless
    `admin` is among them.
    """

    __tablename__ = "api_credential_scopes"
    __table_args__ = (UniqueConstraint("credential_id", "scope", name="uq_api_credential_scope"),)

    credential_id: Mapped[str] = mapped_column(ForeignKey("api_credentials.id"), primary_key=True)
    scope: Mapped[str] = mapped_column(String(40), primary_key=True)
