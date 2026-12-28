from email.utils import formatdate
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

import brain.llm as llm_module
from brain import model_router
from brain.config import get_settings
from brain.database import SessionLocal
from brain.engine import DeterministicEngine, workspace_engine
from brain.plugins import vault
from brain.plugins.models import ModelProviderKey

URL = "/api/v1/model-providers"
QUOTE = "All enterprise customers move to annual billing starting in April."


@pytest.fixture(autouse=True)
def registry_env(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_key", "A" * 43)
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "supermemory_api_key", "")
    llm_module.reset_chat_model()
    model_router._resting.clear()


@pytest.fixture
def upstream(monkeypatch):
    """Fake providers: `replies[key or host]` is a status code or reply text."""
    replies: dict[str, int | str] = {}
    calls: list[tuple[str, str, str]] = []

    def fake_post(url, *, headers=None, json=None, timeout=None):
        host = httpx.URL(url).host
        key = (headers or {}).get("Authorization", "").removeprefix("Bearer ")
        calls.append((host, key, json["model"]))
        reply = replies.get(key, replies.get(host, '{"ok": 1}'))
        request = httpx.Request("POST", url)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx.Response(reply, json={"error": "no"}, request=request)
        body = {"choices": [{"message": {"content": reply}}]}
        return httpx.Response(200, json=body, request=request)

    monkeypatch.setattr(httpx, "post", fake_post)
    return replies, calls


