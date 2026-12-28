"""Opt-in automatic review through streaming Chat, with no CLI or network calls."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock, call
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.endpoints import agent, agent_reviews
from src.agent.agent_backend import AgentRunResult
from src.agent.chat_executor import AgentChatExecutor
from src.agent.executor import PreparedAgentChat
from src.storage import AgentReviewRecord, CodexChatReceipt, ConversationMessage, DatabaseManager


PRIMARY, REVIEWER = "gpt-5.4", "o3"
QUESTION, ANSWER, OPINION = "Synthetic private question", "Synthetic answer only.", "Separate assessment."
GRANTS = ("skillIds", "toolIds", "mcpIds", "dataSourceIds", "expertIds", "expertTeamIds")
BLOCKED = [
    {"target": "claude_code", "state": "blocked", "error_code": "metering_unverified"},
    {"target": "workbuddy", "state": "blocked", "error_code": "billing_status_unavailable"},
]


def _answer(model, text):
    return AgentRunResult(
        success=True, backend="codex_app_server", model=model, final_answer=text,
        diagnostics={"route": "chatgpt_subscription", "account_type": "chatgpt",
                     "isolation_verified": True, "model_source": "turn"},
    )


@pytest.fixture
def auto(tmp_path, monkeypatch):
    env = tmp_path / "empty.env"
    env.touch()
    monkeypatch.setenv("ENV_FILE", str(env))
    monkeypatch.setenv("ADMIN_ACCESS_MODE", "local")
    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'auto.sqlite'}")
    config = SimpleNamespace(agent_backend="codex_app_server", agent_arch="single",
                             agent_orchestrator_timeout_s=60, report_language="zh")
    monkeypatch.setattr(agent, "get_config", lambda: config)
    monkeypatch.setattr(agent_reviews, "get_config", lambda: config)

    # Exercise the real turn/receipt persistence. Only supply synthetic inputs
    # to the prompt builder and replace every external execution boundary.
    primary = Mock(return_value=_answer(PRIMARY, ANSWER))
    backend = SimpleNamespace(backend_id=config.agent_backend, runtime_owns_loop=True, run=primary)
    executor = AgentChatExecutor(backend=backend, config=config, context_llm_adapter=None)
    monkeypatch.setattr(agent, "_build_executor", lambda *args, **kwargs: executor)
    monkeypatch.setattr("src.agent.chat_executor.prepare_agent_chat", lambda **kw: PreparedAgentChat(
        system_prompt="Primary only", history_messages=[{"role": "user", "content": "default history"}], stock_scope=None,
        capability_manifest=kw["context"].get("capability_manifest"),
    ))
    workspace = Mock()
    workspace.validate_bindings.side_effect = lambda bindings: bindings
    workspace._capability_manifest.side_effect = lambda bindings: bindings
    monkeypatch.setattr("src.services.workspace_service.WorkspaceService", lambda: workspace)
    catalogue = Mock(return_value={
        "available": True, "account_type": "chatgpt", "route": "chatgpt_subscription",
        "isolation_verified": True, "models": {PRIMARY: True, REVIEWER: False},
    })
    monkeypatch.setattr(agent_reviews.AgentBackendStatusService, "chat_snapshot", catalogue)
    review = Mock(return_value=_answer(REVIEWER, OPINION))
    monkeypatch.setattr(agent_reviews.CodexAgentBackend, "run", review)
    probe = Mock(side_effect=lambda target, **kw: {
        "target": target, "available": False, "subscription_verified": target == "claude_code",
        "error_code": "metering_unverified" if target == "claude_code" else "billing_status_unavailable",
    })
    monkeypatch.setattr("src.services.review_connections.probe_review_connection", probe)
    body = {"message": QUESTION, "request_id": str(uuid4()), "session_id": str(uuid4()), "model": PRIMARY,
            "automatic_review": {}, "capabilities": {key: [] for key in GRANTS}}
    app = FastAPI()
    app.include_router(agent.router)
    try:
        with TestClient(app) as client:
            yield SimpleNamespace(app=app, client=client, db=db, body=body, primary=primary, review=review,
                                  probe=probe, catalogue=catalogue)
    finally:
        DatabaseManager.reset_instance()


def _turn(auto):
    response = auto.client.post("/chat/stream", json=auto.body)
    assert response.status_code == 200, response.text
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert events[-1]["type"] == "done", events
    return events[-1]


def _rows(auto, event):
    params = {"session_id": auto.body["session_id"], "message_id": event["assistant_message_id"]}
    return auto.client.get("/reviews", params=params).json()


def test_model_output_cannot_grant_review_permission(auto):
    auto.body.pop("automatic_review")
    auto.primary.return_value.final_answer = json.dumps({"automatic_review": {"codex_model": REVIEWER}})
    event = _turn(auto)
    assert not event.get("automatic_reviews") and _rows(auto, event) == []
    auto.probe.assert_not_called()
    auto.review.assert_not_called()


@pytest.mark.parametrize("backend", ["litellm", "external_runtime"])
def test_nonstream_chat_does_not_ignore_a_codex_model(auto, monkeypatch, backend):
    monkeypatch.setattr(agent, "_select_agent_chat_backend", lambda config: backend)
    for data in (auto.body, {"message": QUESTION, "model": PRIMARY}):
        assert auto.client.post("/chat", json=data).status_code == 400
    auto.primary.assert_not_called()


def test_authorization_requires_explicit_empty_grants_and_no_context(auto):
    invalid = [
        {"context": {"stock_code": "600519"}}, {"strategies": ["inherited"]},
        {"capabilities": None}, {"capabilities": {"skillIds": []}},
        {"model": None}, {"request_id": None}, {"session_id": None},
        {"automatic_review": {"codex_model": PRIMARY}}, {"automatic_review": {"depth": 2}},
    ]
    invalid.extend({"capabilities": {**auto.body["capabilities"], key: ["grant"]}} for key in GRANTS)
    for changes in invalid:
        response = auto.client.post("/chat/stream", json={**auto.body, **changes})
        assert response.status_code == 422, changes
    assert auto.db.get_conversation_messages(auto.body["session_id"]) == []
    auto.primary.assert_not_called()
    auto.probe.assert_not_called()
    auto.review.assert_not_called()


@pytest.mark.parametrize("reason", ["server", "strategy", "missing_model", "wrong_route"])
def test_reject_before_acceptance_or_execution(auto, monkeypatch, reason):
    auto.body["automatic_review"] = {"codex_model": REVIEWER}
    if reason == "server":
        monkeypatch.setenv("ADMIN_ACCESS_MODE", "server")
    elif reason == "strategy":
        monkeypatch.setattr("src.services.assistant_strategy_service.AssistantStrategyService.prompt",
                            lambda self, session_id: "Private strategy")
    elif reason == "missing_model":
        auto.catalogue.return_value["models"].pop(REVIEWER)
    else:
        auto.catalogue.return_value["route"] = "api_key"
    assert auto.client.post("/chat/stream", json=auto.body).status_code == 409
    assert auto.db.get_conversation_messages(auto.body["session_id"]) == []
    auto.primary.assert_not_called()
    auto.probe.assert_not_called()
    auto.review.assert_not_called()


def test_two_status_checks_get_no_text_and_never_substitute_a_model(auto):
    event = _turn(auto)
    assert event["content"] == ANSWER and event["automatic_reviews"] == BLOCKED
    assert auto.probe.call_args_list == [call("claude_code"), call("workbuddy")]
    rows = _rows(auto, event)
    assert len(rows) == 2
    assert all(row["evidence"] == "" and row["receipt"]["submitted"] is False for row in rows)
    assert QUESTION not in json.dumps(rows) and ANSWER not in json.dumps(rows)
    assert auto.client.post("/chat/stream", json={**auto.body, "request_id": str(uuid4())}).status_code == 409
    auto.primary.assert_called_once()
    assert auto.primary.call_args.args[0].history_messages == []
    auto.review.assert_not_called()


@pytest.mark.parametrize("changed", ["session_id", "request_id"])
def test_concurrent_first_turn_claim_survives_replay_and_deletion(auto, changed):
    barrier = Barrier(2)

    def post(payload):
        with TestClient(auto.app) as browser:
            barrier.wait(timeout=5)
            return browser.post("/chat/stream", json=payload)

    payloads = [auto.body, {**auto.body, changed: str(uuid4())}]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(post, payloads))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = payloads[next(i for i, r in enumerate(responses) if r.is_success)]
    assert auto.db.delete_conversation_session(winner["session_id"]) == 2
    assert auto.client.post("/chat/stream", json=winner).status_code == 409
    auto.primary.assert_called_once()
    auto.review.assert_not_called()


def test_oversized_answer_requires_a_new_explicit_excerpt_instead_of_truncating(auto):
    auto.body["automatic_review"] = {"codex_model": REVIEWER}
    auto.primary.return_value.final_answer = "X" * 2001
    event = _turn(auto)
    assert event["content"] == auto.primary.return_value.final_answer
    assert event["automatic_reviews"][-1] == {
        "target": "codex_auto", "state": "blocked", "error_code": "excerpt_required",
    }
    assert all(not row["evidence"] for row in _rows(auto, event))
    auto.review.assert_not_called()


def test_one_independent_review_is_idempotent_and_only_status_survives_in_chat(auto):
    plan = {"codex_model": REVIEWER, "focus": "risk"}
    auto.body["automatic_review"] = plan
    event = _turn(auto)
    expected = [*BLOCKED, {"target": "codex_auto", "state": "completed", "error_code": None}]
    assert event["automatic_reviews"] == expected
    session = auto.body["session_id"]
    message_id = int(event["assistant_message_id"])
    repeated = agent_reviews.automatic_reviews(
        agent_reviews.AutomaticReview(**plan), session, message_id, PRIMARY, Event(),
    )
    assert repeated == expected
    auto.primary.assert_called_once()
    auto.review.assert_called_once()
    request = auto.review.call_args.args[0]
    assert request.model == REVIEWER and request.session_id != session and request.max_steps == 1
    assert not request.history_messages and request.stock_scope is None
    assert request.capability_manifest == {"toolIds": []} and QUESTION not in request.system_prompt
    assert json.loads(request.user_message) == {"excerpt": ANSWER}
    rows = _rows(auto, event)
    assert len(rows) == 3
    receipt = next(row["receipt"] for row in rows if row["target"] == "codex_auto")
    assert receipt["opinion"] == OPINION and receipt["focus"] == "risk"
    # Manual requests on the same message must not enter the automatic status list.
    assert auto.client.post("/reviews", json={
        "session_id": session, "message_id": message_id, "target": "manual",
        "request_id": str(uuid4()), "evidence": ANSWER,
    }).is_success
    messages = auto.db.get_conversation_messages(session)
    assert "automatic_reviews" not in messages[0] and messages[1]["automatic_reviews"] == expected
    assert auto.client.get(f"/chat/sessions/{session}").json()["messages"] == messages
    assert OPINION not in json.dumps(messages)
    assert all("automatic_reviews" not in row for row in auto.db.get_visible_conversation_messages(session))


@pytest.mark.parametrize("reason", ["model", "tools"])
def test_unverified_parent_retains_answer_but_never_authorizes_checks(auto, reason):
    auto.body["automatic_review"] = {"codex_model": REVIEWER}
    if reason == "model":
        auto.primary.return_value.model = "o1"
    else:
        auto.primary.return_value.tool_calls_log = [{"name": "unexpected"}]
    event = _turn(auto)
    assert event["content"] == ANSWER and event["review_check_failed"] is True
    assert _rows(auto, event) == []
    auto.probe.assert_not_called()
    auto.review.assert_not_called()


@pytest.mark.parametrize("reason,code", [
    ("mismatch", "unverified_review"), ("exception", "runtime_unavailable"), ("quota", "quota_exceeded"),
    ("echo", "unverified_review"),
])
def test_failed_reviewer_cannot_replace_or_append_to_the_original_answer(auto, reason, code):
    auto.body["automatic_review"] = {"codex_model": REVIEWER}
    if reason == "exception":
        auto.review.side_effect = RuntimeError(OPINION)
    elif reason == "quota":
        auto.review.return_value = AgentRunResult(success=False, error_code=code, error_message=OPINION)
    elif reason == "echo":
        auto.review.return_value.final_answer = "\n".join(ANSWER)
    else:
        auto.review.return_value.model = PRIMARY
    event = _turn(auto)
    assert event["success"] and event["content"] == ANSWER
    assert event["automatic_reviews"] == [*BLOCKED, {"target": "codex_auto", "state": "failed", "error_code": code}]
    assert all("opinion" not in row["receipt"] for row in _rows(auto, event))
    assert OPINION not in json.dumps(_rows(auto, event))
    assert auto.db.get_conversation_messages(auto.body["session_id"])[-1]["automatic_reviews"] == event["automatic_reviews"]
    auto.review.assert_called_once()


def test_stream_cancellation_stops_the_review_and_discards_a_late_reply(auto):
    auto.body["automatic_review"] = {"codex_model": REVIEWER}
    started = Event()

    def late_reply(request):
        started.set()
        request.cancel_event.wait(5)
        return _answer(REVIEWER, OPINION)

    auto.review.side_effect = late_reply
    with ThreadPoolExecutor(max_workers=1) as pool:
        stream = pool.submit(_turn, auto)
        assert started.wait(5)
        # The streaming client owns its event loop until the turn finishes.
        with TestClient(auto.app) as controls:
            assert controls.delete("/chat/sessions/" + auto.body["session_id"]).status_code == 409
            response = controls.post(f"/chat/stream/{auto.body['request_id']}/cancel")
        assert response.json()["accepted"] is True
        event = stream.result(timeout=10)
    assert event["content"] == ANSWER
    assert event["automatic_reviews"][-1]["state"] == "cancelled"
    assert OPINION not in json.dumps(_rows(auto, event))
    auto.review.assert_called_once()


def test_cancel_during_probe_leaves_no_missing_or_retryable_targets(auto):
    auto.body["automatic_review"] = {"codex_model": REVIEWER}

    def cancelled_probe(target):
        auto.primary.call_args.args[0].cancel_event.set()
        return {"target": target, "available": False, "error_code": "probe_timeout"}

    auto.probe.side_effect = cancelled_probe
    event = _turn(auto)
    auto.probe.assert_called_once_with("claude_code")
    auto.review.assert_not_called()
    rows = _rows(auto, event)
    assert {row["target"] for row in rows} == {"claude_code", "workbuddy", "codex_auto"}
    assert all(row["state"] == "cancelled" and row["receipt"]["submitted"] is False
               and not row["evidence"] for row in rows)
    assert auto.db.get_conversation_messages(auto.body["session_id"])[-1]["automatic_reviews"] == event["automatic_reviews"]


@pytest.mark.parametrize("plan, status", [
    ({"claude_code": True, "codex_model": REVIEWER}, 422),
    ({"workbuddy": True, "codex_model": REVIEWER}, 422),
    ({"claude_code": 1}, 422),
    ({"claude_code": True, "workbuddy": True}, 409),
    ({"workbuddy": True}, 409),
    ({"claude_code": True}, 409),
])
def test_external_requirement_never_becomes_a_primary_only_or_substitute_turn(auto, monkeypatch, plan, status):
    cli = agent_reviews.claude_subscription
    preflight = Mock(side_effect=cli.Refused("extra_usage_enabled"))
    review = Mock()
    monkeypatch.setattr(cli, "check_usage", preflight)
    monkeypatch.setattr(cli, "review_once", review)
    res = auto.client.post("/chat/stream", json={**auto.body, "automatic_review": plan})
    assert res.status_code == status
    if plan.get("workbuddy") and status == 409:
        checks = {"workbuddy": "billing_status_unavailable"}
        if plan.get("claude_code"):
            checks["claude_code"] = "metering_unverified"
            assert auto.probe.call_args_list == [call("claude_code", check_local=True), call("workbuddy")]
        assert res.json()["detail"]["checks"] == checks
    assert auto.db.get_conversation_messages(auto.body["session_id"]) == []
    assert preflight.call_count == int(plan == {"claude_code": True} and status == 409)
    auto.primary.assert_not_called()
    auto.review.assert_not_called()
    review.assert_not_called()


@pytest.mark.parametrize("condition", ["blocked", "verified", "quota_exhausted", "probe_failed"])
def test_explicit_subscription_check_accepts_no_content_and_creates_no_turn(auto, monkeypatch, condition):
    path = "/reviews/subscriptions/check"
    check = Mock()
    if condition == "quota_exhausted":
        check.side_effect = agent_reviews.claude_subscription.Refused(condition)
    if condition == "probe_failed":
        check.side_effect = OSError("private credential and paths")
    monkeypatch.setattr(agent_reviews.claude_subscription, "check_usage", check)
    original = auto.probe.side_effect
    auto.probe.side_effect = lambda target, **kw: {
        **original(target), "may_check_usage": target == "claude_code" and condition != "blocked",
    }
    assert auto.client.post(path, json={"message": QUESTION}).status_code == 422
    auto.probe.assert_not_called()
    response = auto.client.post(path, json={})
    assert response.status_code == 200 and "private" not in response.text
    first, second = response.json()
    assert auto.probe.call_args_list == [call("claude_code", check_local=True), call("workbuddy")]
    assert first["available"] is second["available"] is False
    assert check.call_count == int(condition != "blocked")
    if condition == "verified":
        assert first["usage_verified"] is True
    elif condition != "blocked":
        assert first["usage_verified"] is False and first["may_check_usage"] is False
        assert first["error_code"] == condition
    assert second["error_code"] == "billing_status_unavailable"
    assert auto.db.get_conversation_messages(auto.body["session_id"]) == []
    auto.primary.assert_not_called()
    auto.review.assert_not_called()


@pytest.mark.parametrize("with_review", [False, True])
def test_automatic_clients_bind_only_offline_checks_to_answer_and_never_repeat(auto, monkeypatch, with_review):
    if with_review:
        auto.body["automatic_review"] = {"codex_model": REVIEWER}
    hello = Mock(side_effect=[RuntimeError("PRIVATE"), "initialized"])
    monkeypatch.setattr("src.services.workbuddy_clients.check_embedded_client", hello)
    original = auto.probe.side_effect
    auto.probe.side_effect = lambda target: {
        **original(target),
        **({"clients": [{"edition": edition, "detected": True} for edition in ("cn", "global")]}
           if target == "workbuddy" else {}),
    }
    event = _turn(auto)
    assert event["automatic_reviews"][:2] == BLOCKED
    rows = _rows(auto, event)
    row = next(r for r in rows if r["target"] == "workbuddy")
    assert not row["evidence"] and row["receipt"]["submitted"] is False
    assert row["receipt"]["connection"]["offline_protocol"] == {"cn": "failed", "global": "initialized"}
    assert all(text not in json.dumps(row) for text in (QUESTION, ANSWER, "PRIVATE"))
    assert _rows(auto, event) == rows
    assert auto.client.post("/chat/stream", json=auto.body).status_code == 409
    assert hello.call_args_list == [call("cn"), call("global")]
    auto.primary.assert_called_once()
    assert auto.review.call_count == int(with_review)


def test_cancel_stops_remaining_offline_clients(monkeypatch):
    cancel = Event()
    results = Mock(side_effect=lambda _: cancel.set() or "initialized")
    monkeypatch.setattr("src.services.workbuddy_clients.check_embedded_client", results)
    status = {"clients": [{"edition": ed, "detected": True} for ed in ("cn", "global")]}
    assert agent_reviews._buddy_protocol(status, cancel) == {"cn": "initialized"}
    results.assert_called_once_with("cn")


def test_workbuddy_handshakes_grant_no_review_authority(auto, monkeypatch):
    hello = Mock(side_effect=["initialized", "timeout", "initialized", "initialized"])
    monkeypatch.setattr("src.services.workbuddy_clients.check_embedded_client", hello)
    original = auto.probe.side_effect
    auto.probe.side_effect = lambda target, **kw: {
        **original(target),
        **({"clients": [{"edition": edition, "detected": True} for edition in ("cn", "global")]}
           if target == "workbuddy" else {}),
    }
    assert auto.client.get("/reviews/connections").status_code == 200
    assert auto.client.post("/reviews/subscriptions/check", json={"prompt": "PRIVATE"}).status_code == 422
    hello.assert_not_called()
    check = auto.client.post("/reviews/subscriptions/check", json={}).json()[1]
    assert check["offline_protocol"] == {"cn": "initialized", "global": "timeout"}
    assert check["available"] is False and check["error_code"] == "billing_status_unavailable"
    plan = {"claude_code": True, "workbuddy": True}
    denied = auto.client.post("/chat/stream", json={**auto.body, "automatic_review": plan})
    assert denied.status_code == 409
    assert denied.json()["detail"]["workbuddy_protocol"] == {"cn": "initialized", "global": "initialized"}
    assert [item.args for item in hello.call_args_list] == [("cn",), ("global",)] * 2
    assert auto.db.get_conversation_messages(auto.body["session_id"]) == []
    auto.primary.assert_not_called()
    auto.review.assert_not_called()


def test_disconnect_during_claude_preflight_never_starts_a_turn(auto, monkeypatch):
    auto.body["automatic_review"] = {"claude_code": True}
    checking, disconnected = Event(), Event()
    cli = agent_reviews.claude_subscription
    reviewer = Mock()

    def preflight():
        checking.set()
        assert disconnected.wait(5)

    monkeypatch.setattr(cli, "check_usage", preflight)
    monkeypatch.setattr(cli, "review_once", reviewer)

    async def closed_browser(scope, receive, send):
        body_read = False

        async def receive_or_disconnect():
            nonlocal body_read
            if body_read:
                assert await asyncio.to_thread(checking.wait, 5)
                disconnected.set()
                return {"type": "http.disconnect"}
            frame = await receive()
            body_read = frame["type"] == "http.request" and not frame.get("more_body", False)
            return frame

        await auto.app(scope, receive_or_disconnect, send)

    with TestClient(closed_browser) as client:
        result = client.post("/chat/stream", json=auto.body)
    assert result.status_code == 409 and result.json()["detail"]["error"] == "request_cancelled"
    assert auto.db.get_conversation_messages(auto.body["session_id"]) == []
    auto.primary.assert_not_called()
    reviewer.assert_not_called()
    auto.body["automatic_review"] = {}
    assert _turn(auto)["content"] == ANSWER


def test_stop_during_claude_preflight_consumes_neither_first_turn_id(auto, monkeypatch):
    entered, release = Event(), Event()
    auto.body["automatic_review"] = {"claude_code": True}
    cancel_url = f"/chat/stream/{auto.body['request_id']}/cancel"

    def preflight():
        entered.set()
        assert release.wait(10)

    cli = agent_reviews.claude_subscription
    reviewer = Mock()
    monkeypatch.setattr(cli, "check_usage", preflight)
    monkeypatch.setattr(cli, "review_once", reviewer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        stream = pool.submit(auto.client.post, "/chat/stream", json=auto.body)
        try:
            assert entered.wait(5)
            with TestClient(auto.app) as controls:
                assert controls.post(cancel_url).json()["accepted"] is True
        finally:
            release.set()
        stopped = stream.result(timeout=5)
    assert stopped.status_code == 409 and stopped.json()["detail"]["error"] == "request_cancelled"
    assert auto.client.post(cancel_url).status_code == 404
    assert auto.db.get_conversation_messages(auto.body["session_id"]) == []
    auto.primary.assert_not_called()
    reviewer.assert_not_called()
    # Reuse the same session and request IDs for a newly authorized, check-only turn.
    auto.body["automatic_review"] = {}
    assert _turn(auto)["content"] == ANSWER
    auto.primary.assert_called_once()
    reviewer.assert_not_called()


def test_claude_stream_replay_rejected_before_usage_even_after_history_deletion(auto, monkeypatch):
    cli = agent_reviews.claude_subscription
    preflight = Mock(side_effect=[cli.Refused("usage_unavailable"), None])
    monkeypatch.setattr(cli, "check_usage", preflight)
    auto.body["automatic_review"] = {"claude_code": True}
    session = auto.body["session_id"]

    def respond(excerpt, instructions, cancel, before_send):
        before_send()
        return {"route": "claude_subscription", "isolation_verified": True, "extra_usage_disabled": True,
                "tool_count": 0, "opinion": OPINION, "model": "claude-sonnet-0-0"}

    reviewer = Mock(side_effect=respond)
    monkeypatch.setattr(cli, "review_once", reviewer)
    # A failed usage check must leave both IDs available for an explicit retry.
    denied = auto.client.post("/chat/stream", json=auto.body)
    assert denied.status_code == 409 and denied.json()["detail"]["error"] == "claude_subscription_unavailable"
    assert auto.db.get_conversation_messages(session) == []
    auto.primary.assert_not_called()
    reviewer.assert_not_called()
    result = _turn(auto)
    assert result["automatic_reviews"][0]["state"] == "completed"
    assert auto.client.post("/chat/stream", json=auto.body).status_code == 409
    assert auto.db.delete_conversation_session(session) == 2
    # Change one ID at a time, so either persisted fingerprint must suffice.
    for key in ("request_id", "session_id"):
        replay = {**auto.body, key: str(uuid4())}
        assert auto.client.post("/chat/stream", json=replay).status_code == 409
        assert auto.db.get_conversation_messages(replay["session_id"]) == []
    assert preflight.call_args_list == [call(), call()]
    auto.primary.assert_called_once()
    reviewer.assert_called_once()
    auto.review.assert_not_called()


@pytest.mark.parametrize("target,damage", [
    *(("claude_code", field) for field in (
        "missing:submitted", "missing:extra_usage_disabled", "missing:isolation_verified",
        "missing:tool_count", "missing:primary_model", "submitted", "extra_usage_disabled",
        "tool_count", "primary_model", "wrong-model", "wrong-route", "wrong-origin", "echo",
        "empty", "evidence", "digest", "parent", "parent-proof", "no-proof", "key", "malformed",
    )),
    *(("codex_auto", field) for field in (
        "missing:account_type", "missing:model_source", "missing:requested_model", "wrong-model",
        "wrong-route", "wrong-origin", "same-model", "echo", "error",
    )),
    ("workbuddy", "borrow-codex"),
])
def test_invalid_completed_review_never_publishes_in_detail_or_history(auto, monkeypatch, target, damage):
    def respond(excerpt, instructions, cancel, before_send):
        before_send()
        return {"route": "claude_subscription", "isolation_verified": True, "extra_usage_disabled": True,
                "tool_count": 0, "opinion": OPINION, "model": "claude-sonnet-0-0"}

    reviewer = Mock(side_effect=respond)
    monkeypatch.setattr(agent_reviews.claude_subscription, "check_usage", Mock())
    monkeypatch.setattr(agent_reviews.claude_subscription, "review_once", reviewer)
    auto.body["automatic_review"] = {"claude_code": True} if target == "claude_code" else {"codex_model": REVIEWER}
    event = _turn(auto)
    chat = auto.body["session_id"]
    message = int(event["assistant_message_id"])
    # A legitimate later turn must not invalidate the binding to the original answer.
    auto.db.save_conversation_message(chat, "user", "Follow up")
    original = next(row for row in _rows(auto, event) if row["target"] == target)
    if target != "workbuddy":
        assert original["state"] == "completed" and original["receipt"]["opinion"] == OPINION
    with auto.db.session_scope() as session:
        row = session.get(AgentReviewRecord, original["request_id"])
        data = json.loads(row.receipt)
        if damage == "borrow-codex":
            source = session.query(AgentReviewRecord).filter_by(session_id=chat, target="codex_auto").one()
            row.state, row.evidence, data = "completed", source.evidence, json.loads(source.receipt)
        elif damage.startswith("missing:"):
            data.pop(damage.split(":")[1])
        elif damage == "key":
            row.request_id = str(uuid4())
        elif damage == "parent":
            session.get(ConversationMessage, message).content = "Unrelated. " + ANSWER
        elif damage == "parent-proof":
            session.get(CodexChatReceipt, message).tool_count = 1
        elif damage == "no-proof":
            session.delete(session.get(CodexChatReceipt, message))
        elif damage == "digest":
            row.fingerprint = "f" * 64
        elif damage == "evidence":
            row.evidence = "Different evidence"
        elif damage == "same-model":
            data.update(model=PRIMARY, requested_model=PRIMARY)
        elif damage == "wrong-model":
            data["model"] = REVIEWER if target == "claude_code" else "claude-sonnet-0-0"
        elif damage == "wrong-route":
            data["route"] = "chatgpt_subscription" if target == "claude_code" else "claude_subscription"
        elif damage == "wrong-origin":
            data["origin"] = "codex_app_server" if target == "claude_code" else "claude_code"
        elif damage in ("echo", "empty"):
            data["opinion"] = "  " + ANSWER + " " if damage == "echo" else "  "
        elif damage == "error":
            data["error_code"] = "runtime_unavailable"
        elif damage != "malformed":
            data[damage] = REVIEWER if damage == "primary_model" else False
        row.receipt = "{" if damage == "malformed" else json.dumps(data)
        key = row.request_id
    bad = next(item for item in _rows(auto, event) if item["target"] == target)
    assert bad["state"] == "failed" and bad["evidence"] == ""
    assert bad["receipt"] == {"error_code": "unverified_review"}
    summary = auto.client.get(f"/chat/sessions/{chat}").json()["messages"][1]["automatic_reviews"]
    assert next(item for item in summary if item["target"] == target) == {
        "target": target, "state": "failed", "error_code": "unverified_review"}
    with auto.db.session_scope() as session:
        assert session.get(AgentReviewRecord, key).state == "completed"  # Read-only projection.
    assert reviewer.call_count + auto.review.call_count == 1
    auto.primary.assert_called_once()


@pytest.mark.parametrize("during_check", [False, True])
def test_claude_stream_checks_unclaimed_history_before_and_after_usage(auto, monkeypatch, during_check):
    session = auto.body["session_id"]
    auto.body["automatic_review"] = {"claude_code": True}

    def ordinary_turn():
        auto.db.save_conversation_message(session, "user", "Earlier message")

    if not during_check:
        ordinary_turn()
    preflight = Mock(side_effect=ordinary_turn if during_check else None)
    reviewer = Mock()
    monkeypatch.setattr(agent_reviews.claude_subscription, "check_usage", preflight)
    monkeypatch.setattr(agent_reviews.claude_subscription, "review_once", reviewer)
    assert auto.client.post("/chat/stream", json=auto.body).status_code == 409
    assert preflight.call_count == int(during_check)
    assert [m["content"] for m in auto.db.get_conversation_messages(session)] == ["Earlier message"]
    auto.primary.assert_not_called()
    reviewer.assert_not_called()
    auto.review.assert_not_called()


@pytest.mark.parametrize("mode,expected", [
    ("verified", "completed"), ("metering_changed", "blocked"), ("lost", "unknown"),
    ("invalid", "unknown"), ("cancelled", "cancelled"), ("echo", "unknown"),
])
def test_explicit_claude_only_one_bound_review_no_history_no_retry(auto, monkeypatch, mode, expected):
    cli = agent_reviews.claude_subscription
    preflight = Mock()
    monkeypatch.setattr(cli, "check_usage", preflight)
    auto.body["automatic_review"] = {"claude_code": True, "focus": "risk"}

    def respond(excerpt, instructions, cancel, before_send):
        if mode == "metering_changed":
            raise cli.Refused("extra_usage_enabled")
        before_send()
        if mode == "lost":
            raise TimeoutError(QUESTION)
        if mode == "cancelled":
            cancel.set()
        return {"route": "claude_subscription", "isolation_verified": True, "extra_usage_disabled": True,
                "tool_count": int(mode == "invalid"), "opinion": excerpt if mode == "echo" else OPINION,
                "model": "claude-sonnet-0-0"}
    reviewer = Mock(side_effect=respond)
    monkeypatch.setattr(cli, "review_once", reviewer)
    result = _turn(auto)
    assert result["success"] and result["content"] == ANSWER
    rows = _rows(auto, result)
    record = next(row for row in rows if row["target"] == "claude_code")
    assert record["state"] == expected
    assert record["receipt"]["origin"] == "claude_code"
    assert (record["receipt"].get("opinion") == OPINION) == (mode == "verified")
    assert QUESTION not in json.dumps(rows)
    if mode == "metering_changed":
        assert not record["evidence"] and record["receipt"]["submitted"] is False
    elif mode in ("lost", "invalid", "echo"):
        assert record["receipt"]["submitted"] is None
        assert "opinion" not in record["receipt"]
    if mode != "verified":
        assert OPINION not in json.dumps(rows)
    session = auto.body["session_id"]
    saved = auto.db.get_conversation_messages(session)
    assert len(saved) == 2 and OPINION not in json.dumps(saved)
    assert saved[1]["automatic_reviews"] == result["automatic_reviews"]
    again = agent_reviews.automatic_reviews(
        agent_reviews.AutomaticReview(**auto.body["automatic_review"]), session, int(result["assistant_message_id"]),
        PRIMARY, Event(),
    )
    assert again == result["automatic_reviews"]
    auto.primary.assert_called_once()
    preflight.assert_called_once_with()
    auto.review.assert_not_called()
    reviewer.assert_called_once()
    excerpt, instructions, _, _ = reviewer.call_args.args
    assert excerpt == ANSWER and QUESTION not in instructions and "风险" in instructions
