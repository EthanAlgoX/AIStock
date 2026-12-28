# -*- coding: utf-8 -*-
"""Side-effect-free compatibility status for Agent Chat backends."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import threading
import subprocess
import tempfile
import time
from typing import Any, Dict, Optional

from src.agent.agent_backend import resolve_agent_backend_id
from src.agent.codex_app_server_transport import (
    CodexAppServerError,
    CodexAppServerTransport,
    build_hardened_command,
    controlled_environment,
    is_native_windows,
    resolve_command,
)
from src.agent.codex_capabilities import host_codex_allowed, list_models, subscription, verify_isolation
from src.agent.tool_surface import ToolSurface
from src.agent.tools.execution import ToolAccessContext
from src.agent.external_agent_backend import ExternalAgentHTTPTransport, ExternalAgentTransportError
from src.config import Config, parse_env_bool, parse_env_int
from src.services.generation_backend_status_service import GenerationBackendStatusService


_PROBE_TERM_GRACE_SECONDS = 0.5
_PROBE_KILL_GRACE_SECONDS = 2.0


def _probe_process_group_alive(process_group_id: int) -> bool:
    try:
        os.killpg(process_group_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _terminate_probe_process_group(process: subprocess.Popen) -> None:
    """Synchronously reclaim the CLI launcher and its native Codex child."""
    process_group_id = process.pid
    try:
        os.killpg(process_group_id, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError:
        if process.poll() is None:
            process.terminate()

    term_deadline = time.monotonic() + _PROBE_TERM_GRACE_SECONDS
    if process.poll() is None:
        try:
            process.wait(timeout=max(0.0, term_deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
    while _probe_process_group_alive(process_group_id) and time.monotonic() < term_deadline:
        time.sleep(0.02)

    if process.poll() is None or _probe_process_group_alive(process_group_id):
        try:
            os.killpg(process_group_id, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            if process.poll() is None:
                process.kill()
        kill_deadline = time.monotonic() + _PROBE_KILL_GRACE_SECONDS
        if process.poll() is None:
            try:
                process.wait(timeout=max(0.0, kill_deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        while _probe_process_group_alive(process_group_id) and time.monotonic() < kill_deadline:
            time.sleep(0.02)

    if process.poll() is None or _probe_process_group_alive(process_group_id):
        raise CodexAppServerError(
            "resource_cleanup_failed",
            "Codex compatibility-check process group could not be reclaimed",
        )


def _run_codex_probe(
    command: list[str],
    *,
    timeout: float,
    capture_output: bool = False,
) -> subprocess.CompletedProcess:
    """Run one bounded CLI probe without orphaning the native Codex child."""
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE if capture_output else subprocess.DEVNULL,
        stderr=subprocess.PIPE if capture_output else subprocess.DEVNULL,
        text=capture_output,
        env=controlled_environment(),
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            _terminate_probe_process_group(process)
        finally:
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
        raise
    if _probe_process_group_alive(process.pid):
        _terminate_probe_process_group(process)
    return subprocess.CompletedProcess(
        command,
        process.returncode,
        stdout=stdout,
        stderr=stderr,
    )


def _schema_contains_literal(value: Any, literal: str) -> bool:
    if isinstance(value, dict):
        return literal in value or any(
            _schema_contains_literal(item, literal) for item in value.values()
        )
    if isinstance(value, list):
        return any(_schema_contains_literal(item, literal) for item in value)
    return value == literal


def _codex_protocol_schema_is_capable(schema_dir: Path) -> bool:
    requirements = {
        Path("v2", "ThreadStartParams.json"): {"dynamicTools", "runtimeWorkspaceRoots"},
        Path("v2", "ThreadStartResponse.json"): {
            "activePermissionProfile",
            "runtimeWorkspaceRoots",
        },
        Path("ClientRequest.json"): {
            "thread/inject_items",
            "turn/start",
            "turn/interrupt",
            "config/read",
            "mcpServerStatus/list",
        },
        Path("ServerRequest.json"): {"item/tool/call"},
        Path("ServerNotification.json"): {"item/completed", "turn/completed"},
    }
    for relative_path, literals in requirements.items():
        path = schema_dir / relative_path
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if not all(_schema_contains_literal(payload, literal) for literal in literals):
            return False
    return True


def evaluate_agent_backend_config(config: Config) -> Dict[str, Any]:
    """Select the backend and evaluate only request-time configuration invariants."""
    requested = str(getattr(config, "agent_backend", "auto") or "auto").strip().lower()
    try:
        selected = resolve_agent_backend_id(config)
    except ValueError as exc:
        return {
            "backend": requested or "unknown",
            "available": False,
            "error_code": getattr(exc, "code", "capability_unsupported"),
            "message": str(exc),
        }

    if getattr(config, "_agent_mode_explicit", False) and not getattr(config, "agent_mode", False):
        return {
            "backend": selected,
            "available": False,
            "error_code": "agent_mode_disabled",
            "message": "Agent mode is disabled",
        }
    if selected in {"codex_app_server", "external_runtime"} and getattr(config, "agent_arch", "single") != "single":
        return {
            "backend": selected,
            "available": False,
            "error_code": "unsupported_agent_arch",
            "message": f"{selected} currently supports single-agent Chat only",
        }
    if (
        selected == "codex_app_server"
        and int(getattr(config, "agent_orchestrator_timeout_s", 0) or 0) <= 0
    ):
        return {
            "backend": selected,
            "available": False,
            "error_code": "invalid_timeout",
            "message": "Codex Agent requires AGENT_ORCHESTRATOR_TIMEOUT_S greater than 0",
        }
    if selected == "litellm" and not config.is_agent_available():
        return {
            "backend": selected,
            "available": False,
            "error_code": "capability_unsupported",
            "message": "no_agent_primary",
        }
    if selected == "external_runtime" and not str(getattr(config, "agent_runtime_api_base", "") or "").strip():
        return {
            "backend": selected,
            "available": False,
            "error_code": "invalid_config",
            "message": "AGENT_RUNTIME_API_BASE is required",
        }
    return {
        "backend": selected,
        "available": True,
        "error_code": None,
        "message": None,
    }


# Status polling can be frequent and concurrent. Cache only sanitized metadata,
# never use it to authorize an actual turn or to bypass live checks.
_CODEX_LOCK = threading.Lock()
_CODEX_CACHE = None
_CODEX_TTL_S = 30.0


def _probe_local_codex() -> dict:
    result = {
        "backend": "codex_app_server", "available": False, "experimental": True,
        "account_type": "unknown", "route": "unknown", "isolation_verified": False,
        "model_count": 0, "models": {}, "version": None, "error_code": None, "message": None,
    }
    # Cold configuration discovery and the hardened server each launch the CLI.
    # Keep both within the browser's 30-second status request. No model turns here.
    deadline = time.monotonic() + 20
    try:
        command = build_hardened_command(timeout=9, deadline=deadline)
        with CodexAppServerTransport(
            command, tool_surface=ToolSurface.empty(), tool_context=ToolAccessContext(),
            request_timeout=9, deadline=deadline,
        ) as client:
            account = subscription(client)
            result.update(account_type=account.account_type, route=account.route,
                          version=client.version)
            account.require_native()
            models = list_models(client)
            thread = client.start_thread(tool_names=[], base_instructions="Read only.",
                                         developer_instructions="No tools.")
            verify_isolation(client, thread, None)
            result.update(isolation_verified=True, model_count=len(models), models=models)
        result["available"] = True
    except (CodexAppServerError, OSError, subprocess.SubprocessError) as error:
        code = error.code if isinstance(error, CodexAppServerError) else "runtime_unavailable"
        result.update(error_code=code, message={
            "login_required": "请在运行 AIStock 的电脑上使用 ChatGPT 账号登录 Codex。",
            "subscription_required": "未确认 ChatGPT 订阅通道，已阻止调用。",
            "command_not_found": "当前电脑未安装 Codex，或服务无法找到该命令。",
            "startup_permission_denied": "系统权限阻止了本机 Codex 启动，尚未验证订阅。请检查 AIStock 的运行权限。",
            "timeout": "Codex 连接检查超时，请稍后再试。",
        }.get(code, "无法确认 Codex 连接和只读隔离状态，已暂停使用。"))
    return result


def _codex_snapshot(*, refresh: bool = False) -> dict:
    global _CODEX_CACHE
    key = tuple(os.getenv(name) for name in ("HOME", "CODEX_HOME", "PATH"))
    with _CODEX_LOCK:
        # Recheck explicitly after sign-in, coalescing rapid repeated clicks.
        ttl = 2.0 if refresh else _CODEX_TTL_S
        if _CODEX_CACHE is None or key != _CODEX_CACHE[0] or time.monotonic() - _CODEX_CACHE[1] >= ttl:
            result = _probe_local_codex()
            _CODEX_CACHE = key, time.monotonic(), result
        return dict(_CODEX_CACHE[2])


class AgentBackendStatusService:
    """Evaluate whether the selected Chat backend can be attempted."""

    def __init__(self, *, effective_map: Optional[Dict[str, str]] = None, config: Optional[Config] = None) -> None:
        self._effective_map = {
            str(key).upper(): "" if value is None else str(value)
            for key, value in (effective_map or {}).items()
        }
        self._config = config

    def get_status(self) -> Dict[str, Any]:
        config = self._build_config()
        evaluation = evaluate_agent_backend_config(config)
        if not evaluation["available"]:
            return self._response(
                backend=evaluation["backend"],
                available=False,
                error_code=evaluation["error_code"],
                message=evaluation["message"],
            )
        if evaluation["backend"] == "litellm":
            return self._response(backend="litellm", available=True)
        if evaluation["backend"] == "external_runtime":
            return self._external_runtime_cheap_status(config)
        if not host_codex_allowed():
            return self._response(backend="codex_app_server", available=False,
                                  error_code="capability_unsupported", message="当前环境不提供本机 Codex。")
        return self._codex_cheap_status()

    def chat_snapshot(self, *, refresh: bool = False) -> Dict[str, Any]:
        """Runtime metadata for the chat page. Configuration previews remain offline."""
        config = self._build_config()
        evaluation = evaluate_agent_backend_config(config)
        if evaluation["backend"] != "codex_app_server" or not evaluation["available"]:
            return self.get_status()
        if not host_codex_allowed() or is_native_windows():
            return self._response(backend="codex_app_server", available=False,
                                  error_code="capability_unsupported", message="当前环境不提供本机 Codex。")
        return _codex_snapshot(refresh=refresh)

    def _external_runtime_cheap_status(self, config: Config) -> Dict[str, Any]:
        """Probe independent-runtime health and model metadata without running an Agent turn."""
        try:
            transport = ExternalAgentHTTPTransport(
                config.agent_runtime_api_base,
                config.agent_runtime_api_key,
            )
            status = transport.probe(timeout=3.0)
        except ExternalAgentTransportError as exc:
            return self._response(
                backend="external_runtime",
                available=False,
                error_code=exc.code,
                message=str(exc),
            )
        return self._response(
            backend="external_runtime",
            available=True,
            version=status.get("model"),
        )

    def _codex_cheap_status(self) -> Dict[str, Any]:
        if is_native_windows():
            return self._response(
                backend="codex_app_server",
                available=False,
                error_code="platform_unsupported",
                message="Codex App Server Agent is not supported on native Windows in this phase",
            )
        try:
            command = resolve_command()
        except CodexAppServerError as exc:
            return self._response(
                backend="codex_app_server",
                available=False,
                error_code=getattr(exc, "code", "command_not_found"),
                message="Codex was not found on the DSA process PATH",
            )
        try:
            with tempfile.TemporaryDirectory(prefix="dsa-codex-protocol-") as schema_dir:
                schema_result = _run_codex_probe(
                    [
                        command[0],
                        "app-server",
                        "generate-json-schema",
                        "--experimental",
                        "--out",
                        schema_dir,
                    ],
                    timeout=5,
                )
                protocol_capable = (
                    schema_result.returncode == 0
                    and _codex_protocol_schema_is_capable(Path(schema_dir))
                )
        except CodexAppServerError as exc:
            return self._response(
                backend="codex_app_server",
                available=False,
                error_code=exc.code,
                message="Codex compatibility check could not reclaim its background process",
            )
        except (OSError, subprocess.SubprocessError):
            return self._response(
                backend="codex_app_server",
                available=False,
                error_code="capability_unsupported",
                message="Codex App Server capability check failed",
            )
        if not protocol_capable:
            return self._response(
                backend="codex_app_server",
                available=False,
                error_code="capability_unsupported",
                message="This Codex installation does not expose the required dynamic-tool protocol",
            )
        version = None
        try:
            version_result = _run_codex_probe(
                [command[0], "--version"],
                timeout=5,
                capture_output=True,
            )
            if version_result.returncode == 0:
                version = version_result.stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            pass
        return self._response(
            backend="codex_app_server",
            available=True,
            version=version,
        )

    def _response(
        self,
        *,
        backend: str,
        available: bool,
        error_code: Optional[str] = None,
        message: Optional[str] = None,
        version: Optional[str] = None,
    ) -> Dict[str, Any]:
        return {
            "backend": backend,
            "available": available,
            "experimental": backend == "codex_app_server",
            "version": version,
            "error_code": error_code,
            "message": message,
        }

    def _build_config(self) -> Config:
        if self._config is not None:
            return self._config
        generation_service = GenerationBackendStatusService(effective_map=self._effective_map)
        config = generation_service.build_effective_config()
        config.agent_backend = (self._effective_map.get("AGENT_BACKEND") or "auto").strip().lower()
        config.agent_generation_backend = (
            self._effective_map.get("AGENT_GENERATION_BACKEND") or "auto"
        ).strip().lower()
        config.agent_litellm_model = (self._effective_map.get("AGENT_LITELLM_MODEL") or "").strip()
        config.agent_runtime_api_base = (self._effective_map.get("AGENT_RUNTIME_API_BASE") or "").strip()
        config.agent_runtime_api_key = (self._effective_map.get("AGENT_RUNTIME_API_KEY") or "").strip()
        config.agent_arch = (self._effective_map.get("AGENT_ARCH") or "single").strip().lower()
        config.agent_mode = parse_env_bool(self._effective_map.get("AGENT_MODE"), default=False)
        config._agent_mode_explicit = "AGENT_MODE" in self._effective_map
        config.agent_orchestrator_timeout_s = parse_env_int(
            self._effective_map.get("AGENT_ORCHESTRATOR_TIMEOUT_S"),
            600,
            field_name="AGENT_ORCHESTRATOR_TIMEOUT_S",
            minimum=0,
        )
        return config
