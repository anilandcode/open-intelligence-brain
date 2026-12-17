from sqlalchemy.orm import Session

from brain.access import ensure_default_workspace, grant_workspace
from brain.database import engine
from brain.models import Workspace


def _approve_knowledge(client, headers, sensitivity="internal"):
    source_response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Knowledge detail source",
            "kind": "decision",
            "sensitivity": sensitivity,
            "content": (
                "We decided that canonical language must be revised through an explicit human "
                "action."
            ),
        },
    )
    assert source_response.status_code == 201, source_response.text
    source = source_response.json()
    proposals = client.get("/api/v1/proposals", headers=headers).json()
    proposal = next(row for row in proposals if row["source_id"] == source["id"])
    approval = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={},
    )
    assert approval.status_code == 200, approval.text
    return approval.json()


def test_knowledge_record_returns_superseded_history(client, headers):
    original = _approve_knowledge(client, headers)
    source_response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Knowledge replacement source",
            "kind": "decision",
            "sensitivity": "internal",
            "content": "We decided that policy owners must record the rationale for every version change.",
        },
    )
    assert source_response.status_code == 201, source_response.text
    proposal = next(
        row
        for row in client.get("/api/v1/proposals", headers=headers).json()
        if row["source_id"] == source_response.json()["id"]
    )
    replacement = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={"supersedes_knowledge_id": original["id"]},
    )
    assert replacement.status_code == 200, replacement.text

    response = client.get(f"/api/v1/knowledge/{original['id']}", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "superseded"
    assert response.json()["valid_to"] is not None
    assert response.json()["superseded_by"] == replacement.json()["id"]


def test_knowledge_record_is_hidden_from_another_workspace(client, headers):
    knowledge = _approve_knowledge(client, headers)
    with Session(engine) as db:
        ensure_default_workspace(db)
        workspace = Workspace(id="ws_other", slug="other", name="Other")
        db.add(workspace)
        db.flush()
        grant_workspace(db, workspace, "other-workspace-token", role="owner")
        db.commit()

    response = client.get(
        f"/api/v1/knowledge/{knowledge['id']}",
        headers={
            "X-Brain-Token": "other-workspace-token",
            "X-Brain-Workspace": "other",
        },
    )

    assert response.status_code == 404


def test_knowledge_record_is_hidden_above_credential_sensitivity(client, headers):
    knowledge = _approve_knowledge(client, headers, sensitivity="private")
    token = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=headers,
        json={
            "name": "internal knowledge reader",
            "role": "admin",
            "scopes": ["brain:read"],
            "max_sensitivity": "internal",
        },
    )
    assert token.status_code == 201, token.text

    response = client.get(
        f"/api/v1/knowledge/{knowledge['id']}",
        headers={"X-Brain-Token": token.json()["principal"]},
    )

    assert response.status_code == 404
