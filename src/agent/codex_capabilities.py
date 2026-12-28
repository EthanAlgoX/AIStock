"""Bounded, anonymous, read-only Codex metadata. Never cache permission to run."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Optional

from src.agent.codex_app_server_transport import CodexAppServerError, CodexAppServerTransport

# Official model names are slugs. Never display arbitrary CLI output, URLs or labels.
_MODEL = re.compile(r"(?:gpt-|o[0-9]|codex-)[a-z0-9._-]{0,88}")


def safe_model(value: object) -> str:
    return value if isinstance(value, str) and _MODEL.fullmatch(value) else ""


def host_codex_allowed() -> bool:
    from src.services.member_service import current_member, multi_user_enabled

    return current_member() is None and not multi_user_enabled()


@dataclass(frozen=True)
class Subscription:
    account_type: str
    route: str

    def require_native(self) -> None:
        if self.account_type == "none":
            raise CodexAppServerError("login_required", "ChatGPT login required")
        if self.route != "chatgpt_subscription":
            raise CodexAppServerError("subscription_required", "Native ChatGPT route not verified")


def subscription(client: CodexAppServerTransport) -> Subscription:
    # Deliberately project only a category. Do not serialize account or config.
    response = client.request("account/read", {"refreshToken": False})
    account = response.get("account")
    kind = account.get("type") if isinstance(account, dict) else None
    if kind not in ("chatgpt", "apiKey"):
        kind = "none" if "account" in response and account is None else "unknown"
    if kind == "apiKey":
        return Subscription(kind, "api_key")
    conf = client.request("config/read", {
        "includeLayers": False, "cwd": str(client.safe_cwd),
    }).get("config")
    if not isinstance(conf, dict) or not {"model_provider", "openai_base_url", "chatgpt_base_url"} <= conf.keys():
        return Subscription(kind, "unknown")
    if (conf.get("model_provider") not in (None, "openai")
            or conf.get("openai_base_url") is not None
            or conf.get("chatgpt_base_url") not in (None, "https://chatgpt.com/backend-api/",
                                                   "https://chatgpt.com/backend-api")
            or conf.get("model_providers")):
        return Subscription(kind, "custom")
    if response.get("requiresOpenaiAuth") is True and kind == "chatgpt":
        return Subscription(kind, "chatgpt_subscription")
    return Subscription(kind, "unknown")


def list_models(client: CodexAppServerTransport) -> dict[str, bool]:
    models: dict[str, bool] = {}
    seen = set()
    params = {}
    for _ in range(16):
        page = client.request("model/list", params)
        rows = page.get("data")
        if not isinstance(rows, list):
            break
        for row in rows:
            if isinstance(row, dict) and not row.get("hidden"):
                model = safe_model(row.get("model"))
                if model:
                    models[model] = row.get("isDefault") is True
        cursor = page.get("nextCursor")
        if cursor is None:
            return models
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            break
        seen.add(cursor)
        params = {"cursor": cursor}
    raise CodexAppServerError("protocol_error", "Invalid model catalogue")


def verify_isolation(client: CodexAppServerTransport, thread_id: str, requested: Optional[str]) -> None:
    """An empty DSA grant must also exclude every native and inherited tool."""
    meta = client.thread_metadata(thread_id)
    sandbox = meta.get("sandbox")
    if not (
        meta.get("isolated_dynamic_tools") is True
        and meta.get("approval_policy") == "never"
        and meta.get("cwd_matches") is True
        and meta.get("runtime_roots_match") is True
        and isinstance(sandbox, dict)
        and sandbox.get("type") == "readOnly"
        and sandbox.get("networkAccess") is False
        and client.inspect_external_tool_isolation(thread_id).get("passed") is True
    ):
        raise CodexAppServerError("capability_unsupported", "Codex isolation not confirmed")
    if meta.get("model_provider") != "openai":
        raise CodexAppServerError("subscription_required", "Native provider not confirmed")
    if not safe_model(meta.get("model")) or (requested and meta["model"] != requested):
        raise CodexAppServerError("model_unavailable", "Model not confirmed")
