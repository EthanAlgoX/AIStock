# -*- coding: utf-8 -*-
"""Agent-first workspace APIs and the read/compute-only financial MCP surface."""

from __future__ import annotations

import asyncio
from typing import Any, Optional, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from api.v1.schemas.workspace import (
    CapabilityPreferenceRequest,
    PortfolioResearchRequest,
    PortfolioResearchBackendRequest,
    PortfolioWatchCreateRequest,
    DataSourceCreateRequest,
    ExpertCreateRequest,
    ExpertTeamCreateRequest,
    ExpertTeamUpdateRequest,
    ExpertUpdateRequest,
    McpServerCreateRequest,
    McpServerUpdateRequest,
    MarketDashboardUpdateRequest,
    MarketSubscriptionCreateRequest,
    MarketSubscriptionUpdateRequest,
    RunCreateRequest,
    ScheduleCreateRequest,
    ScheduleUpdateRequest,
    SkillCreateRequest,
    SkillUpdateRequest,
    TaskCreateRequest,
    TaskUpdateRequest,
)
from src.agent.capability_grants import (
    CapabilityGrantError,
    GRANT_ARGUMENT_NAME,
    verify_capability_grant,
)
from src.agent.stock_scope import StockScope
from src.agent.tool_surface import ToolSurface
from src.agent.tools.execution import ToolAccessContext
from src.agent.tools.registry import ToolRegistry
from src.config import get_config
from src.agent.factory import get_tool_registry
from src.services.workspace_service import WorkspaceError, WorkspaceService


router = APIRouter()
mcp_router = APIRouter()

_TOOL_DATA_SOURCE_KIND = {
    "get_realtime_quote": "kline",
    "get_daily_history": "kline",
    "get_chip_distribution": "kline",
    "get_capital_flow": "kline",
    "analyze_trend": "kline",
    "calculate_ma": "kline",
    "get_volume_analysis": "kline",
    "analyze_pattern": "kline",
    "get_market_indices": "kline",
    "get_sector_rankings": "kline",
    "get_macro_indicators": "macro",
    "screen_stock_universe": "kline",
    "get_stock_info": "fundamentals",
    "search_stock_news": "news",
    "search_comprehensive_intel": "news",
}


def _service() -> WorkspaceService:
    return WorkspaceService()


class MemberNotificationSettings(BaseModel):
    model_config = {'extra': 'forbid'}
    enabled: bool


class MemberModelSettings(BaseModel):
    model_config = {'extra': 'forbid'}
    provider: str = Field(max_length=32)
    model: str = Field(max_length=160)
    apiKey: str = Field(default='', max_length=4096, repr=False)


def _member_model_action(action):
    from src.services.member_service import current_member
    from src.services.trial_service import TrialError
    from fastapi.responses import JSONResponse
    if not current_member():
        raise HTTPException(403, 'Member workspace required')
    try:
        return action(_service().db)
    except TrialError as exc:
        return JSONResponse(status_code=exc.status, content={'error': exc.code})


@router.get('/model-settings')
def member_model_settings():
    from src.services.member_model_settings import public_settings
    return _member_model_action(public_settings)


@router.put('/model-settings')
def update_member_model_settings(body: MemberModelSettings):
    from src.services.member_model_settings import save
    return _member_model_action(lambda db: save(db, body.provider, body.model.strip(), body.apiKey.strip()))


@router.delete('/model-settings')
def delete_member_model_settings():
    from src.services.member_model_settings import remove
    return _member_model_action(remove)


@router.get('/chat-settings')
def member_chat_settings():
    from src.services.member_service import current_member
    if not current_member():
        raise HTTPException(403, 'Member workspace required')
    return {'enabled': get_config().agent_context_compression_enabled}


@router.put('/chat-settings')
def update_member_chat_settings(body: MemberNotificationSettings):
    from src.services.member_service import current_member
    from src.storage import WorkspaceCapabilityPreferenceRecord
    from sqlalchemy import select
    if not current_member():
        raise HTTPException(403, 'Member workspace required')
    with _service().db.session_scope() as session:
        row = session.scalar(select(WorkspaceCapabilityPreferenceRecord).where(
            WorkspaceCapabilityPreferenceRecord.capability_kind == 'member_chat',
            WorkspaceCapabilityPreferenceRecord.capability_id == 'compression'))
        if row:
            row.enabled = body.enabled
        else:
            session.add(WorkspaceCapabilityPreferenceRecord(capability_kind='member_chat',
                                                           capability_id='compression', enabled=body.enabled))
    return {'enabled': body.enabled}


