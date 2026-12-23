"""Contracts for the opt-in, one-gesture physical-mouse suppression path."""

from __future__ import annotations

import os
import threading
import time
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok.device.interaction_methods import PynputInteraction

import src.foreground_click as foreground_click
from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS
from src.compat.ok_script.forced_release import notify_release_hooks
from src.compat.ok_script.gesture_gate import GestureTicketDenied
from src.compat.ok_script.mouse_suppression import (
    FORCE_OFF_ENV,
    LLMHF_INJECTED,
    LLMHF_LOWER_IL_INJECTED,
    MAX_GUARD_SECONDS,
    MouseHookEvent,
    MouseSuppressionCancelled,
    ReleaseCancellation,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MBUTTONDOWN,
    WM_MBUTTONUP,
    WM_MOUSEHWHEEL,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
    WM_RBUTTONDOWN,
    WM_RBUTTONUP,
    WM_XBUTTONDOWN,
    WM_XBUTTONUP,
    click_with_mouse_suppression,
    mouse_suppression_enabled,
    open_mouse_suppression_lease,
)
from src.config import config
from src.config_options import (
    MOUSE_SUPPRESSION_KEY,
    mouse_suppression_option,
)


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class _Executor:
    def __init__(self):
        self.exit_event = threading.Event()
        self.is_paused = False


class _Task:
    def __init__(self, *, suppression=False):
        self.executor = _Executor()
        self.enabled = True
        self.paused = False
        self.stopped = False
        self.suppression = suppression
        self.read_options = []
        self.clicks = []
        self.sleeps = []
        self.return_value = None
        self.click_error = None
        self.click_hook = None
        self.sleep_hook = None

    def get_global_config(self, option):
        self.read_options.append(option)
        return {MOUSE_SUPPRESSION_KEY: self.suppression}

    def exit_is_set(self):
        return self.stopped or self.executor.exit_event.is_set()

    def click(self, *args, **kwargs):
        self.clicks.append((args, kwargs))
        if self.click_hook is not None:
            self.click_hook()
        if self.click_error is not None:
            raise self.click_error
        return self.return_value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        if self.sleep_hook is not None:
            self.sleep_hook(seconds)


class _FakeDriver:
    """A hook pump without any OS calls; tests drive its poll/swallow surface."""

    def __init__(self, *, ready=True, install_ready=True, error=None, unhook_succeeds=True,
                 unhook_hangs=False):
        self.ready = threading.Event()
        self.released = threading.Event()
        self.go = threading.Event()
        self.error = error
        self.installed = False
        self.unhook_confirmed = False
        self.install_attempts = 0
        self.unhook_attempts = 0
        self.stop_calls = 0
        self.swallow = None
        self.keep_running = None
        self._install_ready = install_ready
        self._configured_ready = ready
        self._unhook_succeeds = unhook_succeeds
        self._unhook_hangs = unhook_hangs

    def start(self, swallow, keep_running):
        self.swallow, self.keep_running = swallow, keep_running
        self.install_attempts = 1
        if not self._install_ready:
            return
        if self._configured_ready:
            self.installed = self.error is None
        self.ready.set()
        if self.error is not None:
            self.released.set()

    def request_stop(self):
        self.stop_calls += 1
        self.go.set()
        if self.installed and self.unhook_attempts == 0:
            self.unhook_attempts = 1
            if self._unhook_hangs:
                return
            if self._unhook_succeeds:
                self.unhook_confirmed = True
            else:
                self.unhook_confirmed = False
                self.error = OSError("unhook failed")
            self.released.set()

    def poll(self):
        return self.keep_running()

    def send(self, event):
        return self.swallow(event)


class _Ticket:
    def __init__(self, *, log=None, claim=True):
        self.log = log if log is not None else []
        self._claim = claim
        self._outcome = None

    def claim(self):
        self.log.append("claim")
        return self._claim

    def finish(self, outcome):
        if self._outcome is None:
            self._outcome = outcome
            self.log.append(("finish", outcome))
        return self._outcome


