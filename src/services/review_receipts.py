"""Validate stored review results without a client probe or a model call."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from src.agent.codex_capabilities import safe_model


def automatic_review_id(session_id, message_id, target, digest):
    return str(uuid5(NAMESPACE_URL, json.dumps(["aistock-review", session_id, message_id, target, digest])))


def independent_text(opinion: object, excerpt: str) -> bool:
    """Reject blank output and verbatim echoes, including whitespace changes."""
    if not isinstance(opinion, str) or len(opinion) > 8000:
        return False
    text = "".join(opinion.split())
    return bool(text) and text != "".join(excerpt.split())


def claude_model(model):
    return isinstance(model, str) and bool(re.fullmatch(r"claude-sonnet-[0-9]+(?:[-.][0-9]+){0,3}", model))


def _valid_completed(row, receipt, parent, proof):
    evidence, target = row.evidence, row.target
    if (not parent or parent.role != "assistant" or parent.session_id != row.session_id
            or parent.id != row.message_id or not isinstance(evidence, str) or not evidence.strip()
            or len(evidence) > 2000 or evidence not in parent.content
            or hashlib.sha256(evidence.encode()).hexdigest() != row.fingerprint
            or receipt.get("error_code") is not None or receipt.get("focus") not in ("evidence", "risk", "counterexample")):
        return False
    opinion = receipt.get("opinion")
    if target in ("manual", "claude_code_export", "workbuddy_export"):
        # An imported opinion never proves an external identity or billing route.
        return (receipt.get("origin") == "user_import" and receipt.get("identity_verified") is False
                and isinstance(opinion, str) and bool(opinion.strip()) and len(opinion) <= 8000
                and "route" not in receipt and "model" not in receipt)
    if (target not in ("claude_code", "codex_auto", "codex_app_server")
            or not independent_text(opinion, evidence) or receipt.get("isolation_verified") is not True
            or type(receipt.get("tool_count")) is not int or receipt["tool_count"] != 0):
        return False
    if target in ("claude_code", "codex_auto"):
        # Follow-up conversation is allowed. Bind to the immutable original
        # assistant message, never to the latest turn or today's model list.
        if (not proof or proof.session_id != row.session_id or proof.message_id != row.message_id
                or proof.tool_count != 0 or proof.model_source not in ("thread", "turn")
                or not safe_model(proof.model) or proof.requested_model != proof.model
                or evidence != parent.content.strip()
                or row.request_id != automatic_review_id(row.session_id, row.message_id, target, row.fingerprint)):
            return False
    model = receipt.get("model")
    if target == "claude_code":
        return (receipt.get("origin") == target and receipt.get("route") == "claude_subscription"
                and receipt.get("primary_model") == proof.model and claude_model(model)
                and receipt.get("submitted") is True and receipt.get("extra_usage_disabled") is True
                and "account_type" not in receipt and "model_source" not in receipt)
    requested = receipt.get("requested_model")
    return (receipt.get("origin") == "codex_app_server" and receipt.get("route") == "chatgpt_subscription"
            and receipt.get("account_type") == "chatgpt" and receipt.get("model_source") in ("turn", "thread")
            and bool(safe_model(model)) and (requested is None or requested == model)
            and receipt.get("submitted", True) is True and "extra_usage_disabled" not in receipt
            and (target != "codex_auto" or (requested == model and model != proof.model)))


def read_review(row, parent=None, proof=None):
    """Use the same fail-closed projection for SSE, detail and history. Never rewrite or retry."""
    try:
        receipt = json.loads(row.receipt) if row.receipt else {}
    except (ValueError, TypeError, RecursionError):
        receipt = None
    state = row.state
    if not isinstance(receipt, dict) or (state == "completed" and not _valid_completed(row, receipt, parent, proof)):
        return "failed", {"error_code": "unverified_review"}
    if state != "completed":
        receipt.pop("opinion", None)
    if state == "running" and row.created_at < datetime.now() - timedelta(minutes=2):
        state = "unknown"
    return state, receipt