@router.get('/notification-settings')
def member_notification_settings():
    from src.services.member_service import current_member
    from src.storage import WorkspaceCapabilityPreferenceRecord
    from sqlalchemy import select
    member = current_member()
    if not member:
        raise HTTPException(403, 'Member workspace required')
    with _service().db.get_session() as session:
        row = session.scalar(select(WorkspaceCapabilityPreferenceRecord).where(
            WorkspaceCapabilityPreferenceRecord.capability_kind == 'member_notification',
            WorkspaceCapabilityPreferenceRecord.capability_id == 'email',
        ))
        return {'enabled': bool(row and row.enabled), 'email': member['email']}


@router.put('/notification-settings')
def update_member_notification_settings(body: MemberNotificationSettings):
    from src.services.member_service import current_member
    from src.storage import WorkspaceCapabilityPreferenceRecord
    from sqlalchemy import select
    if not current_member():
        raise HTTPException(403, 'Member workspace required')
    with _service().db.session_scope() as session:
        row = session.scalar(select(WorkspaceCapabilityPreferenceRecord).where(
            WorkspaceCapabilityPreferenceRecord.capability_kind == 'member_notification',
            WorkspaceCapabilityPreferenceRecord.capability_id == 'email',
        ))
        if row:
            row.enabled = body.enabled
        else:
            session.add(WorkspaceCapabilityPreferenceRecord(capability_kind='member_notification',
                                                           capability_id='email', enabled=body.enabled))
    return {'enabled': body.enabled}


def _raise(error: WorkspaceError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail={"code": error.code, "message": error.message, "details": error.details})


def _call(action):
    try:
        return action()
    except WorkspaceError as exc:
        raise _raise(exc) from exc


@router.get("/capabilities")
def capability_catalog() -> dict[str, Any]:
    return _service().capability_catalog()


@router.get("/default-task-plan")
def get_default_task_plan(kind: str, market: str = "CN", stock: Optional[str] = None) -> dict[str, Any]:
    from src.services.workspace_defaults import default_task_plan

    return _call(lambda: default_task_plan(_service(), kind, market, stock))


def _holding_service():
    from src.services.portfolio_research_service import PortfolioResearchService
    return PortfolioResearchService(_service())


@router.get("/portfolio-research")
def holdings_dashboard() -> dict[str, Any]:
    return _call(lambda: _holding_service().dashboard())


@router.post("/portfolio-research/refresh")
def refresh_holdings_dashboard() -> dict[str, Any]:
    return _call(lambda: _holding_service().dashboard(refresh=True))


@router.post("/portfolio-research/watch", status_code=201)
def create_portfolio_watch(request: PortfolioWatchCreateRequest) -> dict[str, Any]:
    return _call(lambda: _holding_service().create_watch(request.symbol, request.market, request.decisionBackend))


@router.get("/portfolio-research/watch/{symbol}/plan")
def watch_plan(symbol: str) -> dict[str, Any]:
    return _call(lambda: _holding_service().watch_plan(symbol))


@router.put("/portfolio-research/watch/{symbol}/plan")
def configure_watch_plan(symbol: str, request: PortfolioResearchRequest) -> dict[str, Any]:
    return _call(lambda: _holding_service().configure_watch(symbol, request.model_dump(exclude_none=True)))


@router.post("/portfolio-research/watch/{symbol}/run", status_code=202)
def run_watch_research(symbol: str) -> dict[str, Any]:
    return _call(lambda: _holding_service().run_watch(symbol))


@router.delete("/portfolio-research/watch/{symbol}")
def delete_portfolio_watch(symbol: str) -> dict[str, Any]:
    return _call(lambda: _holding_service().remove_watch(symbol))


@router.put("/portfolio-research/{account_id}/{symbol}/backend")
def configure_holding_backend(account_id: int, symbol: str, request: PortfolioResearchBackendRequest) -> dict[str, Any]:
    return _call(lambda: _holding_service().set_backend(account_id, symbol, request.decisionBackend))