class TestMouseSuppressionOption(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.pop(FORCE_OFF_ENV, None)

    def tearDown(self):
        os.environ.pop(FORCE_OFF_ENV, None)
        if self.old is not None:
            os.environ[FORCE_OFF_ENV] = self.old

    def test_option_is_registered_on_by_default_and_uses_public_global_config(self):
        self.assertEqual(mouse_suppression_option.default_config, {MOUSE_SUPPRESSION_KEY: True})
        self.assertIn(mouse_suppression_option, config["global_configs"])
        self.assertIn("默认开启", mouse_suppression_option.config_description[MOUSE_SUPPRESSION_KEY])
        self.assertNotIn("默认关闭", mouse_suppression_option.config_description[MOUSE_SUPPRESSION_KEY])
        task = _Task(suppression=True)
        self.assertTrue(mouse_suppression_enabled(task))
        self.assertEqual(task.read_options, [mouse_suppression_option])
        self.assertFalse(mouse_suppression_enabled(_Task(suppression=False)))

    def test_missing_or_failing_getter_and_non_bool_values_fail_closed(self):
        self.assertFalse(mouse_suppression_enabled(SimpleNamespace()))
        self.assertFalse(mouse_suppression_enabled(SimpleNamespace(get_global_config=lambda _: {MOUSE_SUPPRESSION_KEY: "yes"})))
        self.assertFalse(mouse_suppression_enabled(SimpleNamespace(get_global_config=lambda _: "not a mapping")))
        self.assertFalse(mouse_suppression_enabled(SimpleNamespace(get_global_config=Mock(side_effect=RuntimeError("bad")))))

    def test_emergency_environment_switch_only_disables(self):
        task = _Task(suppression=True)
        for value in ("0", "false", "off", "no", " FALSE "):
            os.environ[FORCE_OFF_ENV] = value
            self.assertFalse(mouse_suppression_enabled(task))
        for value in ("1", "true", "on", "random"):
            os.environ[FORCE_OFF_ENV] = value
            self.assertTrue(mouse_suppression_enabled(task))


class MouseLeaseCase(unittest.TestCase):
    def setUp(self):
        self.old_env = os.environ.pop(FORCE_OFF_ENV, None)
        self.guards = []
        self.clock = _Clock()
        self.task = _Task(suppression=True)
        self.foreground = True
        self.guard = self.new_guard()

    def tearDown(self):
        for guard in self.guards:
            guard.close()
        os.environ.pop(FORCE_OFF_ENV, None)
        if self.old_env is not None:
            os.environ[FORCE_OFF_ENV] = self.old_env

    def new_guard(self):
        guard = ReleaseCancellation(self.task)
        self.guards.append(guard)
        return guard

    def lease(self, driver=None, *, clock=None, budget=MAX_GUARD_SECONDS, ready_timeout=0.0,
              foreground_check=None, guard=None):
        if driver is None:
            driver = _FakeDriver()
        if foreground_check is None:
            def foreground_check():
                return self.foreground
        lease = open_mouse_suppression_lease(
            self.task, guard or self.guard, foreground_check,
            clock=clock or self.clock, hook_factory=lambda: driver,
            budget=budget, ready_timeout=ready_timeout,
        )
        return lease, driver


class TestMouseLease(MouseLeaseCase):
    def test_ready_lease_arms_with_clamped_budget_and_one_hook_install(self):
        lease, driver = self.lease(budget=5)
        self.assertEqual(lease.protection, "armed")
        self.assertEqual(lease.record().budget_seconds, MAX_GUARD_SECONDS)
        self.assertEqual(driver.install_attempts, 1)
        self.assertTrue(driver.go.is_set())
        self.assertTrue(lease.record().hook_installed)
        lease.release()
        self.assertEqual(lease.protection, "released")
        self.assertEqual(driver.install_attempts, 1)
        self.assertEqual(driver.unhook_attempts, 1)
        self.assertTrue(lease.record().unhook_confirmed)

    def test_invalid_budgets_are_unavailable_without_hook_start(self):
        for budget in (0, -0.1, float("nan"), None, "bad"):
            lease, driver = self.lease(budget=budget)
            self.assertEqual(lease.protection, "unavailable")
            self.assertIn(lease.reason, {"invalid_budget"})
            self.assertEqual(driver.install_attempts, 0)

    def test_hook_not_ready_and_install_failure_are_unavailable_not_armed(self):
        driver = _FakeDriver(install_ready=False)
        lease, _ = self.lease(driver, ready_timeout=0)
        self.assertEqual(lease.protection, "unavailable")
        self.assertEqual(lease.reason, "hook_not_ready")
        driver2 = _FakeDriver(error=OSError("denied"))
        lease2, _ = self.lease(driver2)
        self.assertEqual(lease2.protection, "unavailable")
        self.assertEqual(lease2.reason, "hook_install_failed")
        self.assertFalse(driver2.swallow(MouseHookEvent(WM_LBUTTONDOWN)))

    def test_missing_foreground_check_is_unavailable_and_released_confirms_unhook(self):
        driver = _FakeDriver()
        lease = open_mouse_suppression_lease(
            self.task, self.guard, None, clock=self.clock, hook_factory=lambda: driver,
            ready_timeout=0,
        )
        self.assertEqual(lease.protection, "unavailable")
        self.assertEqual(lease.reason, "foreground_check_unavailable")
        lease.release()
        self.assertEqual(lease.protection, "unavailable")
        self.assertTrue(driver.released.is_set())
        self.assertTrue(driver.unhook_confirmed)

    def test_preexisting_cancel_or_config_off_never_arms(self):
        guard = self.new_guard()
        guard.cancelled.set()
        lease, driver = self.lease(guard=guard)
        self.assertEqual(lease.protection, "cancelled")
        self.assertEqual(lease.reason, "forced_cleanup")
        lease.release()
        self.assertEqual(lease.protection, "cancelled")
        guard2 = self.new_guard()
        self.task.suppression = False
        lease2, driver2 = self.lease(guard=guard2)
        self.assertEqual(lease2.protection, "disabled")
        self.assertEqual(lease2.reason, "config_disabled")
        lease2.release()
        self.assertEqual(driver.stop_calls, 1)
        self.assertEqual(driver2.stop_calls, 1)

    def test_physical_move_buttons_and_wheel_are_swallowed_while_armed(self):
        lease, driver = self.lease()
        for event in (
            MouseHookEvent(WM_MOUSEMOVE),
            MouseHookEvent(WM_LBUTTONDOWN), MouseHookEvent(WM_LBUTTONUP),
            MouseHookEvent(WM_RBUTTONDOWN), MouseHookEvent(WM_RBUTTONUP),
            MouseHookEvent(WM_MBUTTONDOWN), MouseHookEvent(WM_MBUTTONUP),
            MouseHookEvent(WM_XBUTTONDOWN, 1 << 16), MouseHookEvent(WM_XBUTTONUP, 1 << 16),
            MouseHookEvent(WM_XBUTTONDOWN, 2 << 16), MouseHookEvent(WM_XBUTTONUP, 2 << 16),
            MouseHookEvent(WM_MOUSEWHEEL), MouseHookEvent(WM_MOUSEHWHEEL),
        ):
            self.assertTrue(driver.send(event), event)
        counters = lease.record().counters
        self.assertEqual(counters["swallowed_move"], 1)
        self.assertEqual(counters["swallowed_button"], 10)
        self.assertEqual(counters["swallowed_wheel"], 2)
        self.assertEqual(counters["passed_unmatched_release"], 0)

    def test_injected_events_and_lower_integrity_injected_flags_pass(self):
        lease, driver = self.lease()
        for flags in (LLMHF_INJECTED, LLMHF_LOWER_IL_INJECTED, LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED):
            self.assertFalse(driver.send(MouseHookEvent(WM_MOUSEMOVE, flags=flags)))
            self.assertFalse(driver.send(MouseHookEvent(WM_LBUTTONDOWN, flags=flags)))
            self.assertFalse(driver.send(MouseHookEvent(WM_LBUTTONUP, flags=flags)))
        self.assertEqual(lease.record().counters["passed_injected"], 9)
        self.assertEqual(lease.record().counters["swallowed_button"], 0)

    def test_unmatched_up_passes_and_pairing_is_not_synthesised_or_timed_out(self):
        lease, driver = self.lease()
        self.assertFalse(driver.send(MouseHookEvent(WM_LBUTTONUP)))
        self.assertTrue(driver.send(MouseHookEvent(WM_LBUTTONDOWN)))
        self.clock.now += MAX_GUARD_SECONDS / 2
        self.assertTrue(lease.protection == "armed")
        self.assertTrue(driver.send(MouseHookEvent(WM_LBUTTONUP)))
        self.assertFalse(driver.send(MouseHookEvent(WM_LBUTTONUP)))
        self.assertTrue(driver.send(MouseHookEvent(WM_LBUTTONDOWN)))
        lease.release()
        self.assertEqual(lease.record().counters["passed_unmatched_release"], 2)
        self.assertEqual(lease.record().counters["swallowed_button"], 3)

    def test_interleaved_buttons_and_missing_original_up_do_not_leak_across_leases(self):
        lease, driver = self.lease()
        self.assertTrue(driver.send(MouseHookEvent(WM_LBUTTONDOWN)))
        self.assertTrue(driver.send(MouseHookEvent(WM_RBUTTONDOWN)))
        self.assertTrue(driver.send(MouseHookEvent(WM_LBUTTONUP)))
        self.assertTrue(driver.send(MouseHookEvent(WM_MOUSEMOVE)))
        self.assertTrue(driver.send(MouseHookEvent(WM_RBUTTONUP)))
        lease.release()
        # A second lease has fresh pending state; its first unmatched up passes.
        guard2 = self.new_guard()
        lease2, driver2 = self.lease(guard=guard2)
        self.assertFalse(driver2.send(MouseHookEvent(WM_LBUTTONUP)))
        self.assertTrue(driver2.send(MouseHookEvent(WM_LBUTTONDOWN)))
        self.assertEqual(driver.send(MouseHookEvent(WM_LBUTTONUP)), False)
        self.assertEqual(lease.protection, "released")
        self.assertEqual(lease2.protection, "armed")

    def test_unknown_mouse_message_fails_open(self):
        lease, driver = self.lease()
        self.assertFalse(driver.send(MouseHookEvent(0x020D)))
        self.assertEqual(lease.record().counters["passed_unknown_message"], 1)
        self.assertEqual(lease.protection, "armed")

    def test_deadline_expires_without_any_event_using_injected_monotonic_clock(self):
        lease, driver = self.lease()
        self.clock.now = MAX_GUARD_SECONDS - 0.0001
        self.assertTrue(driver.poll())
        self.clock.now = MAX_GUARD_SECONDS
        self.assertFalse(driver.poll())
        self.assertEqual(lease.protection, "expired")
        self.assertEqual(lease.reason, "deadline")
        self.assertFalse(driver.send(MouseHookEvent(WM_MOUSEMOVE)))
        self.assertEqual(lease.record().counters["swallowed_move"], 0)

    def test_a_frozen_clock_does_not_expire_while_execution_is_paused(self):
        lease, driver = self.lease(budget=0.1)
        for _ in range(3):
            time.sleep(0.002)
            self.assertTrue(driver.poll())
        self.assertEqual(lease.protection, "armed")
        self.clock.now += 0.1
        self.assertFalse(driver.poll())
        self.assertEqual(lease.protection, "expired")

    def test_release_is_idempotent_and_clears_only_its_own_swallow_state(self):
        lease, driver = self.lease()
        self.assertTrue(driver.send(MouseHookEvent(WM_LBUTTONDOWN)))
        lease.release()
        lease.release()
        self.assertEqual(lease.protection, "released")
        self.assertEqual(driver.unhook_attempts, 1)
        self.assertEqual(driver.install_attempts, 1)
        self.assertFalse(driver.send(MouseHookEvent(WM_MOUSEMOVE)))
        self.assertFalse(lease.filter_event(MouseHookEvent(WM_MOUSEMOVE)))

    def test_unhook_timeout_becomes_failed_not_released(self):
        driver = _FakeDriver(unhook_hangs=True)
        lease, _ = self.lease(driver)
        lease.release()
        self.assertEqual(lease.protection, "failed")
        self.assertEqual(lease.reason, "unhook_timeout")
        self.assertFalse(lease.record().unhook_confirmed)
        self.assertEqual(driver.install_attempts, 1)

    def test_unhook_failure_becomes_failed_not_silently_released(self):
        driver = _FakeDriver(unhook_succeeds=False)
        lease, _ = self.lease(driver)
        lease.release()
        self.assertEqual(lease.protection, "failed")
        self.assertEqual(lease.reason, "driver_error")
        self.assertFalse(lease.record().unhook_confirmed)

    def test_forced_release_from_p0_1_cancels_an_armed_lease(self):
        lease, driver = self.lease()
        notify_release_hooks(self.task.executor)
        self.assertTrue(self.guard.cancelled.is_set())
        self.assertFalse(driver.poll())
        self.assertEqual(lease.protection, "cancelled")
        self.assertEqual(lease.reason, "forced_cleanup")
        self.assertFalse(driver.send(MouseHookEvent(WM_MOUSEMOVE)))
        lease.release()
        self.assertEqual(lease.protection, "cancelled")

    def test_forced_release_waits_for_an_armed_lease_to_acknowledge(self):
        lease, driver = self.lease()
        released = threading.Event()

        def release_after_bounded_delay():
            time.sleep(0.03)
            lease.release()
            released.set()

        thread = threading.Thread(target=release_after_bounded_delay)
        thread.start()
        started = time.monotonic()
        notify_release_hooks(self.task.executor)
        elapsed = time.monotonic() - started
        thread.join(timeout=1)
        self.assertTrue(released.is_set())
        self.assertGreaterEqual(elapsed, 0.02)
        self.assertLess(elapsed, 0.1)
        self.assertEqual(lease.protection, "released")

    def test_live_checks_cancel_on_stop_disabled_foreground_or_config_off(self):
        cases = [
            ("stopped", lambda: self.task.executor.exit_event.set(), "stopped"),
            ("disabled_task", lambda: setattr(self.task, "enabled", False), "disabled_task"),
            ("paused", lambda: setattr(self.task, "paused", True), "paused"),
            ("executor_changed", lambda: setattr(self.task, "executor", _Executor()), "executor_changed"),
            ("not_foreground", lambda: setattr(self, "foreground", False), "not_foreground"),
            ("config_disabled", lambda: setattr(self.task, "suppression", False), "config_disabled"),
        ]
        for _, mutate, expected_reason in cases:
            with self.subTest(expected_reason):
                self.setUp()
                lease, driver = self.lease()
                mutate()
                self.assertFalse(driver.poll())
                expected_state = "disabled" if expected_reason == "config_disabled" else "cancelled"
                self.assertEqual(lease.protection, expected_state)
                self.assertEqual(lease.reason, expected_reason)
                lease.release()
                for guard in self.guards:
                    guard.close()
                self.guards.clear()

    def test_live_probe_exception_cancels_rather_than_swallowing(self):
        lease, driver = self.lease(foreground_check=Mock(side_effect=OSError("gone")))
        self.assertEqual(lease.protection, "armed")
        self.assertFalse(driver.poll())
        self.assertEqual(lease.protection, "cancelled")
        self.assertEqual(lease.reason, "live_check_failed")


class TestControlledClick(MouseLeaseCase):
    def click(self, driver=None, *, ticket=None, after_sleep=0.0, before=None):
        if driver is None:
            driver = _FakeDriver()
        ticket = ticket or _Ticket()
        calls = {"before": 0}

        def before_dispatch():
            calls["before"] += 1
            if before is not None:
                before()

        record = click_with_mouse_suppression(
            self.task, ticket, 352, 716,
            guard=self.guard, before_dispatch=before_dispatch, after_sleep=after_sleep,
            foreground_check=lambda: self.foreground, clock=self.clock,
            hook_factory=lambda: driver, ready_timeout=0,
        )
        return record, driver, ticket, calls

    def test_normal_click_is_sent_once_then_sleeps_only_after_confirmed_unhook(self):
        lease_driver = _FakeDriver()
        sleep_seen = []
        self.task.sleep_hook = lambda seconds: sleep_seen.append((seconds, lease_driver.released.is_set()))
        ticket = _Ticket()
        record, driver, ticket, calls = self.click(lease_driver, ticket=ticket, after_sleep=0.35)
        self.assertEqual(calls["before"], 1)
        self.assertEqual(len(self.task.clicks), 1)
        args, kwargs = self.task.clicks[0]
        self.assertEqual(args, (352, 716))
        self.assertEqual(kwargs, {"down_time": CLICK_HOLD_SECONDS, "after_sleep": 0})
        self.assertEqual(record.protection, "released")
        self.assertEqual(record.dispatch, "returned")
        self.assertEqual(record.action, "unverified")
        self.assertEqual(ticket._outcome, "returned")
        self.assertEqual(sleep_seen, [(0.35, True)])

    def test_click_returning_false_or_none_is_still_only_returned_unverified(self):
        for value in (False, None, True):
            with self.subTest(value):
                self.setUp()
                self.task.return_value = value
                record, _, ticket, _ = self.click()
                self.assertEqual(record.dispatch, "returned")
                self.assertEqual(record.action, "unverified")
                self.assertEqual(ticket._outcome, "returned")
                for guard in self.guards:
                    guard.close()
                self.guards.clear()

    def test_click_exception_is_raised_once_marked_raised_and_never_sleeps(self):
        self.task.click_error = RuntimeError("input failed")
        with self.assertRaisesRegex(RuntimeError, "input failed"):
            self.click(after_sleep=0.35)
        # The helper finished logging/ticket synchronously before re-raising.
        self.assertEqual(self.task.sleeps, [])
        self.assertEqual(len(self.task.clicks), 1)
        self.assertEqual(self.guard._lease.protection, "released")
        self.assertEqual(self.guard._lease.last_record.dispatch, "raised")
        self.guard._lease.release()

    def test_preexisting_cancel_raises_before_safety_recheck_or_dispatch(self):
        self.guard.cancelled.set()
        with self.assertRaises(MouseSuppressionCancelled):
            self.click()
        self.assertEqual(self.task.clicks, [])

    def test_cancel_after_fresh_recheck_still_prevents_dispatch(self):
        def cancel_inside():
            self.guard.cancelled.set()
        with self.assertRaises(MouseSuppressionCancelled):
            self.click(before=cancel_inside)
        self.assertEqual(self.task.clicks, [])

    def test_unavailable_hook_falls_back_after_fresh_safety_check(self):
        driver = _FakeDriver(install_ready=False)
        record, _, ticket, calls = self.click(driver)
        self.assertEqual(calls["before"], 1)
        self.assertEqual(len(self.task.clicks), 1)
        self.assertEqual(record.protection, "unavailable")
        self.assertEqual(record.reason, "hook_not_ready")
        self.assertEqual(record.dispatch, "returned")
        self.assertEqual(ticket._outcome, "returned")

    def test_config_off_at_negotiation_falls_back_without_hook_swallow(self):
        def turn_off():
            self.task.suppression = False
        self.task.read_options = []
        # First read in mouse_suppression_enabled before hook readiness.
        driver = _FakeDriver()
        self.task.suppression = True
        original_click = self.task.click

        def click_then_flip(*args, **kwargs):
            original_click(*args, **kwargs)
            self.task.suppression = False
        self.task.click_hook = lambda: setattr(self.task, "suppression", False)
        record, _, _, _ = self.click(driver)
        self.assertEqual(record.protection, "released")
        self.assertEqual(len(self.task.clicks), 1)
        self.assertIsNotNone(original_click)

    def test_shield_expiring_during_click_still_returns_unverified_and_does_not_retry(self):
        driver = _FakeDriver()
        ticket = _Ticket()

        def expire_mid_click():
            self.clock.now += MAX_GUARD_SECONDS
            self.assertFalse(driver.poll())
        self.task.click_hook = expire_mid_click
        record, _, ticket, _ = self.click(driver, ticket=ticket, after_sleep=0.35)
        self.assertEqual(len(self.task.clicks), 1)
        self.assertEqual(record.protection, "expired")
        self.assertEqual(record.reason, "deadline")
        self.assertEqual(record.dispatch, "returned")
        self.assertEqual(record.action, "unverified")
        self.assertEqual(self.task.sleeps, [0.35])


class _Capture:
    def get_abs_cords(self, x, y):
        return x + 1000, y + 200


class _Pynput(PynputInteraction):
    def __init__(self, capture):
        self.capture = capture
        self.clicks = []

    def clickable(self):
        return True

    def click(self, x=-1, y=-1, move_back=False, name=None, down_time=0.01,
              move=False, key="left"):
        self.clicks.append((x, y, down_time, key))


class _Window:
    def __init__(self, hwnd=100, foreground=True):
        self.hwnd = hwnd
        self.foreground = foreground

    def is_foreground(self):
        return self.foreground

    def bring_to_front(self):
        self.foreground = True
        return True


class _ForegroundTask:
    def __init__(self, interaction, window):
        self.executor = SimpleNamespace(interaction=interaction)
        self.hwnd = window
        self.stopped = False
        self.moves = []
        self.clicks = []
        self.sleeps = []

    def exit_is_set(self):
        return self.stopped

    def move(self, x, y):
        self.moves.append((x, y))
        self.executor.interaction.move(x, y)

    def click(self, x, y=-1, **kwargs):
        self.clicks.append((x, y, kwargs))
        self.executor.interaction.click(x, y, **{k: kwargs[k] for k in ("move_back", "name", "move", "down_time", "key") if k in kwargs})
        return True

    def sleep(self, seconds):
        self.sleeps.append(seconds)


class TestForegroundSuppressionWiring(unittest.TestCase):
    """Exercise the real helper with only OS/window probes and the hook mocked."""

    def setup_task(self):
        interaction = _Pynput(_Capture())
        window = _Window()
        task = _ForegroundTask(interaction, window)
        return task, interaction, window

    def patched(self, *, enabled, guard=None, ticket=None, issue_error=None, helper=None):
        stack = ExitStack()
        patches = [
            patch.object(foreground_click.window_probe, "is_window_shown", return_value=True),
            patch.object(foreground_click.window_probe, "window_root", return_value=77),
            patch.object(foreground_click.window_probe, "point_hits_window", return_value=True),
            patch.object(foreground_click, "held_user_controls", return_value=()),
            patch.object(foreground_click.time, "sleep", return_value=None),
            patch.object(foreground_click, "mouse_suppression_enabled", return_value=enabled),
        ]
        if guard is not None:
            patches.append(patch.object(foreground_click, "ReleaseCancellation", return_value=guard))
        if issue_error is not None:
            patches.append(patch.object(foreground_click, "issue_foreground_ticket", side_effect=issue_error))
        elif ticket is not None:
            patches.append(patch.object(foreground_click, "issue_foreground_ticket", return_value=ticket))
        if helper is not None:
            patches.append(patch.object(foreground_click, "click_with_mouse_suppression", side_effect=helper))
        for item in patches:
            stack.enter_context(item)
        return stack

    def test_default_off_keeps_legacy_click_and_never_registers_a_guard_or_ticket(self):
        task, interaction, _ = self.setup_task()
        with self.patched(enabled=False) as stack:
            enabled = patch.object(foreground_click, "mouse_suppression_enabled", return_value=False)
            replacement = stack.enter_context(enabled)
            original = stack.enter_context(patch.object(
                foreground_click, "ReleaseCancellation", side_effect=AssertionError("must not register")))
            issue = stack.enter_context(patch.object(
                foreground_click, "issue_foreground_ticket", side_effect=AssertionError("must not issue")))
            foreground_click.click_training_point(task, (352, 716), (1080, 1920))
        self.assertEqual(len(interaction.clicks), 1)
        self.assertEqual(interaction.clicks[0][2], CLICK_HOLD_SECONDS)
        self.assertEqual(task.clicks[0][2]["after_sleep"], CLICK_AFTER_SLEEP)
        self.assertEqual(replacement.call_count, 1)
        self.assertEqual(original.call_count, 0)
        self.assertEqual(issue.call_count, 0)

    def test_enabled_path_registers_before_issue_claims_then_uses_controller(self):
        task, interaction, window = self.setup_task()
        log = []
        guard = SimpleNamespace(cancelled=threading.Event(), close=lambda: log.append("guard_closed"))
        ticket = _Ticket(log=log)
        seen = {}

        def make_guard(task_arg):
            seen["guard_task"] = task_arg
            log.append("guard_new")
            return guard

        def issue(task_arg, *, hwnd, point=None, window=None):
            seen["issue"] = (task_arg, hwnd, point)
            log.append("issue")
            return ticket

        def helper(task_arg, ticket_arg, x, y, **kwargs):
            log.append("helper")
            kwargs["before_dispatch"]()
            seen["helper"] = (task_arg, ticket_arg, x, y, kwargs)
            ticket_arg.finish("returned")
            return SimpleNamespace(dispatch="returned")

        with self.patched(enabled=True, ticket=ticket, helper=helper) as stack:
            stack.enter_context(patch.object(foreground_click, "ReleaseCancellation", side_effect=make_guard))
            stack.enter_context(patch.object(foreground_click, "issue_foreground_ticket", side_effect=issue))
            foreground_click.click_training_point(task, (352, 716), (1080, 1920))
        self.assertEqual(log[:4], ["guard_new", "issue", "claim", "helper"])
        self.assertEqual(ticket._outcome, "returned")
        self.assertIs(ticket, seen["helper"][1])
        self.assertEqual(seen["helper"][2:4], (352, 716))
        kwargs = seen["helper"][4]
        self.assertEqual(kwargs["after_sleep"], CLICK_AFTER_SLEEP)
        self.assertIs(kwargs["guard"], guard)
        self.assertTrue(kwargs["foreground_check"]())
        window.foreground = False
        self.assertFalse(kwargs["foreground_check"]())
        self.assertEqual(seen["issue"], (task, window, (1352, 916)))
        self.assertIs(seen["guard_task"], task)
        self.assertEqual(interaction.clicks, [])

    def test_issue_denial_after_guard_registration_is_refused_without_claim(self):
        task, interaction, _ = self.setup_task()
        log = []
        guard = SimpleNamespace(cancelled=threading.Event(), close=lambda: log.append("guard_closed"))
        error = GestureTicketDenied("ownership_changed", "changed")
        with self.patched(enabled=True, guard=guard, issue_error=error):
            with self.assertRaisesRegex(foreground_click.ForegroundClickError, "ownership_changed"):
                foreground_click.click_training_point(task, (352, 716), (1080, 1920))
        self.assertEqual(interaction.clicks, [])
        self.assertEqual(log, ["guard_closed"])

    def test_claim_denial_marks_ticket_not_attempted_and_closes_guard(self):
        task, interaction, _ = self.setup_task()
        log = []
        guard = SimpleNamespace(cancelled=threading.Event(), close=lambda: log.append("guard_closed"))
        ticket = _Ticket(log=log, claim=False)
        with self.patched(
                enabled=True, guard=guard, ticket=ticket,
                helper=AssertionError("must not dispatch")):
            with self.assertRaisesRegex(foreground_click.ForegroundClickError, "ticket_not_claimed"):
                foreground_click.click_training_point(task, (352, 716), (1080, 1920))
        self.assertEqual(ticket._outcome, "not_attempted")
        self.assertEqual(log, ["claim", ("finish", "not_attempted"), "guard_closed"])
        self.assertEqual(interaction.clicks, [])

    def test_controller_exception_is_wrapped_and_outer_finally_records_not_attempted(self):
        task, interaction, _ = self.setup_task()
        log = []
        guard = SimpleNamespace(cancelled=threading.Event(), close=lambda: log.append("guard_closed"))
        ticket = _Ticket(log=log)

        def helper(*args, **kwargs):
            raise RuntimeError("controller boom")

        with self.patched(enabled=True, guard=guard, ticket=ticket, helper=helper):
            with self.assertRaisesRegex(foreground_click.ForegroundClickError, "RuntimeError"):
                foreground_click.click_training_point(task, (352, 716), (1080, 1920))
        self.assertEqual(ticket._outcome, "not_attempted")
        self.assertEqual(log[-2:], [("finish", "not_attempted"), "guard_closed"])
        self.assertEqual(interaction.clicks, [])


if __name__ == "__main__":
    unittest.main()