def add(client, headers, name, keys=("sk-a",), base_url=None, **extra):
    response = client.post(
        URL,
        headers=headers,
        json={
            "name": name,
            "base_url": base_url or f"https://{name}.example/v1",
            "model": f"{name}-model",
            "api_keys": list(keys),
            **extra,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def ask():
    with SessionLocal() as db:
        model = llm_module.get_chat_model(db, "ws_default")
    return None if model is None else (model.complete_json("s", "u"), model.model)


def test_keys_are_sealed_and_never_returned(client, headers):
    created = add(client, headers, "one", keys=["sk-very-secret"])
    listing = client.get(URL, headers=headers).text
    assert "sk-very-secret" not in listing and "sk-very-secret" not in str(created)
    with SessionLocal() as db:
        row = db.scalar(select(ModelProviderKey))
        assert "sk-very-secret" not in row.secret_ciphertext
        assert model_router.open_key(row) == "sk-very-secret"


def test_chain_follows_order_and_falls_back(client, headers, upstream):
    replies, calls = upstream
    first = add(client, headers, "one", keys=["sk-1"])
    second = add(client, headers, "two", keys=["sk-2"])
    replies["one.example"] = 500
    assert ask() == ({"ok": 1}, "two-model")
    assert [c[0] for c in calls] == ["one.example", "two.example"]

    # The provider that just failed goes last while it rests.
    calls.clear()
    assert ask() == ({"ok": 1}, "two-model")
    assert [c[0] for c in calls] == ["two.example"]

    model_router._resting.clear()
    replies.clear()
    ordered = client.put(
        f"{URL}/order", headers=headers, json={"provider_ids": [second["id"], first["id"]]}
    )
    assert [p["name"] for p in ordered.json()] == ["two", "one"]
    calls.clear()
    assert ask() == ({"ok": 1}, "two-model")
    assert [c[0] for c in calls] == ["two.example"]


@pytest.mark.parametrize("status", [401, 402, 403, 429])
def test_key_pool_rotates_and_rests_the_failed_key(client, headers, upstream, status):
    replies, calls = upstream
    add(client, headers, "one", keys=["sk-bad", "sk-good"])
    replies["sk-bad"] = status
    assert ask()[0] == {"ok": 1}
    assert [c[1] for c in calls] == ["sk-bad", "sk-good"]
    calls.clear()
    ask()
    assert [c[1] for c in calls] == ["sk-good"]
    keys = client.get(URL, headers=headers).json()[0]["keys"]
    assert keys[0]["cooldown_seconds"] > 0 and keys[1]["cooldown_seconds"] == 0


@pytest.mark.parametrize("status", [401, 402, 403, 429])
def test_keyless_provider_rests_after_key_failures(client, headers, upstream, status):
    replies, calls = upstream
    row = add(client, headers, "local", keys=[], base_url="http://localhost:11434/v1")
    add(client, headers, "backup")
    replies["localhost"] = status

    assert ask() == ({"ok": 1}, "backup-model")
    assert [call[:2] for call in calls] == [("localhost", ""), ("backup.example", "sk-a")]
    assert model_router.cooldown_seconds(row["id"]) > 0
    calls.clear()
    assert ask() == ({"ok": 1}, "backup-model")
    assert [call[0] for call in calls] == ["backup.example"]


@pytest.mark.parametrize(
    "header,cooldown",
    [("120", 121), (formatdate(1_800_000_120, usegmt=True), 121), ("bad-date", 61), (None, 61)],
)
def test_provider_503_honors_retry_after(monkeypatch, header, cooldown):
    endpoint = model_router.Endpoint("busy", "busy", "https://busy.example/v1", "model", 30)
    monkeypatch.setattr(
        model_router, "time", SimpleNamespace(time=lambda: 1_800_000_000, monotonic=lambda: 100)
    )

    def fake_post(url, **kwargs):
        headers = {"Retry-After": header} if header is not None else {}
        return httpx.Response(503, headers=headers)

    monkeypatch.setattr(httpx, "post", fake_post)
    assert model_router.complete([endpoint], model_router.ChatRequest("s", "u")) is None
    assert model_router.cooldown_seconds(endpoint.id) == cooldown


@pytest.mark.parametrize("failure", [404, 400, "boom-timeout"])
def test_non_key_failures_move_to_the_next_provider(client, headers, upstream, failure):
    replies, calls = upstream
    add(client, headers, "one", keys=["sk-1", "sk-1b"])
    add(client, headers, "two", keys=["sk-2"])
    replies["one.example"] = httpx.ReadTimeout("t") if failure == "boom-timeout" else failure
    assert ask() == ({"ok": 1}, "two-model")
    assert [c[0] for c in calls] == ["one.example", "two.example"]


def test_exhausted_chain_does_not_spill_to_the_env_endpoint(client, headers, upstream, monkeypatch):
    replies, calls = upstream
    monkeypatch.setattr(get_settings(), "llm_api_key", "sk-env")
    add(client, headers, "one", keys=["sk-1"])
    replies["one.example"] = 429
    assert ask() == (None, "one-model")
    assert ask() == (None, "one-model")
    assert [c[1] for c in calls] == ["sk-1"]


def test_env_endpoint_is_used_without_enabled_providers(client, headers, upstream, monkeypatch):
    _, calls = upstream
    monkeypatch.setattr(get_settings(), "llm_api_key", "sk-env")
    provider = add(client, headers, "one")
    client.patch(f"{URL}/{provider['id']}", headers=headers, json={"enabled": False})
    assert ask()[0] == {"ok": 1}
    assert calls == [("api.openai.com", "sk-env", get_settings().llm_model)]


def test_keyless_loopback_and_strict_local(client, headers, upstream, monkeypatch):
    _, calls = upstream
    add(client, headers, "local", keys=[], base_url="http://127.0.0.1:11434/v1")
    assert ask()[0] == {"ok": 1}
    assert calls == [("127.0.0.1", "", "local-model")]
    monkeypatch.setattr(get_settings(), "strict_local", True)
    assert ask() is None


def test_capture_uses_the_workspace_chain(client, headers, upstream):
    replies, calls = upstream
    add(client, headers, "one", keys=["sk-1"])
    add(client, headers, "two", keys=["sk-2"])
    replies["one.example"] = 500
    replies["two.example"] = (
        '{"claims": [{"statement": "Enterprise customers move to annual billing in April.",'
        f' "type": "decision", "quote": "{QUOTE}", "confidence": 0.9}}]}}'
    )
    response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={"title": "Billing", "kind": "note", "sensitivity": "internal", "content": QUOTE},
    )
    assert response.status_code == 201, response.text
    proposals = client.get("/api/v1/proposals", headers=headers).json()
    assert "Enterprise customers move to annual billing in April." in [
        p["statement"] for p in proposals
    ]
    assert {c[0] for c in calls} == {"one.example", "two.example"}


def test_another_workspace_does_not_see_or_use_the_chain(client, headers, upstream):
    _, calls = upstream
    add(client, headers, "one")
    with SessionLocal() as db:
        assert llm_module.get_chat_model(db, "ws_other") is None
        assert model_router.registry_chain(db, "ws_other") is None


def test_management_rules(client, headers, monkeypatch):
    assert client.get(URL).status_code == 401
    post = lambda body: client.post(URL, headers=headers, json=body)  # noqa: E731
    base = {"name": "x", "model": "m"}
    assert post({**base, "base_url": "https://x.example/v1"}).json()["detail"] == "api_key_required"
    for url in ("ftp://x.example", "https://u:p@x.example", "http://x.example/v1"):
        assert post({**base, "base_url": url, "api_keys": ["k"]}).status_code == 422
    one = add(client, headers, "one")
    assert (
        post(
            {**base, "name": "one", "base_url": "https://x.example", "api_keys": ["k"]}
        ).status_code
        == 409
    )
    moved = client.patch(
        f"{URL}/{one['id']}", headers=headers, json={"base_url": "https://evil.example/v1"}
    )
    assert moved.json()["detail"] == "remove_keys_before_changing_base_url"
    assert client.put(f"{URL}/order", headers=headers, json={"provider_ids": []}).status_code == 422

    monkeypatch.setattr(get_settings(), "public_base_url", "https://brain.example.com")
    refused = post({**base, "base_url": "https://127.0.0.1:6799/v1", "api_keys": ["k"]})
    assert refused.json()["detail"] == "host_not_public"
    refused = post({**base, "base_url": "http://127.0.0.1:6799/v1", "api_keys": ["k"]})
    assert refused.json()["detail"] == "https_required"


def test_vault_required(client, headers, monkeypatch):
    monkeypatch.setattr(get_settings(), "vault_key", "")
    response = client.post(
        URL,
        headers=headers,
        json={"name": "x", "model": "m", "base_url": "https://x.example", "api_keys": ["k"]},
    )
    assert response.json()["detail"] == "vault_not_configured"
    assert client.get(URL, headers=headers).json() == []


def test_test_endpoint_reports_each_key_and_delete_removes_them(client, headers, upstream):
    replies, _ = upstream
    provider = add(client, headers, "one", keys=["sk-bad", "sk-good"])
    replies["sk-bad"] = 401
    report = client.post(f"{URL}/{provider['id']}/test", headers=headers).json()
    assert report["ok"] is True
    assert [(a["ok"], a["error"]) for a in report["attempts"]] == [(False, "http_401"), (True, "")]
    assert client.delete(f"{URL}/{provider['id']}", headers=headers).status_code == 204
    with SessionLocal() as db:
        assert db.scalar(select(ModelProviderKey)) is None


def test_vault_rotation_covers_provider_keys(client, headers, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_key", "")
    monkeypatch.setattr(settings, "vault_keys", f"old:{'A' * 43}")
    add(client, headers, "one", keys=["sk-1"])
    monkeypatch.setattr(settings, "vault_keys", f"new:{'B' * 43},old:{'A' * 43}")
    with SessionLocal() as db:
        counts = vault.rewrap_all(db)
        assert counts["model_provider_keys"] == 1 and counts["rotated"] == 1
        row = db.scalar(select(ModelProviderKey))
        assert row.secret_kek_id == "new" and model_router.open_key(row) == "sk-1"
        assert vault.key_status(db)["entries_by_kid"] == {"new": 1}


def test_extraction_engine_uses_the_workspace_chain(client, headers, upstream):
    replies, calls = upstream
    add(client, headers, "one", keys=["sk-1"])
    add(client, headers, "two", keys=["sk-2"])
    replies["one.example"] = 503
    replies["two.example"] = (
        f'{{"candidates": [{{"statement": "Annual billing.", "exact_quote": "{QUOTE}",'
        ' "fact_type": "decision"}]}'
    )
    with SessionLocal() as db:
        engine = workspace_engine(DeterministicEngine(), db, "ws_default")
        other = DeterministicEngine()
        assert workspace_engine(other, db, "ws_other") is other
    doc_id = engine.ingest(QUOTE, "ws_default")
    assert [fact.exact_quote for fact in engine.derived(doc_id, "ws_default")] == [QUOTE]
    assert [c[0] for c in calls] == ["one.example", "two.example"]


def wire(client, headers, monkeypatch, kind, *responses, keys=("sk-1",)):
    """Register a `kind` provider and answer its posts with `responses` in order."""
    add(client, headers, "one", keys=keys, kind=kind)
    sent: list[dict] = []
    queue = list(responses)

    def fake_post(url, *, headers=None, json=None, timeout=None):
        sent.append({"url": url, "headers": headers, "json": json})
        status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    with SessionLocal() as db:
        chain = model_router.registry_chain(db, "ws_default")
    return chain, sent


CLAUDE_OK = {
    "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": '{"ok": 1}'}],
    "usage": {"input_tokens": 11, "output_tokens": 7},
}
RESPONSES_OK = {
    "output": [
        {"type": "reasoning", "summary": []},
        {"type": "message", "content": [{"type": "output_text", "text": '{"ok": 1}'}]},
    ],
    "usage": {"input_tokens": 11, "output_tokens": 7},
}
REQUEST = model_router.ChatRequest("Reply in JSON.", "hello", temperature=0.2, json_mode=True)


