"""A Codex request may neither switch models nor use a configured API fallback."""
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.agent.codex_agent_backend import CodexAgentBackend
from src.agent.codex_app_server_transport import CodexAppServerTransport, TurnResult
from src.agent.codex_research import ACTIVE_CODEX_RESEARCH
from src.agent.tool_surface import ToolSurface
from src.agent.tools.execution import ToolAccessContext
from tests.test_agent_backend import _FakeTransport, _request
from tests.test_workspace_service import _empty_bindings, _task_payload, workspace  # noqa: F401


def test_pinned_turn_rejects_rerouting_and_preserves_actual_receipt(monkeypatch):
    monkeypatch.setattr("src.agent.codex_agent_backend.build_hardened_command", lambda **kwargs: ["codex"])

    class Rerouted(_FakeTransport):
        def run_turn(self, *args, **kwargs):
            return TurnResult(turn_id="turn-1", final_text="unexpected response", model="gpt-5-mini")

    backend = CodexAgentBackend(ToolSurface.empty(), SimpleNamespace(), transport_factory=Rerouted)
    failed = backend.run(_request(model="gpt-5.4", capability_manifest={"toolIds": []}))
    assert not failed.success and not failed.final_answer and not failed.messages
    assert failed.error_code == "model_unavailable"
    assert failed.model == "gpt-5-mini" and failed.diagnostics["requested_model"] == "gpt-5.4"
    assert failed.total_steps == 1 and failed.diagnostics["route"] == "chatgpt_subscription"
    # No explicit model means that a provider's choice may be accepted and displayed.
    allowed = backend.run(_request(capability_manifest={"toolIds": []}))
    assert allowed.success and allowed.model == "gpt-5-mini"


def test_codex_default_is_not_replaced_by_api_during_queue(workspace, monkeypatch):
    monkeypatch.setenv("ADMIN_ACCESS_MODE", "local")
    task = workspace.create_task(_task_payload(
        "research", subject={"stock": "600519"}, config={"strategyVersionId": 1},
        capabilities=_empty_bindings(toolIds=["run_stock_research"]),
    ))
    config = SimpleNamespace(agent_backend="codex_app_server", agent_orchestrator_timeout_s=10)
    with patch("src.services.workspace_service._WORKERS") as workers, \
         patch("src.services.workspace_service.get_config", return_value=config), \
         patch("src.agent.tools.workflow_tools.execute_research_workflow", return_value={"status": "failed"}) as flow, \
         patch("src.agent.factory.build_agent_chat_executor") as executor:
        run = workspace.create_run(task["id"])
        config.agent_backend = "litellm"
        function, *args = workers.submit.call_args.args
        function(*args)
        completed = workspace.get_run(run["id"])
    flow.assert_not_called()
    executor.assert_not_called()
    assert completed["status"] == "failed" and completed["errorCode"] == "subscription_required"


def test_codex_screening_candidate_uses_only_codex_for_stock_report(workspace):
    task = _task_payload("screening", config={"deepResearchCount": 1, "deepResearchVersionId": 1})
    task["workflowResult"] = {"result": {"candidates": [{"code": "600519"}]}}
    config = SimpleNamespace(agent_backend="codex_app_server", agent_orchestrator_timeout_s=10)
    seen = []

    def workflow(version, purpose, inputs, **kwargs):
        binding = ACTIVE_CODEX_RESEARCH.get()
        seen.append(binding is not None and inputs.get("portfolioContext") == {})
        if binding:
            binding.receipt.update(model="gpt-5.4", agentBackend="codex_app_server",
                                   isolationVerified=True, route="chatgpt_subscription")
        return {"status": "success", "contract": "ResearchReport", "result": {"summary": "primary"}}

    with patch("src.services.workspace_service.get_config", return_value=config), \
         patch("src.agent.tools.workflow_tools.execute_research_workflow", side_effect=workflow), \
         patch.object(workspace, "_store_artifact"), patch.object(workspace, "_set_run_stage"):
        result = workspace._research_screening_candidates("test", task, Event(), [])
    assert seen == [True]
    assert ACTIVE_CODEX_RESEARCH.get() is None
    assert result["candidateResearch"][0]["reportReceipt"]["model"] == "gpt-5.4"


