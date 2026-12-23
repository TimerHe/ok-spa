import unittest

from src import hot_update as hu


def word(text, x=100, y=100):
    return hu.OcrWord(text=text, confidence=0.99, left=x - 20, top=y - 10, right=x + 20, bottom=y + 10)


class FakeRecoveryOps:
    """A deterministic clock/process/window stand-in; no real input is sent."""

    def __init__(self):
        self.now = 0.0
        self.prompt = True
        self.words = [word("更新已完成", 100, 100), word("确定", 100, 180)]
        self.click_error = None
        self.activate_error = None
        self.scan_error = None
        self.persist_prompt = False
        self.click_calls = []
        self.activation_calls = 0
        self.scan_calls = 0
        self.fallback_calls = 0
        self.fallback_error = None
        self.fallback_returns_zero = False
        self.fallback_started = False
        self.auto_started = False
        self.auto_delay = None
        self.old_alive = True
        self.old_exit_delay = None
        self.dismissed_at = None
        self.window_ready = True
        self.window_ready_at = None
        self.cancel_at = None
        self.cancel_message = "用户取消"
        self.old_pids = [111]
        self.new_pid = 222

    def check_cancel(self):
        if self.cancel_at is not None and self.now >= self.cancel_at:
            raise hu.HotUpdateCancelled(self.cancel_message)

    def sleep(self, seconds):
        self.now += max(0.0, seconds)
        self.check_cancel()
        if self.dismissed_at is not None and self.old_exit_delay is not None:
            if self.now >= self.dismissed_at + self.old_exit_delay:
                self.old_alive = False
        if self.dismissed_at is not None and self.auto_delay is not None:
            if self.now >= self.dismissed_at + self.auto_delay:
                self.auto_started = True

    def scan_words(self):
        self.scan_calls += 1
        if self.scan_error:
            raise self.scan_error
        return list(self.words) if self.prompt else []

    def activate_window(self):
        self.activation_calls += 1
        if self.activate_error:
            raise self.activate_error
        return True

    def click(self, x, y):
        self.click_calls.append((x, y))
        if self.click_error:
            raise self.click_error
        if not self.prompt:
            raise AssertionError("clicked after prompt disappeared")
        if not self.persist_prompt:
            self.prompt = False
            self.dismissed_at = self.now

    def game_pids(self):
        pids = []
        if self.old_alive:
            pids.extend(self.old_pids)
        if self.auto_started or self.fallback_started:
            pids.append(self.new_pid)
        return pids

    def process_identity(self, pid):
        if pid == self.new_pid:
            return (2000.0, "game.exe")
        if pid in self.old_pids and self.old_alive:
            return (1000.0, "game.exe")
        return None

    def pid_alive(self, pid, create_time):
        ident = self.process_identity(pid)
        return ident is not None and abs(ident[0] - create_time) < 1e-6

    def window_for(self, pids):
        if self.new_pid in pids and (self.auto_started or self.fallback_started):
            ready = self.window_ready and (self.window_ready_at is None or self.now >= self.window_ready_at)
            return 0x222 if ready else 0
        if self.old_pids and self.old_pids[0] in pids and self.old_alive:
            return 0x111
        return 0

    def fallback_launch(self):
        self.fallback_calls += 1
        if self.fallback_error:
            raise self.fallback_error
        if self.fallback_returns_zero:
            return 0
        self.fallback_started = True
        return 0x222


class TestHotUpdateClassification(unittest.TestCase):
    def test_recognized_single_button_is_ready(self):
        inspection = hu.inspect_hot_update_prompt([
            word("更新已完成", 100, 100),
            word("重新启动游戏", 100, 180),
        ])
        self.assertEqual(inspection.kind, "ready")
        self.assertEqual(inspection.prompt.button, "重新启动游戏")
        self.assertEqual((inspection.prompt.x, inspection.prompt.y), (100, 180))

    def test_unknown_update_dialog_is_not_a_hot_restart_prompt(self):
        inspection = hu.inspect_hot_update_prompt([word("发现新版本"), word("立即更新")])
        self.assertEqual(inspection.kind, "none")

    def test_missing_or_ambiguous_action_is_incomplete(self):
        samples = (
            [word("更新已完成")],
            [word("更新已完成"), word("取消")],
            [word("更新已完成，请重新启动游戏")],
            [word("更新已完成"), word("确认"), word("确定")],
            [word("确认")],
        )
        for words in samples:
            with self.subTest(texts=[item.text for item in words]):
                inspection = hu.inspect_hot_update_prompt(words)
                self.assertNotEqual(inspection.kind, "ready")
                self.assertIsNone(inspection.prompt)