def test_anthropic_messages_wire_format(client, headers, monkeypatch):
    chain, sent = wire(client, headers, monkeypatch, "anthropic_messages", (200, CLAUDE_OK))
    reply = model_router.complete(chain, REQUEST)
    assert (reply.text, reply.input_tokens, reply.output_tokens) == ('{"ok": 1}', 11, 7)
    [call] = sent
    assert call["url"] == "https://one.example/v1/messages"
    assert call["headers"] == {"x-api-key": "sk-1", "anthropic-version": "2026-10-21"}
    body = call["json"]
    assert set(body) == {"model", "max_tokens", "system", "messages"}
    assert body["messages"] == [{"role": "user", "content": "hello"}]
    assert body["system"].startswith("Reply in JSON.") and "JSON object" in body["system"]
    model_router.complete(chain, model_router.ChatRequest("plain", "hello"))
    assert sent[-1]["json"]["system"] == "plain"


def test_openai_responses_wire_format(client, headers, monkeypatch):
    chain, sent = wire(client, headers, monkeypatch, "openai_responses", (200, RESPONSES_OK))
    reply = model_router.complete(chain, REQUEST)
    assert (reply.text, reply.input_tokens, reply.output_tokens) == ('{"ok": 1}', 11, 7)
    [call] = sent
    assert call["url"] == "https://one.example/v1/responses"
    assert call["headers"] == {"Authorization": "Bearer sk-1"}
    assert call["json"] == {
        "model": "one-model",
        "temperature": 0.2,
        "input": [
            {"role": "system", "content": "Reply in JSON."},
            {"role": "user", "content": "hello"},
        ],
        "store": False,
        "text": {"format": {"type": "json_object"}},
    }
    model_router.complete(chain, model_router.ChatRequest("plain", "hello"))
    assert "text" not in sent[-1]["json"]