def test_conflicting_turn_metadata_cannot_hide_reroute(monkeypatch):
    client = CodexAppServerTransport(
        ["fake"], tool_surface=ToolSurface.empty(), tool_context=ToolAccessContext(),
    )
    try:
        with patch.object(client, "request", return_value={"turn": {"id": "turn-1"}}):
            for method, values in [
                ("model/rerouted", {"toModel": "gpt-5-mini"}),
                ("item/completed", {"item": {"type": "agentMessage", "text": "different model"}}),
                ("turn/completed", {"turn": {"id": "turn-1", "status": "completed", "model": "gpt-5.4"}}),
            ]:
                client._route_message({"method": method, "params": {
                    "threadId": "thread-1", "turnId": "turn-1", **values,
                }})
            receipt = client.run_turn("thread-1", "test")
            assert receipt.rerouted and receipt.model == "gpt-5.4"
    finally:
        client.close()

    monkeypatch.setattr("src.agent.codex_agent_backend.build_hardened_command", lambda **kwargs: ["codex"])
    monkeypatch.setattr(_FakeTransport, "run_turn", lambda *a, **kw: receipt)
    backend = CodexAgentBackend(ToolSurface.empty(), SimpleNamespace(), transport_factory=_FakeTransport)
    result = backend.run(_request(model="gpt-5.4", capability_manifest={"toolIds": []}))
    assert not result.success and result.error_code == "model_unavailable" and not result.final_answer


@pytest.mark.parametrize("kind", ["research", "screening"])
def test_codex_default_interpretation_does_not_follow_changed_backend(workspace, kind):
    task = _task_payload(
        kind, runContext={"requestedBackend": "codex_app_server"},
        workflowResult={"status": "success", "result": {"summary": "verified evidence"}},
    )
    with patch("src.services.workspace_service.get_config", return_value=SimpleNamespace(agent_backend="litellm")), \
         patch("src.agent.factory.build_agent_chat_executor", side_effect=AssertionError):
        result = workspace._call_agent("id", "interpret", task, Event(), [], "")
    assert not result.success and result.error_code == "subscription_required"


def test_codex_candidate_missing_receipt_cannot_appear_as_success(workspace):
    task = _task_payload(
        "screening", config={"deepResearchCount": 1, "deepResearchVersionId": 1},
        runContext={"requestedBackend": "codex_app_server"},
        workflowResult={"result": {"candidates": [{"code": "600519"}]}},
    )
    stale = {"status": "success", "contract": "ResearchReport", "result": {"summary": "must be rejected"}}
    config = SimpleNamespace(agent_backend="codex_app_server", agent_orchestrator_timeout_s=10)
    with patch("src.services.workspace_service.get_config", return_value=config), \
         patch("src.agent.tools.workflow_tools.execute_research_workflow", return_value=stale), \
         patch.object(workspace, "_store_artifact"), patch.object(workspace, "_set_run_stage"):
        result = workspace._research_screening_candidates("id", task, Event(), [])
    assert result["candidateResearch"][0]["report"]["status"] == "failed"
    assert "must be rejected" not in str(result["candidateResearch"])
    assert ACTIVE_CODEX_RESEARCH.get() is None


def test_screening_does_not_launch_research_when_codex_is_disabled(workspace):
    task = _task_payload(
        "screening", config={"deepResearchCount": 1, "deepResearchVersionId": 1},
        runContext={"requestedBackend": "codex_app_server"},
        workflowResult={"result": {"candidates": [{"code": "600519"}]}},
    )
    disabled = SimpleNamespace(
        agent_backend="codex_app_server", _agent_mode_explicit=True, agent_mode=False,
        agent_orchestrator_timeout_s=60, agent_arch="single",
    )
    with patch("src.services.workspace_service.get_config", return_value=disabled), \
         patch("src.agent.tools.workflow_tools.execute_research_workflow", return_value={"status": "failed"}) as flow, \
         patch.object(workspace, "_store_artifact"), patch.object(workspace, "_set_run_stage"):
        result = workspace._research_screening_candidates("id", task, Event(), [])
    flow.assert_not_called()
    assert result["candidateResearch"][0]["report"]["status"] == "failed"
    assert ACTIVE_CODEX_RESEARCH.get() is None


