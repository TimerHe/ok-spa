"""Tests for the optional post-daily game shutdown (P2-4).

No real process, window, clock or input is touched: every side effect is an
injected fake.  What the real Win32/UIA/click helpers do is covered by
TestScreenClick / TestGameProcessLease; the real exit dialog and the real
force-termination path of the game are explicitly unverified.
"""
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.compat.ok_script.screen_click import ScreenClickError
from src.game_close import (
    CLOSE_AFTER_DAILY_KEY, FORCE_CLOSE_AFTER_TIMEOUT_KEY, MAX_CONFIRM_CLICKS,
    POLL_INTERVAL_S, SETTLE_S, WM_CLOSE, PromptButton, PromptWindow,
    close_game_after_daily, close_message, recognize_prompt,
)
from src.game_process_lease import GameProcessLease

LEASE = GameProcessLease(pid=4321, create_time=1000.0, exe=r"C:\Game\Game.exe")
OTHER_LEASE = GameProcessLease(pid=5555, create_time=2000.0, exe=r"C:\Game\Game.exe")
HWND = 111
DIALOG = 222


class FakeClock:
    def __init__(self, start=100.0):
        self.now = start
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def exit_dialog(hwnd=DIALOG, title="退出游戏", text="确定要退出游戏吗？"):
    return PromptWindow(
        hwnd=hwnd, title=title, text=text,
        buttons=(
            PromptButton("确定", 280, 190, 320, 210),
            PromptButton("取消", 380, 190, 420, 210),
        ),
    )


def completed_report():
    return {
        "status": "completed", "success": True,
        "modules": [{"module": "daily_rewards", "status": "completed", "success": True,
                     "returned_home": True}],
    }


class Harness:
    """Injected side effects for close_game_after_daily."""

    def __init__(self, **overrides):
        self.clock = FakeClock()
        self.config = {CLOSE_AFTER_DAILY_KEY: True}
        self.stopped = False
        self.lease = LEASE
        self.probe_state = "alive"
        self.hwnd = HWND
        self.dialogs = []
        self.prompt_window = exit_dialog()
        self.click_errors = []
        self.clicks = []
        self.close_calls = []
        self.terminated = []
        self.terminate_error = None
        self.world_error = None
        self.on_close = None
        self.on_click = None
        self.on_terminate = None
        self.on_probe = None
        self.on_lease = None
        for key, value in overrides.items():
            setattr(self, key, value)
        self.task = SimpleNamespace(
            config=self.config, enabled=True, exit_is_set=lambda: self.stopped,
        )

    def lease_provider(self):
        if self.on_lease is not None:
            self.on_lease(self)
        return self.lease

    def probe(self, lease):
        if self.on_probe is not None:
            result = self.on_probe(self, lease)
            if result is not None:
                return result
        return self.probe_state

    def window_for_pid(self, pid):
        return self.hwnd if pid == self.lease.pid else 0

    def list_windows(self, pid):
        return list(self.dialogs)

    def read_prompt(self, hwnd):
        return self.prompt_window

    def click_point(self, hwnd, x, y, *, expected_pid):
        self.clicks.append((hwnd, x, y, expected_pid))
        if self.click_errors:
            error = self.click_errors.pop(0)
            if error is not None:
                raise error
        if self.on_click is not None:
            self.on_click(self, hwnd, x, y)

    def post_close(self, hwnd, message):
        self.close_calls.append((hwnd, message))
        if self.on_close is not None:
            self.on_close(self)

    def terminate(self, lease):
        self.terminated.append(lease)
        if self.terminate_error is not None:
            raise self.terminate_error
        if self.on_terminate is not None:
            self.on_terminate(self, lease)

    def world_check(self):
        if self.world_error is not None:
            raise self.world_error
        return True

    def run(self, **kwargs):
        kwargs.setdefault("graceful_timeout", 2.0)
        kwargs.setdefault("force_timeout", 1.0)
        return close_game_after_daily(
            self.task, report=kwargs.pop("report", completed_report()),
            world_check=kwargs.pop("world_check", self.world_check),
            lease_provider=kwargs.pop("lease_provider", self.lease_provider),
            probe=kwargs.pop("probe", self.probe),
            window_for_pid=kwargs.pop("window_for_pid", self.window_for_pid),
            click_point=kwargs.pop("click_point", self.click_point),
            post_close=kwargs.pop("post_close", self.post_close),
            terminate=kwargs.pop("terminate", self.terminate),
            clock=self.clock.monotonic, sleep=self.clock.sleep,
            list_windows=kwargs.pop("list_windows", self.list_windows),
            read_prompt=kwargs.pop("read_prompt", self.read_prompt),
            **kwargs,
        )


def scripted_probe(states, default="alive"):
    """Return ``(probe, calls)``: yields the given states in order, then default."""
    remaining = list(states)
    calls = []

    def probe(lease):
        calls.append(lease)
        return remaining.pop(0) if remaining else default

    return probe, calls


