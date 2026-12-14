"""CLI 与面板共用的进程锁。调用方持有，执行器不重复加锁。"""

import fcntl
from contextlib import contextmanager
from pathlib import Path

from runtime import paths
from runtime.errors import StopRun


@contextmanager
def game_lock(root: Path | None = None):
    # 单株和批量任务共享同一个游戏实例，不能交错下发动作。
    if root is None:
        root = paths.RUNS
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".water-one.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StopRun("已有农场任务运行中。") from None
        yield
