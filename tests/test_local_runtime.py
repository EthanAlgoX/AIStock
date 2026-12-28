"""Launch competing hosts in actual OS processes against a disposable database."""
import subprocess
import sys
from pathlib import Path

import pytest

from src.services.local_runtime import exclusive_host


def test_other_process_cannot_recover_live_tasks_but_restart_can(tmp_path):
    path = tmp_path / "temporary.sqlite"
    program = """
import sys
from pathlib import Path
from src.services.local_runtime import exclusive_host
with exclusive_host(Path(sys.argv[1])):
    print('locked', flush=True)
    sys.stdin.readline()
"""
    process = subprocess.Popen([sys.executable, "-c", program, str(path)], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, cwd=Path(__file__).resolve().parents[1])
    try:
        assert process.stdout.readline().strip() == b"locked"
        with pytest.raises(RuntimeError, match="独占"):
            with exclusive_host(path):
                pytest.fail("second host must never start recovery")
        with exclusive_host(tmp_path / "other.sqlite"):
            pass
    finally:
        process.kill()
        process.wait(timeout=5)
    with exclusive_host(path):
        pass
