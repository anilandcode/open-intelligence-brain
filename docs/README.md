# Open Brain technical documentation

Open Intelligence Brain is a governed memory and action layer for people and agents. It captures raw evidence, extracts reviewable proposals, and exposes approved, cited knowledge for retrieval. Connectors and agents feed or use this workflow; neither provider output nor model output is trusted as approval or authorization.

```mermaid
flowchart LR
    Person[Person] --> Web[Web console]
    Agent[AI agent] --> MCP[MCP transports]
    Web --> API[FastAPI REST API]
    MCP --> Access[Shared workspace and access rules]
    API --> Access
    Provider[External providers] -->|Push notifications and signed webhooks| API
    API --> Queue[Persisted events and jobs]
    Queue --> Worker[Worker]
    Worker -->|Polls on due sync jobs| Provider
    Access --> Raw["1. Raw sources · versions and spans"]
    Worker --> Raw
    Raw --> Extract[Local or optional extraction engine]
    Extract --> Proposal["2. Proposals · candidates and evidence"]
    Proposal --> Review[Governed approval path]
    Review --> Canonical["3. Canonical knowledge · revisions and citations"]
    Canonical --> Recall[Scoped retrieval and grounded answers]
    Access --> Recall
    Recall --> Web
    Recall --> MCP
```

## Where to start

| Role | Reading path |
| --- | --- |
| Developer | [Repository quickstart](../README.md#quickstart) → [Architecture](architecture.md) → [REST API](api-reference.md) → [SDKs and CLI](sdks-and-cli.md). |
| Operator | [Configuration](configuration.md) → [Security baseline](security.md) → [Operations](operations.md) → [Oracle VM](../deploy/oracle-vm/README.md) or [Cloud Run](deploy-cloud-run.md). |
| AI agent integrator | [Agent integrations](agent-integrations.md) → [Client capability matrix](client-capability-matrix.md) → [API and transport reference](api-reference.md). |
| Contributor | [Working agreement](../AGENTS.md) → [Data model](data-model.md) → [Console architecture](interface.md) or [Harness](harness.md) → [Testing](../README.md#testing--verification). |

## Documentation by topic

### Core references

| Document | Contents |
| --- | --- |
| [`README.md`](README.md) | Technical documentation index |
| [`architecture.md`](architecture.md) | System architecture and invariants |
| [`api-reference.md`](api-reference.md) | REST operations, callbacks and transports |
| [`data-model.md`](data-model.md) | Database tables, provenance and schema upgrades |
| [`configuration.md`](configuration.md) | Runtime settings, web and engine environment |
| [`sdks-and-cli.md`](sdks-and-cli.md) | Client methods, commands and capability matrix |
| [`interface.md`](interface.md) | Console routes, data boundaries and architecture |

### Security and operations

| Document | Contents |
| --- | --- |
| [`security.md`](security.md) | Security baseline and deployment checklist |
| [`threat-model.md`](threat-model.md) | Assets, actors and integration trust boundaries |
| [`security-hardening-ops.md`](security-hardening-ops.md) | Vault rotation and PostgreSQL RLS |
| [`operations.md`](operations.md) | Personal install, backups, restores and transfer |
| [`export-format.md`](export-format.md) | Export schema and encrypted backup format |
| [`deploy-cloud-run.md`](deploy-cloud-run.md) | Google Cloud Run deployment |
| [`../deploy/oracle-vm/README.md`](../deploy/oracle-vm/README.md) | Oracle VM deployment, backup and rollback |
| [`free-hosting-plan.md`](free-hosting-plan.md) | Hosting options and trade-offs |

### Integrations and workflows

| Document | Contents |
| --- | --- |
| [`agent-integrations.md`](agent-integrations.md) | MCP tools, transports and client setup |
| [`client-capability-matrix.md`](client-capability-matrix.md) | MCP and API client interoperability |
| [`external-workers.md`](external-workers.md) | Claim, run and report orchestrator steps from outside workers |
| [`google-push-setup.md`](google-push-setup.md) | Drive notifications and Gmail Pub/Sub push |
| [`import-chats.md`](import-chats.md) | Import ChatGPT and Claude conversations |
| [`harness.md`](harness.md) | Event intake, triage and turns |

### Evaluation and evidence

| Document | Contents |
| --- | --- |
| [`eval/baseline.md`](eval/baseline.md) | Answer evaluation baseline |
| [`eval/baseline.json`](eval/baseline.json) | Machine-readable baseline |
| [`eval/studio.md`](eval/studio.md) | Studio answer evaluation |
| [`eval/memorybench.md`](eval/memorybench.md) | Public memory benchmark workflow |
| [`eval/client-matrix/probe.md`](eval/client-matrix/probe.md) | Client probe results |
| [`eval/client-matrix/claude-code.txt`](eval/client-matrix/claude-code.txt) | Claude Code evidence |
| [`eval/client-matrix/codex.txt`](eval/client-matrix/codex.txt) | Codex evidence |
| [`eval/client-matrix/codex-oauth.txt`](eval/client-matrix/codex-oauth.txt) | Codex OAuth evidence |
| [`eval/client-matrix/gemini-cli.txt`](eval/client-matrix/gemini-cli.txt) | Gemini CLI evidence |
| [`eval/client-matrix/grok-build.txt`](eval/client-matrix/grok-build.txt) | Grok Build evidence |
| [`eval/client-matrix/hermes.txt`](eval/client-matrix/hermes.txt) | Hermes evidence |
| [`eval/client-matrix/production-discovery.txt`](eval/client-matrix/production-discovery.txt) | Production discovery evidence |
| [`eval/client-matrix/stdio.txt`](eval/client-matrix/stdio.txt) | Stdio evidence |

### Design and project history

| Document | Contents |
| --- | --- |
| [`design-system.md`](design-system.md) | Console CSS layering, tokens and accessibility |
| [`design-structure.md`](design-structure.md) | Homepage and console layout structure |
| [`design.md`](design.md) | Accepted visual design direction |
| [`design-handoff.md`](design-handoff.md) | Design continuation notes |
| [`ui-validation.md`](ui-validation.md) | Dated UI validation history |
| [`ui/README.md`](ui/README.md) | UI evidence index |
| [`ui/caret-html-port.md`](ui/caret-html-port.md) | Caret HTML port and asset provenance |
| [`ui/caret-performance.json`](ui/caret-performance.json) | Recorded performance measurements |
| [`ui/caret-public-checks.json`](ui/caret-public-checks.json) | Recorded public checks |
| [`ui/landing-console-review.md`](ui/landing-console-review.md) | Landing and console consistency review |
| [`ui/supermemory-console-layout.md`](ui/supermemory-console-layout.md) | Console layout comparison and validation |
| [`roadmap.md`](roadmap.md) | Dependency-ordered roadmap |
| [`supermemory-core-spec.md`](supermemory-core-spec.md) | Supermemory integration design decision |
