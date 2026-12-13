"""End-to-end exit test: hosted workspace -> encrypted .oib -> offline reader -> local SQLite -> local MCP.

Proves the "Take your Brain with you" contract end to end without mocking Brain internals:
1. Capture and approve a private source on a hosted-style workspace and record its cited answer.
2. Verify unauthorized callers cannot export the workspace, then export an encrypted `.oib` backup.
3. Inspect and decrypt the `.oib` archive completely offline with standalone `scripts/oib_reader.py`.
4. Transfer-import the encrypted `.oib` archive into a fresh local SQLite workspace with
   `BRAIN_STRICT_LOCAL=true` and outbound networking blocked at the socket/HTTP layer.
5. Connect to the fresh local SQLite Brain over local stdio MCP (also offline) and reproduce the
   exact same grounded answer and verbatim citation.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from sqlalchemy.orm import Session

from brain.access import ensure_default_workspace, grant_workspace
from brain.database import engine
from brain.models import Workspace

REPO = Path(__file__).resolve().parents[2]
API_DIR = REPO / "api"
READER = REPO / "scripts" / "oib_reader.py"

PASSPHRASE = "exit-test-passphrase-2026"
HOSTED_WORKSPACE_ID = "ws_hosted_exit"
HOSTED_WORKSPACE_SLUG = "hosted-acme"
HOSTED_OWNER_TOKEN = "hosted-owner-exit-token"
HOSTED_MEMBER_TOKEN = "hosted-member-exit-token"
OTHER_WORKSPACE_ID = "ws_other_exit"
OTHER_WORKSPACE_SLUG = "other-co"
OTHER_OWNER_TOKEN = "other-owner-exit-token"
LOCAL_OWNER_TOKEN = "local-owner-exit-token"

SOURCE_TITLE = "Customer Data Residency Policy"
SOURCE_CONTENT = (
    "We decided that European customer records must remain in Frankfurt data centers "
    "for regulatory compliance."
)
QUESTION = "Where must European customer records remain?"
EXCERPT_PROBE = "Frankfurt data centers"

# Shared guard injected into both the local transfer process and the local MCP
# stdio server so any outbound socket or HTTP attempt fails loudly.
_OFFLINE_GUARD = textwrap.dedent(
    """
    import socket

    def _block_network(*args, **kwargs):
        raise RuntimeError("Outbound networking is disabled in offline exit test")

    socket.create_connection = _block_network
    socket.getaddrinfo = _block_network
    socket.socket.connect = _block_network
    socket.socket.connect_ex = _block_network

    # Self-check so the network block cannot silently become a no-op.
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=1)
    except RuntimeError as exc:
        if "Outbound networking is disabled" not in str(exc):
            raise
    else:
        raise AssertionError("Offline network guard did not block outbound socket")
    """
)

_LOCAL_TRANSFER_DRIVER = _OFFLINE_GUARD + textwrap.dedent(
    """
        import json
        import logging
        import os
        import sys
        from pathlib import Path

        sys.path.insert(0, {api_dir!r})
        logging.disable(logging.WARNING)

        from fastapi.testclient import TestClient

        from brain.config import get_settings
        from brain.database import engine
        from brain.main import app

        assert engine.dialect.name == "sqlite", f"Expected sqlite, got {{engine.dialect.name}}"
        assert get_settings().strict_local is True, "Expected BRAIN_STRICT_LOCAL=true"

        envelope = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        passphrase = os.environ["OIB_PASSPHRASE"]
        local_headers = {{"X-Brain-Token": os.environ["BRAIN_OWNER_TOKEN"]}}
        hosted_headers = {{"X-Brain-Token": os.environ["HOSTED_OWNER_TOKEN"]}}
        source_workspace_id = os.environ["SOURCE_WORKSPACE_ID"]

        out = {{}}
        with TestClient(app) as local_client:
            out["initial_knowledge"] = local_client.get(
                "/api/v1/knowledge", headers=local_headers
            ).json()
            out["hosted_token_before_status"] = local_client.get(
                "/api/v1/knowledge", headers=hosted_headers
            ).status_code

            preview = local_client.post(
                "/api/v1/transfer/preview",
                headers=local_headers,
                json={{"backup": envelope, "passphrase": passphrase}},
            )
            assert preview.status_code == 200, preview.text
            out["preview"] = preview.json()

            transferred = local_client.post(
                "/api/v1/transfer",
                headers=local_headers,
                json={{
                    "backup": envelope,
                    "passphrase": passphrase,
                    "confirm_empty_workspace": True,
                    "confirm_source_workspace": source_workspace_id,
                }},
            )
            assert transferred.status_code == 200, transferred.text
            out["transfer"] = transferred.json()

            out["hosted_token_after_status"] = local_client.get(
                "/api/v1/knowledge", headers=hosted_headers
            ).status_code
            out["local_knowledge"] = local_client.get(
                "/api/v1/knowledge", headers=local_headers
            ).json()

        print("RESULT_JSON:" + json.dumps(out))
        """
)

_LOCAL_MCP_OFFLINE_ENTRY = _OFFLINE_GUARD + textwrap.dedent(
    """
        import sys

        sys.path.insert(0, {api_dir!r})
        from brain.mcp_server import main

        main()
        """
)


def _seed_hosted_workspaces() -> None:
    with Session(engine) as db:
        ensure_default_workspace(db)
        for ws_id, slug, name in (
            (HOSTED_WORKSPACE_ID, HOSTED_WORKSPACE_SLUG, "Hosted Acme"),
            (OTHER_WORKSPACE_ID, OTHER_WORKSPACE_SLUG, "Other Co"),
        ):
            if db.get(Workspace, ws_id) is None:
                db.add(Workspace(id=ws_id, slug=slug, name=name))
        db.flush()
        hosted = db.get(Workspace, HOSTED_WORKSPACE_ID)
        other = db.get(Workspace, OTHER_WORKSPACE_ID)
        grant_workspace(db, hosted, HOSTED_OWNER_TOKEN, role="owner")
        grant_workspace(db, hosted, HOSTED_MEMBER_TOKEN, role="member")
        grant_workspace(db, other, OTHER_OWNER_TOKEN, role="owner")
        db.commit()


def _offline_local_env(local_db_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["BRAIN_DATABASE_URL"] = f"sqlite:///{local_db_path}"
    env["BRAIN_OWNER_TOKEN"] = LOCAL_OWNER_TOKEN
    env["BRAIN_SEED_DEMO"] = "false"
    env["BRAIN_RATE_LIMIT_ENABLED"] = "false"
    env["BRAIN_STRICT_LOCAL"] = "true"
    # Even if provider keys exist in the shell, strict_local must never call out.
    env["OPENAI_API_KEY"] = "sk-offline-exit-test-must-not-be-used"
    env["BRAIN_LLM_API_KEY"] = "sk-offline-exit-test-must-not-be-used"
    env["BRAIN_EMBEDDING_API_KEY"] = "sk-offline-exit-test-must-not-be-used"
    return env


def _citation_signature(citations: list[dict]) -> list[tuple[str, str]]:
    return [(c["source_title"], c["excerpt"]) for c in citations]


@pytest.mark.asyncio
async def test_hosted_to_local_offline_exit_over_mcp(client, tmp_path: Path):
    _seed_hosted_workspaces()
    hosted_owner = {
        "X-Brain-Token": HOSTED_OWNER_TOKEN,
        "X-Brain-Workspace": HOSTED_WORKSPACE_SLUG,
    }
    hosted_member = {
        "X-Brain-Token": HOSTED_MEMBER_TOKEN,
        "X-Brain-Workspace": HOSTED_WORKSPACE_SLUG,
    }
    other_owner_targeting_hosted = {
        "X-Brain-Token": OTHER_OWNER_TOKEN,
        "X-Brain-Workspace": HOSTED_WORKSPACE_SLUG,
    }

    # 1. Capture and approve a private source on the hosted-style workspace.
    capture = client.post(
        "/api/v1/sources",
        headers=hosted_owner,
        json={
            "title": SOURCE_TITLE,
            "kind": "decision",
            "sensitivity": "private",
            "content": SOURCE_CONTENT,
        },
    )
    assert capture.status_code == 201, capture.text

    proposals = client.get("/api/v1/proposals", headers=hosted_owner).json()
    assert len(proposals) >= 1
    approved_resp = client.post(
        f"/api/v1/proposals/{proposals[0]['id']}/approve",
        headers=hosted_owner,
        json={},
    )
    assert approved_resp.status_code == 200, approved_resp.text
    hosted_knowledge = approved_resp.json()

    hosted_chat = client.post(
        "/api/v1/chat",
        headers=hosted_owner,
        json={"question": QUESTION},
    )
    assert hosted_chat.status_code == 200, hosted_chat.text
    hosted_answer = hosted_chat.json()
    assert hosted_answer["grounded"] is True
    assert len(hosted_answer["citations"]) >= 1
    assert EXCERPT_PROBE in hosted_answer["citations"][0]["excerpt"]

    # 2. Verify unauthorized callers cannot export, then export an encrypted .oib backup.
    assert (
        client.get(
            "/api/v1/export", headers={"X-Brain-Workspace": HOSTED_WORKSPACE_SLUG}
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/v1/export",
            headers={
                "X-Brain-Token": "invalid-exit-token",
                "X-Brain-Workspace": HOSTED_WORKSPACE_SLUG,
            },
        ).status_code
        == 401
    )
    assert client.get("/api/v1/export", headers=other_owner_targeting_hosted).status_code in (
        401,
        403,
    )

    # A member on the same workspace cannot export private material above their ceiling.
    member_export = client.get("/api/v1/export", headers=hosted_member)
    assert member_export.status_code == 200, member_export.text
    assert member_export.json()["sources"] == []
    assert member_export.json()["knowledge"] == []

    encrypted_export = client.get(
        "/api/v1/export",
        headers={**hosted_owner, "X-Brain-Encryption-Passphrase": PASSPHRASE},
    )
    assert encrypted_export.status_code == 200, encrypted_export.text
    envelope = encrypted_export.json()
    assert envelope["format"] == "encrypted_v4"
    assert envelope["schema_version"] == 4
    assert envelope["workspace_id"] == HOSTED_WORKSPACE_ID

    backup_path = tmp_path / "hosted-exit.oib"
    backup_path.write_bytes(encrypted_export.content)

    # 3. Inspect and decrypt the .oib archive offline with standalone scripts/oib_reader.py.
    reader_dir = tmp_path / "offline_reader"
    reader_dir.mkdir()
    isolated_reader = shutil.copyfile(READER, reader_dir / READER.name)

    inspect_proc = subprocess.run(
        [sys.executable, "-I", str(isolated_reader), "inspect", str(backup_path)],
        cwd=reader_dir,
        env={"OIB_PASSPHRASE": PASSPHRASE},
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    assert inspect_proc.stderr == ""
    summary = json.loads(inspect_proc.stdout)
    assert summary["schema_version"] == 4
    assert summary["workspace"]["id"] == HOSTED_WORKSPACE_ID
    assert summary["counts"]["sources"] == 1
    assert summary["counts"]["knowledge"] == 1
    assert summary["counts"]["source_versions"] >= 1
    assert summary["counts"]["source_spans"] >= 1
    assert summary["counts"]["proposal_evidence"] >= 1
    assert summary["counts"]["knowledge_revisions"] >= 1

    decrypt_proc = subprocess.run(
        [sys.executable, "-I", str(isolated_reader), "decrypt", str(backup_path)],
        cwd=reader_dir,
        env={"OIB_PASSPHRASE": PASSPHRASE},
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    assert decrypt_proc.stderr == ""
    decrypted = json.loads(decrypt_proc.stdout)
    assert decrypted["workspace"]["id"] == HOSTED_WORKSPACE_ID
    assert EXCERPT_PROBE in decrypted["knowledge"][0]["source_excerpt"]
    assert "workspace_grants" not in decrypted
    assert "api_credentials" not in decrypted

    # 4. Transfer-import into a fresh local SQLite workspace with networking disabled.
    local_db_path = tmp_path / "local-brain.db"
    transfer_driver = tmp_path / "run_local_transfer.py"
    transfer_driver.write_text(_LOCAL_TRANSFER_DRIVER.format(api_dir=str(API_DIR)))

    transfer_env = _offline_local_env(local_db_path)
    transfer_env["OIB_PASSPHRASE"] = PASSPHRASE
    transfer_env["HOSTED_OWNER_TOKEN"] = HOSTED_OWNER_TOKEN
    transfer_env["SOURCE_WORKSPACE_ID"] = HOSTED_WORKSPACE_ID

    transfer_proc = subprocess.run(
        [sys.executable, str(transfer_driver), str(backup_path)],
        env=transfer_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert transfer_proc.returncode == 0, (
        f"Local transfer subprocess failed:\nSTDOUT:\n{transfer_proc.stdout}\n"
        f"STDERR:\n{transfer_proc.stderr}"
    )
    result_lines = [
        line for line in transfer_proc.stdout.splitlines() if line.startswith("RESULT_JSON:")
    ]
    assert result_lines, f"Missing RESULT_JSON in output:\n{transfer_proc.stdout}"
    local_report = json.loads(result_lines[-1].removeprefix("RESULT_JSON:"))

    assert local_report["initial_knowledge"] == []
    assert local_report["hosted_token_before_status"] == 401
    assert local_report["preview"]["valid"] is True, local_report["preview"]["blockers"]
    assert local_report["preview"]["source_workspace_id"] == HOSTED_WORKSPACE_ID
    assert local_report["transfer"]["valid"] is True
    assert local_report["transfer"]["remapped_ids"] > 0
    assert local_report["hosted_token_after_status"] == 401
    assert len(local_report["local_knowledge"]) == 1
    local_item = local_report["local_knowledge"][0]
    assert local_item["id"] != hosted_knowledge["id"]
    assert local_item["source_id"] != hosted_knowledge["source_id"]
    assert local_item["statement"] == hosted_knowledge["statement"]

    # 5. Reproduce the same cited answer over local stdio MCP, completely offline.
    mcp_entry = tmp_path / "run_local_mcp_offline.py"
    mcp_entry.write_text(_LOCAL_MCP_OFFLINE_ENTRY.format(api_dir=str(API_DIR)))

    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(mcp_entry)],
        env=_offline_local_env(local_db_path),
    )

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            ask_result = await session.call_tool("ask_brain", {"question": QUESTION})
            assert ask_result.is_error is False
            mcp_answer = ask_result.structured_content
            assert mcp_answer is not None
            assert mcp_answer["grounded"] is True
            assert mcp_answer["answer"] == hosted_answer["answer"]
            assert _citation_signature(mcp_answer["citations"]) == _citation_signature(
                hosted_answer["citations"]
            )
            local_cited_id = mcp_answer["citations"][0]["knowledge_id"]
            assert local_cited_id == local_item["id"]
            assert local_cited_id != hosted_knowledge["id"]

            detail_result = await session.call_tool(
                "get_knowledge", {"knowledge_id": local_cited_id}
            )
            assert detail_result.is_error is False
            detail = detail_result.structured_content
            assert detail is not None
            assert detail["source_title"] == SOURCE_TITLE
            assert detail["source_excerpt"] == hosted_answer["citations"][0]["excerpt"]
            assert len(detail["revisions"]) >= 1

            search_result = await session.call_tool("search_brain", {"query": EXCERPT_PROBE})
            assert search_result.is_error is False
            search_data = search_result.structured_content
            assert search_data is not None
            assert search_data["count"] == 1
            assert search_data["items"][0]["knowledge_id"] == local_cited_id
