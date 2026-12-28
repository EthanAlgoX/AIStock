# -*- coding: utf-8 -*-
"""
Agent API endpoints.
"""

import asyncio
import json
import logging
import threading
from contextvars import copy_context
from functools import partial
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from api.deps import get_agent_chat_session_service
from api.v1.endpoints.agent_reviews import (
    AutomaticReview, automatic_reviews, check_claude_before_primary, isolate_automatic_turn, reserve_automatic_review,
    router as reviews_router, validate_automatic_review,
)
from api.v1.schemas.system_config import AgentBackendStatusResponse
from src.config import get_config
from src.services.agent_chat_session_service import AgentChatSessionService
from src.services.agent_model_service import list_agent_model_deployments
from src.services.member_service import current_member


def _stream_key(request_id):
    member = current_member()
    return (member['id'], request_id) if member else request_id

# Tool name -> Chinese display name mapping
TOOL_DISPLAY_NAMES: Dict[str, str] = {
    "get_realtime_quote":         "获取实时行情",
    "get_daily_history":          "获取历史K线",
    "get_portfolio_snapshot":     "读取组合快照",
    "get_chip_distribution":      "分析筹码分布",
    "get_analysis_context":       "获取分析上下文",
    "get_stock_info":             "获取股票基本面",
    "search_stock_news":          "搜索股票新闻",
    "search_comprehensive_intel": "搜索综合情报",
    "analyze_trend":              "分析技术趋势",
    "calculate_ma":               "计算均线系统",
    "get_volume_analysis":        "分析量能变化",
    "analyze_pattern":            "识别K线形态",
    "get_market_indices":         "获取市场指数",
    "get_sector_rankings":        "分析行业板块",
    "screen_stock_universe":      "运行股票池筛选",
    "get_skill_backtest_summary": "获取技能回测概览",
    "get_strategy_backtest_summary": "获取策略回测概览",
    "get_stock_backtest_summary": "获取个股回测数据",
}

logger = logging.getLogger(__name__)

router = APIRouter()
router.include_router(reviews_router)

_ACTIVE_CANCELLABLE_STREAMS: Dict[str, threading.Event] = {}
_ACTIVE_STREAM_SESSIONS = {}
_ACTIVE_CANCELLABLE_STREAMS_LOCK = threading.Lock()

class ChatRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    message: str
    model: Optional[str] = Field(default=None, min_length=1, max_length=96, pattern=r"^[a-z0-9._-]+$")
    session_id: Optional[str] = None
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    skills: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("skills", "strategies"),
    )
    context: Optional[Dict[str, Any]] = None  # Previous analysis context for data reuse
    capabilities: Optional[Dict[str, Any]] = None
    automatic_review: Optional[AutomaticReview] = None

    @property
    def effective_skills(self) -> Optional[List[str]]:
        """Return skill ids from the unified request shape."""
        if isinstance(self.capabilities, dict) and isinstance(self.capabilities.get("skillIds"), list):
            return [str(item) for item in self.capabilities["skillIds"]]
        return self.skills


def _build_agent_chat_context(request: ChatRequest, config, skills: Optional[List[str]]) -> Dict[str, Any]:
    """Build the shared context contract for regular and streaming Agent Chat."""
    context = dict(request.context or {})
    context.pop("skills", None)
    context.pop("strategies", None)
    context.pop("strategy_authoring_prompt", None)
    if request.session_id:
        from src.services.assistant_strategy_service import AssistantStrategyService
        authoring_prompt = AssistantStrategyService().prompt(request.session_id)
        if authoring_prompt:
            context["strategy_authoring_prompt"] = authoring_prompt

    if skills is not None:
        context["skills"] = skills
    from src.agent.agent_backend import resolve_agent_backend_id
    from src.services.workspace_service import WorkspaceService

    workspace = WorkspaceService()
    capability_input = request.capabilities
    if capability_input is None and resolve_agent_backend_id(config) == "external_runtime":
        capability_input = workspace.capability_catalog()["defaults"]["chat"]
    if capability_input is not None:
        bindings = workspace.validate_bindings(capability_input)
        context["capability_manifest"] = workspace._capability_manifest(bindings)
    report_language = context.get("report_language")
    if report_language is None or (isinstance(report_language, str) and not report_language.strip()):
        context["report_language"] = config.report_language
    return context


