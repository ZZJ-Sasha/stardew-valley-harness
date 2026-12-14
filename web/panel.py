"""本机单角色执行服务。服务器保存待确认任务，浏览器只提交一次性票据和决定。"""

import logging
import secrets
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic

from agent.dispatch import dispatch
from game.adapter import AdapterError
from runtime.errors import StopRun
from runtime.lock import game_lock
from runtime.recorder import Recorder
from web.preflight import Prepared, prepare, state
from web.progress import Progress

logger = logging.getLogger(__name__)


@dataclass
class Proposal:
    original: str
    prepared: Prepared
    expires: float
    labels: tuple[str, ...] = ()


class ConnectedGame:
    """切档时中止任务。对没有 LoadId 的旧档，仍由执行器核对每一步现场。"""

    def __init__(self, game, initial):
        self.game = game
        self.identity = initial["SaveId"], initial.get("LoadId")

    def observe(self):
        raw = self.game.observe()
        if (raw.get("SaveId"), raw.get("LoadId")) != self.identity:
            raise StopRun("游戏已重新读档，请重新检查现场。")
        return raw

    def __getattr__(self, name):
        return getattr(self.game, name)


class Panel:
    def __init__(self, game, root: Path):
        self.game, self.root = game, root
        self.lock = Lock()
        self.proposals: dict[str, Proposal] = {}
        self.scene = {}
        self.job: Progress | None = None
        self.cancelled = Event()
        self.worker = None

    @property
    def active(self):
        return self.job is not None and self.job.ended is None

    def _observe(self):
        raw = self.game.observe()
        snapshot = state(raw, self.root)
        session = snapshot.get("session")
        if session and session != self.scene.get("session"):
            self.proposals.clear()
            self.job = None
        self.scene = snapshot
        return raw

    def read(self):
        with self.lock:
            if not self.active:
                try:
                    with game_lock(self.root):
                        self._observe()
                except (AdapterError, StopRun) as exc:
                    msg = str(exc) if isinstance(exc, StopRun) else "没能连上游戏，请先启动实验游戏并载入农场。"
                    return dict(ready=False, message=msg, actions=[], resume=None)
            scene = {k: v for k, v in self.scene.items() if k != "session"}
            if self.active:
                scene.update(actions=[], resume=None)
                for key in ("location", "money", "clock", "water", "stamina"):
                    scene[key] = self.job.data[key]
            return scene

    def current(self):
        with self.lock:
            return self.job.view() if self.job else None

    def _ticket(self, original, prepared, labels=()):
        now = monotonic()
        self.proposals = {k: v for k, v in self.proposals.items() if v.expires > now}
        if len(self.proposals) >= 16:
            self.proposals.pop(next(iter(self.proposals)))
        token = secrets.token_urlsafe(24)
        self.proposals[token] = Proposal(original, prepared, now + 300, tuple(labels))
        return token

    def plan(self, text: str, version: str | None = None):
        with self.lock:
            if self.active:
                raise StopRun("角色正在工作，请等待当前任务结束。")
            with game_lock(self.root):
                raw = self._observe()
                if version is not None and version != self.scene.get("version"):
                    raise StopRun("游戏或任务进度已变化，请刷新面板再安排。")
                draft = prepare(text, raw, self.root)
                return dict(draft.public, token=self._ticket(text, draft))

    def start(self, token, decision, choice, *, resume=False):
        with self.lock, ExitStack() as stack:
            if self.active:
                raise StopRun("角色正在工作，请等待当前任务结束。")
            item = self.proposals.pop(token, None)
            if not item or item.expires <= monotonic():
                raise StopRun("这次安排已过期或已提交，请重新检查。")
            info = item.prepared.public
            if resume != (info["kind"] == "resume"):
                raise StopRun("请重新检查要继续的任务。")
            if (item.labels and (choice is None or not 0 <= choice < len(item.labels))
                    or not item.labels and choice is not None):
                raise StopRun("请选择当前列出的后续任务。")
            if info["purchase"]:
                if decision != "purchase" and not (decision == "stock" and info["stockFeasible"]):
                    raise StopRun("请确认本次购买，或选择只用库存。")
            elif decision != "execute":
                raise StopRun("本次不需要购买，请重新检查。")
            stack.enter_context(game_lock(self.root))
            raw = self._observe()
            fresh = prepare(item.original, raw, self.root)
            if (fresh.fingerprint != item.prepared.fingerprint or fresh.public != info
                    or fresh.clock < item.prepared.clock):
                raise StopRun("角色、资源或上次任务已有变化，请重新确认。")
            self.proposals.clear()
            self.cancelled = Event()
            self.job = Progress(info, self.scene, decision)
            # 将同一文件锁移交给工作线程，确保从核对报价到最后一次回读全程独占。
            guard = stack.pop_all()
            try:
                self.worker = Thread(target=self._execute, name="farm-task",
                                     args=(guard, ConnectedGame(self.game, raw), item, decision, choice))
                self.worker.start()
            except Exception:
                guard.close()
                self.job = None
                raise
            return self.job.view()

    def _execute(self, guard, game, item, decision, choice):
        job = self.job
        error = None

        def notify(entry):
            with self.lock:
                job.event(entry)

        def choose(labels):
            if item.labels:
                if tuple(labels) != item.labels:
                    raise StopRun("后续可选范围已变化，请重新检查。")
                return choice
            job.labels = labels
            return None

        try:
            with guard:
                log = Recorder(self.root, notify=notify, cancelled=self.cancelled.is_set)
                log.check_stop()
                dispatch(item.prepared.text, game, log, choose=choose,
                         authorize=partial(item.prepared.authorize, decision=decision))
        except (StopRun, AdapterError) as exc:
            error = exc
        except Exception as exc:
            logger.exception("面板任务未完成")
            error = exc
        finally:
            with self.lock:
                if job.labels and job.outcome == "choice" and not error:
                    job.data.update(choices=job.labels, token=self._ticket(item.original, item.prepared, job.labels))
                job.finish(error)

    def stop(self, task_id):
        with self.lock:
            if not self.job or self.job.data["id"] != task_id:
                raise StopRun("这项任务已结束，请刷新面板。")
            if self.active:
                self.cancelled.set()
                self.job.data["status"] = "stopping"
            return self.job.view()

    def close(self):
        with self.lock:
            self.cancelled.set()
            thread = self.worker
        if thread:
            thread.join()
