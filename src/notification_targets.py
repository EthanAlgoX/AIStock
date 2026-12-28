"""Private destination bindings for alerts and scheduled account briefs."""
from __future__ import annotations

from copy import copy
import hashlib
import json


def _fingerprint(config, channels):
    prefixes = tuple(channel + "_" for channel in channels) + (
        "stock_email_", "notification_", "webhook_", "serverchan",
    )
    selected = {k: v for k, v in getattr(config, "__dict__", {}).items() if k.startswith(prefixes)}
    return hashlib.sha256(json.dumps(selected, sort_keys=True, default=str).encode()).hexdigest()


def channel_binding(config, channel):
    """Keep existing single-channel fingerprints compatible across upgrades."""
    return _fingerprint(config, [channel])


def report_binding(config):
    """Freeze the configured report destinations without storing addresses."""
    from src.notification import NotificationChannel

    allowed = getattr(config, "notification_report_channels", None)
    return _fingerprint(config, [ch.value for ch in NotificationChannel if not allowed or ch.value in allowed])


def _targets(config):
    urls = getattr(config, "custom_webhook_urls", None) or ()
    unique = tuple(dict.fromkeys(url.strip() for url in urls if url.strip()))
    if len(unique) == 1:
        return {"custom": unique[0]}
    return {f"custom:{index}": url for index, url in enumerate(unique, start=1)}


def custom_bindings(config):
    """Opaque ordinal names, bound to the entire ordered route and its settings."""
    return dict.fromkeys(_targets(config), channel_binding(config, "custom"))


def bound_custom_sender(notifier, target, binding):
    """Recheck the route before each send. Never mutate the shared sender or its config."""
    from src.notification_sender.custom_webhook_sender import CustomWebhookSender

    config = copy(notifier._config_provider())
    config.custom_webhook_urls = list(config.custom_webhook_urls or ())
    url = _targets(config).get(target)
    if not url or channel_binding(config, "custom") != binding:
        return None
    sender = copy(notifier)
    config.custom_webhook_urls = [url]
    CustomWebhookSender.__init__(sender, config)
    if target.startswith("custom:"):
        sender._custom_http_refused = False
    return sender