class ChatResponse(BaseModel):
    success: bool
    content: str
    session_id: str
    error: Optional[str] = None


class SkillInfo(BaseModel):
    id: str
    name: str
    description: str

class SkillsResponse(BaseModel):
    skills: List[SkillInfo]
    default_skill_id: str = ""


class StrategiesResponse(BaseModel):
    strategies: List[SkillInfo]
    default_strategy_id: str = ""


class AgentModelDeployment(BaseModel):
    deployment_id: str
    model: str
    provider: str
    source: str
    api_base: Optional[str] = None
    deployment_name: Optional[str] = None
    is_primary: bool = False
    is_fallback: bool = False


class AgentModelsResponse(BaseModel):
    models: List[AgentModelDeployment]


@router.get("/models", response_model=AgentModelsResponse)
async def get_agent_models():
    """Get configured Agent model deployments for frontend selection."""
    config = get_config()
    from src.agent.agent_backend import AgentBackendConfigError, resolve_agent_backend_id

    try:
        selected_backend = resolve_agent_backend_id(config)
    except AgentBackendConfigError:
        return AgentModelsResponse(models=[])
    if selected_backend == "codex_app_server":
        snapshot = await asyncio.to_thread(_get_agent_chat_status, config)
        return AgentModelsResponse(models=[
            AgentModelDeployment(deployment_id=name, model=name, provider=selected_backend,
                                 source="codex", is_primary=primary)
            for name, primary in (snapshot.get("models") or {}).items()
        ] if snapshot["available"] else [])
    if selected_backend == "external_runtime":
        return AgentModelsResponse(models=[])
    return AgentModelsResponse(
        models=[AgentModelDeployment(**item) for item in list_agent_model_deployments(config)]
    )


class AgentChatStatusResponse(AgentBackendStatusResponse):
    account_type: Optional[str] = None
    route: Optional[str] = None
    isolation_verified: Optional[bool] = None
    model_count: Optional[int] = None


@router.get("/status", response_model=AgentChatStatusResponse, response_model_exclude_unset=True)
async def get_agent_status(refresh: bool = False):
    """Return the current effective Chat backend status for the Chat page."""
    payload = await asyncio.to_thread(_get_agent_chat_status, get_config(), refresh=refresh)
    return _agent_status_response(payload)


def _agent_status_response(payload: Dict[str, Any]) -> AgentBackendStatusResponse:
    metadata = {key: payload[key] for key in ("account_type", "route", "isolation_verified", "model_count")
                if key in payload}
    response_type = AgentChatStatusResponse if metadata else AgentBackendStatusResponse
    return response_type(
        **metadata,
        backend=payload["backend"],
        available=payload["available"],
        experimental=payload["experimental"],
        version=payload.get("version"),
        error_code=payload.get("error_code"),
        message=payload.get("message"),
    )


def _build_skills_response(config) -> SkillsResponse:
    from src.agent.factory import get_skill_manager
    from src.agent.skills.defaults import get_primary_default_skill_id

    skill_manager = get_skill_manager(config)
    available_skills = sorted(
        [
            skill
            for skill in skill_manager.list_skills()
            if getattr(skill, "user_invocable", True)
        ],
        key=lambda skill: (
            int(getattr(skill, "default_priority", 100)),
            skill.display_name,
            skill.name,
        ),
    )
    enabled_skill_ids = {skill.name for skill in available_skills}
    custom_skills: List[SkillInfo] = []
    try:
        from src.services.workspace_service import WorkspaceService

        workspace_skills = WorkspaceService().list_skills()
        enabled_skill_ids = {
            str(item["id"])
            for item in workspace_skills
            if item.get("enabled")
        }
        known_builtin = {skill.name for skill in available_skills}
        custom_skills = [
            SkillInfo(id=item["id"], name=item["name"], description=item["description"])
            for item in workspace_skills
            if not item["builtIn"] and item["enabled"] and item["id"] not in known_builtin
        ]
    except Exception as exc:  # Capability catalog failure must not break core Chat.
        logger.warning("Unable to apply workspace Skill catalog to Chat: %s", exc)
    enabled_builtin_skills = [
        skill for skill in available_skills if skill.name in enabled_skill_ids
    ]
    skills = [
        SkillInfo(id=skill.name, name=skill.display_name, description=skill.description)
        for skill in enabled_builtin_skills
    ]
    skills.extend(custom_skills)
    return SkillsResponse(
        skills=skills,
        default_skill_id=get_primary_default_skill_id(enabled_builtin_skills),
    )


