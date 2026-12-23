"""Bounded recovery for explicit, OCR-recognized hot-update restart prompts.

This module contains no capture, window or input implementation.  The launcher
provides those operations; tests provide a deterministic clock and processes.
Only the exact title/action vocabulary below can authorize a confirmation
click.  Ordinary startup is never blocked by this state machine.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import threading
from typing import Callable, Iterable, Sequence


_HOT_TITLE_KEYWORDS = (
    "更新已完成",
    "更新完成",
    "更新完毕",
    "重新启动游戏",
    "重启游戏",
)
_ACTION_LABELS = frozenset(("确认", "确定", "重新启动游戏", "重启游戏", "立即重启"))
_EPSILON = 1e-9
_RECOVERY_LOCK = threading.Lock()


class HotUpdateError(RuntimeError):
    """A readable failure; callers must not turn this into successful startup."""


class HotUpdateCancelled(HotUpdateError):
    """The launcher's shutdown/cancellation signal won the race."""


@dataclass(frozen=True)
class OcrWord:
    text: str
    confidence: float
    left: float
    top: float
    right: float
    bottom: float

    @property
    def center_x(self) -> float:
        return (self.left + self.right) / 2.0

    @property
    def center_y(self) -> float:
        return (self.top + self.bottom) / 2.0


@dataclass(frozen=True)
class HotUpdatePrompt:
    title: str
    button: str
    x: float
    y: float


@dataclass(frozen=True)
class HotUpdateInspection:
    kind: str
    prompt: HotUpdatePrompt | None = None
    detail: str = ""


@dataclass(frozen=True)
class HotUpdateTimeouts:
    confirm: float = 30.0
    click_retry: float = 1.5
    max_clicks: int = 2
    poll: float = 0.4
    exit: float = 40.0
    auto_start: float = 25.0
    startup: float = 30.0

    def __post_init__(self) -> None:
        if min(self.confirm, self.click_retry, self.poll, self.exit, self.auto_start, self.startup) <= 0:
            raise ValueError("热更恢复的各阶段超时/轮询必须大于 0")
        if self.max_clicks < 1:
            raise ValueError("热更确认最多点击次数至少为 1")


@dataclass(frozen=True)
class HotUpdateResult:
    detected: bool
    recovered: bool
    new_pid: int | None = None
    window: int = 0
    clicks: int = 0
    launched_fallback: bool = False
    waited: float = 0.0


def _normalized(text: str) -> str:
    return "".join(str(text).split()).strip("。.!！?？:：")


def _is_title(text: str) -> bool:
    norm = _normalized(text)
    return any(keyword in norm for keyword in _HOT_TITLE_KEYWORDS)


def _is_action(text: str) -> bool:
    return _normalized(text) in _ACTION_LABELS


def inspect_hot_update_prompt(words: Sequence[OcrWord] | None) -> HotUpdateInspection:
    """Classify OCR words without guessing unknown dialogs or ambiguous buttons."""
    if words is None:
        return HotUpdateInspection("unavailable", detail="OCR 或画面暂时不可用")
    if not words:
        return HotUpdateInspection("none")
    titles = [item for item in words if _is_title(item.text)]
    if not titles:
        return HotUpdateInspection("none")
    actions = [item for item in words if _is_action(item.text)]
    # A title such as the button text "重新启动游戏" may itself be clickable.
    # If a separate explicit confirmation label exists, prefer it.
    non_title_actions = [item for item in actions if not _is_title(item.text)]
    if len(actions) > 1 and len(non_title_actions) == 1:
        actions = non_title_actions
    if len(actions) != 1:
        reason = "未找到唯一明确的确认按钮" if not actions else "未找到唯一明确的确认按钮（存在多个可能）"
        return HotUpdateInspection("incomplete", detail=reason)
    button = actions[0]
    return HotUpdateInspection(
        "ready",
        HotUpdatePrompt(
            title=titles[0].text,
            button=button.text,
            x=button.center_x,
            y=button.center_y,
        ),
    )


@contextmanager
def recovery_guard():
    """Non-blocking, process-local single-flight guard for restart recovery."""
    acquired = _RECOVERY_LOCK.acquire(False)
    try:
        yield acquired
    finally:
        if acquired:
            _RECOVERY_LOCK.release()