class TestPromptRecognition(unittest.TestCase):
    def test_exit_dialog_with_one_confirm_button_is_recognized(self):
        button = recognize_prompt(exit_dialog())
        self.assertIsNotNone(button)
        self.assertEqual(button.name, "确定")
        self.assertEqual(button.center, (300, 200))

    def test_english_quit_dialog_is_recognized(self):
        window = PromptWindow(DIALOG, "Quit Game", "Are you sure you want to quit?", (
            PromptButton("Cancel", 0, 0, 10, 10),
            PromptButton("Quit", 20, 0, 30, 10),
        ))
        button = recognize_prompt(window)
        self.assertIsNotNone(button)
        self.assertEqual(button.name, "Quit")

    def test_two_confirm_buttons_are_ambiguous_and_rejected(self):
        window = PromptWindow(DIALOG, "退出游戏", "确定退出？", (
            PromptButton("确定", 0, 0, 10, 10),
            PromptButton("退出", 20, 0, 30, 10),
        ))
        self.assertIsNone(recognize_prompt(window))

    def test_only_cancel_button_is_rejected(self):
        window = PromptWindow(DIALOG, "退出游戏", "确定退出？", (
            PromptButton("取消", 0, 0, 10, 10),
        ))
        self.assertIsNone(recognize_prompt(window))

    def test_confirm_button_with_cancel_word_is_rejected(self):
        window = PromptWindow(DIALOG, "退出游戏", "确定退出？", (
            PromptButton("退出并取消任务", 0, 0, 10, 10),
        ))
        self.assertIsNone(recognize_prompt(window))

    def test_non_exit_prompts_are_rejected_even_with_confirm_button(self):
        update = PromptWindow(DIALOG, "更新", "发现新版本，是否立即更新？", (
            PromptButton("确定", 0, 0, 10, 10),
        ))
        self.assertIsNone(recognize_prompt(update))
        login = PromptWindow(DIALOG, "退出登录", "确定要退出登录吗？", (
            PromptButton("确定", 0, 0, 10, 10),
        ))
        self.assertIsNone(recognize_prompt(login))
        unrelated = PromptWindow(DIALOG, "提示", "是否领取奖励？", (
            PromptButton("确定", 0, 0, 10, 10),
        ))
        self.assertIsNone(recognize_prompt(unrelated))

    def test_invalid_button_rectangle_is_rejected(self):
        window = PromptWindow(DIALOG, "退出游戏", "确定退出？", (
            PromptButton("确定", 10, 10, 10, 10),
        ))
        self.assertIsNone(recognize_prompt(window))
        self.assertIsNone(recognize_prompt(None))

    def test_ascii_words_respect_word_boundaries(self):
        window = PromptWindow(DIALOG, "Closing notice", "The gate is closed", (
            PromptButton("okay", 0, 0, 10, 10),
        ))
        self.assertIsNone(recognize_prompt(window))
        window = PromptWindow(DIALOG, "Exit", "Leave now?", (PromptButton("book", 0, 0, 10, 10),))
        self.assertIsNone(recognize_prompt(window))