@router.get("/skills", response_model=SkillsResponse)
async def get_skills():
    """
    Get available agent strategy skills.
    """
    return _build_skills_response(get_config())


@router.get("/strategies", response_model=StrategiesResponse, include_in_schema=False)
async def get_strategies():
    """Compatibility alias for legacy clients."""
    payload = _build_skills_response(get_config())
    return StrategiesResponse(
        strategies=payload.skills,
        default_strategy_id=payload.default_skill_id,
    )

@router.post("/chat", response_model=ChatResponse)
async def agent_chat(
    request: ChatRequest,
    session_service: AgentChatSessionService = Depends(get_agent_chat_session_service),
):
    """
    Chat with the AI Agent without progress events.

    Codex Agent callers must use ``/chat/stream``, which provides progress
    events and request cancellation. The default LiteLLM Agent keeps this
    endpoint's existing behavior.
    """
    config = get_config()
    backend_id = _select_agent_chat_backend(config)
    if backend_id == "codex_app_server" or request.automatic_review is not None or request.model is not None:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "capability_unsupported",
                "message": "Codex Agent requires the Chat interface with progress and stop support",
            },
        )
    
    session_id = request.session_id or str(uuid.uuid4())
    
    try:
        skill_selection = session_service.resolve_skill_selection(
            config,
            session_id,
            request.effective_skills,
        )
        skills = skill_selection.effective_skill_ids
        selected_skill_ids = skill_selection.selected_skill_ids_update
        executor = (
            _build_executor(config, skills or None)
            if request.capabilities is None
            else _build_executor(config, skills or None, request.capabilities)
        )

        ctx = _build_agent_chat_context(request, config, skills)

        # Offload the blocking call to a thread to avoid blocking the event loop.
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None,
            partial(copy_context().run, lambda: executor.chat(
                message=request.message, session_id=session_id,
                context=ctx, selected_skill_ids=selected_skill_ids)),
        )

        return ChatResponse(
            success=result.success,
            content=result.content,
            session_id=session_id,
            error=result.error,
        )
            
    except Exception as e:
        logger.error(f"Agent chat API failed: {e}")
        logger.exception("Agent chat error details:")
        raise HTTPException(status_code=500, detail=str(e))


class SessionItem(BaseModel):
    session_id: str
    title: str
    message_count: int
    created_at: Optional[str] = None
    last_active: Optional[str] = None

class SessionsResponse(BaseModel):
    sessions: List[SessionItem]

class SessionStateResponse(BaseModel):
    selected_skill_ids: Optional[List[str]]

class SessionMessagesResponse(BaseModel):
    session_id: str
    messages: List[Dict[str, Any]]
    session_state: SessionStateResponse


@router.get("/chat/sessions", response_model=SessionsResponse)
async def list_chat_sessions(
    limit: int = 50,
    user_id: Optional[str] = None,
    session_service: AgentChatSessionService = Depends(get_agent_chat_session_service),
):
    """获取聊天会话列表

    Args:
        limit: Maximum number of sessions to return.
        user_id: Optional platform-prefixed user identifier for session
            isolation.  When provided, only sessions whose session_id
            starts with this prefix are returned.  The value must
            include the platform prefix, e.g. ``telegram_12345``,
            ``feishu_ou_abc``.
    """
    sessions = session_service.list_sessions(limit, user_id)
    return SessionsResponse(sessions=sessions)


