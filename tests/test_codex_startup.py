"""Exercise a real stdio subprocess without credentials or model requests."""
import sys

import pytest

from src.agent.codex_app_server_transport import (
    CodexAppServerError,
    CodexAppServerTransport,
)
from src.agent.tool_surface import ToolSurface
from src.agent.tools.execution import ToolAccessContext
from src.services import agent_backend_status_service as status


def _command(stderr, stdout=""):
    return [sys.executable, "-I", "-B", "-c", (
        "import sys; sys.stdin.readline(); "
        f"sys.stderr.write({stderr!r}); sys.stdout.write({stdout!r}); sys.exit(1)"
    )]


@pytest.mark.parametrize("detail", [
    "Operation not permitted (os error 1)", "Permission denied (os error 13)",
])
def test_startup_access_error_reported_before_account_check(monkeypatch, detail):
    command = _command(f"private-value\nError: {detail}\n")
    monkeypatch.setattr(status, "build_hardened_command", lambda **kw: command)
    result = status._probe_local_codex()
    assert result["error_code"] == "startup_permission_denied"
    assert not result["available"] and not result["isolation_verified"]
    assert result["account_type"] == result["route"] == "unknown"
    assert "权限" in result["message"]
    assert "private-value" not in str(result)


@pytest.mark.parametrize("stderr, stdout", [
    ("WARNING: could not create PATH aliases: Operation not permitted (os error 1)\n", ""),
    ("Error: Operation not permitted (os error 1)\n", "bad-json\n"),
    ("", '{"id":1,"error":{"code":-32602,"message":"bad request"}}\n'),
])
def test_nonfatal_warnings_and_real_protocol_errors_are_not_permission_failures(stderr, stdout):
    client = CodexAppServerTransport(_command(stderr, stdout), tool_surface=ToolSurface.empty(),
                                     tool_context=ToolAccessContext(), request_timeout=3)
    with pytest.raises(CodexAppServerError) as exc:
        client.start()
    assert exc.value.code == "protocol_error"
    assert client.process.poll() is not None
    assert not client.safe_cwd.exists()
