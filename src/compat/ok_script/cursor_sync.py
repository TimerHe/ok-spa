"""光标同步后台交互后端。

ok-script 自带的 ``PostMessageInteraction`` 只投递窗口消息：部分 UMG 按钮/卡片
只播放点击音却不触发，因为游戏按真实光标位置与鼠标状态处理 UI。实测发现
两件事：

1. 对按钮/卡片这类 UMG 控件，先把真实光标移动到目标点，再向窗口投递
   ``WM_MOUSEMOVE`` 与按键消息，点击才生效；点击结束后把光标还给用户
   （仅当光标仍停在目标点且用户没有按键时）。
2. 游戏客户端会按应用激活状态过滤后台鼠标消息，投递按键前需要向目标窗口
   发送 ``WM_ACTIVATEAPP(TRUE, 前台线程 id)`` 伪装激活，结束后恢复。

本类继承 ``PostMessageInteraction``，因此键盘、滚轮、长按等仍走框架原有的
纯窗口消息路径；覆盖 ``click``（光标同步点击）与 ``mouse_down`` /
``mouse_up``（长按期间维持应用激活状态），并屏蔽框架的 ``WM_ACTIVATE``
伪造（只保留本类同步投递的 ``WM_ACTIVATEAPP`` 应用激活状态）。
``is_background_interaction`` 会把本类识别为后台后端，任务守卫不再要求游戏
位于 OS 前台。

前台回落：实测游戏窗口已经在前台时，再向它投递
``WM_LBUTTONDOWN``/``WM_LBUTTONUP`` 反而不会被客户端当成点击（自动历练的
“进入历练”按钮就卡在这里）。因此当 ``GetForegroundWindow`` 就是游戏时，
``click`` / ``mouse_down`` / ``mouse_up`` / ``scroll``
改用真实前台路径：``SetCursorPos`` 到目标点，确认光标就位、用户没有占用
输入且目标未被遮挡，再用 ``mouse_event`` 发真实鼠标按键/滚轮；只有游戏不在
前台时才投递窗口消息并伪装 ``WM_ACTIVATEAPP``。这样同一后端在“后台点菜单”
和“导航切回前台后点按钮/按住战斗”两种状态下都能工作。

导航例外：游戏在后台会忽略镜头/移动消息，镜头也只认真实鼠标的
相对位移。因此自动历练与旅馆的转视角、按住移动键由 ``navigation.py``、
``camera_control.py``、``hotel/adapter.py`` 和 ``training_flow.py`` 在动作前
把游戏窗口切回真实前台并使用真实鼠标/键盘，完成后游戏保持在前台；菜单点击
与战斗按键仍走本类的后台路径。详见 ``src/compat/ok_script/navigation.py``。

激活状态（实测 + 上游核实）：ok-script 的 ``PostMessageInteraction`` 在发送
键鼠消息前会投递 ``WM_ACTIVATE(WA_ACTIVE)`` 伪装窗口激活。实测这会让引擎
Slate 误以为窗口已经激活（并清掉“激活时重新捕获鼠标”的标记），之后真正把
游戏切回前台时引擎不再重新捕获鼠标，表现为光标常显、镜头不跟随，要 Alt+Tab
出去再回来才恢复；加载界面期间手动切回游戏也会稳定复现。客户端只用应用
激活状态过滤后台鼠标消息，因此本类屏蔽框架的 ``WM_ACTIVATE`` 伪造，只同步
投递 ``WM_ACTIVATEAPP(TRUE/FALSE)``（每次后台点击/长按前后，以及切回真实
前台之前补发 FALSE），不改变系统焦点。

消息顺序（实测）：只把伪造的应用激活/撤销用 ``PostMessage`` 放进队列时，游戏
在后台被节流，队列里的撤销消息可能晚于 ``SetForegroundWindow`` 触发的真实
激活才被处理，把刚切回前台的窗口又置为失活（现象仍是光标常显、镜头不跟随，
手动 Alt+Tab 出去再回来才恢复）。所以伪造的 ``WM_ACTIVATEAPP(TRUE/FALSE)``
改为 ``SendMessageTimeout`` 同步送达：鼠标消息总是在伪造激活被处理之后才
投递，切回真实前台也一定发生在撤销被处理之后。

核实依据（ok-script==3.0.31）：``BaseInteraction`` 没有提供“移动真实光标后
再向目标窗口投递消息”的能力，也没有后台输入的应用激活状态管理；这是项目级
适配，统一收敛在 ``src/compat/ok_script``，契约守卫见
``tests/TestCursorSyncBackground.py``。

已知边界（沿用并记录实测结论）：

- 后台状态下的纯窗口消息（本后端的键盘、长按、滚轮）不会移动光标；需要光标
  同步的 UMG 点击由 ``click`` 负责。
- 历练界面点击（``src/foreground_click.py``）对本后端放行：后台分支只检查
  任务停止、用户占用输入与窗口可见，不再要求游戏位于 OS 前台或把窗口提到
  前台，然后经框架 ``task.move`` + ``task.click`` 完成一次点击（游戏在前台
  时 ``task.click`` 会走真实鼠标回落）。普通 ``PostMessageInteraction`` 与
  其他后端仍被拒绝。
- 后台方案会短暂移动真实光标，不能在用户正在操作鼠标/键盘时抢占；检测到
  用户按键或光标被移走时本次点击直接放弃（返回 False），不会把光标拉回。
- 前台回落只在“目标点确实属于游戏窗口且游戏仍是前台窗口”时按下真实鼠标；
  中途用户切走窗口或按键占用输入会放弃本次点击（可能已经按下，会在
  ``finally`` 里释放）。

输入所有权（P0-1）：本类记录自己实际按下的鼠标键/键盘键、借用的用户光标，
并通过 ``input_ownership()`` 给出只读快照；``mouse_up`` / ``send_key_up``
只释放快照里的输入，``forced_release.force_release_input`` 也复用同一入口。
``post`` 会先确认目标窗口仍然有效、可见且未最小化，投递失败时本次点击返回
``False`` 且不登记所有权；后台滚轮先投递 ``WM_MOUSEMOVE``（客户区坐标）再
投递 ``WM_MOUSEWHEEL``（屏幕坐标）。
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time

import win32api
import win32con
import win32gui
import win32process

from ok.device.interaction_methods import PostMessageInteraction
from ok.util.logger import Logger

logger = Logger.get_logger(__name__)

WM_ACTIVATEAPP = 0x001C

#: 同步投递伪造激活/撤销消息时的等待上限（毫秒）。游戏在后台被节流时，
#: 一帧可能要几十到几百毫秒才处理一次消息。
ACTIVATION_MESSAGE_TIMEOUT_MS = 1000

# 用户正在使用的输入：鼠标键、X 键、Shift/Ctrl/Alt、左右 Win。
_USER_INPUT_VKS = (
    0x01, 0x02, 0x04, 0x05, 0x06,  # LBUTTON/RBUTTON/MBUTTON/XBUTTON1/XBUTTON2
    0x10, 0x11, 0x12,              # SHIFT/CONTROL/MENU
    0x5B, 0x5C,                    # LWIN/RWIN
)

# key -> (按下消息, 按下时的 wParam 鼠标键掩码, 抬起消息)
_BUTTONS = {
    "left": (win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, win32con.WM_LBUTTONUP),
    "middle": (win32con.WM_MBUTTONDOWN, win32con.MK_MBUTTON, win32con.WM_MBUTTONUP),
    "right": (win32con.WM_RBUTTONDOWN, win32con.MK_RBUTTON, win32con.WM_RBUTTONUP),
}


def _cursor_pos():
    return win32api.GetCursorPos()


def _set_cursor_pos(point):
    win32api.SetCursorPos((int(point[0]), int(point[1])))


def _user_input_held():
    """只读探测用户是否正按着鼠标键/修饰键（不注入、不吞输入）。"""
    try:
        return any(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in _USER_INPUT_VKS)
    except Exception:
        # 探测失败时按“用户占用”处理，宁可不点也不抢光标。
        return True


_REAL_BUTTON_FLAGS = {
    "left": (win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP),
    "middle": (win32con.MOUSEEVENTF_MIDDLEDOWN, win32con.MOUSEEVENTF_MIDDLEUP),
    "right": (win32con.MOUSEEVENTF_RIGHTDOWN, win32con.MOUSEEVENTF_RIGHTUP),
}


def _real_button(down, key):
    """用真实鼠标输入按下/抬起一个按键（只在前台回落里使用）。"""
    flags = _REAL_BUTTON_FLAGS[key][0 if down else 1]
    win32api.mouse_event(flags, 0, 0, 0, 0)


def _real_wheel(scroll_amount):
    """用真实滚轮输入滚动（只在前台回落里使用）。"""
    win32api.mouse_event(
        win32con.MOUSEEVENTF_WHEEL, 0, 0, int(win32con.WHEEL_DELTA * scroll_amount), 0
    )


def _point_hits_window(root_hwnd, screen_x, screen_y):
    """目标屏幕点当前是否真的落在游戏窗口上（只读探针，测试可替换）。"""
    try:
        from src.compat.ok_script.window_probe import point_hits_window

        return bool(point_hits_window(root_hwnd, screen_x, screen_y))
    except Exception:
        return False


def _window_shown(hwnd):
    """目标窗口当前是否仍然有效、可见且未最小化（只读探针，测试可替换）。"""
    try:
        from src.compat.ok_script.window_probe import is_window_shown, window_root

        return bool(is_window_shown(window_root(hwnd)))
    except Exception:
        return False


@dataclass(frozen=True)
class InputOwnership:
    """本交互后端输入持有情况的只读快照。

    ``mouse`` 只包含本后端确实按下的鼠标键（前台真实按键与后台投递的按键），
    ``keys`` 是已投递按下、尚未抬起的键盘键；``borrowed_cursor`` 表示是否
    借用着用户的光标（前台长按期间）；``epoch`` 在持有集合或光标借用状态
    变化时单调递增。调用方据此判断“这个键现在是不是还由本后端持有”，
    不需要导入任何钩子实现。
    """

    mouse: frozenset = frozenset()
    keys: frozenset = frozenset()
    borrowed_cursor: bool = False
    epoch: int = 0

    def owns_mouse(self, name):
        return str(name).strip().lower() in self.mouse

    def owns_key(self, name):
        return str(name).strip().lower() in self.keys


@dataclass(frozen=True)
class MouseHoldState:
    """One held mouse button together with the input route it was sent on.

    ``real`` is True only when the button is physically held by the foreground
    fallback.  A real hold cannot survive the game losing and regaining the
    foreground: Windows drops the game's mouse capture on the first switch, so
    the button must be released and pressed again even though the key is still
    down.  Posted holds have the opposite requirement when the game becomes the
    foreground window.  ``route_epoch`` changes on either foreground transition
    and on a window-identity change; ``current`` compares the hold's recorded
    route with the current one.

    The backend keeps ownership until its normal ``mouse_up`` succeeds;
    observing a stale route never silently forgets a real button that still
    needs releasing.
    """

    key: str
    real: bool
    route_epoch: int
    target: tuple
    current: bool

    @property
    def mode(self):
        return "real" if self.real else "posted"


class CursorSyncBackground(PostMessageInteraction):
    """后台窗口消息 + 光标同步点击；在连接方式下拉中显示为类名。"""

    #: 光标移到目标后的稳定时间（秒），让 UMG 处理悬停状态。
    SETTLE_SECONDS = 0.03
    #: 点击结束后的短暂停顿，让窗口处理抬起消息后再归还光标。
    AFTER_UP_SECONDS = 0.02
    # 后台的 WM_LBUTTONDOWN 只是投递，游戏不一定接收成持续按住。只在新的
    # 战斗 HUD 帧上、以有限次数重投按下消息。不能靠
    # 定时器盲重投，也不能把刷新无限延长成“永远按住”。
    BACKGROUND_HOLD_REFRESH_INTERVAL = 0.35
    BACKGROUND_HOLD_REFRESH_LIMIT = 3

    def __init__(self, capture, hwnd_window):
        super().__init__(capture, hwnd_window)
        self._state_lock = threading.RLock()
        self._cursor_lock = threading.Lock()
        self._held_mouse_keys: set[str] = set()
        # 其中哪些是按下的真实鼠标键（前台回落）而不是投递的窗口消息。
        self._held_real_keys: set[str] = set()
        # 每个长按的按键：发出时的路由代号/目标，用于判断游戏是否已经
        # 因前后台切换而丢掉这次按住（集合本身仍是权威所有权）。
        self._hold_routes: dict[str, int] = {}
        self._hold_targets: dict[str, tuple] = {}
        # 后台长按的原始按钮坐标（lParam）以及刷新节流状态。只用于仍在
        # 当前路由上的投递长按；真实长按不需要、也不能重复补发按下。
        self._hold_lparams: dict[str, int] = {}
        self._hold_refresh_counts: dict[str, int] = {}
        self._hold_refresh_at: dict[str, float] = {}
        self._route_epoch = 0
        self._route_foreground = None
        self._route_target = None
        # 已投递 WM_KEYDOWN 尚未抬起的键盘键：规范化名字 → 调用方传入的原值。
        self._held_posted_keys: dict[str, str] = {}
        # 前台长按期间借用的用户光标：(原位置, 放到的位置) 或 None。
        self._borrowed_cursor = None
        # 输入所有权代号：持有集合/光标借用变化时单调递增。
        self._input_epoch = 0
        # 最近一次 post 是否真的投递给了有效窗口。
        self._last_post_ok = False
        # 是否已经向游戏投递了 WM_ACTIVATEAPP(TRUE) 且尚未恢复。
        self._spoofed_app_state = False
        # 最近一次 click 是否真正投递了按下/抬起（None 表示尚未尝试）。
        self.last_click_succeeded = None

    # ---- 输入所有权视图 ----------------------------------------------------
    def input_ownership(self):
        """只读快照：本后端当前实际持有哪些输入、是否借用着用户光标。"""
        with self._state_lock:
            return InputOwnership(
                mouse=frozenset(self._held_mouse_keys),
                keys=frozenset(self._held_posted_keys),
                borrowed_cursor=self._borrowed_cursor is not None,
                epoch=self._input_epoch,
            )

    def _route_identity(self):
        """Stable identity of the window receiving the hold."""
        try:
            top = int(getattr(self.hwnd_window, "top_hwnd", 0) or 0)
        except Exception:
            top = 0
        return (int(self.hwnd), top)

    def _observe_route(self, foreground):
        """Record the current route; bump its epoch when the route changes.

        The first observation establishes the baseline without invalidating
        anything.  Later observations come from a fresh foreground probe or
        from the window's visible callback: polling alone can miss a short
        switch away and back, while the callback alone may not have run before
        a task's next poll.
        """
        with self._state_lock:
            current = bool(foreground)
            target = self._route_identity()
            if self._route_foreground is None:
                self._route_foreground = current
                self._route_target = target
            elif current != self._route_foreground or target != self._route_target:
                self._route_epoch += 1
                self._route_foreground = current
                self._route_target = target

    def mouse_hold_state(self, key="left"):
        """Return a fresh route attestation for ``key``, or None if not owned.

        This is separate from :class:`InputOwnership`: ownership answers "must
        this backend release the button?", while this answers "does the game
        still receive this hold on the route where it was sent?".
        """
        key = str(key).strip().lower()
        self._observe_route(self._game_is_foreground())
        with self._state_lock:
            if key not in self._held_mouse_keys:
                return None
            real = key in self._held_real_keys
            route = self._hold_routes.get(key)
            target = self._hold_targets.get(key)
            current = (
                route == self._route_epoch
                and target == self._route_target
                and real == self._route_foreground
            )
            return MouseHoldState(
                key=key, real=real, route_epoch=route,
                target=target, current=current,
            )

    def refresh_mouse_hold(self, key="left"):
        """On a fresh HUD frame, re-post a background hold so the game resumes it.

        A posted ``WM_LBUTTONDOWN`` has no delivery receipt from the game; the
        first press may be dropped, especially after switching the game to the
        background.  Retry only an already-owned posted hold on a newly
        confirmed HUD frame, at most a small number of times.  This never
        refreshes a real foreground hold or
        a hold whose route has become stale: those are released and rebuilt by
        the caller.  Returns True only when another button-down was posted.
        """
        key = str(key).strip().lower()
        now = time.monotonic()
        self._observe_route(self._game_is_foreground())
        with self._state_lock:
            if key not in self._held_mouse_keys or key in self._held_real_keys:
                return False
            if self._hold_routes.get(key) != self._route_epoch:
                return False
            if self._hold_targets.get(key) != self._route_target:
                return False
            if self._route_foreground:
                return False
            if self._hold_refresh_counts.get(key, 0) >= self.BACKGROUND_HOLD_REFRESH_LIMIT:
                return False
            if now - self._hold_refresh_at.get(key, 0.0) < self.BACKGROUND_HOLD_REFRESH_INTERVAL:
                return False
            if _user_input_held() or not self._window_accepts_input():
                return False
            long_position = self._hold_lparams.get(key)
            if long_position is None:
                return False
            if not self.post(win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, long_position):
                return False
            self._hold_refresh_counts[key] = self._hold_refresh_counts.get(key, 0) + 1
            self._hold_refresh_at[key] = now
            return True

    def _window_accepts_input(self, hwnd=None):
        """目标窗口仍然有效、可见且未最小化（最小化窗口不报告点击成功）。"""
        try:
            return _window_shown(self.hwnd if hwnd is None else hwnd)
        except Exception:
            return False

    def post(self, message, wParam=0, lParam=0, hwnd=None):
        """投递窗口消息，并把“是否真的投递给有效窗口”记到 ``_last_post_ok``。

        无效句柄、已最小化窗口或投递异常都返回 False，调用方不会把它当成
        已按下/已释放。
        """
        try:
            target = int(hwnd or self.hwnd)
        except Exception:
            self._last_post_ok = False
            return False
        if not target or not _window_shown(target):
            self._last_post_ok = False
            return False
        try:
            win32gui.PostMessage(target, message, int(wParam), int(lParam))
        except Exception as exc:
            logger.debug(f"post message 0x{message:x} failed ({type(exc).__name__}: {exc})")
            self._last_post_ok = False
            return False
        self._last_post_ok = True
        return True

    # ---- 应用激活状态伪装 ------------------------------------------------
    def _game_is_foreground(self):
        try:
            fg = win32gui.GetForegroundWindow()
            if not fg:
                return False
            candidates = {int(self.hwnd)}
            for attr in ("hwnd", "top_hwnd"):
                value = getattr(self.hwnd_window, attr, None)
                if value:
                    candidates.add(int(value))
            return int(fg) in candidates
        except Exception:
            return False

    def _send_activation_message(self, message, wparam, hwnd=None, lparam=0):
        """同步向目标窗口发送一条激活相关消息（不改变真实系统焦点）。

        用 ``SendMessageTimeout`` 而不是 ``PostMessage``：保证消息已被游戏
        窗口过程处理后才继续，伪造激活/撤销与随后的真实激活顺序才确定。
        """
        try:
            target = int(hwnd or self.hwnd)
            if not target or not win32gui.IsWindow(target):
                return False
            win32gui.SendMessageTimeout(
                target,
                message,
                int(wparam),
                int(lparam),
                win32con.SMTO_ABORTIFHUNG | win32con.SMTO_BLOCK,
                ACTIVATION_MESSAGE_TIMEOUT_MS,
            )
            return True
        except Exception:
            logger.debug(f"send activation message 0x{message:x} failed")
            return False

    def _send_app_state(self, active):
        """同步向目标窗口发送 WM_ACTIVATEAPP；不改变真实系统焦点。"""
        try:
            target = int(self.hwnd)
            if not target or not win32gui.IsWindow(target):
                return False
            if self._game_is_foreground():
                # 游戏真的在前台，不需要也无法伪装。
                return False
            fg = win32gui.GetForegroundWindow()
            if not fg:
                return False
            _thread, fg_tid = win32process.GetWindowThreadProcessId(fg)
            if not fg_tid:
                return False
            return self._send_activation_message(
                WM_ACTIVATEAPP, 1 if active else 0, hwnd=target, lparam=int(fg_tid)
            )
        except Exception:
            logger.debug("send WM_ACTIVATEAPP failed")
            return False

    def activate(self, hwnd=None):
        """屏蔽框架的 ``WM_ACTIVATE(WA_ACTIVE)`` 伪造，返回 False 表示未发送。"""
        return False

    def deactivate(self, hwnd=None):
        """屏蔽 ``WM_ACTIVATE(WA_INACTIVE)``：本类不再伪造窗口激活。"""
        return False

    def try_activate(self, force=False):
        """不伪造 ``WM_ACTIVATE``。

        框架的 ``PostMessageInteraction.try_activate`` 会投递
        ``WM_ACTIVATE(WA_ACTIVE)``；实测它让引擎 Slate 误以为窗口已激活，真实
        切回前台时不再重新捕获鼠标（光标常显、镜头不跟随）。后台鼠标所需的
        应用激活状态由 ``_app_state_enter`` 同步投递 ``WM_ACTIVATEAPP(TRUE)``。
        """

    def _app_state_enter(self):
        with self._state_lock:
            if not self._spoofed_app_state and self._send_app_state(True):
                self._spoofed_app_state = True

    def _app_state_exit(self):
        with self._state_lock:
            if self._held_mouse_keys:
                return
            if not self._spoofed_app_state:
                return
            # 期间用户把游戏切回前台时，真正的激活已生效，不能再发 FALSE。
            if not self._game_is_foreground():
                self._send_app_state(False)
            self._spoofed_app_state = False

    def on_visible(self, visible):
        # 真实的前后台切换由系统投递真正的 WM_ACTIVATEAPP，之前伪造的应用
        # 激活状态被真实状态取代；清掉记录，避免下次后台点击误以为仍激活。
        super().on_visible(visible)
        # 切换路由不会静默释放真实按键：所有权保留到显式 mouse_up 成功，
        # 这里只推进路由代号，让任务在下一帧释放并按新路由重按。
        self._observe_route(visible)
        with self._state_lock:
            self._spoofed_app_state = False

    def release_spoofed_activation(self):
        """切回真实前台之前，撤销后台点击伪造的应用激活状态。

        只同步补发 ``WM_ACTIVATEAPP(FALSE)``（绝不发 ``WM_ACTIVATE``），返回后
        再让调用方切回真实前台。
        """
        with self._state_lock:
            if self._game_is_foreground():
                # 真实激活已经发生，之前的伪造状态被取代，不需要也不能再补发消息。
                self._spoofed_app_state = False
                return False
            sent = False
            if self._spoofed_app_state:
                sent = self._send_app_state(False)
                self._spoofed_app_state = False
        return sent

    # ---- 长按（战斗连击等）-----------------------------------------------
    def _hold_point(self):
        """长按的默认位置：画面中心。"""
        try:
            width = int(self.capture.width)
            height = int(self.capture.height)
            if width > 0 and height > 0:
                return width // 2, height // 2
        except Exception:
            pass
        return 0, 0

    def _client_screen_point(self, x, y, *, activate):
        """把画面坐标换算成 (顶层客户区 lParam, 屏幕坐标, 顶层窗口句柄)。"""
        long_position = self.update_mouse_pos(x, y, activate=activate)
        base = self.hwnd_window.top_hwnd if self.hwnd_window.top_hwnd else self.hwnd_window.hwnd
        base_x, base_y = self.bg_mouse_pos
        goal = win32gui.ClientToScreen(int(base), (int(base_x), int(base_y)))
        return long_position, (int(goal[0]), int(goal[1])), int(base)

    def _foreground_ready(self, goal, base):
        """前台回落按下前的守卫：游戏仍在前台、光标就位、目标未被遮挡。"""
        if not self._game_is_foreground():
            return False
        if not self._window_accepts_input(base):
            return False
        if not self._cursor_ready(goal):
            return False
        return _point_hits_window(base, goal[0], goal[1])

    # ---- 输入所有权维护 ----------------------------------------------------
    def _note_pressed(self, key, *, real):
        """登记一次真正发生的按下；只有按下成功之后才会调用这里。"""
        key = str(key).strip().lower()
        with self._state_lock:
            self._held_mouse_keys.add(key)
            if real:
                self._held_real_keys.add(key)
            self._hold_routes[key] = self._route_epoch
            self._hold_targets[key] = self._route_target
            if real:
                self._hold_lparams.pop(key, None)
            else:
                self._hold_lparams[key] = win32api.MAKELONG(*self.mouse_pos)
            self._hold_refresh_counts[key] = 0
            self._hold_refresh_at[key] = time.monotonic()
            self._input_epoch += 1

    def _forget_mouse_hold_ledger(self, key):
        """Drop per-hold metadata after the authoritative ownership was removed."""
        self._hold_routes.pop(key, None)
        self._hold_targets.pop(key, None)
        self._hold_lparams.pop(key, None)
        self._hold_refresh_counts.pop(key, None)
        self._hold_refresh_at.pop(key, None)

    def _release_owned_real(self, key):
        """抬起本后端实际按下的真实鼠标键；抬不起时保留所有权等待重试。"""
        with self._state_lock:
            if key not in self._held_real_keys:
                return False
            try:
                _real_button(False, key)
            except Exception as exc:
                logger.warning(f"foreground mouse_up failed for {key} ({type(exc).__name__}: {exc})")
                return False
            self._held_real_keys.discard(key)
            self._held_mouse_keys.discard(key)
            self._forget_mouse_hold_ledger(key)
            self._input_epoch += 1
            return True

    def _restore_borrowed_cursor(self):
        """归还前台长按期间借用的用户光标（调用方需持有状态锁）。"""
        borrowed = self._borrowed_cursor
        self._borrowed_cursor = None
        if borrowed is not None:
            old, goal = borrowed
            self._restore_cursor(old, goal)
            self._input_epoch += 1

    def _signal_posted_up(self, key):
        """向窗口投递一个后台鼠标抬起消息（不改变所有权，由调用方处理）。"""
        try:
            self._last_post_ok = False
            super().mouse_up(key=key)
        except Exception:
            return False
        return bool(self._last_post_ok)

    def _lift_posted_button(self, key, long_position=None):
        """抬起由本后端投递按下的鼠标键；只有投递成功后才放弃所有权。"""
        with self._state_lock:
            if key not in self._held_mouse_keys or key in self._held_real_keys:
                return False
            if long_position is None:
                ok = self._signal_posted_up(key)
                if ok:
                    self._held_mouse_keys.discard(key)
                    self._forget_mouse_hold_ledger(key)
            else:
                ok = self.post(_BUTTONS[key][2], 0, long_position)
                if ok:
                    self._held_mouse_keys.discard(key)
                    self._forget_mouse_hold_ledger(key)
            if ok:
                self._input_epoch += 1
            return ok

    def _lift_posted_key(self, name):
        original = self._held_posted_keys.get(name)
        if original is None:
            return False
        try:
            self._last_post_ok = False
            super().send_key_up(original)
        except Exception as exc:
            logger.warning(f"keyboard release failed for {name} ({type(exc).__name__}: {exc})")
            return False
        if not self._last_post_ok:
            return False
        self._held_posted_keys.pop(name, None)
        self._input_epoch += 1
        return True

    # ---- 键盘：记录本后端实际按下的键 --------------------------------------
    def send_key_down(self, key, activate=True):
        name = str(key).strip().lower()
        with self._state_lock:
            if name in self._held_posted_keys:
                return True
            if not self._window_accepts_input():
                return False
            self._last_post_ok = False
            super().send_key_down(key, activate=activate)
            if not self._last_post_ok:
                return False
            self._held_posted_keys[name] = key
            self._input_epoch += 1
            return True

    def send_key_up(self, key):
        name = str(key).strip().lower()
        with self._state_lock:
            if name not in self._held_posted_keys:
                return False
            return self._lift_posted_key(name)

    def _background_scroll(self, x, y, scroll_amount):
        """后台滚动：先投递 WM_MOUSEMOVE（客户区坐标）再投递 WM_MOUSEWHEEL（屏幕坐标）。"""
        if not self._window_accepts_input():
            return False
        if x <= 0 or y <= 0:
            x, y = getattr(self, "bg_mouse_pos", (0, 0))
        with self._cursor_lock:
            try:
                client_position = self.update_mouse_pos(x, y, activate=False)
                screen_position = self.update_mouse_pos(x, y, activate=False, screen_coordinates=True)
            except Exception as exc:
                logger.warning(f"background scroll skipped: cannot resolve point ({exc})")
                return False
            if screen_position is None or not self.post(win32con.WM_MOUSEMOVE, 0, client_position):
                return False
            wparam = win32api.MAKELONG(0, win32con.WHEEL_DELTA * scroll_amount)
            return bool(self.post(win32con.WM_MOUSEWHEEL, wparam, screen_position))

    def scroll(self, x, y, scroll_amount):
        if not self._game_is_foreground():
            return self._background_scroll(x, y, scroll_amount)
        # 前台回落：真实滚轮只作用于光标所在窗口，所以先把光标放到目标点。
        if x <= 0 or y <= 0:
            x, y = getattr(self, "bg_mouse_pos", (0, 0))
        try:
            _long, goal, base = self._client_screen_point(x, y, activate=False)
        except Exception as exc:
            logger.warning(f"foreground scroll skipped: cannot resolve screen point ({exc})")
            return
        with self._cursor_lock:
            if _user_input_held():
                return
            try:
                old = _cursor_pos()
            except Exception:
                old = None
            try:
                _set_cursor_pos(goal)
                time.sleep(self.SETTLE_SECONDS)
                if not self._foreground_ready(goal, base):
                    return
                _real_wheel(scroll_amount)
            except Exception as exc:
                logger.warning(f"foreground scroll failed ({type(exc).__name__}: {exc})")
            finally:
                self._restore_cursor(old, goal)

    def mouse_down(self, x=-1, y=-1, name=None, key="left"):
        if key not in _BUTTONS:
            raise ValueError(f"unsupported mouse button: {key}")
        if x == -1 or y == -1:
            # 任务用 mouse_down(key="left") 表示“在当前位置按住”。纯窗口消息
            # 下没有真实光标位置可用，固定按在画面中心，避免落到上一个按钮上。
            x, y = self._hold_point()
        foreground = self._game_is_foreground()
        self._observe_route(foreground)
        if foreground:
            # 前台回落：把真实光标放到目标点（默认画面中心）再按下真实鼠标键。
            try:
                _long, goal, base = self._client_screen_point(x, y, activate=False)
            except Exception as exc:
                logger.warning(f"foreground mouse_down skipped: cannot resolve screen point ({exc})")
                return False
            with self._state_lock:
                if key in self._held_mouse_keys:
                    return True
                if _user_input_held():
                    return False
                try:
                    old = _cursor_pos()
                except Exception:
                    old = None
                pressed = False
                try:
                    _set_cursor_pos(goal)
                    time.sleep(self.SETTLE_SECONDS)
                    if not self._foreground_ready(goal, base):
                        # 等待落定期间目标被遮挡或用户移动/占用了光标：还没有按下
                        # 真实按键，但已经借用的光标必须归还（用户动过时不抢回）。
                        self._restore_cursor(old, goal)
                        return False
                    _real_button(True, key)
                    pressed = True
                    self._note_pressed(key, real=True)
                    self._borrowed_cursor = (tuple(old), tuple(goal)) if old is not None else None
                except Exception as exc:
                    logger.warning(f"foreground mouse_down failed ({type(exc).__name__}: {exc})")
                    if pressed:
                        # 真实键已经按下：异常分支同样必须抬起本后端按下的键并
                        # 归还借用的光标，否则调用方拿到 False 却留下持续按住的键。
                        self._release_owned_real(key)
                        if self._borrowed_cursor is None:
                            self._restore_cursor(old, goal)
                        else:
                            self._restore_borrowed_cursor()
                    else:
                        self._restore_cursor(old, goal)
                    return False
                return True
        with self._state_lock:
            if key in self._held_mouse_keys:
                return True
            if not self._window_accepts_input():
                return False
            if not self._held_mouse_keys:
                self._app_state_enter()
            try:
                self._last_post_ok = False
                super().mouse_down(x, y, name=name, key=key)
            except Exception as exc:
                logger.warning(f"background mouse_down failed ({type(exc).__name__}: {exc})")
                self._app_state_exit()
                return False
            if not self._last_post_ok:
                # 没有真的投递出按下消息：不登记所有权，也不留下伪造的激活状态。
                self._app_state_exit()
                return False
            self._note_pressed(key, real=False)
            return True

    def mouse_up(self, key="left"):
        with self._state_lock:
            if key in self._held_real_keys:
                released = self._release_owned_real(key)
                if released:
                    self._restore_borrowed_cursor()
                    self._app_state_exit()
                return released
            # 不是本后端当前持有的键：绝不发出无配对的抬起消息。
            if key not in self._held_mouse_keys:
                return False
            if self._lift_posted_button(key):
                self._app_state_exit()
                return True
            return False

    # ---- 光标同步点击 ----------------------------------------------------
    def click(self, x=-1, y=-1, move_back=False, name=None, down_time=0.01, move=True, key="left"):
        button = _BUTTONS.get(key)
        if button is None:
            raise ValueError(f"unsupported mouse button: {key}")
        btn_down, btn_mk, btn_up = button
        # 从“未成功”开始：任何提前放弃或异常路径都保持 False，只有投递完成
        # 按下与抬起后才置 True，调用方可据此区分“点了但界面没变”和“根本没点”。
        self.last_click_succeeded = False
        if not self._window_accepts_input():
            # 最小化/隐藏/已销毁的窗口：不报告点击成功。
            return False
        # 先按框架原有逻辑把画面坐标换算为目标窗口的客户区坐标，并确定本次
        # 实际接收消息的窗口（可能是一个子窗口）。
        foreground = self._game_is_foreground()
        long_position = self.update_mouse_pos(x, y, activate=not foreground)
        try:
            # update_mouse_pos 把顶层窗口客户区坐标保存在 bg_mouse_pos，并把
            # 子窗口客户区坐标放进 mouse_pos；换算屏幕点时必须用顶层窗口，否则
            # 目标落在子窗口时坐标会偏移。
            base = self.hwnd_window.top_hwnd if self.hwnd_window.top_hwnd else self.hwnd_window.hwnd
            base_x, base_y = self.bg_mouse_pos
            goal = win32gui.ClientToScreen(int(base), (int(base_x), int(base_y)))
        except Exception as exc:
            logger.warning(f"cursor-sync click skipped: cannot resolve screen point ({exc})")
            return False

        if foreground:
            return self._foreground_click(goal, long_position, key, down_time, int(base))

        with self._cursor_lock:
            # 用户正在按键/用鼠标时绝不动他的光标，直接放弃本次点击。
            if _user_input_held():
                return False
            try:
                old = _cursor_pos()
            except Exception:
                old = None
            self._app_state_enter()
            try:
                _set_cursor_pos(goal)
                time.sleep(self.SETTLE_SECONDS)
                if not self._cursor_ready(goal):
                    return False
                # SetCursorPos 本身不会刷新 Unreal UMG 的指针状态，必须补一条
                # WM_MOUSEMOVE，游戏才会把随后的按键当成落在该控件上。
                if not self.post(win32con.WM_MOUSEMOVE, 0, long_position):
                    return False
                time.sleep(self.AFTER_UP_SECONDS)
                if not self._cursor_ready(goal):
                    return False
                if not self.post(btn_down, btn_mk, long_position):
                    # 按下消息没有投递成功：不登记所有权，也不置成功标记。
                    return False
                self._note_pressed(key, real=False)
                lifted = False
                try:
                    time.sleep(max(0.0, float(down_time)))
                finally:
                    # 无论按下期间发生什么（含任务停止/异常）都要抬起按钮。
                    lifted = self._lift_posted_button(key, long_position)
                time.sleep(self.AFTER_UP_SECONDS)
                self.last_click_succeeded = bool(lifted)
                return bool(lifted)
            except Exception as exc:
                logger.warning(f"cursor-sync click failed ({type(exc).__name__}: {exc})")
                return False
            finally:
                self._restore_cursor(old, goal)
                self._app_state_exit()

    def _foreground_click(self, goal, long_position, key, down_time, base):
        """游戏在前台时用真实鼠标点击（投递的按键消息会被客户端忽略）。"""
        with self._cursor_lock:
            if _user_input_held():
                return False
            try:
                old = _cursor_pos()
            except Exception:
                old = None
            pressed = False
            try:
                _set_cursor_pos(goal)
                time.sleep(self.SETTLE_SECONDS)
                if not self._foreground_ready(goal, base):
                    return False
                # 与后台路径一致：SetCursorPos 本身不会刷新 UMG 指针状态，
                # 补一条 WM_MOUSEMOVE 让控件先进入悬停。
                self.post(win32con.WM_MOUSEMOVE, 0, long_position)
                time.sleep(self.AFTER_UP_SECONDS)
                if not self._foreground_ready(goal, base):
                    return False
                _real_button(True, key)
                pressed = True
                self._note_pressed(key, real=True)
                try:
                    time.sleep(max(0.0, float(down_time)))
                finally:
                    # 无论按下期间发生什么（含任务停止/异常）都要抬起按钮。
                    self._release_owned_real(key)
                    # 抬不起时所有权仍保留：交给下面的 finally 再试一次。
                    pressed = key in self._held_real_keys
                time.sleep(self.AFTER_UP_SECONDS)
                if key in self._held_real_keys:
                    # 两次抬起尝试之后键仍由本后端持有：本次动作没有真正完成，
                    # 不能仅因为按下成功过就报告点击成功。
                    return False
                self.last_click_succeeded = True
                return True
            except Exception as exc:
                logger.warning(f"foreground click failed ({type(exc).__name__}: {exc})")
                return False
            finally:
                if pressed:
                    self._release_owned_real(key)
                self._restore_cursor(old, goal)

    def _cursor_ready(self, goal):
        """光标仍在目标点且用户没有正在按键时才允许点击/继续。"""
        try:
            return tuple(_cursor_pos()) == tuple(goal) and not _user_input_held()
        except Exception:
            return False

    def _restore_cursor(self, old, goal):
        """只在光标仍停在我们放的位置、且用户没有按键时归还光标。"""
        if old is None:
            return
        try:
            if tuple(_cursor_pos()) == tuple(goal) and not _user_input_held():
                _set_cursor_pos(old)
        except Exception:
            logger.debug("cursor restore failed")

    # ---- 生命周期 --------------------------------------------------------
    def on_destroy(self):
        # 兜底：交互后端销毁时释放仍按着的按钮/键、归还借用的光标并恢复应用激活状态。
        with self._state_lock:
            for key in list(self._held_real_keys):
                self._release_owned_real(key)
            for key in list(self._held_mouse_keys):
                if key not in self._held_real_keys:
                    if self._signal_posted_up(key):
                        self._held_mouse_keys.discard(key)
                        self._input_epoch += 1
            for name in list(self._held_posted_keys):
                self._lift_posted_key(name)
            # 窗口已经销毁：投递类按键不可能再送达目标窗口，继续保留所有权只会
            # 让后续清理反复失败。窗口消息不是物理按键，丢弃它们不会遗留按住的
            # 输入；真实键若抬起失败仍保留在集合里等待重试，不会被静默丢弃。
            abandoned = [key for key in self._held_mouse_keys if key not in self._held_real_keys]
            if abandoned:
                self._held_mouse_keys.difference_update(abandoned)
                for key in abandoned:
                    self._forget_mouse_hold_ledger(key)
                self._input_epoch += 1
            if self._held_posted_keys:
                self._held_posted_keys.clear()
                self._input_epoch += 1
            self._restore_borrowed_cursor()
            self._app_state_exit()