class TestHotUpdateRecovery(unittest.TestCase):
    def test_unknown_prompt_is_not_clicked_or_reported_as_success(self):
        ops = FakeRecoveryOps()
        ops.words = [word("发现新版本"), word("确定")]
        result = hu.recover_hot_update(ops, hu.HotUpdateTimeouts(confirm=2.0, poll=0.1))
        self.assertFalse(result.detected)
        self.assertFalse(result.recovered)
        self.assertEqual(ops.click_calls, [])
        self.assertEqual(ops.fallback_calls, 0)

    def test_incomplete_or_ambiguous_prompt_times_out_without_click(self):
        samples = (
            [word("更新已完成")],
            [word("更新已完成"), word("稍后")],
            [word("更新已完成"), word("确认"), word("确定")],
        )
        for words in samples:
            with self.subTest(texts=[item.text for item in words]):
                ops = FakeRecoveryOps()
                ops.words = words
                with self.assertRaisesRegex(hu.HotUpdateError, "唯一"):
                    hu.recover_hot_update(ops, hu.HotUpdateTimeouts(confirm=1.0, poll=0.25))
                self.assertEqual(ops.click_calls, [])
                self.assertEqual(ops.fallback_calls, 0)
                self.assertGreaterEqual(ops.now, 1.0)

    def test_happy_path_clicks_once_waits_auto_restart_and_never_falls_back(self):
        ops = FakeRecoveryOps()
        ops.old_exit_delay = 1.0
        ops.auto_delay = 2.0
        result = hu.recover_hot_update(
            ops,
            hu.HotUpdateTimeouts(confirm=3.0, click_retry=0.4, poll=0.1, exit=3.0, auto_start=3.0),
        )
        self.assertTrue(result.detected)
        self.assertTrue(result.recovered)
        self.assertEqual(result.new_pid, 222)
        self.assertEqual(result.window, 0x222)
        self.assertFalse(result.launched_fallback)
        self.assertEqual(result.clicks, 1)
        self.assertEqual(ops.click_calls, [(100, 180)])
        self.assertEqual(ops.fallback_calls, 0)
        self.assertGreaterEqual(ops.now, 2.0)

    def test_confirm_is_bounded_and_never_falls_back_while_prompt_persists(self):
        ops = FakeRecoveryOps()
        ops.persist_prompt = True
        timeouts = hu.HotUpdateTimeouts(confirm=10.0, click_retry=0.5, max_clicks=2, poll=0.1, exit=1.0, auto_start=1.0)
        with self.assertRaisesRegex(hu.HotUpdateError, "最多点击 2 次"):
            hu.recover_hot_update(ops, timeouts)
        self.assertEqual(len(ops.click_calls), 2)
        self.assertEqual(ops.fallback_calls, 0)

    def test_second_click_after_stale_prompt_is_allowed_but_bounded(self):
        ops = FakeRecoveryOps()
        ops.persist_prompt = True
        ops.words = [word("更新已完成"), word("确定")]
        timeouts = hu.HotUpdateTimeouts(confirm=3.0, click_retry=0.5, max_clicks=1, poll=0.1, exit=1.0, auto_start=1.0)
        with self.assertRaisesRegex(hu.HotUpdateError, "最多点击 1 次"):
            hu.recover_hot_update(ops, timeouts)
        self.assertEqual(len(ops.click_calls), 1)

    def test_old_pid_must_exit_before_any_fallback_launch(self):
        ops = FakeRecoveryOps()
        ops.old_exit_delay = None
        with self.assertRaisesRegex(hu.HotUpdateError, "旧游戏进程退出超时"):
            hu.recover_hot_update(
                ops,
                hu.HotUpdateTimeouts(confirm=1.0, click_retry=0.1, poll=0.1, exit=1.0, auto_start=1.0),
            )
        self.assertEqual(len(ops.click_calls), 1)
        self.assertEqual(ops.fallback_calls, 0)

    def test_new_pid_while_old_pid_is_alive_is_rejected_without_launch(self):
        ops = FakeRecoveryOps()
        ops.old_exit_delay = 10.0
        ops.auto_delay = 0.3
        with self.assertRaisesRegex(hu.HotUpdateError, "旧进程尚未退出"):
            hu.recover_hot_update(
                ops,
                hu.HotUpdateTimeouts(confirm=1.0, poll=0.1, exit=2.0, auto_start=2.0),
            )
        self.assertEqual(ops.fallback_calls, 0)

    def test_auto_restart_timeout_launches_one_fallback_after_old_exits(self):
        ops = FakeRecoveryOps()
        ops.old_exit_delay = 0.3
        result = hu.recover_hot_update(
            ops,
            hu.HotUpdateTimeouts(confirm=1.0, click_retry=0.2, poll=0.1, exit=2.0, auto_start=1.0, startup=1.0),
        )
        self.assertTrue(result.recovered)
        self.assertTrue(result.launched_fallback)
        self.assertEqual(result.new_pid, 222)
        self.assertEqual(ops.fallback_calls, 1)

    def test_fallback_failure_is_not_retried_and_cannot_claim_success(self):
        ops = FakeRecoveryOps()
        ops.old_exit_delay = 0.2
        ops.fallback_error = RuntimeError("launcher failed")
        with self.assertRaisesRegex(hu.HotUpdateError, "补拉起游戏失败"):
            hu.recover_hot_update(
                ops,
                hu.HotUpdateTimeouts(confirm=1.0, click_retry=0.2, poll=0.1, exit=1.0, auto_start=0.5, startup=1.0),
            )
        self.assertEqual(ops.fallback_calls, 1)

    def test_fallback_that_returns_no_window_is_not_success(self):
        ops = FakeRecoveryOps()
        ops.old_exit_delay = 0.2
        ops.fallback_returns_zero = True
        with self.assertRaisesRegex(hu.HotUpdateError, "补拉起"):
            hu.recover_hot_update(
                ops,
                hu.HotUpdateTimeouts(confirm=1.0, click_retry=0.2, poll=0.1, exit=0.5, auto_start=0.5, startup=1.0),
            )
        self.assertEqual(ops.fallback_calls, 1)

    def test_delayed_window_for_new_pid_is_awaited(self):
        ops = FakeRecoveryOps()
        ops.old_exit_delay = 0.2
        ops.auto_delay = 0.5
        ops.window_ready_at = 1.2
        result = hu.recover_hot_update(
            ops,
            hu.HotUpdateTimeouts(confirm=1.0, click_retry=0.2, poll=0.1, exit=1.0, auto_start=1.0, startup=1.5),
        )
        self.assertTrue(result.recovered)
        self.assertEqual(result.window, 0x222)
        self.assertGreaterEqual(ops.now, 1.2)

    def test_click_failure_is_wrapped_and_never_falls_back(self):
        ops = FakeRecoveryOps()
        ops.click_error = RuntimeError("input unavailable")
        with self.assertRaisesRegex(hu.HotUpdateError, "热更确认点击失败"):
            hu.recover_hot_update(ops, hu.HotUpdateTimeouts(confirm=1.0, poll=0.1))
        self.assertEqual(len(ops.click_calls), 1)
        self.assertEqual(ops.fallback_calls, 0)

    def test_activation_failure_means_no_click(self):
        ops = FakeRecoveryOps()
        ops.activate_error = RuntimeError("foreground denied")
        with self.assertRaisesRegex(hu.HotUpdateError, "前台"):
            hu.recover_hot_update(ops, hu.HotUpdateTimeouts(confirm=1.0, poll=0.1))
        self.assertEqual(ops.click_calls, [])
        self.assertEqual(ops.fallback_calls, 0)

    def test_ocr_failure_before_click_is_not_treated_as_success_after_click(self):
        ops = FakeRecoveryOps()
        ops.old_exit_delay = 0.2
        original_click = ops.click

        def click_then_fail(x, y):
            original_click(x, y)
            ops.scan_error = RuntimeError("capture unavailable")

        ops.click = click_then_fail
        with self.assertRaisesRegex(hu.HotUpdateError, "无法.*热更|无法.*提示|无法.*确认"):
            hu.recover_hot_update(ops, hu.HotUpdateTimeouts(confirm=2.0, click_retry=0.2, poll=0.1, exit=0.5, auto_start=0.5))
        self.assertEqual(ops.fallback_calls, 0)

    def test_cancellation_before_click_and_during_wait(self):
        ops = FakeRecoveryOps()
        ops.cancel_at = 0.0
        with self.assertRaises(hu.HotUpdateCancelled):
            hu.recover_hot_update(ops, hu.HotUpdateTimeouts(confirm=1.0, poll=0.1))
        self.assertEqual(ops.click_calls, [])

        ops = FakeRecoveryOps()
        ops.old_exit_delay = 2.0
        ops.cancel_at = 0.5
        with self.assertRaisesRegex(hu.HotUpdateCancelled, "用户取消"):
            hu.recover_hot_update(ops, hu.HotUpdateTimeouts(confirm=1.0, click_retry=0.2, poll=0.1, exit=2.0, auto_start=2.0))
        self.assertEqual(len(ops.click_calls), 1)
        self.assertEqual(ops.fallback_calls, 0)

    def test_concurrent_recovery_is_rejected_without_actions(self):
        ops = FakeRecoveryOps()
        with hu.recovery_guard() as acquired:
            self.assertTrue(acquired)
            with self.assertRaisesRegex(hu.HotUpdateError, "正在进行|已在进行|重复"):
                hu.recover_hot_update(ops, hu.HotUpdateTimeouts(confirm=1.0, poll=0.1))
        self.assertEqual(ops.click_calls, [])
        self.assertEqual(ops.fallback_calls, 0)


if __name__ == "__main__":
    unittest.main()
