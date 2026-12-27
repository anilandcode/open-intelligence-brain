# Use a laptop agent as a model provider

A hosted Open Brain can route completions to Codex or Claude Code on a
trusted laptop. The laptop makes outbound HTTPS requests to your Brain; it
doesn't listen on a public port. Install the official agent and sign in on
the laptop first. The bridge does not collect or transfer that login.

1. As an owner or admin with access to private workspace data, call
   `POST /api/v1/laptop-bridge/tokens` with `{"name":"My laptop"}`. Save the
   returned `token` securely; the API only displays it once.
2. Call `POST /api/v1/model-providers` in the same workspace, for example with
   `{"name":"Laptop Codex","kind":"laptop_bridge","base_url":"bridge://codex_cli","model":"default"}`.
   For Claude Code, use `bridge://claude_code`. No model API key is needed.
3. On the laptop, install this version of Open Brain's Python package
   (`pip install ./api` from the repo). Set `BRAIN_LAPTOP_BRIDGE_TOKEN` to the
   token from step 1 in the process environment and run:

   ```sh
   python -m brain.laptop_bridge_client --server-url https://brain.example.com --agent codex_cli
   ```

   Use `--agent claude_code` for Claude Code, or pass both options to advertise
   both agents. Use a different bridge token for each laptop.

`GET /api/v1/laptop-bridge/tokens` shows registration and last-seen status.
If there is no recent matching laptop, or a job fails or times out, the
router tries the next provider. Revoke a laptop with
`POST /api/v1/laptop-bridge/tokens/{token_id}/revoke`.

The laptop and its model vendor can see prompts routed to them, including
private workspace data. Only grant a bridge token to a laptop you trust with
that data. The adapter disables agent tools, uses an empty temporary working
folder, and passes only allowlisted environment variables. The bridge returns
unreviewed model text, not approved knowledge or external write authority.

Use PostgreSQL for hosted deployments: the bridge queue is database-backed,
and the laptop must be able to claim and return jobs while the originating
request is in progress. SQLite cannot do this while an originating workflow
holds a write transaction.