@pytest.mark.parametrize("code", ["usageLimitExceeded", "login_required", "timeout"])
def test_unavailable_codex_never_falls_back_to_litellm(code):
    from src.agent.codex_app_server_transport import CodexAppServerError
    from src.agent.codex_research import CodexResearch, build_research_analyzer
    from src.llm.generation_backend import GenerationError

    attempts = []

    class OutOfBudget(_FakeTransport):
        def run_turn(self, *args, **kwargs):
            attempts.append(True)
            raise CodexAppServerError(code, "service unavailable", turn_started=True)

    runtime = SimpleNamespace(agent_backend="codex_app_server", agent_orchestrator_timeout_s=15)
    backend = CodexAgentBackend(ToolSurface.empty(), runtime, transport_factory=OutOfBudget)
    binding = CodexResearch("gpt-5.4", Event())
    with (
        patch("src.analyzer.GeminiAnalyzer._init_litellm", side_effect=AssertionError),
        patch("src.analyzer.GeminiAnalyzer._call_litellm", side_effect=AssertionError),
        patch("src.agent.codex_agent_backend.CodexAgentBackend", return_value=backend),
        patch("src.agent.codex_agent_backend.build_hardened_command", return_value=["codex"]),
    ):
        analyzer = build_research_analyzer(binding, runtime, [])
        with pytest.raises(GenerationError) as exc:
            analyzer._call_litellm("synthetic", {})
    assert not exc.value.fallbackable
    assert attempts == [True]
    assert binding.receipt["errorCode"]
    assert binding.receipt["route"] == "chatgpt_subscription"
    assert not binding.verified()


@pytest.mark.parametrize("info, expected", [
    ("usageLimitExceeded", "usage_limit"), ("sessionBudgetExceeded", "usage_limit"),
    ("rateLimitExceeded", "rate_limit"), ("modelNotFound", "model_unavailable"),
    ("unauthorized", "login_required"), ("other", "unknown_backend_error"),
])
def test_failed_subscription_turn_is_not_retried_or_routed_to_an_api(info, expected):
    from src.agent.codex_app_server_transport import CodexAppServerError
    client = CodexAppServerTransport(
        ["fake"], tool_surface=ToolSurface.empty(), tool_context=ToolAccessContext(),
    )
    try:
        with patch.object(client, "request", return_value={"turn": {"id": "t"}}) as start:
            client._route_message({"method": "turn/completed", "params": {
                "threadId": "thread", "turn": {"id": "t", "status": "failed",
                                               "error": {"codexErrorInfo": info, "message": "private detail"}},
            }})
            with pytest.raises(CodexAppServerError) as failure:
                client.run_turn("thread", "example", timeout=1)
            assert failure.value.code == expected and failure.value.turn_started
            assert CodexAgentBackend._normalize_error_code(expected) == expected
            assert start.call_count == 1
    finally:
        client.close()


@pytest.mark.parametrize("turn_model, source", [(None, "thread"), ("gpt-5.4", "turn")])
def test_model_receipt_distinguishes_thread_from_turn(turn_model, source):
    client = CodexAppServerTransport(
        ["fake"], tool_surface=ToolSurface.empty(), tool_context=ToolAccessContext(),
    )
    try:
        with patch.object(client, "request", return_value={"turn": {"id": "t"}}):
            client._thread_metadata["thread"] = {"model": "gpt-5.4"}
            client._route_message({"method": "turn/completed", "params": {
                "threadId": "thread", "turn": {"id": "t", "status": "completed", "model": turn_model},
            }})
            result = client.run_turn("thread", "example", timeout=1)
            assert result.model == "gpt-5.4" and result.model_source == source
    finally:
        client.close()
