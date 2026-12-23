"""Deterministic tests for one-shot foreground gesture tickets (P0-1 D1-D6)."""
from __future__ import annotations

import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ok.device.interaction_methods.pynput import PynputInteraction as FrameworkPynputInteraction

from src.compat.ok_script import gesture_gate
from src.compat.ok_script.cursor_sync import InputOwnership
from src.compat.ok_script.forced_release import notify_release_hooks
from src.compat.ok_script.gesture_gate import (
    ForegroundTicket,
    GestureTicketDenied,
    invalidate_foreground_tickets,
    issue_foreground_ticket,
    open_foreground_tickets,
)
from src.compat.ok_script import register_release_hook
from src.compat.ok_script.forced_release import force_release_input
from src.held_inputs import held_controls, mark_held, release_held_inputs
from src.run_coordinator import RunCoordinator, stop_executor

_WINDOW = 0x1234
_POINT = (100.0, 200.0)


class _Probe:
    """Stand-in for ``window_probe`` with switchable facts."""

    def __init__(self):
        self.root = 0x2222
        self.shown = True
        self.hit = True
        self.root_fails = False
        self.shown_calls = []
        self.hit_calls = []

    def window_root(self, hwnd):
        if self.root_fails:
            raise OSError("window disappeared")
        return self.root

    def is_window_shown(self, hwnd):
        self.shown_calls.append(hwnd)
        return self.shown

    def point_hits_window(self, root, x, y):
        self.hit_calls.append((root, x, y))
        return self.hit


class FakeWindow:
    def __init__(self, hwnd=_WINDOW):
        self.hwnd = hwnd
        self.foreground = True

    def is_foreground(self):
        return self.foreground


class FakeInteraction:
    """CursorSync-like interaction exposing an input ownership snapshot."""

    def __init__(self):
        self.snapshot = InputOwnership(
            mouse=frozenset(),
            keys=frozenset(),
            borrowed_cursor=False,
            epoch=1,
        )
        self.last_click_succeeded = None

    def input_ownership(self):
        return self.snapshot


class FakeRawInteraction(FrameworkPynputInteraction):
    """Pynput double recording releases in order for the D4 hook test."""

    def __init__(self):
        self.order = []
        self.key_releases = []

    def _key_controller(self, name):
        return self, str(name).strip().lower()

    def release(self, parsed):
        self.order.append(("release", parsed))
        self.key_releases.append(parsed)


class FakeExecutor:
    def __init__(self):
        self.interaction = FakeInteraction()
        self.exit_event = threading.Event()
        self.paused = False
        self.exclusive_owner = None
        self.onetime_tasks = []
        self.current_task = None

    def pause(self):
        self.paused = True

    def start(self):
        self.paused = False


class FakeTask:
    def __init__(self, executor=None):
        self.executor = executor if executor is not None else FakeExecutor()
        self.enabled = True
        self.paused = False
        self.hwnd = FakeWindow()

    def exit_is_set(self):
        return self.executor.exit_event.is_set()


class GateTestCase(unittest.TestCase):
    def setUp(self):
        self.probe = _Probe()
        self.user_controls = ()
        patcher = patch.object(gesture_gate, "window_probe", self.probe)
        patcher.start()
        self.addCleanup(patcher.stop)
        user_patcher = patch.object(gesture_gate, "held_user_controls", lambda: self.user_controls)
        user_patcher.start()
        self.addCleanup(user_patcher.stop)

    def tearDown(self):
        # Never leave tickets from this test valid for the next one.
        invalidate_foreground_tickets("test_teardown")

    def issue(self, task=None, *, point=_POINT, **kwargs):
        task = FakeTask() if task is None else task
        ticket = issue_foreground_ticket(task, hwnd=task.hwnd if "hwnd" not in kwargs else kwargs.pop("hwnd"),
                                         point=point, **kwargs)
        self.addCleanup(ticket.finish, "not_attempted")
        return ticket

    def assert_denied(self, code, task, **kwargs):
        kwargs.setdefault("point", _POINT)
        if task is not None and "hwnd" not in kwargs:
            kwargs["hwnd"] = task.hwnd
        with self.assertRaises(GestureTicketDenied) as raised:
            issue_foreground_ticket(task, **kwargs)
        self.assertEqual(raised.exception.code, code, f"detail={raised.exception.detail!r}")
        return raised.exception