@pytest.mark.parametrize("kind,ok", [("openai_chat", None), ("openai_responses", RESPONSES_OK)])
def test_a_refused_temperature_is_left_out(client, headers, monkeypatch, kind, ok):
    ok = ok or {"choices": [{"message": {"content": "{}"}}]}
    refusal = {"error": {"message": "Unsupported parameter: 'temperature'"}}
    chain, sent = wire(client, headers, monkeypatch, kind, (400, refusal), (200, ok))
    assert model_router.complete(chain, REQUEST) is not None
    assert ["temperature" in call["json"] for call in sent] == [True, False]


def test_a_refused_responses_text_format_is_left_out(client, headers, monkeypatch):
    refusal = {"error": {"message": "Unsupported parameter: 'text.format'"}}
    chain, sent = wire(
        client, headers, monkeypatch, "openai_responses", (400, refusal), (200, RESPONSES_OK)
    )
    assert model_router.complete(chain, REQUEST) is not None
    original, retried = [call["json"] for call in sent]
    assert original["text"] == {"format": {"type": "json_object"}}
    assert retried == {name: value for name, value in original.items() if name != "text"}


def test_a_missing_responses_text_format_cannot_be_retried(client, headers, monkeypatch):
    refusal = {"error": {"message": "Unsupported parameter: 'text.format'"}}
    chain, sent = wire(client, headers, monkeypatch, "openai_responses", (400, refusal))
    assert model_router.complete(chain, model_router.ChatRequest("s", "u")) is None
    assert len(sent) == 1


