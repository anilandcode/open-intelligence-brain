import json
from datetime import datetime
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from .triage import TRIAGE_VERSION

EntityKind = Literal["person", "company", "project", "topic"]


class EntityChip(BaseModel):
    """An entity as it appears on a proposal or an approved item."""

    id: str | None = None
    name: str
    kind: str = "topic"


def _entity_chips(value):
    # Proposals store suggestions as a JSON string list of {"name", "kind"}.
    if value is None or value == "":
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return (
        [item for item in value if isinstance(item, (dict, EntityChip))]
        if isinstance(value, list)
        else []
    )


class EntityRefIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    kind: EntityKind = "topic"


class SourceCreate(BaseModel):
    title: str = Field(min_length=3, max_length=240)
    kind: str = Field(
        default="note", pattern="^(note|research|interview|decision|transcript|document)$"
    )
    sensitivity: str = Field(default="private", pattern="^(private|internal|public)$")
    content: str = Field(min_length=20, max_length=100_000)


class DerivedProposalCreate(BaseModel):
    statement: str = Field(min_length=3, max_length=5_000)
    rationale: str = Field(min_length=3, max_length=10_000)
    premise_ids: list[str] = Field(min_length=2, max_length=8)
    type: str | None = None


class ConnectorIngestRequest(BaseModel):
    """Fetch one provider document and ingest it as a source + proposals.

    Give exactly one credential: `access_token`, used for this read only and
    never stored, logged or echoed back; or `connection_id`, one of the caller's
    saved connections, whose token stays in the vault.
    """

    document_id: str = Field(min_length=1, max_length=500)
    access_token: str | None = Field(default=None, min_length=1, max_length=4000)
    connection_id: str | None = Field(default=None, min_length=1, max_length=32)
    sensitivity: str = Field(default="private", pattern="^(private|internal|public)$")
    kind: str = Field(default="research", pattern="^(note|research|interview|decision|transcript)$")

    @model_validator(mode="after")
    def _one_credential(self) -> "ConnectorIngestRequest":
        if bool(self.access_token) == bool(self.connection_id):
            raise ValueError("Give either access_token or connection_id")
        return self


class CaptureRequest(BaseModel):
    text: str = Field(min_length=1, max_length=100_000)
    title: str = Field(default="", max_length=240)
    url: str = Field(default="", max_length=2_000, pattern=r"^(https?://\S+)?$")
    kind: str = Field(default="note", pattern="^(note|research|interview|decision|transcript)$")
    sensitivity: str = Field(default="private", pattern="^(private|internal|public)$")
    via: str = Field(default="api", pattern="^(share|clipper|voice|console|api)$")


class LocalClaimRequest(BaseModel):
    code: str = Field(min_length=1, max_length=128)


class AgentNoteRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    author: str
    topic: str
    content: str
    sensitivity: str
    created_at: datetime
    expires_at: datetime
    promoted_source_id: str | None = None
    promoted_at: datetime | None = None


class PromoteNoteRequest(BaseModel):
    title: str = Field(default="", max_length=240)


class SourceHitRead(BaseModel):
    source_id: str
    source_title: str
    source_kind: str
    version: int
    excerpt: str
    speaker: str | None = None
    status: str
    knowledge_id: str | None = None
    score: float


class UnansweredRead(BaseModel):
    id: str
    question: str
    times_asked: int
    via: str
    near_ids: list[str]
    status: str
    first_asked_at: datetime
    last_asked_at: datetime
    resolved_at: datetime | None = None


class TodayItemRead(BaseModel):
    key: str
    count: int
    label: str
    view: str
    detail: str = ""


class TodayRead(BaseModel):
    generated_at: str
    items: list[TodayItemRead]
    top_unanswered: list[dict]


class SourceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    title: str
    kind: str
    sensitivity: str
    content: str
    created_at: datetime
    proposal_count: int = 0
    current_version: int = 1
    content_hash: str = ""


class SourceVersionCreate(BaseModel):
    content: str = Field(min_length=20, max_length=100_000)
    change_note: str = Field(min_length=3, max_length=1_000)


class SourceVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    source_id: str
    version: int
    content_hash: str
    content: str
    parser_version: str
    change_note: str
    created_at: datetime
    span_count: int = 0
    proposal_count: int = 0


class ProposalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    source_id: str
    source_title: str = ""
    type: str
    statement: str
    rationale: str
    source_excerpt: str
    status: str
    critic_notes: str = ""
    summary: str = ""
    tags: str = "[]"
    conflict_with_id: str | None = None
    conflict_note: str | None = None
    relation: str = "new"
    inferred: bool = False
    derived_from: list[str] = Field(default_factory=list)
    premises: list[dict[str, str]] = Field(default_factory=list)
    target_knowledge_id: str | None = None
    # Wording of the target, only when the caller may read it.
    target_statement: str = ""
    confidence: float | None = None
    # Suggested entities; the reviewer confirms or edits them at approval.
    entities: list[EntityChip] = Field(default_factory=list)
    # Likely to change; approval suggests a review-by date.
    time_sensitive: bool = False
    suggested_expires_at: datetime | None = None
    expiry_phrase: str = ""
    created_at: datetime

    @field_validator("relation", mode="before")
    @classmethod
    def _relation_text(cls, value):
        return value or "new"

    @field_validator("entities", mode="before")
    @classmethod
    def _entities_list(cls, value):
        return _entity_chips(value)

    @field_validator("derived_from", mode="before")
    @classmethod
    def _derived_from_list(cls, value):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return []
        return value if isinstance(value, list) else []


class DreamRunRead(BaseModel):
    id: str
    status: Literal["pending", "running", "done", "failed"]
    requested_at: datetime
    not_before: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    stats: dict[str, int | str] = Field(default_factory=dict)
    error: str = ""


class ApprovalRequest(BaseModel):
    statement: str | None = Field(default=None, min_length=3, max_length=5_000)
    rationale: str | None = Field(default=None, max_length=10_000)
    valid_from: datetime | None = None
    supersedes_knowledge_id: str | None = None
    # None keeps the proposal's tags; a list (even empty) replaces them.
    tags: list[str] | None = Field(default=None, max_length=12)
    # An `update` or `contradiction` proposal revises its target by default.
    # True adds it as a separate approved item instead.
    as_new: bool = False
    # None keeps the proposal's suggested entities; a list (even empty)
    # replaces them. Approval links the item to these.
    entities: list[EntityRefIn] | None = Field(default=None, max_length=12)
    # Time frame. Omitted keys keep the defaults (a time-sensitive claim gets
    # a review-by date); an explicit null leaves that date unset.
    as_of: datetime | None = None
    review_by: datetime | None = None
    expires_at: datetime | None = None

    def timeframe(self) -> dict[str, datetime | None]:
        return {
            key: getattr(self, key)
            for key in ("as_of", "review_by", "expires_at")
            if key in self.model_fields_set
        }


class BatchApprovalRequest(BaseModel):
    proposal_ids: list[str] = Field(min_length=1, max_length=100)


class BatchRejectRequest(BaseModel):
    proposal_ids: list[str] = Field(min_length=1, max_length=100)
    reason: str = Field(default="Declined in bulk review", min_length=3, max_length=1_000)


class BatchApprovalResponse(BaseModel):
    approved_count: int
    knowledge_ids: list[str]
    failed_ids: list[str] = Field(default_factory=list)


class BatchRejectResponse(BaseModel):
    declined_count: int
    declined_ids: list[str]


class RejectRequest(BaseModel):
    reason: str = Field(default="Not ready for canonical use", min_length=3, max_length=1_000)


class BatchReviewRequest(BaseModel):
    """Approve or reject several proposals in one call, each as proposed.

    Approval keeps the proposed wording exactly; to change wording, approve the
    one item on its own. Every id is checked against the caller's scope.
    """

    proposal_ids: list[str] = Field(min_length=1, max_length=200)
    action: Literal["approve", "reject"]
    reason: str = Field(default="Not ready for canonical use", min_length=3, max_length=1_000)