class TestForegroundTicketIssue(GateTestCase):
    def test_issues_ticket_with_ownership_snapshot_and_unique_tokens(self):
        task = FakeTask()
        executor = task.executor
        executor.interaction.snapshot = InputOwnership(
            mouse=frozenset({"left"}),
            keys=frozenset({"w"}),
            borrowed_cursor=True,
            epoch=7,
        )
        mark_held(executor, "mouse", "left")
        first = self.issue(task)
        second = self.issue(task)
        self.assertIsInstance(first, ForegroundTicket)
        self.assertNotEqual(first.token, second.token)
        self.assertEqual(first.state, "open")
        self.assertEqual(first.hwnd, _WINDOW)
        self.assertEqual(first.point, _POINT)
        self.assertEqual(first.epoch, 7)
        self.assertEqual(first.held_mouse, frozenset({"left"}))
        self.assertEqual(first.held_keys, frozenset({"w"}))
        self.assertTrue(first.borrowed_cursor)
        self.assertTrue(first.ownership_known)
        self.assertEqual(first.ledger, held_controls(executor))
        self.assertEqual(first.validity(), (True, ""))
        self.assertTrue(first.is_valid())

    def test_probe_checks_shown_window_root_and_point(self):
        task = FakeTask()
        self.issue(task, point=(11.0, 22.0))
        self.assertEqual(self.probe.shown_calls, [_WINDOW])
        self.assertEqual(self.probe.hit_calls, [(0x2222, 11.0, 22.0)])

    def test_plain_handle_resolves_to_task_window(self):
        task = FakeTask()
        ticket = self.issue(task, hwnd=_WINDOW)
        self.assertEqual(ticket.hwnd, _WINDOW)
        self.assertTrue(ticket.is_valid())

    def test_explicit_window_overrides_handle(self):
        task = FakeTask()
        other = FakeWindow(0x4444)
        ticket = issue_foreground_ticket(task, hwnd=_WINDOW, point=_POINT, window=other)
        self.addCleanup(ticket.finish, "not_attempted")
        self.assertEqual(ticket.hwnd, 0x4444)
        self.assertEqual(self.probe.shown_calls, [0x4444])

    def test_no_point_skips_coverage_check(self):
        task = FakeTask()
        ticket = issue_foreground_ticket(task, hwnd=task.hwnd, point=None)
        self.addCleanup(ticket.finish, "not_attempted")
        self.assertIsNone(ticket.point)
        self.assertEqual(self.probe.hit_calls, [])
        self.assertTrue(ticket.is_valid())

    def test_invalid_points_are_denied_before_any_probe_use(self):
        for point in (5, (1.0, 2.0, 3.0), ("a", "b"), (float("nan"), 1.0), object()):
            task = FakeTask()
            with self.subTest(point=repr(point)):
                self.assert_denied("invalid_point", task, point=point)

    def test_non_ownership_backend_is_recorded_as_unknown(self):
        task = FakeTask()
        task.executor.interaction = SimpleNamespace()
        ticket = self.issue(task)
        self.assertFalse(ticket.ownership_known)
        self.assertIsNone(ticket.ownership)
        self.assertTrue(ticket.is_valid())

    def test_ownership_view_error_is_recorded_as_unknown(self):
        task = FakeTask()

        def broken():
            raise RuntimeError("backend exploded")

        task.executor.interaction.input_ownership = broken
        with patch.object(gesture_gate.logger, "warning") as warning:
            ticket = self.issue(task)
        self.assertFalse(ticket.ownership_known)
        self.assertTrue(warning.called)


