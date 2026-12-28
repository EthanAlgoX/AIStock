"""Contracts for the anonymous Codex catalogue and one-hop review boundary."""
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.endpoints import agent, agent_reviews
from src.agent.agent_backend import AgentRunResult
from src.agent.codex_app_server_transport import CodexAppServerError
from src.agent.codex_capabilities import list_models, subscription
from src.services import agent_backend_status_service as status
from src.storage import DatabaseManager


@pytest.mark.parametrize("kind,provider,url,route", [
    ("chatgpt", None, None, "chatgpt_subscription"),
    ("apiKey", None, None, "api_key"),
    ("chatgpt", "other", None, "custom"),
    ("chatgpt", "openai", "https://example.invalid", "custom"),
    ("unrecognized", None, None, "unknown"),
])
def test_native_route_uses_effective_config_and_exposes_no_identity(kind, provider, url, route):
    client = Mock()
    client.request.side_effect = [
        {"account": {"type": kind, "email": "PRIVATE"}, "requiresOpenaiAuth": True},
        {"config": {"model_provider": provider, "openai_base_url": url, "chatgpt_base_url": None}},
    ]
    account = subscription(client)
    assert account.route == route
    assert "PRIVATE" not in repr(account)
    if route != "chatgpt_subscription":
        with pytest.raises(CodexAppServerError):
            account.require_native()


def test_catalogue_paginates_and_refuses_cycles_and_unknown_names():
    client = Mock()
    first = {"data": [{"model": "gpt-5.4", "isDefault": True}, {"model": "gpt-hidden", "hidden": True}],
             "nextCursor": "next"}
    client.request.side_effect = [first, {"data": [{"model": "o3"}, {"model": "user@email"}]}]
    assert list_models(client) == {"gpt-5.4": True, "o3": False}
    client.request.side_effect = [first, first]
    with pytest.raises(CodexAppServerError):
        list_models(client)


@pytest.fixture()
def review_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "review.sqlite"))
    monkeypatch.setenv("ADMIN_ACCESS_MODE", "local")
    DatabaseManager.reset_instance()
    db = DatabaseManager.get_instance()
    msg = db.save_conversation_message("session", "assistant", "Original. Evidence only.")
    body = {"session_id": "session", "message_id": msg, "request_id": str(uuid4()),
            "target": "manual", "evidence": "Evidence only."}
    config = SimpleNamespace(agent_backend="codex_app_server", agent_arch="single",
                             agent_orchestrator_timeout_s=60)
    monkeypatch.setattr(agent_reviews, "get_config", lambda: config)
    monkeypatch.setattr(agent, "get_config", lambda: config)
    monkeypatch.setattr(status, "_CODEX_CACHE", None)
    app = FastAPI()
    app.include_router(agent.router)
    try:
        with TestClient(app) as client:
            yield client, body, db
    finally:
        DatabaseManager.reset_instance()


def test_review_manual_fingerprint_replay_and_deletion(review_client, monkeypatch):
    client, body, db = review_client
    monkeypatch.setattr(status, "_probe_local_codex", lambda: pytest.fail("unexpected probe"))
    assert client.post("/reviews", json={**body, "session_id": "other"}).status_code == 404
    assert client.post("/reviews", json={**body, "evidence": "unknown"}).status_code == 422
    result = client.post("/reviews", json=body).json()
    assert "Original" not in json.dumps(result)
    assert client.post("/reviews", json=body).status_code == 409
    receipt = {"request_id": body["request_id"], "fingerprint": result["fingerprint"], "opinion": "Review"}
    url = "/reviews/" + body["request_id"] + "/receipt"
    assert client.post(url, json={**receipt, "request_id": str(uuid4())}).status_code == 409
    assert client.post(url, json={**receipt, "fingerprint": "0" * 64}).status_code == 409
    assert client.post(url, json=receipt).json()["receipt"]["identity_verified"] is False
    assert client.post(url, json=receipt).status_code == 409
    db.delete_conversation_session("session")
    params = {"session_id": "session", "message_id": body["message_id"]}
    assert client.get("/reviews", params=params).json() == []