class TestPreflight(unittest.TestCase):
    def test_switch_off_returns_none_without_reading_anything(self):
        h = Harness()
        h.task.config = {}
        h.on_lease = lambda _h: self.fail("lease must not be read when the switch is off")
        h.on_probe = lambda _h, _lease: self.fail("probe must not be called when the switch is off")
        self.assertIsNone(h.run())
        self.assertEqual(h.close_calls, [])
        self.assertEqual(h.terminated, [])

    def test_incomplete_report_skips_without_any_side_effect(self):
        h = Harness()
        report = completed_report()
        report["status"] = "partial"
        block = h.run(report=report)
        self.assertEqual(block["outcome"], "skipped_run_incomplete")
        self.assertFalse(block["attempted"])
        self.assertFalse(block["verified_exit"])
        self.assertEqual(h.close_calls, [])

    def test_failed_module_or_unreturned_home_skips(self):
        h = Harness()
        report = completed_report()
        report["modules"][0]["returned_home"] = False
        self.assertEqual(h.run(report=report)["outcome"], "skipped_run_incomplete")
        report = completed_report()
        report["modules"].append({"module": "city_estate", "status": "failed",
                                  "success": False, "returned_home": True})
        self.assertEqual(h.run(report=report)["outcome"], "skipped_run_incomplete")
        report = completed_report()
        report["success"] = False
        self.assertEqual(h.run(report=report)["outcome"], "skipped_run_incomplete")
        self.assertEqual(h.close_calls, [])

    def test_stop_requested_before_start_skips(self):
        h = Harness()
        h.stopped = True
        block = h.run()
        self.assertEqual(block["outcome"], "skipped_stop_requested")
        self.assertFalse(block["attempted"])
        self.assertEqual(h.close_calls, [])
        self.assertEqual(h.terminated, [])

    def test_unconfirmed_world_skips_and_never_reads_lease(self):
        h = Harness()
        h.on_lease = lambda _h: self.fail("lease must not be read when the world is unconfirmed")
        block = h.run(world_check=lambda: False)
        self.assertEqual(block["outcome"], "skipped_world_unconfirmed")
        self.assertEqual(h.close_calls, [])
        h2 = Harness()
        h2.world_error = RuntimeError("no frame")
        self.assertEqual(h2.run()["outcome"], "skipped_world_unconfirmed")
        self.assertEqual(h2.close_calls, [])

    def test_not_owned_skips(self):
        h = Harness()
        h.lease = None
        block = h.run()
        self.assertEqual(block["outcome"], "skipped_not_owned")
        self.assertIsNone(block["pid"])
        self.assertEqual(h.close_calls, [])
        self.assertEqual(h.terminated, [])

    def test_unknown_identity_before_start_skips(self):
        h = Harness()
        h.probe_state = "unknown"
        block = h.run()
        self.assertEqual(block["outcome"], "skipped_unverified_identity")
        self.assertFalse(block["verified_exit"])
        self.assertEqual(h.close_calls, [])

    def test_exited_before_start_needs_two_probes_and_a_settle_to_verify(self):
        h = Harness()
        probe, calls = scripted_probe(["exited", "exited"])
        block = h.run(probe=probe)
        self.assertEqual(block["outcome"], "skipped_already_exited")
        self.assertTrue(block["verified_exit"])
        self.assertFalse(block["attempted"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(h.clock.sleeps, [SETTLE_S])
        self.assertEqual(h.close_calls, [])
        self.assertEqual(h.terminated, [])

    def test_no_window_skips(self):
        h = Harness()
        h.hwnd = 0
        block = h.run()
        self.assertEqual(block["outcome"], "skipped_no_window")
        self.assertFalse(block["attempted"])
        self.assertEqual(h.close_calls, [])

    def test_window_lookup_failure_is_treated_as_no_window(self):
        h = Harness()

        def window_for_pid(pid):
            raise RuntimeError("enumeration failed")

        block = h.run(window_for_pid=window_for_pid)
        self.assertEqual(block["outcome"], "skipped_no_window")
        self.assertEqual(block["reason"], "no_window")
        self.assertFalse(block["attempted"])
        self.assertEqual(h.close_calls, [])
        self.assertEqual(h.terminated, [])

    def test_stop_between_window_lookup_and_close_skips(self):
        h = Harness()

        def window_for_pid(pid):
            h.stopped = True
            return HWND

        block = h.run(window_for_pid=window_for_pid)
        self.assertEqual(block["outcome"], "skipped_stop_requested")
        self.assertFalse(block["attempted"])
        self.assertEqual(h.close_calls, [])

    def test_lease_change_before_close_aborts_without_action(self):
        h = Harness()
        calls = []

        def lease_provider():
            calls.append(True)
            return LEASE if len(calls) == 1 else OTHER_LEASE

        block = h.run(lease_provider=lease_provider)
        self.assertEqual(block["outcome"], "aborted_lease_changed")
        self.assertFalse(block["attempted"])
        self.assertFalse(block["verified_exit"])
        self.assertEqual(h.close_calls, [])
        self.assertEqual(h.terminated, [])

    def test_exit_observed_before_close_after_settle_skips(self):
        h = Harness()
        first = {"done": False}

        def probe(lease):
            if not first["done"]:
                first["done"] = True
                return "alive"
            return "exited"

        block = h.run(probe=probe)
        self.assertEqual(block["outcome"], "skipped_already_exited")
        self.assertTrue(block["verified_exit"])
        self.assertEqual(h.close_calls, [])
        self.assertEqual(h.clock.sleeps, [SETTLE_S])

    def test_single_exited_probe_then_alive_continues_without_verification(self):
        h = Harness()
        probe, calls = scripted_probe(["exited", "alive"])
        block = h.run(probe=probe)
        self.assertEqual(block["outcome"], "graceful_unverified")
        self.assertTrue(block["attempted"])
        self.assertFalse(block["verified_exit"])
        self.assertEqual(block["actions"], ["wm_close"])
        self.assertEqual(h.close_calls, [(HWND, WM_CLOSE)])
        self.assertEqual(h.terminated, [])
        self.assertGreaterEqual(len(calls), 3)

    def test_single_exited_probe_then_alive_still_closes_through_normal_flow(self):
        h = Harness()
        probe, calls = scripted_probe(["exited", "alive", "alive", "exited", "exited"])
        block = h.run(probe=probe)
        self.assertEqual(block["outcome"], "closed_gracefully")
        self.assertTrue(block["attempted"])
        self.assertTrue(block["verified_exit"])
        self.assertEqual(block["actions"], ["wm_close"])
        self.assertEqual(h.close_calls, [(HWND, WM_CLOSE)])
        self.assertEqual(len(calls), 5)
        self.assertEqual(h.clock.sleeps, [SETTLE_S, SETTLE_S])

    def test_exited_then_unknown_or_none_stays_unverified(self):
        for second in ("unknown", None):
            with self.subTest(second=second):
                h = Harness()
                probe, calls = scripted_probe(["exited", second])
                block = h.run(probe=probe)
                self.assertEqual(block["outcome"], "skipped_unverified_identity")
                self.assertFalse(block["verified_exit"])
                self.assertEqual(block["reason"], "probe_unknown")
                self.assertFalse(block["attempted"])
                self.assertEqual(len(calls), 2)
                self.assertEqual(h.clock.sleeps, [SETTLE_S])
                self.assertEqual(h.close_calls, [])
                self.assertEqual(h.terminated, [])

    def test_stop_requested_right_after_exited_probe_aborts_unverified(self):
        h = Harness()

        def probe(lease):
            h.stopped = True
            return "exited"

        block = h.run(probe=probe)
        self.assertEqual(block["outcome"], "aborted_stop_requested")
        self.assertFalse(block["verified_exit"])
        self.assertFalse(block["attempted"])
        self.assertEqual(h.clock.sleeps, [])
        self.assertEqual(h.close_calls, [])

    def test_lease_change_right_after_exited_probe_aborts_unverified(self):
        h = Harness()

        def probe(lease):
            h.lease = OTHER_LEASE
            return "exited"

        block = h.run(probe=probe)
        self.assertEqual(block["outcome"], "aborted_lease_changed")
        self.assertFalse(block["verified_exit"])
        self.assertFalse(block["attempted"])
        self.assertEqual(h.clock.sleeps, [])
        self.assertEqual(h.close_calls, [])

    def test_stop_requested_during_settle_aborts_before_second_probe(self):
        h = Harness()
        probe, calls = scripted_probe(["exited", "exited"])
        settle_sleep = h.clock.sleep

        def sleep(seconds):
            settle_sleep(seconds)
            h.stopped = True

        h.clock.sleep = sleep
        block = h.run(probe=probe)
        self.assertEqual(block["outcome"], "aborted_stop_requested")
        self.assertFalse(block["verified_exit"])
        self.assertFalse(block["attempted"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(h.clock.sleeps, [SETTLE_S])
        self.assertEqual(h.close_calls, [])

    def test_lease_change_during_settle_aborts_before_second_probe(self):
        h = Harness()
        probe, calls = scripted_probe(["exited", "exited"])
        settle_sleep = h.clock.sleep

        def sleep(seconds):
            settle_sleep(seconds)
            h.lease = OTHER_LEASE

        h.clock.sleep = sleep
        block = h.run(probe=probe)
        self.assertEqual(block["outcome"], "aborted_lease_changed")
        self.assertFalse(block["verified_exit"])
        self.assertFalse(block["attempted"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(h.clock.sleeps, [SETTLE_S])
        self.assertEqual(h.close_calls, [])

    def test_stop_requested_during_settle_after_preclose_exit_aborts(self):
        h = Harness()
        probe, calls = scripted_probe(["alive", "exited", "exited"])
        settle_sleep = h.clock.sleep

        def sleep(seconds):
            settle_sleep(seconds)
            h.stopped = True

        h.clock.sleep = sleep
        block = h.run(probe=probe)
        self.assertEqual(block["outcome"], "aborted_stop_requested")
        self.assertFalse(block["verified_exit"])
        self.assertFalse(block["attempted"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(h.clock.sleeps, [SETTLE_S])
        self.assertEqual(h.close_calls, [])

    def test_exited_after_window_lookup_then_alive_still_sends_close(self):
        h = Harness()
        probe, calls = scripted_probe(["alive", "exited", "alive"])
        block = h.run(probe=probe)
        self.assertEqual(block["outcome"], "graceful_unverified")
        self.assertTrue(block["attempted"])
        self.assertFalse(block["verified_exit"])
        self.assertEqual(h.close_calls, [(HWND, WM_CLOSE)])
        self.assertGreaterEqual(len(calls), 4)


class TestGracefulPath(unittest.TestCase):
    def test_wm_close_then_two_exited_probes_is_verified(self):
        h = Harness()
        h.on_close = lambda h_: setattr(h_, "probe_state", "exited")
        block = h.run()
        self.assertEqual(block["outcome"], "closed_gracefully")
        self.assertTrue(block["attempted"])
        self.assertTrue(block["verified_exit"])
        self.assertFalse(block["forced"])
        self.assertEqual(block["pid"], LEASE.pid)
        self.assertEqual(block["actions"], ["wm_close"])
        self.assertEqual(h.close_calls, [(HWND, WM_CLOSE)])
        self.assertEqual(h.clock.sleeps, [SETTLE_S])
        self.assertEqual(h.terminated, [])
        self.assertEqual(close_message(block), f"Game: closed (PID {LEASE.pid} exit verified).")

    def test_single_exited_probe_followed_by_alive_is_not_verified(self):
        h = Harness()
        probes = {"n": 0}

        def probe(lease):
            probes["n"] += 1
            # preflight 1 alive, preflight 2 alive, then one exited + re-check alive
            return "exited" if probes["n"] == 3 else "alive"

        block = h.run(probe=probe, graceful_timeout=1.0)
        self.assertEqual(block["outcome"], "graceful_unverified")
        self.assertFalse(block["verified_exit"])
        self.assertEqual(block["reason"], "timeout")
        self.assertEqual(h.terminated, [])

    def test_timeout_without_force_switch_never_terminates(self):
        h = Harness()
        block = h.run()
        self.assertEqual(block["outcome"], "graceful_unverified")
        self.assertEqual(block["reason"], "timeout")
        self.assertTrue(block["attempted"])
        self.assertFalse(block["forced"])
        self.assertFalse(block["verified_exit"])
        self.assertEqual(h.terminated, [])
        self.assertEqual(block["actions"], ["wm_close"])
        self.assertGreaterEqual(h.clock.now - 100.0, 2.0)
        self.assertAlmostEqual(h.clock.now - 100.0, 2.0)
        self.assertEqual(close_message(block),
                         f"Game: close not confirmed; the process may still be running "
                         f"(PID {LEASE.pid}, graceful_unverified).")

    def test_unknown_probe_during_wait_ends_unverified_without_force(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})

        def on_close(h_):
            h_.probe_state = "unknown"

        h.on_close = on_close
        block = h.run()
        self.assertEqual(block["outcome"], "graceful_unverified")
        self.assertEqual(block["reason"], "probe_unknown")
        self.assertEqual(h.terminated, [])

    def test_stop_requested_during_wait_aborts_and_never_terminates(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})

        def on_close(h_):
            h_.stopped = True

        h.on_close = on_close
        block = h.run()
        self.assertEqual(block["outcome"], "aborted_stop_requested")
        self.assertTrue(block["attempted"])
        self.assertFalse(block["verified_exit"])
        self.assertFalse(block["forced"])
        self.assertEqual(h.terminated, [])
        self.assertIn("stop request", close_message(block))
        self.assertIn("exit not verified", close_message(block))

    def test_lease_change_during_wait_aborts_and_never_terminates(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})

        def on_close(h_):
            h_.lease = OTHER_LEASE

        h.on_close = on_close
        block = h.run()
        self.assertEqual(block["outcome"], "aborted_lease_changed")
        self.assertTrue(block["attempted"])
        self.assertFalse(block["verified_exit"])
        self.assertEqual(h.terminated, [])
        self.assertIn("lease changed", close_message(block))

    def test_terminate_error_does_not_turn_into_success(self):
        import psutil

        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})
        h.terminate_error = psutil.AccessDenied(LEASE.pid)
        block = h.run()
        self.assertEqual(block["outcome"], "force_failed")
        self.assertEqual(block["reason"], "access_denied")
        self.assertTrue(block["attempted"])
        self.assertFalse(block["forced"])
        self.assertFalse(block["verified_exit"])
        self.assertEqual(block["actions"], ["wm_close"])
        self.assertEqual(len(h.terminated), 1)


class TestForcePath(unittest.TestCase):
    def test_force_terminates_single_lease_only_after_graceful_timeout(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})

        def on_terminate(h_, lease):
            self.assertIs(lease, LEASE)
            h_.probe_state = "exited"

        h.on_terminate = on_terminate
        block = h.run()
        self.assertEqual(block["outcome"], "closed_by_force")
        self.assertTrue(block["forced"])
        self.assertTrue(block["verified_exit"])
        self.assertEqual(h.terminated, [LEASE])
        self.assertEqual(block["actions"], ["wm_close", "terminate"])
        self.assertEqual(block["pid"], LEASE.pid)
        self.assertEqual(close_message(block),
                         f"Game: force-closed (PID {LEASE.pid} exit verified).")

    def test_force_without_any_dialog_but_probe_unknown_does_not_terminate(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})
        calls = {"n": 0}

        def probe(lease):
            calls["n"] += 1
            # preflight(2) + graceful loop(5 at 0.25s up to 1.0s) are alive;
            # the force gate probe (#8) cannot confirm identity.
            return "unknown" if calls["n"] >= 8 else "alive"

        block = h.run(probe=probe, graceful_timeout=1.0)
        self.assertEqual(block["outcome"], "force_unverified")
        self.assertEqual(block["reason"], "probe_unknown")
        self.assertEqual(h.terminated, [])
        self.assertFalse(block["forced"])

    def test_force_timeout_is_unverified(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})
        block = h.run(graceful_timeout=0.5, force_timeout=0.5)
        self.assertEqual(block["outcome"], "force_unverified")
        self.assertEqual(block["reason"], "timeout")
        self.assertTrue(block["forced"])
        self.assertFalse(block["verified_exit"])
        self.assertEqual(h.terminated, [LEASE])

    def test_force_never_runs_while_a_dialog_is_present(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})
        h.dialogs = [DIALOG]
        h.click_errors = [ScreenClickError("游戏不在前台")] * 200
        block = h.run()
        self.assertEqual(block["outcome"], "confirmation_unconfirmed")
        self.assertEqual(block["reason"], "foreground_refused")
        self.assertGreater(len(h.clicks), 0)
        self.assertEqual(h.terminated, [])
        self.assertFalse(block["forced"])
        self.assertFalse(block["verified_exit"])

    def test_dialog_appearing_at_the_force_gate_stops_force(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})
        calls = {"n": 0}
        graceful_iterations = int(round(1.0 / POLL_INTERVAL_S)) + 1

        def list_windows(pid):
            calls["n"] += 1
            return [] if calls["n"] <= graceful_iterations else [DIALOG]

        block = h.run(list_windows=list_windows, graceful_timeout=1.0)
        self.assertEqual(block["outcome"], "confirmation_unconfirmed")
        self.assertEqual(block["reason"], "dialog_still_open")
        self.assertEqual(h.terminated, [])
        self.assertEqual(h.clicks, [])
        self.assertFalse(block["forced"])

    def test_window_enumeration_failure_at_force_gate_fails_closed(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})
        calls = {"n": 0}
        graceful_iterations = int(round(1.0 / POLL_INTERVAL_S)) + 1

        def list_windows(pid):
            calls["n"] += 1
            if calls["n"] <= graceful_iterations:
                return []
            raise OSError("enum failed")

        block = h.run(list_windows=list_windows, graceful_timeout=1.0)
        self.assertEqual(block["outcome"], "confirmation_unconfirmed")
        self.assertEqual(block["reason"], "window_enumeration_failed")
        self.assertEqual(h.terminated, [])