@router.get("/portfolio-research/{account_id}/{symbol}/plan")
def holding_plan(account_id: int, symbol: str) -> dict[str, Any]:
    return _call(lambda: _holding_service().plan(account_id, symbol))


@router.put("/portfolio-research/{account_id}/{symbol}/plan")
def configure_holding_plan(account_id: int, symbol: str, request: PortfolioResearchRequest) -> dict[str, Any]:
    return _call(lambda: _holding_service().configure(account_id, symbol, request.model_dump(exclude_none=True)))


@router.post("/portfolio-research/{account_id}/{symbol}/run", status_code=202)
def run_holding_research(account_id: int, symbol: str) -> dict[str, Any]:
    return _call(lambda: _holding_service().run(account_id, symbol))


@router.get("/runtime-manifest")
def runtime_manifest(request: Request) -> dict[str, Any]:
    """Describe the website-owned financial surface an external Agent may mount."""
    catalog = _service().capability_catalog()
    mcp_url = f"{str(request.base_url).rstrip('/')}/api/v1/mcp"
    return {
        "schemaVersion": 2,
        "runtimeRole": "external_agent_runtime",
        "taskCapabilityIsolation": {
            "version": 1,
            "mode": "required_for_external_runtime",
            "enforcement": ["runtime_tool_view", "runtime_skill_view", "signed_gateway_grant"],
        },
        "financialMcp": {
            "transport": "streamable_http",
            "url": mcp_url,
            "serverName": "finance",
            "requiresTaskGrant": True,
            "permissions": ["READ", "COMPUTE"],
            "toolIds": [item["id"] for item in catalog["tools"] if item.get("enabled")],
        },
        "enabledSkillIds": [item["id"] for item in catalog["skills"] if item.get("enabled")],
        "workspaceMcpServers": [
            {
                "id": item["id"],
                "transport": item["transport"],
                "selectable": item.get("selectable", False),
                "healthStatus": item.get("healthStatus"),
            }
            for item in catalog["mcpServers"]
            if item.get("enabled")
        ],
        "defaults": catalog["defaults"],
        "notes": [
            "The independent Agent engine owns its ReAct loop, sessions, memory, recovery and runtime-local MCP processes.",
            "The website owns task boundaries, capability allowlists, artifacts, approvals and the run ledger.",
            "stdio commands are never executed by the website process.",
        ],
    }


@router.get("/skills")
def list_skills() -> list[dict[str, Any]]:
    return _service().list_skills()


@router.post("/skills", status_code=201)
def create_skill(request: SkillCreateRequest) -> dict[str, Any]:
    return _call(lambda: _service().create_skill(request.model_dump()))


@router.patch("/skills/{skill_id}")
def update_skill(skill_id: str, request: SkillUpdateRequest) -> dict[str, Any]:
    return _call(lambda: _service().update_skill(skill_id, request.model_dump(exclude_none=True)))


@router.delete("/skills/{skill_id}")
def archive_skill(skill_id: str) -> dict[str, Any]:
    return _call(lambda: _service().archive_skill(skill_id))


@router.get("/tools")
def list_tools() -> list[dict[str, Any]]:
    return _service().list_tools()


@router.get("/data-sources")
def list_data_sources() -> list[dict[str, Any]]:
    return _service().list_data_sources()


@router.post("/data-sources", status_code=201)
def create_data_source(request: DataSourceCreateRequest) -> dict[str, Any]:
    return _call(lambda: _service().create_data_source(request.model_dump()))


@router.delete("/data-sources/{source_id}")
def archive_data_source(source_id: int) -> dict[str, Any]:
    return _call(lambda: _service().archive_data_source(source_id))


@router.post("/data-sources/{source_id}/probe")
def probe_data_source(source_id: str) -> dict[str, Any]:
    return _call(lambda: _service().probe_data_source(source_id))


@router.put("/capabilities/{kind}/preferences")
def set_capability_preferences(kind: str, request: CapabilityPreferenceRequest) -> dict[str, Any]:
    return _call(lambda: _service().set_preferences(kind, request.enabledIds))


@router.get("/mcp-servers")
def list_mcp_servers() -> list[dict[str, Any]]:
    return _service().list_mcp_servers()


@router.post("/mcp-servers", status_code=201)
def create_mcp_server(request: McpServerCreateRequest) -> dict[str, Any]:
    return _call(lambda: _service().create_mcp_server(request.model_dump()))