class TestForegroundTicketDenials(GateTestCase):
    def test_no_task_is_denied(self):
        self.assert_denied("no_task", None, hwnd=FakeWindow())

    def test_task_without_executor_is_denied(self):
        task = FakeTask()
        task.executor = None
        self.assert_denied("no_executor", task, hwnd=FakeWindow())

    def test_stopped_executor_is_denied(self):
        task = FakeTask()
        task.executor.exit_event.set()
        self.assert_denied("stopped", task)

    def test_task_exit_flag_is_denied(self):
        task = FakeTask()
        task.exit_is_set = lambda: True
        self.assert_denied("stopped", task)

    def test_task_exit_probe_error_fails_closed(self):
        task = FakeTask()

        def broken():
            raise RuntimeError("cannot read exit state")

        task.exit_is_set = broken
        self.assert_denied("stopped", task)

    def test_disabled_task_is_denied(self):
        task = FakeTask()
        task.enabled = False
        self.assert_denied("task_disabled", task)

    def test_paused_task_is_denied(self):
        task = FakeTask()
        task.paused = True
        self.assert_denied("task_paused", task)

    def test_paused_executor_is_denied(self):
        task = FakeTask()
        task.executor.paused = True
        self.assert_denied("paused", task)

    def test_hidden_window_is_denied(self):
        self.probe.shown = False
        task = FakeTask()
        self.assert_denied("window_hidden", task)

    def test_missing_window_is_denied(self):
        task = FakeTask()
        task.hwnd = None
        self.assert_denied("no_window", task)

    def test_foreign_handle_without_window_object_is_denied(self):
        task = FakeTask()
        self.assert_denied("no_window", task, hwnd=0x9999)

    def test_window_root_failure_fails_closed(self):
        self.probe.root_fails = True
        task = FakeTask()
        self.assert_denied("no_window", task)

    def test_background_window_is_denied(self):
        task = FakeTask()
        task.hwnd.foreground = False
        self.assert_denied("not_foreground", task)

    def test_covered_point_is_denied(self):
        self.probe.hit = False
        task = FakeTask()
        self.assert_denied("target_covered", task)

    def test_held_user_controls_are_denied(self):
        self.user_controls = ("mouse_left",)
        task = FakeTask()
        self.assert_denied("user_busy", task)

    def test_unknown_user_controls_are_denied(self):
        self.user_controls = None
        task = FakeTask()
        self.assert_denied("user_controls_unknown", task)

    def test_user_controls_probe_error_fails_closed(self):
        def broken():
            raise OSError("GetAsyncKeyState unavailable")

        task = FakeTask()
        with patch.object(gesture_gate, "held_user_controls", broken):
            self.assert_denied("user_controls_unknown", task)