class TestExitDialogPath(unittest.TestCase):
    def test_recognized_dialog_is_confirmed_through_validated_click_only(self):
        h = Harness()
        h.dialogs = [DIALOG]

        def on_click(h_, hwnd, x, y):
            self.assertEqual((hwnd, x, y), (DIALOG, 300, 200))
            h_.probe_state = "exited"

        h.on_click = on_click
        block = h.run()
        self.assertEqual(block["outcome"], "closed_gracefully")
        self.assertTrue(block["verified_exit"])
        self.assertEqual(h.clicks, [(DIALOG, 300, 200, LEASE.pid)])
        self.assertEqual(block["actions"], ["wm_close", "confirm_click"])
        self.assertEqual(h.terminated, [])
        self.assertEqual(h.close_calls, [(HWND, WM_CLOSE)])

    def test_unrecognized_dialog_is_recorded_without_any_click_or_force(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})
        h.dialogs = [DIALOG]
        h.prompt_window = PromptWindow(DIALOG, "发现新版本", "是否立即更新？", (
            PromptButton("立即更新", 280, 190, 320, 210),
            PromptButton("稍后", 380, 190, 420, 210),
        ))
        block = h.run()
        self.assertEqual(block["outcome"], "confirmation_unconfirmed")
        self.assertEqual(block["reason"], "dialog_unrecognized")
        self.assertTrue(block["attempted"])
        self.assertFalse(block["verified_exit"])
        self.assertEqual(h.clicks, [])
        self.assertEqual(h.terminated, [])
        self.assertEqual(block["actions"], ["wm_close"])

    def test_uia_unreadable_dialog_is_treated_as_unrecognized(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})
        h.dialogs = [DIALOG]
        block = h.run(read_prompt=lambda hwnd: None)
        self.assertEqual(block["outcome"], "confirmation_unconfirmed")
        self.assertEqual(block["reason"], "dialog_unrecognized")
        self.assertEqual(h.clicks, [])
        self.assertEqual(h.terminated, [])

    def test_confirm_clicks_are_capped_at_two_and_never_force(self):
        h = Harness(config={CLOSE_AFTER_DAILY_KEY: True, FORCE_CLOSE_AFTER_TIMEOUT_KEY: True})
        h.dialogs = [DIALOG]
        # first click at t=0, second at t=2.5 (PROMPT_RETRY_S later), and the
        # "still open" verdict at t=4.5 when the dialog survived the cap.
        block = h.run(graceful_timeout=5.0)
        self.assertEqual(block["outcome"], "confirmation_unconfirmed")
        self.assertEqual(block["reason"], "dialog_still_open")
        self.assertEqual(len(h.clicks), MAX_CONFIRM_CLICKS)
        self.assertEqual(block["actions"].count("confirm_click"), MAX_CONFIRM_CLICKS)
        self.assertEqual(h.terminated, [])
        self.assertFalse(block["forced"])

    def test_dialog_that_closes_after_confirm_ends_gracefully(self):
        h = Harness()
        h.dialogs = [DIALOG]

        def on_click(h_, hwnd, x, y):
            h_.dialogs = []
            h_.probe_state = "exited"

        h.on_click = on_click
        block = h.run()
        self.assertEqual(block["outcome"], "closed_gracefully")
        self.assertEqual(len(h.clicks), 1)
        self.assertTrue(block["verified_exit"])

    def test_dialog_click_refusal_reason_maps_visibility(self):
        h = Harness()
        h.dialogs = [DIALOG]
        h.click_errors = [ScreenClickError("游戏窗口不可见或已最小化")] * 200
        block = h.run()
        self.assertEqual(block["outcome"], "confirmation_unconfirmed")
        self.assertEqual(block["reason"], "hidden")
        self.assertEqual(h.clicks and len(h.clicks), len(h.clicks))
        self.assertGreater(len(h.clicks), 0)
        self.assertEqual(h.terminated, [])

    def test_dialog_owned_by_other_window_is_never_clicked(self):
        # list_windows must only report the leased PID's own windows; the main
        # window handle is filtered out so it can never be mistaken for a dialog.
        h = Harness()
        h.dialogs = [HWND]
        block = h.run()
        self.assertEqual(block["outcome"], "graceful_unverified")
        self.assertEqual(h.clicks, [])

    def test_unknown_probe_never_clicks_dialog(self):
        h = Harness()

        def on_close(h_):
            h_.dialogs = [DIALOG]
            h_.probe_state = "unknown"

        h.on_close = on_close
        block = h.run(graceful_timeout=0.5)
        self.assertEqual(block["outcome"], "confirmation_unconfirmed")
        self.assertEqual(block["reason"], "probe_unknown")
        self.assertEqual(h.clicks, [])
        self.assertEqual(h.terminated, [])