class BatchReviewSkip(BaseModel):
    proposal_id: str
    reason: str


class BatchReviewResult(BaseModel):
    approved: list[str] = Field(default_factory=list)
    rejected: list[str] = Field(default_factory=list)
    skipped: list[BatchReviewSkip] = Field(default_factory=list)


class DismissSourceResult(BaseModel):
    source_id: str
    rejected: int


class KnowledgeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    proposal_id: str
    source_id: str
    source_title: str = ""
    type: str
    statement: str
    rationale: str
    source_excerpt: str
    revision_id: str | None = None
    source_version_id: str | None = None
    source_span_id: str | None = None
    span_start: int | None = None
    span_end: int | None = None
    status: str
    inferred: bool = False
    version: int
    approved_at: datetime
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    superseded_by: str | None = None
    summary: str = ""
    tags: list[str] = Field(default_factory=list)
    revision_count: int = 1
    stale: bool = False
    conflict_ids: list[str] = Field(default_factory=list)
    entities: list[EntityChip] = Field(default_factory=list)
    as_of: datetime | None = None
    review_by: datetime | None = None
    expires_at: datetime | None = None
    last_reviewed_at: datetime | None = None
    due_for_review: bool = False
    expired: bool = False

    @field_validator("summary", mode="before")
    @classmethod
    def _summary_text(cls, value):
        return value or ""

    @field_validator("tags", mode="before")
    @classmethod
    def _tags_list(cls, value):
        # Stored as a JSON string list on the row; older rows may hold NULL.
        if value is None or value == "":
            return []
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except ValueError:
                return []
            return [str(tag) for tag in parsed] if isinstance(parsed, list) else []
        return value


class CheckupItemRead(BaseModel):
    knowledge: KnowledgeRead
    # "cut_off", "formatting" or "short"; empty when the wording looks sound.
    problems: list[str] = Field(default_factory=list)
    # The full sentence from the source, for the reviewer to edit.
    suggestion: str | None = None


class CheckupRead(BaseModel):
    remaining: int
    kept: int
    retired: int
    items: list[CheckupItemRead] = Field(default_factory=list)


class CleanupItemRead(BaseModel):
    knowledge_id: str
    source_id: str
    statement: str
    reasons: list[str]
    recommended_action: Literal["retire", "supersede"]
    suggestion: str | None


class CleanupReportRead(BaseModel):
    scanned: int
    flagged: int
    by_reason: dict[str, int]
    items: list[CleanupItemRead]


class RetireRequest(BaseModel):
    reason: str = Field(default="", max_length=1_000)


class EntityRead(BaseModel):
    id: str
    name: str
    kind: str
    aliases: list[str] = Field(default_factory=list)
    # Approved items the caller may read that are linked to this entity.
    item_count: int = 0


class EntityDetail(EntityRead):
    items: list[KnowledgeRead] = Field(default_factory=list)
    related: list[EntityRead] = Field(default_factory=list)


class EntityCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    kind: EntityKind = "topic"
    aliases: list[str] = Field(default_factory=list, max_length=20)
    # Link approved items whose wording already names this entity.
    link_existing: bool = True


class EntityUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    kind: EntityKind | None = None
    aliases: list[str] | None = Field(default=None, max_length=20)


class EntityMerge(BaseModel):
    into_id: str = Field(min_length=3, max_length=32)


class KnowledgeRevisionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    knowledge_id: str
    revision: int
    statement: str
    rationale: str
    source_id: str
    source_version_id: str
    source_span_id: str | None
    source_excerpt: str
    change_note: str
    approved_at: datetime


class AgentActivityRead(BaseModel):
    actor: str | None
    context: str
    query: str | None
    knowledge_id: str
    statement: str
    created_at: datetime


class SupersedeRequest(BaseModel):
    statement: str = Field(min_length=3, max_length=5_000)
    rationale: str = Field(default="", max_length=10_000)
    change_note: str = Field(min_length=3, max_length=1_000)