@router.get("/chat/sessions/{session_id}", response_model=SessionMessagesResponse)
async def get_chat_session_messages(
    session_id: str,
    limit: int = 100,
    session_service: AgentChatSessionService = Depends(get_agent_chat_session_service),
):
    """获取单个会话的完整消息"""
    detail = session_service.get_session_detail(
        session_id,
        limit,
    )
    return SessionMessagesResponse(
        session_id=session_id,
        messages=detail.messages,
        session_state=SessionStateResponse(
            selected_skill_ids=detail.selected_skill_ids,
        ),
    )


@router.delete("/chat/sessions/{session_id}")
async def delete_chat_session(
    session_id: str,
    session_service: AgentChatSessionService = Depends(get_agent_chat_session_service),
):
    """删除指定会话"""
    with _ACTIVE_CANCELLABLE_STREAMS_LOCK:
        if _stream_key(session_id) in _ACTIVE_STREAM_SESSIONS.values():
            raise HTTPException(409, "会话仍在运行，请先停止或等待本轮结束")
        count = session_service.delete_session(session_id)
    return {"deleted": count}


class SendChatRequest(BaseModel):
    """Request body for sending chat content to notification channels."""

    content: str = Field(..., min_length=1, max_length=50000)
    title: Optional[str] = None


@router.post("/chat/send")
async def send_chat_to_notification(request: SendChatRequest):
    """
    Send chat session content to configured notification channels.
    Uses run_in_executor to avoid blocking the event loop.
    """
    from src.notification import NotificationService

    loop = asyncio.get_running_loop()
    success = await loop.run_in_executor(
        None,
        lambda: NotificationService().send(request.content),
    )
    if not success:
        return {
            "success": False,
            "error": "no_channels",
            "message": "未配置通知渠道，请先在设置中配置",
        }
    return {"success": True}


def _build_executor(config, skills: Optional[List[str]] = None, capabilities: Optional[Dict[str, Any]] = None):
    """Build and return the backend-neutral Chat executor (sync helper)."""
    from src.agent.factory import build_agent_chat_executor
    from src.services.workspace_service import WorkspaceService, normalize_bindings

    service = WorkspaceService()
    bindings = service.validate_bindings(capabilities) if capabilities is not None else normalize_bindings({"skillIds": skills or []})
    requested_skills = bindings["skillIds"] if capabilities is not None else (skills or [])
    builtin_skills, extra_instructions = service.resolve_skill_selection(requested_skills)
    external_tools = service.resolve_mcp_tool_definitions(bindings["mcpIds"])
    # An explicit empty Skills selection on a subscription turn must not
    # inherit a configured strategy or the legacy bull_trend default.
    no_skills = (getattr(config, "agent_backend", "") == "codex_app_server"
                 and capabilities is not None and capabilities.get("skillIds") == [])
    return build_agent_chat_executor(
        config,
        skills=builtin_skills or None,
        frozen_skill_instructions="" if no_skills else None,
        tool_ids=bindings["toolIds"] if capabilities is not None else None,
        extra_skill_instructions=extra_instructions,
        external_tools=external_tools,
    )


def _get_agent_chat_status(config, *, refresh: bool = False) -> Dict[str, Any]:
    from src.services.agent_backend_status_service import AgentBackendStatusService

    return AgentBackendStatusService(config=config).chat_snapshot(refresh=refresh)


def _select_agent_chat_backend(config) -> str:
    """Select the runtime backend without repeating the compatibility probe."""
    from src.services.agent_backend_status_service import evaluate_agent_backend_config

    evaluation = evaluate_agent_backend_config(config)
    if not evaluation["available"]:
        raise HTTPException(
            status_code=400,
            detail={
                "error": evaluation["error_code"],
                "message": evaluation["message"],
            },
        )
    return evaluation["backend"]


async def _run_research_in_background(
    agent,
    question: str,
    context: Optional[Dict[str, Any]],
    *,
    timeout: int,
):
    """Run deep research off the event loop with an internal overall timeout."""
    return await asyncio.to_thread(
        agent.research,
        question,
        context,
        timeout_seconds=timeout,
    )


