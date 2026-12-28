"""Per-run Codex binding for the trusted single-stock pipeline, never global config."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
import threading
from typing import Optional

@dataclass
class CodexResearch:
    model: Optional[str]
    cancel_event: threading.Event
    receipt: dict = field(default_factory=dict)

    def verified(self) -> bool:
        from src.agent.codex_capabilities import safe_model

        actual = safe_model(self.receipt.get("model"))
        return bool(actual and (self.model is None or self.model == actual)
                    and self.receipt.get("agentBackend") == "codex_app_server"
                    and self.receipt.get("route") == "chatgpt_subscription"
                    and self.receipt.get("isolationVerified") is True
                    and not self.receipt.get("errorCode"))


ACTIVE_CODEX_RESEARCH: ContextVar[Optional[CodexResearch]] = ContextVar("codex_research", default=None)


def build_research_analyzer(binding, config, skills):
    from src.agent.agent_backend import AgentRunRequest
    from src.agent.codex_agent_backend import CodexAgentBackend
    from src.agent.tool_surface import ToolSurface
    from src.analyzer import GeminiAnalyzer
    from src.llm.generation_backend import GenerationError, GenerationErrorCode

    class SubscriptionAnalyzer(GeminiAnalyzer):
        # Keep the stock pipeline's prompt, schema validation, data and report
        # persistence. Replace its entire inference entry point, including retry
        # routing. A failed turn must never call the default generation backend.
        def _init_litellm(self):
            return None

        def _resolve_generation_backend_config(self):
            # Reuse the analyzer's local transport redaction and logging policy.
            return "codex_cli", None

        def get_generation_backend_config_error(self):
            return None

        def _call_litellm(self, prompt, generation_config, *, system_prompt=None,
                           response_validator=None, **kwargs):
            result = CodexAgentBackend(ToolSurface.empty(), config).run(AgentRunRequest(
                system_prompt=system_prompt or "", history_messages=[], user_message=prompt,
                session_id="codex-research", stock_scope=None, max_steps=1,
                max_wall_clock_seconds=config.agent_orchestrator_timeout_s,
                cancel_event=binding.cancel_event, capability_manifest={"toolIds": []},
                model=binding.model,
            ))
            binding.receipt.update(
                requestedModel=binding.model, model=result.model or None, agentBackend=result.backend,
                route=result.diagnostics.get("route"), errorCode=result.error_code,
                modelSource=result.diagnostics.get("model_source"),
                isolationVerified=result.diagnostics.get("isolation_verified", False),
            )
            if not result.success or not binding.verified():
                if not binding.receipt["errorCode"]:
                    binding.receipt["errorCode"] = "subscription_required"
                raise GenerationError(
                    GenerationErrorCode.CAPABILITY_UNSUPPORTED, "subscription", False, False, "codex_app_server"
                )
            if response_validator:
                response_validator(result.final_answer)
            # Usage has already been recorded by CodexAgentBackend.
            return result.final_answer, result.model, {}

    return SubscriptionAnalyzer(config=config, skills=skills)
