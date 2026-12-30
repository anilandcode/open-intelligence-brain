import json
from importlib.resources import files

import pytest
from pydantic import ValidationError
from test_jobs import _mcp_result, _mint, _rpc

from brain.agency_personas import PersonaSummaryRead, get_persona, list_divisions, list_personas
from brain.agents_registry import ALLOWED_TOOL_CLASSES

BASE = "/api/v1/personas"
SLUG = "product-manager"
EXCLUDED_SLUGS = {
    "security-ai-generated-code-auditor",
    "security-appsec-engineer",
    "security-architect",
    "security-blockchain-security-auditor",
    "security-cloud-security-architect",
    "security-penetration-tester",
    "security-threat-detection-engineer",
    "security-threat-intelligence-analyst",
    "testing-api-tester",
}


def test_bundled_catalog_integrity():
    divisions = list_divisions()
    personas = list_personas(limit=300)
    assert len(divisions) == 18
    assert [row.label for row in divisions] == sorted(
        (row.label for row in divisions), key=str.casefold
    )
    assert len(personas) == sum(row.count for row in divisions) == 275
    assert len({row.slug for row in personas}) == 275
    assert EXCLUDED_SLUGS.isdisjoint(row.slug for row in personas)
    assert {row.division for row in personas} == {row.key for row in divisions}
    for row in personas:
        assert all(field.strip() for field in (row.slug, row.name, row.division))
        assert get_persona(row.slug).prompt.strip()
        assert row.tool_classes and ALLOWED_TOOL_CLASSES.issuperset(row.tool_classes)
    license_file = files("brain").joinpath("data", "AGENCY_AGENTS_LICENSE.txt")
    assert license_file.read_text(encoding="utf-8").startswith("MIT License\n")


@pytest.mark.parametrize("forbidden", ["approval", "canonical_write", "external_write"])
def test_persona_validation_refuses_forbidden_tool_classes(forbidden):
    row = list_personas(limit=1)[0].model_dump()
    with pytest.raises(ValidationError, match="unsupported tool class"):
        PersonaSummaryRead.model_validate({**row, "tool_classes": [forbidden]})


def test_rest_filters_paginates_and_renders_the_prompt(client, headers):
    response = client.get(f"{BASE}/divisions", headers=headers)
    assert response.status_code == 200
    assert response.json() == [division.model_dump() for division in list_divisions()]
    matches = client.get(BASE, headers=headers, params={"q": "PRODUCT-MANAGER"}).json()
    assert matches[0]["slug"] == SLUG
    matches = client.get(BASE, headers=headers, params={"q": "tReNd", "division": "product"}).json()
    assert matches[0]["slug"] == "product-trend-researcher"
    assert all(row["division"] == "product" and "prompt" not in row for row in matches)
    product = client.get(BASE, headers=headers, params={"division": "product"}).json()
    page = client.get(
        BASE, headers=headers, params={"division": "product", "limit": 1, "offset": 1}
    ).json()
    assert page == product[1:2]
    assert client.get(BASE, headers=headers, params={"q": "No such persona"}).json() == []
    assert client.get(BASE, headers=headers, params={"limit": 301}).status_code == 422
    assert client.get(BASE, headers=headers, params={"offset": -1}).status_code == 422

    response = client.get(
        f"{BASE}/{SLUG}", headers=headers, params={"task": "Draft options", "job_id": "job_123"}
    )
    assert response.status_code == 200
    row = response.json()
    assert row["rendered_prompt"].startswith(row["prompt"])
    assert row["brain_guidance"] in row["rendered_prompt"]
    assert row["rendered_prompt"].endswith("Task: Draft options\nJob ID: job_123")
    assert "## Task handoff" not in get_persona(SLUG).rendered_prompt
    for slug in ("missing", "security-penetration-tester"):
        missing = client.get(f"{BASE}/{slug}", headers=headers)
        assert missing.status_code == 404
        assert missing.json() == {"detail": "Persona not found"}


@pytest.mark.parametrize("path", [BASE, f"{BASE}/divisions", f"{BASE}/{SLUG}"])
def test_persona_endpoints_require_authentication(client, path):
    assert client.get(path).status_code == 404


def test_persona_tools_on_hosted_mcp(client, headers):
    token, _ = _mint(client, headers)
    principal = token["principal"]
    tools = {row["name"]: row for row in _rpc(client, principal).json()["result"]["tools"]}
    for name in ("persona_list", "persona_get"):
        assert tools[name]["annotations"]["readOnlyHint"] is True
    response = _rpc(client, principal, "persona_list", query=SLUG, division="product", limit=1)
    matches = _mcp_result(response)
    assert [row["slug"] for row in matches["personas"]] == [SLUG]
    for params in ({"division": "product", "limit": 2}, {"query": "No such persona"}):
        response = _rpc(client, principal, "persona_list", **params)
        personas = _mcp_result(response)
        assert len(personas["personas"]) == params.get("limit", 0)
        [block] = response.json()["result"]["content"]
        assert block["type"] == "text"
        assert json.loads(block["text"]) == personas
    row = _mcp_result(_rpc(client, principal, "persona_get", slug=SLUG, job_id="job_123"))
    assert row["rendered_prompt"].endswith("Job ID: job_123")
    error = _rpc(client, principal, "persona_get", slug="missing").json()["result"]
    assert error["isError"] and "Persona not found" in str(error["content"])
    assert _rpc(client, "invalid", "persona_list").status_code == 401