# ============================================================
# Deep research endpoint
# ============================================================

class ResearchRequest(BaseModel):
    question: str
    stock_code: Optional[str] = None

class ResearchResponse(BaseModel):
    success: bool
    content: str
    sources: List[str] = Field(default_factory=list)
    token_usage: int = 0
    error: Optional[str] = None


@router.post("/research", response_model=ResearchResponse)
async def agent_research(request: ResearchRequest):
    """Run a deep-research query via the ResearchAgent.

    Similar to the ``/research`` bot command but exposed as a REST endpoint.
    """
    config = get_config()
    if not config.is_agent_available():
        raise HTTPException(status_code=400, detail="Agent mode is not enabled")

    question = request.question
    context: Optional[Dict[str, Any]] = None
    if request.stock_code:
        question = f"[Stock: {request.stock_code}] {question}"
        context = {"stock_code": request.stock_code}

    try:
        from src.agent.research import ResearchAgent
        from src.agent.factory import get_tool_registry
        from src.agent.llm_adapter import LLMToolAdapter

        registry = get_tool_registry()
        llm_adapter = LLMToolAdapter(config)
        budget = getattr(config, "agent_deep_research_budget", 30000)

        agent = ResearchAgent(
            tool_registry=registry,
            llm_adapter=llm_adapter,
            token_budget=budget,
        )

        research_timeout = getattr(config, "agent_deep_research_timeout", 180)

        result = await _run_research_in_background(
            agent,
            question,
            context,
            timeout=research_timeout,
        )
        if getattr(result, "timed_out", False):
            logger.warning("Agent research API timed out after %ss", research_timeout)
            return ResearchResponse(
                success=False,
                content="",
                sources=[],
                token_usage=0,
                error=f"Deep research timed out after {research_timeout}s",
            )

        return ResearchResponse(
            success=result.success,
            content=result.report,
            sources=[f"Sub-question {i+1}: {q}" for i, q in enumerate(result.sub_questions)],
            token_usage=result.total_tokens,
            error=result.error if not result.success else None,
        )
    except Exception as e:
        logger.error("Agent research API failed: %s", e)
        logger.exception("Agent research error details:")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/chat/stream")