@pytest.mark.parametrize(
    "kind,ok", [("anthropic_messages", CLAUDE_OK), ("openai_responses", RESPONSES_OK)]
)
def test_new_formats_rotate_and_rest_keys(client, headers, monkeypatch, kind, ok):
    chain, sent = wire(
        client, headers, monkeypatch, kind, (429, {}), (200, ok), keys=["sk-1", "sk-2"]
    )
    assert model_router.complete(chain, REQUEST) is not None
    assert len(sent) == 2 and sent[0]["headers"] != sent[1]["headers"]
    first_key, second_key = chain[0].keys
    assert model_router.cooldown_seconds(first_key.id) > 0
    assert model_router.cooldown_seconds(second_key.id) == 0


@pytest.mark.parametrize(
    "kind,status,body",
    [
        ("anthropic_messages", 529, {"type": "error"}),
        ("anthropic_messages", 200, {"content": [], "stop_reason": "refusal"}),
        ("anthropic_messages", 200, {"unexpected": True}),
        ("openai_responses", 500, {}),
        ("openai_responses", 200, {"status": "failed", "output": []}),
        ("openai_responses", 200, {"unexpected": True}),
    ],
)
def test_new_formats_fall_through_on_bad_replies(client, headers, monkeypatch, kind, status, body):
    chain, _ = wire(client, headers, monkeypatch, kind, (status, body))
    assert model_router.complete(chain, REQUEST) is None
    assert (model_router.cooldown_seconds(chain[0].id) > 0) == (status >= 500)


def test_wire_format_is_validated_and_listed(client, headers):
    bad = client.post(
        URL,
        headers=headers,
        json={
            "name": "x",
            "model": "m",
            "kind": "smoke_signals",
            "base_url": "https://x.example",
            "api_keys": ["k"],
        },
    )
    assert bad.status_code == 422
    one = add(client, headers, "one")
    assert one["kind"] == "openai_chat"
    changed = client.patch(
        f"{URL}/{one['id']}", headers=headers, json={"kind": "anthropic_messages"}
    )
    assert changed.json()["kind"] == "anthropic_messages"
    assert set(model_router.ADAPTERS) == {
        "openai_chat",
        "openai_responses",
        "anthropic_messages",
        "antigravity_cli",
        "codex_cli",
        "claude_code",
        "laptop_bridge",
    }