@router.patch("/mcp-servers/{server_id}")
def update_mcp_server(server_id: str, request: McpServerUpdateRequest) -> dict[str, Any]:
    return _call(lambda: _service().update_mcp_server(server_id, request.model_dump(exclude_none=True)))


@router.delete("/mcp-servers/{server_id}")
def archive_mcp_server(server_id: str) -> dict[str, Any]:
    return _call(lambda: _service().archive_mcp_server(server_id))


@router.post("/mcp-servers/{server_id}/probe")
def probe_mcp_server(server_id: str) -> dict[str, Any]:
    return _call(lambda: _service().probe_mcp_server(server_id))


@router.get("/experts")
def list_experts() -> list[dict[str, Any]]:
    return _service().list_experts()


@router.post("/experts", status_code=201)
def create_expert(request: ExpertCreateRequest) -> dict[str, Any]:
    return _call(lambda: _service().create_expert(request.model_dump()))


@router.patch("/experts/{expert_id}")
def update_expert(expert_id: int, request: ExpertUpdateRequest) -> dict[str, Any]:
    return _call(lambda: _service().update_expert(expert_id, request.model_dump(exclude_none=True)))


@router.delete("/experts/{expert_id}")
def archive_expert(expert_id: int) -> dict[str, Any]:
    return _call(lambda: _service().archive_expert(expert_id))


@router.get("/expert-teams")
def list_expert_teams() -> list[dict[str, Any]]:
    return _service().list_expert_teams()


@router.post("/expert-teams", status_code=201)
def create_expert_team(request: ExpertTeamCreateRequest) -> dict[str, Any]:
    return _call(lambda: _service().create_expert_team(request.model_dump()))


@router.patch("/expert-teams/{team_id}")
def update_expert_team(team_id: int, request: ExpertTeamUpdateRequest) -> dict[str, Any]:
    return _call(lambda: _service().update_expert_team(team_id, request.model_dump(exclude_none=True)))


@router.delete("/expert-teams/{team_id}")
def archive_expert_team(team_id: int) -> dict[str, Any]:
    return _call(lambda: _service().archive_expert_team(team_id))


@router.get("/tasks")
def list_tasks(kind: Optional[str] = None, include_archived: bool = False) -> list[dict[str, Any]]:
    return _service().list_tasks(kind, include_archived)


@router.post("/tasks", status_code=201)
def create_task(request: TaskCreateRequest) -> dict[str, Any]:
    return _call(lambda: _service().create_task(request.model_dump()))


@router.get("/tasks/{task_id}")
def get_task(task_id: str) -> dict[str, Any]:
    return _call(lambda: _service().get_task(task_id))


@router.patch("/tasks/{task_id}")
def update_task(task_id: str, request: TaskUpdateRequest) -> dict[str, Any]:
    return _call(lambda: _service().update_task(task_id, request.model_dump(exclude_none=True)))


@router.delete("/tasks/{task_id}")
def archive_task(task_id: str) -> dict[str, Any]:
    return _call(lambda: _service().archive_task(task_id))


@router.post("/tasks/{task_id}/runs", status_code=202)
def create_run(task_id: str, request: RunCreateRequest) -> dict[str, Any]:
    options = {
        "client_request_id": request.clientRequestId,
        "expected_version": request.expectedVersion,
        "execution_model": request.executionModel,
    }
    return _call(lambda: _service().create_run(task_id, request.triggerType, **{
        key: value for key, value in options.items() if value is not None
    }))


@router.get("/runs/receipts/{client_request_id}")
def get_run_receipt(client_request_id: str) -> dict[str, Any]:
    return _call(lambda: _service().run_receipt(client_request_id))


@router.get("/runs")
def list_runs(kind: Optional[str] = None, task_id: Optional[str] = None, limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
    return _service().list_runs(kind, task_id, limit)


@router.get("/run-history")
def run_history(kind: Optional[str] = None, status: Optional[str] = None,
                query: Optional[str] = Query(None, max_length=200), stock: Optional[str] = None,
                market: Optional[str] = None, start: Optional[str] = None, end: Optional[str] = None,
                offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)):
    from src.services.workspace_inputs import history
    return _call(lambda: history(_service(), kind=kind, status=status, query=query, stock=stock,
                                 market=market, start=start, end=end, offset=offset, limit=limit))