class IntegrityIssue(BaseModel):
    kind: str
    knowledge_id: str
    related_id: str | None = None
    detail: str


class IntegrityRead(BaseModel):
    stale_count: int
    conflict_count: int
    issues: list[IntegrityIssue]


class DeletionPreview(BaseModel):
    source_id: str
    versions: int
    spans: int
    proposals: int
    canonical_items: int
    audit_events: int
    blocked: bool
    reason: str


class DeletionResult(BaseModel):
    source_id: str
    deleted: bool
    versions_deleted: int
    spans_deleted: int
    proposals_deleted: int
    detail: str


class ExportRequest(BaseModel):
    # Length is checked in the endpoint so a rejected value is never echoed.
    passphrase: str | None = None


class RestoreRequest(BaseModel):
    backup: dict | str = Field(default_factory=dict)
    passphrase: str | None = None
    confirm_empty_workspace: bool = False


class RestorePreview(BaseModel):
    schema_version: int
    valid: bool
    empty_workspace: bool
    counts: dict[str, int]
    blockers: list[str]


class TransferRequest(RestoreRequest):
    # The admin types the source workspace id back, so a transfer cannot be
    # triggered by replaying a restore request.
    confirm_source_workspace: str | None = None


class TransferPreview(RestorePreview):
    source_workspace_id: str | None = None
    dropped: list[str] = Field(default_factory=list)
    remapped_ids: int = 0


class ChatRequest(BaseModel):
    question: str = Field(min_length=3, max_length=2_000)


class Citation(BaseModel):
    knowledge_id: str
    source_id: str
    source_title: str
    excerpt: str
    # Time frame of the cited item, so a reader can tell a dated fact.
    as_of: datetime | None = None
    due_for_review: bool = False
    expired: bool = False


class AnswerSentence(BaseModel):
    text: str
    # The approved items this sentence relies on; always among `citations`.
    knowledge_ids: list[str]


class ChatResponse(BaseModel):
    answer: str
    citations: list[Citation]
    grounded: bool
    # Approved items that share words with the question but do not answer it.
    # Only set when `grounded` is false; never counted as citations or usage.
    near_matches: list[Citation] = Field(default_factory=list)
    # True when a model wrote the answer from the cited items. Each sentence
    # then names its items, and sentences that could not be traced to them
    # were dropped (counted here). False means the answer quotes the items.
    written: bool = False
    sentences: list[AnswerSentence] = Field(default_factory=list)
    dropped_sentences: int = 0


class EngineRead(BaseModel):
    """Which extraction engine answered, and why not a better one.

    Surfaced because a silent fallback to local extraction is how a deployment
    ends up believing it is running on a model when it is not.
    """

    name: str
    available: bool
    detail: str
    container_tag: str = ""
    # Reachable but not working. An engine with no model provider configured
    # accepts content and extracts nothing, which is indistinguishable from
    # success at the HTTP layer and so has to be reported separately.
    degraded: bool = False


class ProposalStatusCounts(BaseModel):
    proposed: int
    approved: int
    rejected: int


class WorkspaceCounts(BaseModel):
    sources: int
    proposals: int
    canonical: int
    pending_reviews: int
    active_canonical: int
    proposals_by_status: ProposalStatusCounts


class OverviewRead(WorkspaceCounts):
    recent_activity: list[dict]
    engine: EngineRead
    legacy_read_access_count: int | None = None


class WorkspaceCreate(BaseModel):
    slug: str = Field(min_length=2, max_length=64, pattern="^[a-z0-9][a-z0-9-]*$")
    name: str = Field(min_length=2, max_length=120)


class WorkspaceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    slug: str
    name: str
    created_at: datetime


class WorkspaceCreated(WorkspaceRead):
    """A new workspace. `owner_token` is set only when an API key created it:
    a fresh hashed owner key for the new workspace, returned exactly once."""

    owner_token: str | None = None


