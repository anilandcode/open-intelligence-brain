# Interface architecture and capability matrix

The UI keeps original sources, proposed claims, working memory, and approved knowledge distinct. The public landing explains capture → human review → approved knowledge → cited reuse. Token access remains the live authentication mechanism; this UI phase does not add Google authentication or change API contracts.

## Routes and data boundaries

- `#/` opens the public landing even if a token is already present.
- `#/login` opens branded token access. Existing token-fragment handling strips the credential from the address bar.
- `#/console/<view>` selects the existing API client and authenticated workspace.
- `#/demo/<view>` selects an isolated synthetic adapter. Demo reads and mutations never call the production API, including when a real token is stored in the browser.
- Brain, Sources and People support `?record=<id>` detail links. Missing records show an unavailable message instead of substituting another record. Hash navigation supports refresh and browser back/forward. The current list keeps its search, filters and position when a record opens or closes; a page reload does not persist filters.

The Caret landing uses lightweight synthetic React illustrations, Context/Evidence/History recall tabs, capture/review/reuse demonstration tabs and the shared exact-excerpt citation component. It does not mount a full console or load an iframe. Full-demo links select the isolated adapter. Local sample changes are discarded on reload. Production failures never trigger a sample-data fallback. Hosting, engine availability, and authentication are separate indicators; unknown state is displayed honestly.

## Capability matrix

“Live” means the frontend preserves an existing API workflow. It does not certify deployment availability or infrastructure reliability. The demo uses a separate synthetic adapter; some live operations are unavailable.

| Surface | Live console | Demo / preview |
|---|---|---|
| Overview | Stored counts, pending reviews, recent knowledge, engine status | Synthetic health and review queue |
| Inbox | Edit, approve, reject with exact evidence; proposals carry an extracted summary + tags | Local sample approval/rejection |
| Brain | Search, attention filters, sorting, evidence, revision history, superseding | Same page with local revisions |
| Ask | Canonical retrieval and cited answers. Each numbered reference opens its exact excerpt; Back to answer returns to that reference. | Keyword retrieval from approved sample records, no model |
| Studio | Interviews, questions, responses, completion, drafts and cited assembly | Same forms with local sample records |
| Activate | Approved-only context assembly, copy and Markdown export | Same builder using synthetic knowledge |
| Sources | Search, visibility/type filters, versions and immutable updates | Local sample version history |
| Analytics | Knowledge-health counts with named denominators | Synthetic counts; no usage/outcome attribution |
| Audit | Integrity signals and filterable domain event details | Synthetic events; possible conflicts remain signals |
| Connections | Connected LinkedIn/X accounts, alias edits, staged action approvals with recorded post URNs, developer-app credentials onboarding | Sample accounts and staged queue; publication and rejection are disabled |
| Import: Text | Existing capture endpoint | Local capture and opening-sentence sample extraction |
| Import: ChatGPT / Claude | Preview a conversation export and select chats for review | Files tab stages a selection locally only |
| Import: URL | Preview only; no web ingestion | Locally staged selection only |
| Backup & Restore | Export, restore, or transfer. Restore and transfer require a valid preview, an empty destination and confirmation. Changing the file or passphrase invalidates confirmation. | Unavailable |
| Workspaces | Explicit preview entry | Sample browsing and detail; tags are not permissions |
| Working Memory | Manage expiring agent notes and search unreviewed sources. Promoting a note sends it for review. | Sample notes and source search |
| Brain Graph | Live entry (real `/api/v1/graph`) | Knowledge graph over sources + approved knowledge: hubs, edges by type, filters, zoom/pan, inspection, accessible list |
| Connectors | **Live** (real `/api/v1/connectors/{provider}/ingest`) | Fetch one Google Drive / Notion / OneDrive document into the review queue (source + proposals, never canonical). Provider token read-only, not stored |
| API Keys | Issue and revoke workspace agent keys, set access limits and inspect activity | Scope/expiry row creation/removal; no credential issued |
| Agents & MCP | **Live** | Connected-apps registry: every MCP client that reached this workspace (OAuth or direct bearer) with principal, role, calls, last-seen and status. Read-only tools; approval stays in the console |
| Requests | Explicit preview entry | Synthetic operation/status/latency details, separate from domain Audit |
| Insights | Explicit preview entry | Labelled sample report, separate from knowledge-health Analytics |
| Home / Agent runs | Filter live activity, see worker check-ins, open transcripts, stop active runs and verify research results. Pending external actions link to Connections. | Local sample runs and decisions |
| Ask / Assign a goal | Queue a shared research question with an optional due date. Owners and admins verify matching evidence. | Immediate lookup in sample records |
| Proactivity | View channel policies. Owners and admins can save response modes, thresholds, investigations and reactions. | Local policy controls |
| Settings | Local appearance preference works | General, Team, Usage, Advanced, Account administration previews |

## Frontend modules

`App.tsx` owns the shell, navigation, access gate, loading/retry behavior and global search. `LivePages.tsx` retains working page handlers. `client.ts` provides the selected client; `demo.ts` holds synthetic state with no network or token dependency. `PreviewPages.tsx` contains previews as well as the Import and Settings workflows. `GraphMap.tsx` renders the interactive graph. `routes.ts` centralizes hash routing. The console uses `design-system/index.css`; the separate public page uses `LandingPage.tsx` and `landing.css`. Public anchors and their exact mappings are listed in [design-structure.md](design-structure.md).

The existing `api.ts` remains the live contract. Only approval creates new canonical knowledge. Source updates retain previous versions; canonical updates retain revisions. Citations keep the exact stored excerpt. Demo source-version proposals retain the corresponding version ID on approval.

## UI states and accessibility

Working screens provide populated, empty, loading and failed-request states. Refused authentication returns to token access. Future capabilities require an explicit preview entry. Failed form submissions keep the input and allow retry; submit actions disable while in flight. Global search and record links open the relevant detail.

`ListToolbar` keeps search visible and moves filters into a sheet at 880px and below. Record rows stack their metadata. `Detail` opens a native side drawer on desktop and a bottom sheet on phones. Escape dismisses the top dialog. `useModalDialog` restores the opener or focuses the main region when no opener survives.

`PanelTabs` provides manual activation for Studio, Import and Backup: arrows, Home and End move focus; Enter or Space selects. Hidden forms stay mounted so switching tabs preserves drafts. Global search keeps the active result visible. Reduced motion suppresses transitions, including shared selection and drawer movement. Graph panning and wheel zoom never ease. See [UI validation](ui-validation.md) for coverage and limits.

## Historical console layout — 1 October 2026

The console now uses the live Supermemory layout as its spatial reference:240px sidebar,48px workspace header,33px navigation rows, sidebar search,24px desktop gutters, wide data pages and centered setup forms. Settings uses secondary sidebar navigation. Appearance remains real; future administration stays Preview. All existing capability boundaries in the matrix above are retained. See [layout evidence](ui/supermemory-console-layout.md).

## Historical appearance baseline — 1 October 2026

The current console has 10px panels, 6px controls, 7px navigation and 4px badges. Outer shell/sidebar/header remain square and full-screen, with no wallpaper or inset frame. The website's public console illustrations share these tokens; its scenic workflow graphics remain decorative. Landing typography and text-only wordmark follow [design.md](design.md). These appearance changes do not alter the capability matrix.