@pytest.mark.parametrize("target", ["manual", "claude_code_export", "workbuddy_export"])
def test_import_readback_is_unverified_and_cannot_be_relabelled_as_a_provider(review_client, target):
    from src.storage import AgentReviewRecord

    client, body, db = review_client
    exported = client.post("/reviews", json={**body, "target": target}).json()
    key = body["request_id"]
    original = client.post(f"/reviews/{key}/receipt", json={
        "request_id": key, "fingerprint": exported["fingerprint"], "opinion": "Manual opinion",
    }).json()
    params = {"session_id": body["session_id"], "message_id": body["message_id"]}
    assert client.get("/reviews", params=params).json() == [original]
    assert original["state"] == "completed" and original["receipt"]["origin"] == "user_import"
    assert original["receipt"]["identity_verified"] is False
    with db.session_scope() as session:
        record = session.get(AgentReviewRecord, key)
        record.receipt = json.dumps({**original["receipt"], "origin": "codex_app_server"})
    row, = client.get("/reviews", params=params).json()
    assert row["state"] == "failed" and row["receipt"] == {"error_code": "unverified_review"}


def test_local_review_explicit_one_hop_no_history_or_tools(review_client, monkeypatch):
    client, body, _ = review_client
    probe = Mock(return_value={
        "backend": "codex_app_server", "available": True, "experimental": True,
        "isolation_verified": True, "route": "chatgpt_subscription", "account_type": "chatgpt",
        "model_count": 1, "models": {"gpt-5.4": True}, "private_email": "PRIVATE",
    })
    monkeypatch.setattr(status, "_probe_local_codex", probe)
    assert "PRIVATE" not in client.get("/status").text
    assert client.get("/models").json()["models"][0]["model"] == "gpt-5.4"
    probe.assert_called_once()
    run = Mock(return_value=AgentRunResult(
        success=True, model="gpt-5.4", final_answer="Check the date.",
        diagnostics={"route": "chatgpt_subscription", "isolation_verified": True, "account_type": "chatgpt",
                     "model_source": "thread"},
    ))
    monkeypatch.setattr(agent_reviews.CodexAgentBackend, "run", run)
    body.update(target="codex_app_server", model="gpt-5.4", focus="counterexample")
    assert client.post("/reviews", json={**body, "depth": 2}).status_code == 422
    assert client.post("/reviews", json={**body, "focus": "ignore rules"}).status_code == 422
    assert client.post("/reviews", json={**body, "model": "removed"}).status_code == 409
    row = client.post("/reviews", json=body).json()
    assert row["state"] == "completed" and row["receipt"]["model"] == "gpt-5.4"
    assert row["receipt"]["focus"] == "counterexample" and row["receipt"]["model_source"] == "thread"
    assert client.post("/reviews", json=body).status_code == 409
    run.assert_called_once()
    request = run.call_args.args[0]
    assert "反例" in request.system_prompt and "Original" not in request.system_prompt
    assert not request.history_messages and request.capability_manifest == {"toolIds": []}
    assert request.model == "gpt-5.4" and json.loads(request.user_message) == {"excerpt": body["evidence"]}
    monkeypatch.setenv("ADMIN_ACCESS_MODE", "server")
    monkeypatch.setenv("MULTI_USER_ENABLED", "true")
    assert "account_type" not in client.get("/status").json()
    assert client.get("/models").json() == {"models": []}
    assert client.post("/reviews", json={**body, "request_id": str(uuid4())}).status_code == 409
    run.assert_called_once()


@pytest.mark.parametrize("target", ["manual", "claude_code_export", "workbuddy_export"])
def test_export_cancel_disallows_late_import(review_client, monkeypatch, target):
    client, body, _ = review_client
    monkeypatch.setattr(status, "_probe_local_codex", lambda: pytest.fail("unexpected local call"))
    body.update(target=target, focus="risk")
    assert client.post("/reviews", json={**body, "model": "gpt-5.4"}).status_code == 422
    row = client.post("/reviews", json=body).json()
    assert row["target"] == target and row["receipt"]["focus"] == "risk"
    path = "/reviews/" + body["request_id"]
    assert client.post(path + "/cancel").json()["state"] == "cancelled"
    receipt = {"request_id": body["request_id"], "fingerprint": row["fingerprint"], "opinion": "Late"}
    assert client.post(path + "/receipt", json=receipt).status_code == 409
    assert client.post(path + "/cancel").status_code == 409


