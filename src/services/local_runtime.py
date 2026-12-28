"""Protect local SQLite task recovery from overlapping desktop/API hosts."""
from contextlib import contextmanager
import os
from pathlib import Path


@contextmanager
def local_runtime_owner():
    from src.auth import access_mode
    from src.storage import DatabaseManager

    if access_mode() != "local":
        yield
        return
    db = DatabaseManager.get_instance()
    if not db._sqlite_file_db:
        yield
        return
    with exclusive_host(Path(db._engine.url.database).resolve()):
        yield


@contextmanager
def exclusive_host(database: Path):
    """Advisory locks are released by the OS, even after abrupt termination.

    Never unlink a lock file while another host may have opened its inode.
    """
    lock = database.with_name(database.name + ".runtime.lock")
    with lock.open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError(
                "无法独占本地任务数据库。请检查文件权限，或连接已运行的 AIStock 服务。"
            ) from exc
        yield