def _failure(stage: str, error: BaseException) -> HotUpdateError:
    if isinstance(error, HotUpdateCancelled):
        return error
    return HotUpdateError(f"{stage}: {error}")


class _Recovery:
    def __init__(self, ops, timeouts: HotUpdateTimeouts):
        self.ops = ops
        self.t = timeouts
        self.started = float(ops.now)
        self.clicks = 0
        self.last_click: float | None = None
        self.deadline = self.started + timeouts.confirm
        self.baseline: dict[int, tuple[float, str | None]] = {}

    def now(self) -> float:
        return float(self.ops.now)

    def cancel(self) -> None:
        try:
            self.ops.check_cancel()
        except HotUpdateCancelled:
            raise
        except Exception as exc:
            raise _failure("检查启动取消状态失败", exc) from exc

    def pause(self, seconds: float) -> None:
        self.cancel()
        try:
            self.ops.sleep(max(0.0, seconds))
        except HotUpdateCancelled:
            raise
        except Exception as exc:
            raise _failure("等待热更重启时失败", exc) from exc
        self.cancel()

    def scan(self) -> HotUpdateInspection:
        self.cancel()
        try:
            words = self.ops.scan_words()
        except HotUpdateCancelled:
            raise
        except Exception as exc:
            raise _failure("无法读取热更提示（截图/OCR 失败）", exc) from exc
        return inspect_hot_update_prompt(words)

    def snapshot(self) -> tuple[set[int], bool, list[int]]:
        """Return current pids, whether any baseline process is alive, and new pids."""
        self.cancel()
        try:
            current = {int(pid) for pid in self.ops.game_pids()}
            old_alive = False
            for pid, (created, _exe) in self.baseline.items():
                if bool(self.ops.pid_alive(pid, created)):
                    old_alive = True
            new: list[int] = []
            for pid in current:
                try:
                    identity = self.ops.process_identity(pid)
                except Exception as exc:
                    raise _failure(f"无法读取游戏进程 {pid} 的身份", exc) from exc
                if identity is None:
                    continue
                baseline = self.baseline.get(pid)
                if baseline is None or baseline[0] != identity[0]:
                    new.append(pid)
            return current, old_alive, sorted(new)
        except HotUpdateCancelled:
            raise
        except HotUpdateError:
            raise
        except Exception as exc:
            raise _failure("无法读取游戏进程状态", exc) from exc

    def initialize_processes(self) -> None:
        self.cancel()
        try:
            pids = {int(pid) for pid in self.ops.game_pids()}
            self.baseline = {}
            for pid in pids:
                identity = self.ops.process_identity(pid)
                if identity is None or identity[0] is None:
                    raise HotUpdateError(f"无法记录旧游戏进程 {pid} 的创建时间/路径，拒绝执行热更重启")
                self.baseline[pid] = (float(identity[0]), identity[2] if len(identity) > 2 else None)
        except HotUpdateCancelled:
            raise
        except HotUpdateError:
            raise
        except Exception as exc:
            raise _failure("无法记录旧游戏进程身份", exc) from exc
        if not self.baseline:
            raise HotUpdateError("未能识别待退出的旧游戏进程，拒绝确认热更或启动第二个实例")

    def inspect_ready_and_click(self, inspection: HotUpdateInspection) -> None:
        if self.clicks >= self.t.max_clicks:
            raise HotUpdateError(
                f"热更确认已达到最多点击 {self.t.max_clicks} 次，提示仍然存在；"
                "未把重复提示当成成功，也未补拉起游戏"
            )
        now = self.now()
        if now >= self.deadline - _EPSILON:
            raise HotUpdateError(
                f"等待热更确认超时（{self.t.confirm:g}s），已点击 {self.clicks} 次；未补拉起游戏"
            )
        self.cancel()
        try:
            activated = bool(self.ops.activate_window())
        except HotUpdateCancelled:
            raise
        except Exception as exc:
            raise _failure("无法将游戏窗口切到前台以确认热更", exc) from exc
        if not activated:
            raise HotUpdateError("无法把游戏窗口切到真实前台，未发送热更确认点击")
        # Re-scan after activation/visibility checks.  A stale OCR result must
        # not authorize a click at coordinates that no longer contain the prompt.
        fresh = self.scan()
        if fresh.kind != "ready":
            if fresh.kind == "none":
                raise HotUpdateError("热更提示在确认点击前消失，未发送点击；不能据此声称重启成功")
            if fresh.kind == "unavailable":
                raise HotUpdateError("确认前无法再次读取热更提示，未发送点击")
            raise HotUpdateError(f"热更确认前画面发生变化（{fresh.detail or fresh.kind}），未发送点击")
        self.cancel()
        if self.now() >= self.deadline - _EPSILON:
            raise HotUpdateError(
                f"等待热更确认超时（{self.t.confirm:g}s），已点击 {self.clicks} 次；未发送新的点击"
            )
        self.clicks += 1
        button = fresh.prompt
        assert button is not None
        try:
            self.ops.click(button.x, button.y)
        except HotUpdateCancelled:
            raise
        except Exception as exc:
            raise _failure("发送热更确认点击失败", exc) from exc
        self.last_click = self.now()

    def resolve_confirmation(self) -> None:
        inspection = self.scan()
        if inspection.kind in ("none", "unavailable"):
            raise HotUpdateError("无法读取热更提示，未点击或补拉起游戏")
        while True:
            if self.last_click is not None and self.now() >= self.deadline - _EPSILON:
                if inspection.kind == "ready":
                    raise HotUpdateError(
                        f"等待热更确认超时（{self.t.confirm:g}s），已点击 {self.clicks} 次，提示仍然存在；未补拉起游戏"
                    )
                raise HotUpdateError(
                    f"热更确认后无法读取或无法安全操作提示（{inspection.detail or inspection.kind}），"
                    f"已点击 {self.clicks} 次；未补拉起游戏"
                )
            if inspection.kind == "ready":
                retry_at = (self.last_click + self.t.click_retry) if self.last_click is not None else self.now()
                if self.now() + _EPSILON < retry_at:
                    self.pause(min(self.t.poll, retry_at - self.now(), self.deadline - self.now()))
                    inspection = self.scan()
                    continue
                self.inspect_ready_and_click(inspection)
                inspection = self.scan()
                continue
            if inspection.kind == "none":
                if self.clicks == 0:
                    raise HotUpdateError("热更提示在没有确认点击的情况下消失，未补拉起游戏")
                return
            # Incomplete or temporarily unavailable: never click, but poll for
            # a bounded time so a transient OCR frame can still be resolved.
            if self.now() >= self.deadline - _EPSILON:
                reason = inspection.detail if inspection.kind == "incomplete" else "OCR/画面不可用"
                raise HotUpdateError(
                    f"等待热更确认超时（{self.t.confirm:g}s）：{reason or '未找到唯一明确的确认按钮'}；"
                    f"已点击 {self.clicks} 次，未补拉起游戏"
                )
            self.pause(min(self.t.poll, self.deadline - self.now()))
            inspection = self.scan()

    def wait_for_restart(self) -> HotUpdateResult:
        exit_deadline = self.now() + self.t.exit
        auto_deadline: float | None = None
        while True:
            self.cancel()
            _current, old_alive, new = self.snapshot()
            if new:
                if old_alive:
                    raise HotUpdateError("检测到旧进程尚未退出却出现新游戏进程；未补拉起第二个实例")
                if len(new) != 1:
                    raise HotUpdateError(f"识别到多个新游戏进程 {new}，无法唯一登记/授权窗口")
                return self._await_window(new[0], False)
            if old_alive:
                if self.now() >= exit_deadline - _EPSILON:
                    raise HotUpdateError(
                        f"等待旧游戏进程退出超时（{self.t.exit:g}s），已点击热更确认 {self.clicks} 次；"
                        "旧进程仍存活，绝不补拉起第二个实例"
                    )
                self.pause(min(self.t.poll, exit_deadline - self.now()))
                continue
            if auto_deadline is None:
                auto_deadline = self.now() + self.t.auto_start
            if self.now() < auto_deadline - _EPSILON:
                self.pause(min(self.t.poll, auto_deadline - self.now()))
                continue
            # Old PID exited and the updater's own restart did not appear in
            # time.  The caller permits exactly one bounded fallback launch.
            if _current:
                raise HotUpdateError("旧进程退出后仍有不确定的游戏进程，拒绝补拉起")
            self.cancel()
            try:
                hwnd = self.ops.fallback_launch()
            except HotUpdateCancelled:
                raise
            except Exception as exc:
                raise _failure("自动重启超时后补拉起游戏失败", exc) from exc
            if not hwnd:
                raise HotUpdateError(
                    "自动重启超时后补拉起游戏失败：官方启动器未返回有效窗口；不重复尝试"
                )
            return self._await_fallback_pid(int(hwnd))

    def _await_window(self, pid: int, fallback: bool) -> HotUpdateResult:
        try:
            identity = self.ops.process_identity(pid)
        except Exception as exc:
            raise _failure(f"无法读取新游戏进程 {pid} 的身份", exc) from exc
        if identity is None:
            raise HotUpdateError(f"新游戏进程 {pid} 尚未提供可读创建时间/路径，无法确认重启")
        created = float(identity[0])
        deadline = self.now() + self.t.startup
        while True:
            self.cancel()
            try:
                alive = bool(self.ops.pid_alive(pid, created))
            except Exception as exc:
                raise _failure("无法确认新游戏进程存活", exc) from exc
            if not alive:
                raise HotUpdateError(f"新游戏进程 {pid} 在窗口稳定前退出")
            try:
                window = int(self.ops.window_for({pid}))
            except Exception as exc:
                raise _failure("无法查找新游戏进程的窗口", exc) from exc
            if window:
                return HotUpdateResult(
                    detected=True,
                    recovered=True,
                    new_pid=pid,
                    window=window,
                    clicks=self.clicks,
                    launched_fallback=fallback,
                    waited=self.now() - self.started,
                )
            if self.now() >= deadline - _EPSILON:
                raise HotUpdateError(
                    f"新游戏进程 {pid} 已出现，但等待其有效窗口超时（{self.t.startup:g}s）"
                )
            self.pause(min(self.t.poll, deadline - self.now()))

    def _await_fallback_pid(self, hwnd: int) -> HotUpdateResult:
        deadline = self.now() + self.t.startup
        while True:
            self.cancel()
            _current, old_alive, new = self.snapshot()
            if old_alive:
                raise HotUpdateError("补拉起后检测到旧进程仍未退出，拒绝把新窗口当作成功")
            if len(new) > 1:
                raise HotUpdateError(f"补拉起后识别到多个新游戏进程 {new}，无法唯一确认所有权")
            if len(new) == 1:
                pid = new[0]
                try:
                    identity = self.ops.process_identity(pid)
                except Exception as exc:
                    raise _failure(f"无法读取补拉起进程 {pid} 的身份", exc) from exc
                if identity is not None:
                    try:
                        window = int(self.ops.window_for({pid}))
                    except Exception as exc:
                        raise _failure("无法查找补拉起游戏的窗口", exc) from exc
                    if window or hwnd:
                        # The official launcher's hwnd is only accepted when
                        # exactly one new, identity-readable PID was observed.
                        return HotUpdateResult(
                            detected=True,
                            recovered=True,
                            new_pid=pid,
                            window=window or hwnd,
                            clicks=self.clicks,
                            launched_fallback=True,
                            waited=self.now() - self.started,
                        )
            if self.now() >= deadline - _EPSILON:
                raise HotUpdateError(
                    f"补拉起游戏后等待唯一的新进程及窗口超时（{self.t.startup:g}s）；不重复拉起"
                )
            self.pause(min(self.t.poll, deadline - self.now()))


def recover_hot_update(ops, timeouts: HotUpdateTimeouts | None = None) -> HotUpdateResult:
    """Drive the bounded confirmation/exit/auto-start/fallback sequence.

    ``ops`` is a narrow protocol supplied by the launcher (and by fake objects
    in tests).  No action is performed when the single-flight guard is busy.
    """
    t = timeouts or HotUpdateTimeouts()
    with recovery_guard() as acquired:
        if not acquired:
            raise HotUpdateError("热更重启恢复已在进行中，拒绝重复触发启动/点击")
        recovery = _Recovery(ops, t)
        recovery.cancel()
        first = recovery.scan()
        if first.kind in ("none", "unavailable"):
            return HotUpdateResult(detected=False, recovered=False, waited=recovery.now() - recovery.started)
        recovery.initialize_processes()
        recovery.resolve_confirmation()
        return recovery.wait_for_restart()