class TokenCreate(BaseModel):
    """Create a hashed, optionally scoped access token for a workspace."""

    role: str = Field(default="member", pattern="^(owner|admin|member)$")
    name: str = Field(default="", max_length=120)
    max_sensitivity: str | None = Field(default=None, pattern="^(public|internal|private)$")
    # Preferred: explicit operation scopes. Empty/omitted = unrestricted.
    scopes: list[str] | None = Field(default=None, max_length=32)
    # Legacy single string — folded into `scopes` when provided alone.
    scope: str | None = Field(default=None, max_length=80)
    expires_in_hours: int | None = Field(default=None, ge=1, le=8760)  # max 1 year


class TokenRead(BaseModel):
    """The creation response — the ONLY place a raw token string is returned.

    A listing must never carry live credentials: one captured response or XSS
    would hand over every token in the workspace, including the owner's.
    """

    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    principal: str
    role: str
    name: str = ""
    max_sensitivity: str | None = None
    scope: str | None = None
    scopes: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None
    created_at: datetime


class TokenListRead(BaseModel):
    """A listed token: a recognisable preview, never the credential itself."""

    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    principal_preview: str
    role: str
    name: str = ""
    max_sensitivity: str | None = None
    scope: str | None = None
    scopes: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    legacy_read_access: bool = False
    kind: str = "api_key"  # api_key | legacy_grant
    trusted: bool = False


class TokenTrustUpdate(BaseModel):
    trusted: bool


class LegacyReadAccessUpdate(BaseModel):
    legacy_read_access: Literal[False]


class McpConnectionRead(BaseModel):
    """One MCP client that has reached this Brain (telemetry, no secrets)."""

    model_config = ConfigDict(from_attributes=True)
    id: str
    client_id: str
    client_name: str
    source_kind: str  # oauth | api_key
    principal_preview: str
    role: str
    user_agent: str
    access_count: int
    first_seen: datetime
    last_seen: datetime
    status: str  # active | idle | expired


class EventCreate(BaseModel):
    """One inbound message, as a channel or an agent would report it.

    `model_output` is optional and private: it is the harness's own reading of
    the event, carried so triage can be tested against a model reply without
    that reply ever becoming the decision itself.
    """

    channel: str = Field(default="#general", min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=8_000)
    author: str = Field(default="", max_length=120)
    addressed: bool = False
    is_bot: bool = False
    external_id: str = Field(default="", max_length=120)
    model_output: str | None = Field(default=None, max_length=4_000)
    evidence_strength: float = Field(default=0.0, ge=0.0, le=1.0)


class EventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    channel: str
    kind: str
    author: str
    text: str
    external_id: str
    created_at: datetime


class TriageRead(BaseModel):
    """The decision, plus the rule that produced it.

    `reason` is assembled from parsed fields only. `private_raw` stays on the
    service object and is deliberately not part of this response.
    """

    action: str
    confidence: float
    reason: str
    source: str
    kind: str
    react: str = ""
    version: str = TRIAGE_VERSION


class TurnStepRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    ordinal: int
    tool: str
    kind: str
    summary: str
    created_at: datetime

    @field_validator("summary")
    @classmethod
    def hide_legacy_principal(cls, summary: str, info: ValidationInfo) -> str:
        # Older resume steps interpolated the caller's principal, including
        # legacy workspace tokens. Never expose that text in the transcript.
        if info.data.get("kind") != "resume":
            return summary
        if summary.startswith("Approved by "):
            return "Approved."
        if summary.startswith("Rejected by "):
            return "Rejected."
        return summary


class TurnRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    event_id: str | None = None
    channel: str
    action: str
    status: str
    confidence: float
    reason: str
    instructions: str = ""
    step_budget: int
    steps_used: int
    stop_reason: str = ""
    superseded_by: str = ""
    created_at: datetime
    updated_at: datetime


class TurnDetail(TurnRead):
    """A turn with its transcript, its plan, and its allowed tools.

    The tool set is returned rather than implied so a client can render the
    budget honestly and never offer an action the server would refuse.
    """

    steps: list[TurnStepRead] = Field(default_factory=list)
    plan: list[str] = Field(default_factory=list)
    active_tools: list[str] = Field(default_factory=list)