async def agent_chat_stream(
    request: ChatRequest,
    session_service: AgentChatSessionService = Depends(get_agent_chat_session_service),
    http_request: Request = None,
):
    """
    Chat with the AI Agent, streaming progress via SSE.
    Each SSE event is a JSON object with a 'type' field:
      - thinking: AI is deciding next action
      - stage_start: an agent or orchestrator stage has begun
      - stage_done: an agent or orchestrator stage finished
      - tool_start: a tool call has begun
      - tool_done: a tool call finished
      - generating: final answer being generated
      - pipeline_timeout: analysis stopped because the stage/pipeline budget expired
      - pipeline_budget_skipped: analysis stopped before an unstarted stage
        because the remaining budget was too low for useful work
      - done: analysis complete, contains 'content' and 'success'
      - error: error occurred, contains 'message'
    """
    config = get_config()
    backend_id = _select_agent_chat_backend(config)
    if request.model is not None and backend_id != "codex_app_server":
        raise HTTPException(status_code=400, detail="Per-turn model selection requires Codex")
    supports_server_cancellation = backend_id in {"codex_app_server", "external_runtime"}

    session_id = request.session_id or str(uuid.uuid4())
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    cancel_event = threading.Event()
    request_id = request.request_id or str(uuid.uuid4())
    if request.automatic_review is not None:
        if backend_id != "codex_app_server":
            raise HTTPException(409, "自动复核仅支持原生 Codex 订阅")
        await asyncio.to_thread(validate_automatic_review, config, request, session_id)
    skill_selection = session_service.resolve_skill_selection(
        config,
        session_id,
        request.effective_skills,
    )
    skills = skill_selection.effective_skill_ids
    selected_skill_ids = skill_selection.selected_skill_ids_update
    stream_ctx = _build_agent_chat_context(request, config, skills)
    if request.automatic_review is not None and (skills or stream_ctx.get("strategy_authoring_prompt")):
        raise HTTPException(409, "当前对话已有技能或策略上下文，不能自动复核")

    request_key = _stream_key(request_id)
    if supports_server_cancellation:
        with _ACTIVE_CANCELLABLE_STREAMS_LOCK:
            if request_key in _ACTIVE_CANCELLABLE_STREAMS:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": "request_conflict",
                        "message": "This Agent request is already running",
                    },
                )
            _ACTIVE_CANCELLABLE_STREAMS[request_key] = cancel_event
            _ACTIVE_STREAM_SESSIONS[request_key] = _stream_key(session_id)

    def unregister_stream():
        if supports_server_cancellation:
            with _ACTIVE_CANCELLABLE_STREAMS_LOCK:
                if _ACTIVE_CANCELLABLE_STREAMS.get(request_key) is cancel_event:
                    _ACTIVE_CANCELLABLE_STREAMS.pop(request_key, None)
                    _ACTIVE_STREAM_SESSIONS.pop(request_key, None)

    async def check_subscription():
        # FastAPI has consumed the body. Keep an ASGI receive pending while
        # checking usage: is_disconnected() alone can miss a closed connection
        # behind BaseHTTPMiddleware. Release the reader before SSE takes over.
        watcher = asyncio.create_task(http_request.receive()) if http_request is not None else None
        try:
            await asyncio.to_thread(check_claude_before_primary, request_id, session_id)
        finally:
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
                if not watcher.cancelled() and watcher.result()["type"] == "http.disconnect":
                    cancel_event.set()

    if request.automatic_review is not None:
        try:
            if request.automatic_review.claude_code:
                await check_subscription()
            # A stopped request must not spend its first-turn claim or call Codex.
            if (http_request is not None and await http_request.is_disconnected()) or cancel_event.is_set():
                raise HTTPException(409, detail={
                    "error": "request_cancelled",
                    "message": "本轮协作已取消，未调用主模型。",
                })
            await asyncio.to_thread(reserve_automatic_review, request_id, session_id)
        except BaseException:
            unregister_stream()
            raise

    def progress_callback(event: dict):
        if supports_server_cancellation and cancel_event.is_set():
            return
        # Enrich tool events with display names
        if event.get("type") in ("tool_start", "tool_done"):
            tool = event.get("tool", "")
            event["display_name"] = TOOL_DISPLAY_NAMES.get(tool, tool)
        asyncio.run_coroutine_threadsafe(queue.put(event), loop)

    def run_sync(executor, turn):
        try:
            execute_kwargs = {
                "progress_callback": progress_callback,
            }
            if supports_server_cancellation:
                execute_kwargs["cancel_event"] = cancel_event
            result = executor.execute_turn(
                turn,
                **execute_kwargs,
            )
            event = {
                "type": "done",
                "success": result.success,
                "content": result.content,
                "error": result.error,
                "total_steps": result.total_steps,
                "session_id": session_id,
            }
            event.update({
                "backend": getattr(result, "backend", "") or backend_id,
                "error_code": getattr(result, "error_code", None),
                "request_id": request_id,
            })
            if getattr(result, "assistant_message_id", None):
                event["assistant_message_id"] = str(result.assistant_message_id)
            if backend_id == "codex_app_server":
                event.update({
                    "requested_model": request.model,
                    "model_source": getattr(result, "model_source", None),
                    "model": getattr(result, "model", "") or None,
                    "account_type": getattr(result, "account_type", None),
                    "route": getattr(result, "route", None),
                    "isolation_verified": getattr(result, "isolation_verified", False),
                })
                if request.automatic_review is not None and result.success:
                    try:
                        if not event.get("assistant_message_id") or event["error_code"]:
                            raise ValueError("unverified parent")
                        event["automatic_reviews"] = automatic_reviews(
                            request.automatic_review, session_id, int(event["assistant_message_id"]),
                            request.model, cancel_event,
                        )
                    except Exception as exc:
                        # A persisted primary answer must survive an unavailable reviewer.
                        logger.warning("Automatic review unavailable (%s)", type(exc).__name__)
                        event["review_check_failed"] = True
            asyncio.run_coroutine_threadsafe(queue.put(event), loop)
        except Exception as exc:
            logger.error("Agent stream error: %s", exc)
            event = {
                "type": "error",
                "message": "Agent Chat failed" if supports_server_cancellation else str(exc),
                "error_code": getattr(exc, "code", "unknown_backend_error"),
                "backend": backend_id,
                "request_id": request_id,
            }
            asyncio.run_coroutine_threadsafe(queue.put(event), loop)

    async def event_generator():
        fut = None
        try:
            try:
                if request.capabilities is None:
                    executor = await asyncio.to_thread(_build_executor, config, skills or None)
                else:
                    executor = await asyncio.to_thread(
                        _build_executor,
                        config,
                        skills or None,
                        request.capabilities,
                    )
                if request.model is not None:
                    executor.model = request.model
                turn = await asyncio.to_thread(
                    executor.prepare_turn,
                    message=request.message,
                    session_id=session_id,
                    context=stream_ctx,
                    selected_skill_ids=selected_skill_ids,
                )
                if request.automatic_review is not None:
                    turn = await asyncio.to_thread(isolate_automatic_turn, turn)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("Agent request preparation failed: %s", exc, exc_info=True)
                event = {
                    "type": "error",
                    "message": "Agent request was not accepted",
                    "error_code": "request_not_accepted",
                    "backend": backend_id,
                    "request_id": request_id,
                }
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                return

            accepted_event = {
                "type": "accepted",
                "backend": backend_id,
                "request_id": request_id,
                "session_id": session_id,
            }
            yield "data: " + json.dumps(accepted_event, ensure_ascii=False) + "\n\n"

            # Backend execution starts only after the accepted event has been
            # yielded, so Web state and server persistence share one commit point.
            fut = loop.run_in_executor(None, copy_context().run, run_sync, executor, turn)
            while True:
                try:
                    if supports_server_cancellation:
                        # The external runtime owns one authoritative backend deadline. A
                        # second API timeout would race it and could emit a
                        # terminal event before process cleanup finishes.
                        event = await queue.get()
                    else:
                        event = await asyncio.wait_for(queue.get(), timeout=300.0)
                except asyncio.TimeoutError:
                    event = {"type": "error", "message": "分析超时"}
                    yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                    break
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                if event.get("type") in ("done", "error"):
                    break
        finally:
            if supports_server_cancellation and (fut is None or not fut.done()):
                cancel_event.set()
            try:
                if supports_server_cancellation and fut is not None:
                    while not fut.done():
                        try:
                            await asyncio.shield(fut)
                        except asyncio.CancelledError:
                            # Client disconnect cancellation must not abandon the
                            # owned runtime/tool worker before it actually exits.
                            cancel_event.set()
                    if not fut.cancelled():
                        fut.result()
                elif fut is not None:
                    await asyncio.wait_for(fut, timeout=5.0)
            except asyncio.CancelledError:
                pass
            except asyncio.TimeoutError:
                # Cleanup taking longer than 5s is treated as an expected timeout; no warning.
                logger.debug("agent executor cleanup timed out after 5s for session %s", session_id)
            except Exception as exc:
                logger.warning("agent executor cleanup error (ignored): %s", exc, exc_info=True)
            finally:
                unregister_stream()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/chat/stream/{request_id}/cancel")
async def cancel_agent_chat_stream(request_id: str):
    """Signal cancellation while the original cancellable Agent SSE remains open."""
    with _ACTIVE_CANCELLABLE_STREAMS_LOCK:
        cancel_event = _ACTIVE_CANCELLABLE_STREAMS.get(_stream_key(request_id))
    if cancel_event is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "request_not_active",
                "message": "This Agent request is no longer running",
            },
        )
    cancel_event.set()
    return {"accepted": True, "request_id": request_id}