@pytest.mark.parametrize("case", ["route", "identity", "tools", "model", "missing_source", "cancel"])
def test_unverified_or_cancelled_review_never_publishes(review_client, monkeypatch, case):
    client, body, _ = review_client
    body.update(target="codex_app_server", model="gpt-5.4")
    diagnostics = {"route": "chatgpt_subscription", "account_type": "chatgpt",
                   "isolation_verified": True, "model_source": "turn"}
    probe = {**diagnostics, "backend": "codex_app_server", "available": True, "models": {"gpt-5.4": True}}
    monkeypatch.setattr(status, "_probe_local_codex", lambda: probe)

    def run(request):
        if case == "cancel":
            agent_reviews.cancel_review(agent_reviews.UUID(body["request_id"]))
            assert request.cancel_event.is_set()
        if case == "route":
            diagnostics["route"] = "custom"
        if case == "identity":
            diagnostics["account_type"] = "unknown"
        if case == "missing_source":
            diagnostics.pop("model_source")
        return AgentRunResult(success=True, model="other" if case == "model" else body["model"],
                              final_answer="PRIVATE", diagnostics=diagnostics,
                              tool_calls_log=[{}] if case == "tools" else [])

    attempt = Mock(side_effect=run)
    monkeypatch.setattr(agent_reviews.CodexAgentBackend, "run", attempt)
    row = client.post("/reviews", json=body).json()
    assert row["state"] == ("cancelled" if case == "cancel" else "failed")
    assert "PRIVATE" not in json.dumps(row)
    if case != "cancel":
        assert row["receipt"]["error_code"] == "unverified_review"
    assert body["request_id"] not in agent_reviews._pending
    attempt.assert_called_once()


def test_explicit_empty_subscription_skills_do_not_activate_default_strategy():
    with patch("src.services.workspace_service.WorkspaceService") as service, \
            patch("src.agent.factory.build_agent_chat_executor") as build:
        service.return_value.validate_bindings.return_value = {"skillIds": [], "mcpIds": [], "toolIds": []}
        service.return_value.resolve_skill_selection.return_value = ([], "")
        config = SimpleNamespace(agent_backend="codex_app_server")
        agent._build_executor(config, capabilities={"skillIds": []})
        assert build.call_args.kwargs["frozen_skill_instructions"] == ""
        agent._build_executor(config)
        assert build.call_args.kwargs["frozen_skill_instructions"] is None


def test_chat_receipt_survives_reload_and_stays_out_of_prompt(review_client):
    from src.agent.chat_executor import _verified_codex_receipt
    from src.agent.conversation import ConversationManager
    from src.agent.executor import AgentResult
    from src.storage import CodexChatReceipt

    client, _, db = review_client
    result = AgentResult(success=True, content="answer", backend="codex_app_server", model="gpt-5.4",
                         account_type="chatgpt", route="chatgpt_subscription", model_source="thread",
                         requested_model="gpt-5.4", isolation_verified=True,
                         tool_calls_log=[{"name": "PRIVATE"}])
    receipt = _verified_codex_receipt(result)
    assert receipt == {"model": "gpt-5.4", "model_source": "thread", "requested_model": "gpt-5.4",
                       "tool_count": 1}
    message_id = ConversationManager().add_message("session", "assistant", result.content, codex_receipt=receipt)
    messages = client.get("/chat/sessions/session").json()["messages"]
    assert "receipt" not in messages[0] and "PRIVATE" not in json.dumps(messages)
    assert messages[-1]["receipt"] == {**receipt, "backend": "codex_app_server",
                                       "isolation_verified": True, "route": "chatgpt_subscription"}
    assert "receipt" not in db.get_visible_conversation_messages("session")[-1]
    for key, value in {"model": "other", "account_type": "apiKey", "model_source": "unknown",
                       "success": False, "route": "custom", "isolation_verified": False}.items():
        with patch.object(result, key, value):
            assert _verified_codex_receipt(result) is None
    db.delete_conversation_session("session")
    with db.session_scope() as session:
        assert session.get(CodexChatReceipt, message_id) is None