class TestDailyIntegration(unittest.TestCase):
    def make_task(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = AutoDailyTask(Mock(), None)
        task._enabled = True
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.sleep = Mock()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        task._reports_dir = lambda: self.temp / "reports" / "daily"
        return task

    def saved_report(self, task):
        files = list(task._reports_dir().glob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    @staticmethod
    def fake_estate(task, sink):
        from src.estate import EstateRun

        run = EstateRun(0)
        run.outcome, run.home, run.confirmed, run.notes = "verified", True, True, []
        sink.append("estate")
        task._report(run)
        return True

    def run_task(self, task, **patches):
        from src.tasks.AutoDailyTask import AutoDailyTask

        context = [
            patch.object(AutoDailyTask.__mro__[1], "run",
                         side_effect=lambda: self.fake_estate(task, [])),
            patch("src.tasks.AutoDailyTask.DailyExtrasRunner"),
            patch("src.tasks.AutoDailyTask.DailyRewardsRunner"),
            patch("src.tasks.AutoDailyTask.record_event"),
            patch("src.tasks.AutoDailyTask.record_diagnostic"),
        ]
        for target, value in patches.items():
            context.append(patch(target, value))
        for item in context:
            item.start()
            self.addCleanup(item.stop)
        return task.run()

    def test_new_switches_defaults_and_stay_out_of_the_plan(self):
        from src.daily_tasks_page import _PLAN_KEYS
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = AutoDailyTask(Mock(), None)
        self.assertIs(task.default_config[CLOSE_AFTER_DAILY_KEY], False)
        self.assertIs(task.default_config[FORCE_CLOSE_AFTER_TIMEOUT_KEY], False)
        self.assertIn(CLOSE_AFTER_DAILY_KEY, task.config_description)
        self.assertIn(FORCE_CLOSE_AFTER_TIMEOUT_KEY, task.config_description)
        self.assertIn("Off by default.", task.config_description[CLOSE_AFTER_DAILY_KEY])
        self.assertIn("toggle at the bottom of the Daily Tasks page",
                      task.config_description[CLOSE_AFTER_DAILY_KEY])
        self.assertIn("Off by default.", task.config_description[FORCE_CLOSE_AFTER_TIMEOUT_KEY])
        self.assertNotIn(CLOSE_AFTER_DAILY_KEY, _PLAN_KEYS)
        self.assertNotIn(FORCE_CLOSE_AFTER_TIMEOUT_KEY, _PLAN_KEYS)

    def test_default_config_never_attempts_post_daily_shutdown(self):
        task = self.make_task()
        self.assertIs(task.config[CLOSE_AFTER_DAILY_KEY], False)
        self.assertIs(task.config[FORCE_CLOSE_AFTER_TIMEOUT_KEY], False)
        with patch("src.game_close._default_lease_provider",
                   side_effect=AssertionError("default config must not read a lease")), \
                patch("src.game_close._default_probe",
                      side_effect=AssertionError("default config must not probe a process")):
            self.assertTrue(self.run_task(task))
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "completed")
        self.assertNotIn("close_game", saved)
        self.assertNotIn("Game:", saved["message"])

    def test_run_with_switch_off_never_reads_a_lease_and_keeps_old_report_shape(self):
        task = self.make_task()
        task.config[CLOSE_AFTER_DAILY_KEY] = False
        with patch("src.game_close._default_lease_provider",
                   side_effect=AssertionError("lease must not be read when the switch is off")), \
                patch("src.game_close._default_probe",
                      side_effect=AssertionError("probe must not run when the switch is off")):
            self.assertTrue(self.run_task(task))
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "completed")
        self.assertNotIn("close_game", saved)
        self.assertNotIn("Game:", saved["message"])

    def test_completed_run_records_close_block_without_changing_daily_result(self):
        task = self.make_task()
        task.config[CLOSE_AFTER_DAILY_KEY] = True
        block = {"outcome": "closed_gracefully", "attempted": True, "forced": False,
                 "pid": 4321, "verified_exit": True, "actions": ["wm_close"], "reason": ""}
        captured = {}

        def fake_close(owner, **kwargs):
            captured["owner"] = owner
            captured.update(kwargs)
            return block

        with patch("src.tasks.AutoDailyTask.close_game_after_daily", side_effect=fake_close), \
                patch("src.tasks.AutoDailyTask.confirm_world", return_value=True) as world:
            self.assertTrue(self.run_task(task))
            self.assertTrue(captured["world_check"]())
            world.assert_called_once_with(task)
        self.assertIs(captured["owner"], task)
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "completed")
        self.assertTrue(saved["success"])
        self.assertEqual(saved["close_game"], block)
        self.assertIn("Game: closed (PID 4321 exit verified).", saved["message"])

    def test_unconfirmed_close_keeps_daily_success_and_says_so(self):
        task = self.make_task()
        task.config[CLOSE_AFTER_DAILY_KEY] = True
        block = {"outcome": "graceful_unverified", "attempted": True, "forced": False,
                 "pid": 4321, "verified_exit": False, "actions": ["wm_close"], "reason": "timeout"}
        with patch("src.tasks.AutoDailyTask.close_game_after_daily", return_value=block), \
                patch("src.tasks.AutoDailyTask.confirm_world", return_value=True):
            self.assertTrue(self.run_task(task))
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "completed")
        self.assertTrue(saved["success"])
        self.assertEqual(saved["close_game"], block)
        self.assertIn("close not confirmed", saved["message"])
        self.assertNotIn("closed (PID", saved["message"])

    def test_skipped_close_adds_no_message_and_no_report_field(self):
        task = self.make_task()
        task.config[CLOSE_AFTER_DAILY_KEY] = True
        block = {"outcome": "skipped_not_owned", "attempted": False, "forced": False,
                 "pid": None, "verified_exit": False, "actions": [], "reason": "not_owned"}
        with patch("src.tasks.AutoDailyTask.close_game_after_daily", return_value=block), \
                patch("src.tasks.AutoDailyTask.confirm_world", return_value=True):
            self.assertTrue(self.run_task(task))
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "completed")
        self.assertEqual(saved["close_game"], block)
        self.assertNotIn("Game:", saved["message"])
        self.assertIsNone(close_message(block))

    def test_unexpected_close_error_is_contained(self):
        task = self.make_task()
        task.config[CLOSE_AFTER_DAILY_KEY] = True
        with patch("src.tasks.AutoDailyTask.close_game_after_daily",
                   side_effect=RuntimeError("boom")), \
                patch("src.tasks.AutoDailyTask.confirm_world", return_value=True):
            self.assertTrue(self.run_task(task))
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "completed")
        self.assertTrue(saved["success"])
        self.assertEqual(saved["close_game"]["outcome"], "skipped_internal_error")
        self.assertFalse(saved["close_game"]["attempted"])
        self.assertNotIn("Game:", saved["message"])

    def test_failed_daily_run_never_calls_close(self):
        from src.daily_plan import STEP_CONFIG_KEYS, VERSION_KEY

        task = self.make_task()
        task.config[CLOSE_AFTER_DAILY_KEY] = True
        task.config.update({VERSION_KEY: 1, "Read Only (No Claim)": False,
                            **{key: False for key in STEP_CONFIG_KEYS}})
        with patch("src.tasks.AutoDailyTask.close_game_after_daily") as close:
            self.assertFalse(self.run_task(task))
        close.assert_not_called()
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "failed")
        self.assertNotIn("close_game", saved)