class TestForegroundTicketLifecycle(GateTestCase):
    def test_claim_is_single_use(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assertTrue(ticket.claim())
        self.assertEqual(ticket.state, "claimed")
        self.assertFalse(ticket.claim())
        self.assertFalse(ticket.is_valid())
        self.assertEqual(ticket.validity(), (False, "already_claimed"))

    def test_finish_records_first_outcome_only(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assertTrue(ticket.claim())
        self.assertEqual(ticket.finish("returned"), "returned")
        self.assertEqual(ticket.outcome, "returned")
        self.assertTrue(ticket.attempted)
        self.assertEqual(ticket.state, "finished")
        self.assertEqual(ticket.finish("raised"), "returned")
        self.assertEqual(ticket.outcome, "returned")
        self.assertEqual(ticket.finish("not_attempted"), "returned")
        self.assertEqual(ticket.validity(), (False, "finished"))
        self.assertFalse(ticket.claim())

    def test_invalid_outcome_is_rejected_without_changing_state(self):
        task = FakeTask()
        ticket = self.issue(task)
        for bad in ("success", "confirmed", "clicked", True, None, ""):
            with self.subTest(outcome=repr(bad)):
                with self.assertRaises(ValueError):
                    ticket.finish(bad)
                self.assertEqual(ticket.state, "open")
                self.assertIsNone(ticket.outcome)
        self.assertTrue(ticket.claim())

    def test_attempted_is_tri_state_and_unknown_is_not_success(self):
        task = FakeTask()
        fresh = self.issue(task)
        self.assertIsNone(fresh.attempted)
        fresh.finish("unknown")
        self.assertIsNone(fresh.attempted)

        raised = self.issue(task)
        raised.claim()
        raised.finish("raised")
        self.assertTrue(raised.attempted)
        self.assertEqual(raised.outcome, "raised")

        skipped = self.issue(task)
        skipped.finish("not_attempted")
        self.assertFalse(skipped.attempted)
        self.assertEqual(skipped.state, "finished")
        self.assertFalse(skipped.claim())

    def test_concurrent_claim_has_exactly_one_winner(self):
        task = FakeTask()
        ticket = self.issue(task)
        barrier = threading.Barrier(8)
        winners = []
        lock = threading.Lock()

        def contender():
            barrier.wait()
            won = ticket.claim()
            with lock:
                winners.append(won)

        threads = [threading.Thread(target=contender) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(winners.count(True), 1)
        self.assertEqual(winners.count(False), 7)
        self.assertEqual(ticket.state, "claimed")

    def test_claim_rechecks_live_state_after_issue(self):
        task = FakeTask()
        ticket = self.issue(task)
        task.hwnd.foreground = False
        self.assertEqual(ticket.validity(), (False, "not_foreground"))
        self.assertFalse(ticket.claim())
        self.assertEqual(ticket.state, "open")
        self.assertEqual(ticket.finish("not_attempted"), "not_attempted")
        self.assertFalse(ticket.attempted)

    def test_observation_is_json_friendly_and_reports_lifecycle(self):
        task = FakeTask()
        executor = task.executor
        executor.interaction.snapshot = InputOwnership(
            mouse=frozenset({"left"}), keys=frozenset({"w"}), borrowed_cursor=True, epoch=4
        )
        mark_held(executor, "mouse", "left")
        ticket = self.issue(task)
        observation = ticket.observation()
        self.assertEqual(
            set(observation),
            {
                "token", "state", "outcome", "attempted", "valid", "reason", "hwnd", "point",
                "ownership_known", "epoch", "held_mouse", "held_keys", "borrowed_cursor",
                "ledger", "issued_at",
            },
        )
        self.assertEqual(observation["state"], "open")
        self.assertTrue(observation["valid"])
        self.assertIsNone(observation["attempted"])
        self.assertEqual(observation["held_mouse"], ["left"])
        self.assertEqual(observation["held_keys"], ["w"])
        self.assertTrue(observation["borrowed_cursor"])
        json.dumps(observation)
        open_tokens = {item["token"] for item in open_foreground_tickets()}
        self.assertIn(ticket.token, open_tokens)
        ticket.claim()
        ticket.finish("returned")
        observation = ticket.observation()
        self.assertEqual(observation["state"], "finished")
        self.assertEqual(observation["outcome"], "returned")
        self.assertTrue(observation["attempted"])
        self.assertFalse(observation["valid"])
        self.assertEqual(observation["reason"], "finished")
        open_tokens = {item["token"] for item in open_foreground_tickets()}
        self.assertNotIn(ticket.token, open_tokens)

    def test_observation_never_writes_interaction_last_click_succeeded(self):
        task = FakeTask()
        interaction = task.executor.interaction
        interaction.last_click_succeeded = None
        ticket = self.issue(task)
        ticket.claim()
        ticket.finish("raised")
        ticket.observation()
        ticket.validity()
        self.assertIsNone(interaction.last_click_succeeded)
        self.assertFalse(hasattr(interaction, "click"))


class TestForegroundTicketLiveInvalidation(GateTestCase):
    def assert_reason_after(self, ticket, code, mutate=None):
        if mutate is not None:
            mutate()
        self.assertFalse(ticket.is_valid(), f"expected {code}, got {ticket.validity()}")
        self.assertEqual(ticket.validity()[1], code)
        self.assertFalse(ticket.claim())

    def test_focus_loss_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "not_foreground", lambda: setattr(task.hwnd, "foreground", False))

    def test_window_hidden_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "window_hidden", lambda: setattr(self.probe, "shown", False))

    def test_disabled_task_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "task_disabled", lambda: setattr(task, "enabled", False))

    def test_paused_task_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "task_paused", lambda: setattr(task, "paused", True))

    def test_paused_executor_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "paused", lambda: setattr(task.executor, "paused", True))

    def test_exit_event_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "stopped", lambda: task.executor.exit_event.set())

    def test_task_exit_flag_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "stopped", lambda: setattr(task, "exit_is_set", lambda: True))

    def test_user_takeover_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "user_busy", lambda: setattr(self, "user_controls", ("alt",)))

    def test_point_becoming_covered_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "target_covered", lambda: setattr(self.probe, "hit", False))

    def test_ownership_epoch_change_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(
            ticket, "ownership_changed",
            lambda: setattr(task.executor.interaction, "snapshot", InputOwnership(epoch=2)),
        )

    def test_ownership_becoming_unknown_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(
            ticket, "ownership_changed",
            lambda: setattr(task.executor.interaction, "input_ownership", None),
        )

    def test_mouse_ownership_change_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(
            ticket, "ownership_changed",
            lambda: setattr(
                task.executor.interaction, "snapshot",
                InputOwnership(mouse=frozenset({"right"}), epoch=1),
            ),
        )

    def test_held_ledger_change_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "held_inputs_changed", lambda: mark_held(task.executor, "key", "w"))

    def test_executor_replacement_invalidates(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assert_reason_after(ticket, "executor_changed", lambda: setattr(task, "executor", FakeExecutor()))


class TestForegroundTicketRevocationSources(GateTestCase):
    def test_generation_invalidation_reports_reason(self):
        task = FakeTask()
        ticket = self.issue(task)
        generation = invalidate_foreground_tickets("focus_lost")
        self.assertEqual(ticket.validity(), (False, "focus_lost"))
        self.assertFalse(ticket.claim())
        self.assertEqual(ticket.generation, generation - 1)

    def test_forced_release_invalidates_ticket_even_with_empty_ledger(self):
        task = FakeTask()
        ticket = self.issue(task)
        self.assertEqual(release_held_inputs(task.executor), 0)
        self.assertEqual(ticket.validity(), (False, "forced_cleanup"))
        self.assertFalse(ticket.claim())

    def test_forced_release_invalidates_ticket_with_held_control(self):
        task = FakeTask()
        task.executor.interaction = FakeRawInteraction()
        mark_held(task.executor, "mouse", "left")
        ticket = self.issue(task)
        self.assertEqual(release_held_inputs(task.executor), 1)
        self.assertEqual(task.executor.interaction.key_releases, ["left"])
        self.assertEqual(ticket.validity(), (False, "forced_cleanup"))

    def test_stop_executor_invalidates_tickets(self):
        task = FakeTask()
        ticket = self.issue(task)
        with patch("src.run_coordinator.stop_sequence_issues", return_value=[]):
            self.assertTrue(stop_executor(task.executor))
        self.assertTrue(task.executor.paused)
        self.assertEqual(ticket.validity(), (False, "stop"))
        self.assertFalse(ticket.claim())

    def test_tick_manual_pause_branch_invalidates_and_releases(self):
        task = FakeTask()
        task.executor.interaction = FakeRawInteraction()
        mark_held(task.executor, "mouse", "left")
        ticket = self.issue(task)
        coordinator = object.__new__(RunCoordinator)
        coordinator.executor = task.executor
        coordinator._available = True
        coordinator._was_timing_paused = False
        coordinator._lock = threading.RLock()
        coordinator.clock = SimpleNamespace(sync=lambda paused: None)
        coordinator._owned_pauses = set()
        coordinator._is_blocked = lambda: True
        task.executor.paused = True
        self.assertFalse(coordinator.tick())
        self.assertEqual(task.executor.interaction.key_releases, ["left"])
        self.assertEqual(ticket.validity(), (False, "forced_cleanup"))
        self.assertFalse(ticket.claim())
        self.assertTrue(coordinator._was_timing_paused)

    def test_stale_ticket_cannot_be_reused_after_new_ticket_issued(self):
        task = FakeTask()
        old = self.issue(task)
        invalidate_foreground_tickets("manual_pause")
        new = self.issue(task)
        self.assertEqual(old.validity(), (False, "manual_pause"))
        self.assertTrue(new.is_valid())
        self.assertTrue(new.claim())
        self.assertFalse(old.claim())


class TestReleaseHookOrdering(GateTestCase):
    def test_release_hook_runs_before_release_and_cancels_ticket(self):
        task = FakeTask()
        interaction = FakeRawInteraction()
        task.executor.interaction = interaction
        mark_held(task.executor, "mouse", "left")
        ticket = self.issue(task)

        def cancel():
            interaction.order.append(("hook", "cancel"))

        unregister = register_release_hook(task.executor, cancel)
        self.addCleanup(unregister)
        self.assertEqual(release_held_inputs(task.executor), 1)
        self.assertEqual(interaction.order, [("hook", "cancel"), ("release", "left")])
        self.assertEqual(ticket.validity(), (False, "forced_cleanup"))

    def test_hooks_run_once_per_release_batch_not_per_control(self):
        task = FakeTask()
        interaction = FakeRawInteraction()
        task.executor.interaction = interaction
        mark_held(task.executor, "mouse", "left")
        mark_held(task.executor, "key", "w")
        calls = []
        unregister = register_release_hook(task.executor, lambda: calls.append("hook"))
        self.addCleanup(unregister)
        self.assertEqual(release_held_inputs(task.executor), 2)
        self.assertEqual(calls, ["hook"])
        self.assertEqual([item[1] for item in interaction.order], ["left", "w"])

    def test_direct_force_release_notifies_hooks_before_dispatch(self):
        task = FakeTask()
        interaction = FakeRawInteraction()
        task.executor.interaction = interaction
        order = []
        unregister = register_release_hook(task.executor, lambda: order.append("hook"))
        self.addCleanup(unregister)
        self.assertTrue(force_release_input(interaction, "mouse", "left", owner=task.executor))
        self.assertEqual(order, ["hook"])
        self.assertEqual(interaction.order, [("release", "left")])

    def test_direct_force_release_can_skip_hook_notification(self):
        task = FakeTask()
        interaction = FakeRawInteraction()
        task.executor.interaction = interaction
        calls = []
        unregister = register_release_hook(task.executor, lambda: calls.append("hook"))
        self.addCleanup(unregister)
        self.assertTrue(force_release_input(interaction, "mouse", "left", owner=task.executor, notify=False))
        self.assertEqual(calls, [])
        self.assertEqual(interaction.order, [("release", "left")])

    def test_hook_without_owner_argument_is_noop(self):
        task = FakeTask()
        interaction = FakeRawInteraction()
        task.executor.interaction = interaction
        calls = []
        register_release_hook(task.executor, lambda: calls.append("hook"))
        self.assertTrue(force_release_input(interaction, "mouse", "left"))
        self.assertEqual(calls, [])

    def test_hook_timeout_is_bounded_and_release_still_happens(self):
        task = FakeTask()
        interaction = FakeRawInteraction()
        task.executor.interaction = interaction
        mark_held(task.executor, "mouse", "left")
        never = threading.Event()
        register_release_hook(task.executor, lambda: never)
        started = time.monotonic()
        released = release_held_inputs(task.executor)
        elapsed = time.monotonic() - started
        self.assertEqual(released, 1)
        self.assertEqual(interaction.key_releases, ["left"])
        self.assertLess(elapsed, 0.6)
        self.assertGreaterEqual(elapsed, 0.0)

    def test_polling_event_acknowledgement_stops_waiting_early(self):
        task = FakeTask()
        done = threading.Event()
        seen = []
        thread = threading.Thread(target=lambda: (time.sleep(0.02), done.set()))
        thread.start()
        self.addCleanup(thread.join)

        def hook():
            seen.append("hook")
            return done

        unregister = register_release_hook(task.executor, hook)
        self.addCleanup(unregister)
        started = time.monotonic()
        self.assertEqual(notify_release_hooks(task.executor), 1)
        elapsed = time.monotonic() - started
        self.assertEqual(seen, ["hook"])
        self.assertLess(elapsed, 0.5)

    def test_raising_hook_is_logged_and_release_continues(self):
        task = FakeTask()
        interaction = FakeRawInteraction()
        task.executor.interaction = interaction
        mark_held(task.executor, "mouse", "left")

        def broken():
            raise RuntimeError("hook broke")

        register_release_hook(task.executor, broken)
        with patch("src.compat.ok_script.forced_release.logger") as logger:
            self.assertEqual(release_held_inputs(task.executor), 1)
        self.assertTrue(logger.warning.called)
        self.assertEqual(interaction.key_releases, ["left"])

    def test_unregister_is_idempotent_and_stops_notification(self):
        task = FakeTask()
        calls = []
        unregister = register_release_hook(task, lambda: calls.append("hook"))
        self.assertEqual(notify_release_hooks(task.executor), 1)
        unregister()
        unregister()
        self.assertEqual(notify_release_hooks(task.executor), 0)
        self.assertEqual(calls, ["hook"])

    def test_release_hooks_are_scoped_per_executor(self):
        first = FakeTask()
        second = FakeTask()
        calls = []
        register_release_hook(first.executor, lambda: calls.append("first"))
        self.assertEqual(notify_release_hooks(second.executor), 0)
        self.assertEqual(calls, [])
        self.assertEqual(notify_release_hooks(first.executor), 1)
        self.assertEqual(calls, ["first"])

    def test_non_weak_referenceable_subject_is_not_hooked(self):
        self.assertEqual(notify_release_hooks(object()), 0)
        callback = lambda: None
        self.assertTrue(callable(register_release_hook(object(), callback)))


if __name__ == "__main__":
    unittest.main()
