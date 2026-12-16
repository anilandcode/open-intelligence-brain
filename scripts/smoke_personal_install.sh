#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
shopt -s nullglob
wheels=("$repo_root"/dist/open_intelligence_brain-*.whl)
if [[ ${#wheels[@]} -ne 1 ]]; then
  printf 'Expected exactly one open_intelligence_brain wheel in dist/, found %s\n' "${#wheels[@]}" >&2
  exit 1
fi

work_parent="${RUNNER_TEMP:-${TMPDIR:-/tmp}}"
work_dir="$(mktemp -d "$work_parent/open-brain-personal-smoke.XXXXXX")"
server_pid=""

cleanup() {
  if [[ -n "$server_pid" ]]; then
    kill "$server_pid" >/dev/null 2>&1 || true
    wait "$server_pid" 2>/dev/null || true
  fi
  rm -rf -- "$work_dir"
}
trap cleanup EXIT

python3 -m venv "$work_dir/venv"
cli="$work_dir/venv/bin/open-brain"
"$work_dir/venv/bin/python" -m pip install --no-input "${wheels[0]}"
export PATH="$work_dir/venv/bin:$PATH"

data_dir="$work_dir/brain-data"
empty_dir="$work_dir/empty"
mkdir "$empty_dir"
(
  cd "$empty_dir"
  exec "$cli" serve --no-open --port 8765 --data-dir "$data_dir"
) >"$work_dir/server.log" 2>&1 &
server_pid=$!

base_url="http://127.0.0.1:8765"
ready=false
for _ in {1..60}; do
  if curl --fail --silent "$base_url/health/ready" >/dev/null 2>&1; then
    ready=true
    break
  fi
  sleep 1
done
if [[ "$ready" != true ]]; then
  printf 'Personal install server did not become ready:\n' >&2
  cat "$work_dir/server.log" >&2
  exit 1
fi
printf 'PASS /health/ready\n'

curl --fail --silent "$base_url/" >"$work_dir/index.html"
"$work_dir/venv/bin/python" - "$work_dir/index.html" <<'PY'
import sys
from pathlib import Path

assert 'id="root"' in Path(sys.argv[1]).read_text(encoding="utf-8")
PY
printf 'PASS bundled console serves the app root\n'

"$work_dir/venv/bin/python" <<'PY'
from pathlib import Path

import brain

assets = Path(brain.__file__).resolve().parent / "_console" / "assets"
bundle = "\n".join(path.read_text(encoding="utf-8") for path in assets.glob("*.js"))
assert "Paste the token you were given" in bundle
assert "#token=" in bundle
assert "/api/v1/local/claim" in bundle
assert "test-client-id.apps.googleusercontent.com" not in bundle
PY
printf 'PASS token screen and one-time local claim are bundled without a Google client ID\n'

status="$(
  curl --silent --show-error --output "$work_dir/unauthenticated.json" \
    --write-out '%{http_code}' "$base_url/api/v1/knowledge"
)"
[[ "$status" == 401 ]]
printf 'PASS unauthenticated API request returns 401\n'

owner_token="$(open-brain token --data-dir "$data_dir")"
[[ -n "$owner_token" ]]
status="$(
  curl --silent --show-error --output "$work_dir/authenticated.json" \
    --write-out '%{http_code}' -H "X-Brain-Token: $owner_token" \
    "$base_url/api/v1/knowledge"
)"
[[ "$status" == 200 ]]
status="$(
  curl --silent --show-error --output "$work_dir/default-token.json" \
    --write-out '%{http_code}' -H "X-Brain-Token: local-dev-token" \
    "$base_url/api/v1/knowledge"
)"
[[ "$status" == 401 ]]
printf 'PASS generated owner token authenticates; local-dev-token is rejected\n'

curl --fail --silent -H "X-Brain-Token: $owner_token" \
  "$base_url/api/v1/sources" >"$work_dir/sources.json"
curl --fail --silent -H "X-Brain-Token: $owner_token" \
  "$base_url/api/v1/knowledge" >"$work_dir/knowledge.json"
"$work_dir/venv/bin/python" - "$work_dir/sources.json" "$work_dir/knowledge.json" <<'PY'
import json
import sys
from pathlib import Path

assert json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) == []
assert json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")) == []
PY
printf 'PASS demo data is not seeded\n'

"$work_dir/venv/bin/python" - "$data_dir" <<'PY'
import stat
import sys
from pathlib import Path

data_dir = Path(sys.argv[1])
assert stat.S_IMODE(data_dir.stat().st_mode) == 0o700
assert stat.S_IMODE((data_dir / "owner_token").stat().st_mode) == 0o600
PY
printf 'PASS data directory and owner token permissions are 0700/0600\n'

