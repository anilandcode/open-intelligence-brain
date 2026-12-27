# Open Intelligence Brain Python SDK & CLI

The official Python SDK and developer CLI for [Open Intelligence Brain](https://github.com/anilandcode/open-intelligence-brain).

## Installation

The SDK is not published to PyPI (the PyPI package named `openbrain` is unrelated). Install it from a repository checkout, run from the repository root:

```bash
python -m pip install -e ./sdks/python
```

---

## 1. Developer CLI (`openbrain`)

When installed, the `openbrain` command-line interface provides instant terminal access to search, ask, ingest, and govern agent memories:

```bash
# Check connectivity, latency, and workspace auto-approval policy
openbrain status

# Search canonical facts with bi-temporal time-travel
openbrain search "PostgreSQL"
openbrain search "database standard" --as-of 2025-01-01

# Ask grounded questions with citations
openbrain ask "What is our database standard?"

# Ingest raw text or documents into the review queue
openbrain ingest "Architecture Note: All agent updates require bi-temporal timestamps." --title "Memory Policy"
openbrain ingest path/to/spec.md --kind decision

# Interactive terminal governance (human-in-the-loop review)
openbrain review
openbrain review --approve prop_12345
openbrain review --reject prop_12345 --reason "Obsolete specification"

# Inspect or update auto-approval policy
openbrain policy get
openbrain policy set --auto-approve true --types note,fact,evidence

# Export or restore passphrase-encrypted Fernet backups
openbrain export -o backup.oib -p secretpassphrase

# Inspect knowledge graph nodes and evolutionary lineage
openbrain graph --include-superseded
```

### Environment Configuration

The CLI automatically reads standard environment variables:

- `OPENBRAIN_URL`: Server endpoint (default: `http://localhost:8000`)
- `OPENBRAIN_TOKEN`: API access token (default: `local-dev-token`)
- `BRAIN_SESSION`: human console session; when set, the CLI uses it instead of any API token
- `OPENBRAIN_WORKSPACE`: Workspace slug or ID (default: `default`)

Person-only connector administration requires a human session, not an API token.
After signing in to the console, the browser stores the session returned by
`POST /api/v1/auth/login` in tab `sessionStorage` under `brain.session`. In
Chrome/Chromium DevTools Console, copy it with
`copy(sessionStorage.getItem("brain.session"))`, then paste it into a hidden
shell prompt:

```bash
read -rs BRAIN_SESSION
export BRAIN_SESSION
```

The session remains in that shell's environment; avoid putting it in scripts,
command history, or logs. The CLI prefers `BRAIN_SESSION` over
`OPENBRAIN_TOKEN` and `--token`.

---

## 2. Python SDK

```python
from openbrain import BrainClient

with BrainClient(base_url="http://localhost:8000", api_key="your-token") as brain:
    # 1. Ingest content with exact source span tracking
    source = brain.add(
        "All customer data must be encrypted with AES-256 at rest.",
        title="Security Policy",
        kind="decision",
    )

    # 2. Search with bi-temporal filters
    memories = brain.search("encryption policy", as_of="2025-06-01")
    for mem in memories:
        print(mem["statement"], mem["valid_from"], mem["superseded_by"])

    # 3. Grounded Q&A with citation provenance
    result = brain.ask("How is customer data encrypted?")
    print(f"Grounded: {result['grounded']}")
    print(f"Answer: {result['answer']}")
    for cit in result["citations"]:
        print(f"  • {cit['statement']}")

    # 4. Review proposals
    pending = brain.proposals(status="proposed")
    for p in pending:
        if not p.get("conflict_with_id"):
            brain.approve(p["id"])
```

`BrainClient(session="...")` sends `X-Brain-Session` for person-only routes.
The existing `Brain` name remains an alias; provide either `api_key` or
`session`, never both.

## Model providers

Add any number of model endpoints. `--kind` is the wire format: `openai_chat`
(the default), `openai_responses` or `anthropic_messages`. Enabled ones are tried in order;
a rate-limited or rejected key hands over to the provider's next key, and any
other failure to the next provider. Keys are read from stdin, sealed in the
server vault and never returned. Owner or admin only.

```bash
printf '%s' "$KEY_A" | openbrain models add primary --base-url https://api.openai.com/v1 --model gpt-4o-mini --key-stdin
printf '%s' "$CLAUDE_KEY" | openbrain models add claude --kind anthropic_messages --base-url https://api.anthropic.com/v1 --model <claude-model> --key-stdin
printf '%s' "$OPENAI_KEY" | openbrain models add openai --kind openai_responses --base-url https://api.openai.com/v1 --model <openai-model> --key-stdin
printf '%s' "$GEMINI_KEY" | openbrain models add gemini --base-url https://generativelanguage.googleapis.com/v1beta/openai --model <gemini-model> --key-stdin
openbrain models add local --base-url http://127.0.0.1:11434/v1 --model llama3.2
openbrain models agents
openbrain models add antigravity --kind antigravity_cli --model default
openbrain models add codex --kind codex_cli --model default
openbrain models add claude-code --kind claude_code --model default
printf '%s' "$KEY_B" | openbrain models key-add <provider-id> --key-stdin --label backup
openbrain models test <provider-id>
openbrain models order <provider-id> <provider-id>
openbrain models list
```

## Connected tools

The SDK and CLI use the existing plugin, connection, tool, and approval APIs.
Provider tokens are stored in the server-side vault; they are never printed by
the CLI. Read results are labelled as untrusted provider content, and writes
remain staged until the connection owner approves them.

```bash
# 1. Enable Gmail tools for Google.
openbrain plugins enable google --service gmail

# 2. Open the printed URL in a browser on the same machine and keep the CLI running.
openbrain connect google --alias work --oauth

# 3. After creating a Gmail sync job in the console or SDK, enable its push watch.
openbrain sync list
openbrain sync push on <sync-job-id>

# 4. Discover Gmail search tools and their usable connections.
openbrain tools find gmail --plugin google
openbrain connections google

# 5. Run a read tool; provider content is printed under an untrusted-data header.
openbrain tools run GOOGLE_GMAIL_SEARCH --connection <connection-id> \
  --args '{"query":"from:alice@example.com"}'

# 6. Grant a machine key access to this specific tool and connection.
openbrain grants add --key <credential-id> --connection <connection-id> \
  GOOGLE_GMAIL_SEARCH
```

The SDK can list and start a curated hosted MCP connection:

```python
catalog = brain.mcp_catalog()
connection = brain.connect_mcp_catalog("notion", alias="work")
print(connection["authorization_url"])
```

Writes appear as staged actions. `openbrain actions approve <id>` displays the
request summary and digest, then asks for confirmation; use `--yes` only when
the approval is intentionally non-interactive. `--json` emits the raw API
response, including a webhook secret exactly once when a webhook is created.

Workspace OAuth apps can be managed by an owner or admin. The client secret is
read from stdin, never accepted as a command-line argument, and is never
returned by the server:

```bash
openbrain plugins oauth-app get google
openbrain plugins oauth-app set google --client-id "$GOOGLE_CLIENT_ID" \
  --secret-stdin < /secure/path/google-client-secret
```

The same routes are available from `Brain`: `plugins()`, `set_plugin()`,
`connections()`, `find_tools()`, `tool_schema()`, `run_tool()`,
`staged_actions()`, `approve_action()`, and the sync, grant, webhook, MCP,
policy, and vault helpers. The app-catalog helpers are `mcp_catalog()`,
`connect_mcp_catalog()`, `plugin_oauth_app()`, `set_plugin_oauth_app()`,
`delete_plugin_oauth_app()`, and `enable_mcp_server_tools()`.