@router.get("/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    return _call(lambda: _service().get_run(run_id))


@router.post("/runs/{run_id}/cancel", status_code=202)
def cancel_run(run_id: str) -> dict[str, Any]:
    return _call(lambda: _service().cancel_run(run_id))


@router.get("/schedules")
def list_schedules() -> list[dict[str, Any]]:
    return _service().list_schedules()


@router.post("/schedules", status_code=201)
def create_schedule(request: ScheduleCreateRequest) -> dict[str, Any]:
    return _call(lambda: _service().create_schedule(request.model_dump()))


@router.patch("/schedules/{schedule_id}")
def update_schedule(schedule_id: str, request: ScheduleUpdateRequest) -> dict[str, Any]:
    return _call(lambda: _service().update_schedule(schedule_id, request.model_dump(exclude_none=True)))


@router.delete("/schedules/{schedule_id}")
def delete_schedule(schedule_id: str) -> dict[str, Any]:
    return _call(lambda: _service().delete_schedule(schedule_id))


@router.get("/market-dashboards/{market}")
def get_market_dashboard(market: str) -> dict[str, Any]:
    return _call(lambda: _service().get_market_dashboard(market))


@router.put("/market-dashboards/{market}")
def update_market_dashboard(market: str, request: MarketDashboardUpdateRequest) -> dict[str, Any]:
    return _call(lambda: _service().update_market_dashboard(market, request.model_dump()))


@router.get("/market-subscriptions")
def list_market_subscriptions(market: Optional[str] = None) -> list[dict[str, Any]]:
    return _call(lambda: _service().list_market_subscriptions(market))


@router.post("/market-subscriptions", status_code=201)
def create_market_subscription(request: MarketSubscriptionCreateRequest) -> dict[str, Any]:
    return _call(lambda: _service().create_market_subscription(request.model_dump()))


@router.patch("/market-subscriptions/{subscription_id}")
def update_market_subscription(subscription_id: str, request: MarketSubscriptionUpdateRequest) -> dict[str, Any]:
    return _call(lambda: _service().update_market_subscription(subscription_id, request.model_dump(exclude_none=True)))


@router.delete("/market-subscriptions/{subscription_id}")
def delete_market_subscription(subscription_id: str) -> dict[str, Any]:
    return _call(lambda: _service().delete_market_subscription(subscription_id))


def _jsonrpc_result(request_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _jsonrpc_error(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    payload = {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
    if data is not None:
        payload["error"]["data"] = data
    return payload


@mcp_router.post("")
async def financial_mcp(request: Request, response: Response) -> Any:
    """Stateless Streamable-HTTP-compatible MCP endpoint for DSA financial tools."""
    try:
        payload = await request.json()
    except ValueError:
        return _jsonrpc_error(None, -32700, "Parse error")
    if not isinstance(payload, dict):
        return _jsonrpc_error(None, -32600, "Invalid Request")
    method, request_id = payload.get("method"), payload.get("id")
    if method == "initialize":
        response.headers["Mcp-Session-Id"] = "dsa-stateless"
        return _jsonrpc_result(request_id, {"protocolVersion": "2025-03-26", "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "llm-tradebot-finance", "version": "1.0"}})
    if method == "notifications/initialized":
        response.status_code = 202
        return None
    service = _service()
    enabled = {item["id"] for item in service.list_tools() if item.get("enabled")}
    registry = get_tool_registry()
    gateway_registry = ToolRegistry()
    for definition in registry.list_tools():
        if definition.name in enabled:
            gateway_registry.register(definition)
    selectable_mcp_ids = [
        item["id"]
        for item in service.list_mcp_servers()
        if item.get("selectable")
    ]
    for definition in service.resolve_mcp_tool_definitions(selectable_mcp_ids):
        gateway_registry.register(definition)
    if method == "tools/list":
        tools = [item.to_mcp_descriptor() for item in gateway_registry.list_tools()]
        return _jsonrpc_result(request_id, {"tools": tools})
    if method == "tools/call":
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        name = params.get("name")
        arguments = dict(params.get("arguments")) if isinstance(params.get("arguments"), dict) else {}
        grant = arguments.pop(GRANT_ARGUMENT_NAME, None)
        try:
            claims = verify_capability_grant(
                grant,
                configured_secret=getattr(get_config(), "agent_capability_grant_secret", ""),
            )
        except CapabilityGrantError as exc:
            return _jsonrpc_error(request_id, -32001, str(exc))
        if name not in claims.gateway_tool_ids:
            return _jsonrpc_error(request_id, -32003, "Tool is outside this task's capability grant")
        tool_definition = gateway_registry.resolve(str(name))
        if tool_definition is None:
            return _jsonrpc_error(request_id, -32601, "Tool is not available in the workspace gateway")
        required_source_kind = _TOOL_DATA_SOURCE_KIND.get(str(name))
        if required_source_kind:
            source_kind_by_id = {
                str(item.get("sourceId")): str(item.get("kind") or "")
                for item in service.list_data_sources()
            }
            selected_source_kinds = {
                source_kind_by_id[source_id]
                for source_id in claims.data_source_ids
                if source_id in source_kind_by_id
            }
            if required_source_kind not in selected_source_kinds:
                return _jsonrpc_error(
                    request_id,
                    -32003,
                    f"Tool requires an authorized {required_source_kind} data source",
                )
        requested_stock = str(arguments.get("stock_code") or "").strip().upper()
        if requested_stock and not claims.stock_codes:
            return _jsonrpc_error(request_id, -32003, "This task has no authorized stock scope")
        scope = None
        if claims.stock_codes:
            expected = next(iter(sorted(claims.stock_codes)))
            scope = StockScope(
                expected_stock_code=expected,
                allowed_stock_codes=set(claims.stock_codes),
                mode="maintain",
            )
        execution_context = ToolAccessContext(
            stock_scope=scope,
            data_sources=sorted(claims.data_source_ids),
            backend="mcp",
            session_id=claims.policy_id,
            # Tools that do not declare cooperative cancellation are still
            # bounded by the independent runtime's MCP client timeout. Giving them an internal
            # deadline would make ToolSurface reject them before execution.
            timeout_seconds=60 if tool_definition.policy.cancellation_safe else None,
            max_result_bytes=1024 * 1024,
            redact_result=True,
            audit_context={"capability_policy_id": claims.policy_id},
        )
        result = await asyncio.to_thread(
            ToolSurface(gateway_registry).execute_tool,
            str(name),
            arguments,
            execution_context,
        )
        is_error = not bool(result.get("ok"))
        return _jsonrpc_result(request_id, {"content": [{"type": "text", "text": str(result.get("result_text") or result.get("message") or result)}], "structuredContent": result, "isError": is_error})
    if request_id is None:
        response.status_code = 202
        return None
    return _jsonrpc_error(request_id, -32601, "Method not found")


@mcp_router.get("")
def financial_mcp_get() -> dict[str, Any]:
    return {"name": "llm-tradebot-finance", "protocol": "MCP Streamable HTTP", "status": "ready"}


class StrategyAuthoringBegin(BaseModel):
    model_config = {'extra': 'forbid'}
    kind: Literal['research', 'screening', 'trading']


class StrategyAuthoringRevision(BaseModel):
    model_config = {'extra': 'forbid'}
    revision: int = Field(ge=1, strict=True)


def _authoring():
    from src.services.assistant_strategy_service import AssistantStrategyService
    return AssistantStrategyService()


@router.get('/strategy-drafts/{session_id}')
def strategy_draft_get(session_id: str):
    return _call(lambda: _authoring().get(session_id))


@router.post('/strategy-drafts/{session_id}')
def strategy_draft_begin(session_id: str, body: StrategyAuthoringBegin):
    if not 1 <= len(session_id) <= 80:
        raise HTTPException(422, 'Invalid session ID')
    return _call(lambda: _authoring().begin(session_id, body.kind))


@router.post('/strategy-drafts/{session_id}/sync')
def strategy_draft_sync(session_id: str):
    return _call(lambda: _authoring().sync(session_id))


@router.post('/strategy-drafts/{session_id}/validate')
def strategy_draft_validate(session_id: str, body: StrategyAuthoringRevision):
    return _call(lambda: _authoring().validate(session_id, body.revision))


@router.post('/strategy-drafts/{session_id}/save')
def strategy_draft_save(session_id: str, body: StrategyAuthoringRevision):
    return _call(lambda: _authoring().save(session_id, body.revision))