class EventIntake(BaseModel):
    event: EventRead
    turn: TurnRead
    triage: TriageRead
    superseded: list[str] = Field(default_factory=list)


class StepRequest(BaseModel):
    tool: str = Field(min_length=3, max_length=60)
    summary: str = Field(min_length=3, max_length=1_000)


class StepResponse(BaseModel):
    turn: TurnRead
    step: TurnStepRead
    exhausted: bool = False


class SteerRequest(BaseModel):
    note: str = Field(min_length=3, max_length=2_000)


class SuspendRequest(BaseModel):
    proposal_id: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=3, max_length=600)


class ResumeRequest(BaseModel):
    approved: bool
    note: str = Field(default="", max_length=1_000)


class StopRequest(BaseModel):
    reason: str = Field(default="", max_length=40)


class ProactivityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    channel: str
    mode: str
    min_confidence: float
    answer_threshold: float
    allow_investigate: bool
    react: bool
    updated_at: datetime


class ProactivityUpdate(BaseModel):
    channel: str = Field(min_length=1, max_length=120)
    expected_updated_at: datetime | Literal["new"] | None = None
    mode: str = Field(default="mentions", pattern="^(off|mentions|contextual|proactive)$")
    min_confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    answer_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    allow_investigate: bool = True
    react: bool = True


class WorkspacePolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    capture_approval_mode: Literal[
        "always_review", "by_sensitivity", "trusted_keys", "auto_approve_all"
    ]
    auto_approve_enabled: bool
    auto_approve_types: str
    auto_approve_max_sensitivity: str
    require_clean_critic: bool
    require_zero_conflicts: bool
    updated_at: datetime


class WorkspacePolicyUpdate(BaseModel):
    capture_approval_mode: (
        Literal["always_review", "by_sensitivity", "trusted_keys", "auto_approve_all"] | None
    ) = None
    auto_approve_enabled: bool | None = None
    auto_approve_types: str | None = Field(default=None, max_length=200)
    auto_approve_max_sensitivity: str | None = Field(
        default=None, pattern="^(public|internal|private)$"
    )
    require_clean_critic: bool | None = None
    require_zero_conflicts: bool | None = None


class EvalQuestionCreate(BaseModel):
    question: str = Field(min_length=3, max_length=2_000)
    # Approved items a correct answer cites; any one counts.
    expected_ids: list[str] = Field(default_factory=list, max_length=20)
    # True for a question the brain should not answer.
    expect_abstain: bool = False
    note: str = Field(default="", max_length=1_000)


class EvalQuestionRead(BaseModel):
    id: str
    question: str
    expected_ids: list[str]
    expect_abstain: bool
    note: str
    created_at: datetime


class EvalRunRequest(BaseModel):
    label: str = Field(default="", max_length=120)
    # Also have the model write each answer (slower; checks the writer too).
    write_answers: bool = False


class EvalQuestionResult(BaseModel):
    id: str
    question: str
    expect_abstain: bool
    expected_ids: list[str]
    passed: bool
    grounded: bool
    cited_ids: list[str]
    retrieved_ids: list[str]
    hit_rank: int | None
    stale_ids: list[str]
    reason: str


class EvalRunRead(BaseModel):
    id: str
    label: str
    summary: dict
    created_at: datetime


class EvalReport(EvalRunRead):
    results: list[EvalQuestionResult]


class TimeframeUpdate(BaseModel):
    """Only the keys sent change; null clears a date."""

    as_of: datetime | None = None
    review_by: datetime | None = None
    expires_at: datetime | None = None

    def changes(self) -> dict[str, datetime | None]:
        return {
            key: getattr(self, key)
            for key in ("as_of", "review_by", "expires_at")
            if key in self.model_fields_set
        }


class ReviewedRequest(BaseModel):
    # Schedule the next check this many days out; null schedules none.
    next_review_days: int | None = Field(default=90, ge=1, le=3_650)