class TestConfirmWorld(unittest.TestCase):
    def test_confirm_world_uses_rewards_reader_without_input(self):
        from src import daily_rewards

        task = SimpleNamespace(next_frame=lambda: "frame")
        runner = Mock()
        runner._is_world.return_value = True
        with patch.object(daily_rewards, "normalize_frame", return_value="image") as norm, \
                patch.object(daily_rewards, "DailyRewardsRunner", return_value=runner) as made, \
                patch.object(daily_rewards, "TaskRewardsSession") as session:
            self.assertTrue(daily_rewards.confirm_world(task))
        session.assert_called_once_with(task)
        norm.assert_called_once_with("frame")
        runner._is_world.assert_called_once_with("image")
        made.assert_called_once()

    def test_confirm_world_failures_are_unconfirmed(self):
        from src import daily_rewards

        task = SimpleNamespace(next_frame=Mock(side_effect=RuntimeError("stopped")))
        self.assertFalse(daily_rewards.confirm_world(task))
        task = SimpleNamespace(next_frame=lambda: None)
        self.assertFalse(daily_rewards.confirm_world(task))
        task = SimpleNamespace(next_frame=lambda: "frame")
        runner = Mock()
        runner._is_world.side_effect = RuntimeError("reader failed")
        with patch.object(daily_rewards, "normalize_frame", return_value="image"), \
                patch.object(daily_rewards, "DailyRewardsRunner", return_value=runner), \
                patch.object(daily_rewards, "TaskRewardsSession"):
            self.assertFalse(daily_rewards.confirm_world(task))


if __name__ == "__main__":
    unittest.main()