open-brain mcp-config --data-dir "$data_dir" >"$work_dir/mcp-config.json"
"$work_dir/venv/bin/python" - "$work_dir/mcp-config.json" "$data_dir" <<'PY'
import json
import sys
from pathlib import Path

text = Path(sys.argv[1]).read_text(encoding="utf-8")
config = json.loads(text)
server = config["mcpServers"]["open-brain"]
assert Path(server["command"]).is_absolute()
assert server["args"] == ["mcp", "--data-dir", str(Path(sys.argv[2]).resolve())]
assert "owner_token" not in text
assert "BRAIN_OWNER_TOKEN" not in text
assert not any("token" in key.lower() for key in server)
PY
printf 'PASS mcp-config is valid JSON and contains no token\n'

fresh_mcp_data="$work_dir/mcp-fresh-data"
"$work_dir/venv/bin/python" - "$cli" "$fresh_mcp_data" "$empty_dir" <<'PY'
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    server = StdioServerParameters(
        command=sys.argv[1],
        args=["mcp", "--data-dir", sys.argv[2]],
        cwd=sys.argv[3],
    )
    async with stdio_client(server) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "search_brain" in {tool.name for tool in tools.tools}
            result = await session.call_tool(
                "search_brain",
                {"query": "fresh install smoke query"},
            )
            assert not getattr(result, "is_error", getattr(result, "isError", False))


asyncio.run(main())
print("PASS fresh-data MCP initializes, lists search_brain, and searches")
PY

smoke_title="Personal install MCP source"
smoke_content="The team decided to use the amber compass as the personal Brain smoke-test marker."
curl --fail --silent --show-error -H "X-Brain-Token: $owner_token" \
  -H "Content-Type: application/json" \
  --data "$(printf '{"title":"%s","kind":"note","sensitivity":"private","content":"%s"}' "$smoke_title" "$smoke_content")" \
  "$base_url/api/v1/sources" >"$work_dir/source.json"
"$work_dir/venv/bin/python" - "$work_dir/source.json" "$work_dir/proposals.json" <<'PY'
import json
import sys
from pathlib import Path

source = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
Path(sys.argv[2]).write_text(
    json.dumps({"source_id": source["id"]}),
    encoding="utf-8",
)
PY
curl --fail --silent --show-error -H "X-Brain-Token: $owner_token" \
  "$base_url/api/v1/proposals" >"$work_dir/pending-proposals.json"
proposal_id="$("$work_dir/venv/bin/python" - "$work_dir/proposals.json" "$work_dir/pending-proposals.json" <<'PY'
import json
import sys
from pathlib import Path

source_id = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["source_id"]
proposals = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
matching = [proposal for proposal in proposals if proposal["source_id"] == source_id]
assert matching, "the smoke source did not produce an approval proposal"
print(matching[0]["id"])
PY
)"
curl --fail --silent --show-error -X POST -H "X-Brain-Token: $owner_token" \
  -H "Content-Type: application/json" -d '{}' \
  "$base_url/api/v1/proposals/$proposal_id/approve" >"$work_dir/approved.json"
"$work_dir/venv/bin/python" - "$work_dir/approved.json" "$work_dir/source.json" >"$work_dir/search-assertions.json" <<'PY'
import json
import sys
from pathlib import Path

approved = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
source = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
assert approved["source_id"] == source["id"]
assert approved["source_excerpt"]
json.dump(
    {
        "knowledge_id": approved["id"],
        "source_excerpt": approved["source_excerpt"],
        "source_id": source["id"],
        "statement": approved["statement"],
    },
    sys.stdout,
)
PY

"$work_dir/venv/bin/python" - "$cli" "$data_dir" "$work_dir/search-assertions.json" "$empty_dir" <<'PY'
import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    cli, data_dir, assertions_path, cwd = sys.argv[1:]
    expected = json.load(open(assertions_path, encoding="utf-8"))
    query = " ".join(expected["statement"].split()[:6])
    server = StdioServerParameters(
        command=cli,
        args=["mcp", "--data-dir", data_dir],
        cwd=cwd,
    )
    async with stdio_client(server) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool("search_brain", {"query": query})
            assert not getattr(result, "is_error", getattr(result, "isError", False))
            text = "\n".join(
                block.text for block in result.content if hasattr(block, "text")
            )
            for value in expected.values():
                assert value in text, f"MCP result omitted citation value: {value}"


asyncio.run(main())
print("PASS MCP search returns approved knowledge with its source citation")
PY

printf 'Personal install wheel smoke test passed.\n'
