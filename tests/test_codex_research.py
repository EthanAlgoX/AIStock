"""Pinned Codex research must never switch to a billable generation path."""
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.agent.agent_backend import AgentRunResult
from src.agent.codex_research import ACTIVE_CODEX_RESEARCH, CodexResearch, build_research_analyzer
from src.agent.executor import AgentResult
from src.llm.generation_backend import GenerationError
from tests.test_workspace_service import _ImmediateExecutor, _empty_bindings, _task_payload, workspace  # noqa: F401


def test_subscription_report_uses_pinned_model_no_tools_no_fallback():
    binding = CodexResearch("gpt-5", Event())
    config = SimpleNamespace(agent_backend="codex_app_server", agent_orchestrator_timeout_s=10)
    result = AgentRunResult(
        success=True, final_answer="verified answer", backend="codex_app_server", model="gpt-5",
        diagnostics={"route": "chatgpt_subscription", "isolation_verified": True},
    )
    with patch("src.analyzer.GeminiAnalyzer._init_litellm", side_effect=AssertionError), \
         patch("src.agent.codex_agent_backend.CodexAgentBackend.run", return_value=result) as run:
        analyzer = build_research_analyzer(binding, config, [])
        assert analyzer.is_available()
        validate = Mock()
        assert analyzer._call_litellm("probe", {}, system_prompt="instructions", response_validator=validate) == (
            "verified answer", "gpt-5", {})
        request = run.call_args.args[0]
        assert request.capability_manifest == {"toolIds": []}
        assert request.history_messages == [] and request.model == "gpt-5"
        assert request.cancel_event is binding.cancel_event
        validate.assert_called_once_with("verified answer")
        assert binding.receipt["model"] == "gpt-5" and binding.receipt["route"] == "chatgpt_subscription"
        result.success, result.error_code = False, "login_required"
        with pytest.raises(GenerationError) as error:
            analyzer._call_litellm("probe", {})
        assert not error.value.fallbackable and binding.receipt["errorCode"] == "login_required"


def test_model_pin_rejects_changed_backend_before_either_turn(workspace):
    task = _task_payload("research", runContext={"requestedModel": "gpt-5"}, config={"strategyVersionId": 1})
    with patch("src.services.workspace_service.get_config", return_value=SimpleNamespace(agent_backend="litellm")), \
         patch("src.agent.factory.build_agent_chat_executor", side_effect=AssertionError), \
         patch("src.agent.tools.workflow_tools.execute_research_workflow", side_effect=AssertionError):
        assert workspace._execute_agent_task("id", task, Event())["errorCode"] == "subscription_required"
        task["workflowResult"] = {"contract": "ResearchReport"}
        result = workspace._call_agent("id", "interpret", task, Event(), [], "")
        assert not result.success and result.error_code == "subscription_required"


def test_report_survives_failed_interpretation_and_binding_is_reset(workspace, monkeypatch):
    monkeypatch.setenv("ADMIN_ACCESS_MODE", "local")
    task = workspace.create_task(_task_payload(
        "research", subject={"stock": "600519"}, config={"strategyVersionId": 1},
        capabilities=_empty_bindings(toolIds=["run_stock_research"]),
    ))
    config = SimpleNamespace(agent_backend="codex_app_server", agent_orchestrator_timeout_s=10)
    status = {"available": True, "isolation_verified": True, "route": "chatgpt_subscription", "models": {"gpt-5": True}}

    def workflow(version, purpose, inputs, **kwargs):
        assert inputs["portfolioContext"] == {}
        binding = ACTIVE_CODEX_RESEARCH.get()
        assert binding.model == "gpt-5"
        binding.receipt.update(requestedModel="gpt-5", model="gpt-5", agentBackend="codex_app_server",
                               isolationVerified=True, route="chatgpt_subscription")
        return {"status": "success", "contract": "ResearchReport", "result": {"summary": "primary"}}

    executor = SimpleNamespace(
        backend=SimpleNamespace(backend_id="codex_app_server"),
        chat=Mock(return_value=AgentResult(success=False, error="timeout", error_code="timeout", backend="codex_app_server")),
    )
    with patch("src.services.workspace_service._WORKERS", _ImmediateExecutor()), \
         patch("src.services.workspace_service.get_config", return_value=config), \
         patch("src.services.agent_backend_status_service.AgentBackendStatusService.chat_snapshot", return_value=status), \
         patch("src.agent.tools.workflow_tools.execute_research_workflow", side_effect=workflow), \
         patch("src.agent.factory.build_agent_chat_executor", return_value=executor) as build:
        run = workspace.create_run(task["id"], execution_model="gpt-5", expected_version=task["version"])
        run = workspace.get_run(run["id"])
    assert ACTIVE_CODEX_RESEARCH.get() is None
    assert run["status"] == "failed", run
    assert [item["type"] for item in run["artifacts"]] == ["ResearchReport"], run
    assert run["resultSummary"]["reportReceipt"]["model"] == "gpt-5"
    assert run["resultSummary"]["interpretationFailed"] is True
    assert executor.model == "gpt-5"
    assert build.call_args.kwargs["tool_ids"] == [] and build.call_args.kwargs["external_tools"] == []


def test_failed_immutable_report_keeps_pipeline_error_without_relaxing_success_schema():
    from src.services.strategy_kernel_executor_service import StrategyKernelExecutorService, StrategyKernelExecutionError
    from src.strategy_kernels.catalog import builtin_package

    package = builtin_package(
        "单股研究策略", purpose="research_report", output_contract="ResearchReport", timeframe="1d", run_interval="1d",
    )
    executor = StrategyKernelExecutorService(Mock(get_version=Mock(return_value={"strategyPackage": package})))
    payload = {"inputs": {"symbol": "600519", "portfolioContext": {}}}
    with patch("src.services.analysis_service.AnalysisService") as service:
        service.return_value.analyze_stock.return_value = None
        service.return_value.last_error = "本轮订阅不可用"
        response = executor.execute(1, payload)
    assert response["reasonCode"] == "RESEARCH_PIPELINE_FAILED"
    assert response["result"] is None and response["message"] == "本轮订阅不可用"
    with patch.object(executor, "_execute_builtin", return_value={
        "contract": "ResearchReport", "status": "success", "dataCoverage": {}, "warnings": [],
    }), pytest.raises(StrategyKernelExecutionError):
        executor.execute(1, payload)
