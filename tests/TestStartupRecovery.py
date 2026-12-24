import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src import quick_launch as ql
from src import startup_recovery as recovery
from src.compat.ok_script.startup_ocr import (
    STARTUP_OCR_FRAME_TIMEOUT,
    _parse_onnx_ocr_result,
    scan_startup_ocr_words,
)
from src.hot_update import HotUpdateError, HotUpdateResult


class TestStartupOcr(unittest.TestCase):
    def test_parses_onnx_rows_to_bounding_boxes(self):
        raw = [[[[[10, 20], [110, 20], [110, 50], [10, 50]], ['更新已完成', 0.97]],
                 [[[200, 300], [260, 300], [260, 330], [200, 330]], ['重新启动游戏', 0.92]]]]
        words = _parse_onnx_ocr_result(raw)
        self.assertEqual([word.text for word in words], ['更新已完成', '重新启动游戏'])
        self.assertEqual((words[0].left, words[0].top, words[0].right, words[0].bottom), (10, 20, 110, 50))
        self.assertAlmostEqual(words[0].confidence, 0.97)

    def test_empty_result_is_no_words_not_an_error(self):
        self.assertEqual(_parse_onnx_ocr_result([]), [])
        self.assertEqual(_parse_onnx_ocr_result([[]]), [])

    def test_rejects_malformed_rows_instead_of_guessing_a_target(self):
        for raw in (
            [[[[[1, 2], [3, 4]], ['text', 0.9]]]],
            [[[[[1, 2], [3, 4], [5, float('nan')]], ['text', 0.9]]]],
            [[[[[1, 2], [3, 4], [5, 6]], ['', 0.9]]]],
            [[[[[1, 2], [3, 4], [5, 6]], ['text', float('inf')]]]],
            [[['only-a-title-without-a-score', 0.9]]],
            [[[[[1, 2], [3, 4], [5, 6]], ['text', 0.9]]], []],
        ):
            with self.subTest(raw=raw), self.assertRaises((ValueError, TypeError)):
                _parse_onnx_ocr_result(raw)

    def test_scan_uses_capture_method_and_onnx_engine(self):
        engine = Mock()
        engine.ocr.return_value = [[[[[0, 0], [10, 0], [10, 10], [0, 10]], ['test', 0.9]]]]
        executor = Mock()
        executor.method.get_frame.return_value = 'frame'
        executor.ocr_lib.return_value = engine
        words = scan_startup_ocr_words(executor, frame_timeout=0.4)
        executor.method.get_frame.assert_called_once_with(busy_wait=0.4)
        executor.next_frame.assert_not_called()
        executor.ocr_lib.assert_called_once_with('default')
        engine.ocr.assert_called_once_with('frame')
        self.assertEqual(words[0].text, 'test')

    def test_scan_never_calls_next_frame_while_executor_is_paused_before_start(self):
        # start_device() hands us an executor whose start() has not run yet:
        # ok-script 3.0.31 TaskExecutor.next_frame() would sleep forever there.
        class PausedBeforeStartExecutor:
            paused = True

            def __init__(self):
                self.method = Mock()
                self.method.get_frame.return_value = 'frame'
                self.ocr_lib = Mock(return_value=Mock(ocr=Mock(return_value=[])))

            def next_frame(self, time_out=None):
                raise AssertionError('next_frame blocks forever while paused before start()')

        executor = PausedBeforeStartExecutor()
        self.assertEqual(scan_startup_ocr_words(executor), [])
        executor.method.get_frame.assert_called_once_with(busy_wait=STARTUP_OCR_FRAME_TIMEOUT)
        executor.ocr_lib.assert_called_once_with('default')

    def test_scan_reports_unavailable_for_missing_frame_engine_or_bad_result(self):
        for executor in (
            None,
            SimpleNamespace(method=None),
            SimpleNamespace(method=SimpleNamespace(get_frame=None)),
            Mock(**{'method.get_frame.return_value': None}),
        ):
            self.assertIsNone(scan_startup_ocr_words(executor))
        no_ocr = Mock()
        no_ocr.method.get_frame.return_value = object()
        no_ocr.ocr_lib.return_value = None
        self.assertIsNone(scan_startup_ocr_words(no_ocr))
        broken = Mock()
        broken.method.get_frame.side_effect = RuntimeError('capture failed')
        self.assertIsNone(scan_startup_ocr_words(broken))
        bad = Mock()
        bad.method.get_frame.return_value = object()
        bad.ocr_lib.return_value.ocr.side_effect = RuntimeError('model failed')
        self.assertIsNone(scan_startup_ocr_words(bad))


class TestStartupRecoveryOps(unittest.TestCase):
    def _ops(self, **kwargs):
        return ql._startup_recovery_ops(object(), {'device': 'windows'}, **kwargs)

    @patch.object(recovery, 'click_screen_point')
    @patch.object(ql, 'find_game_window', return_value=321)
    @patch.object(ql, '_game_process_ids', return_value={100})
    def test_click_converts_verified_client_point_to_screen(self, pids, find_window, click):
        ops = self._ops()
        ops._prompt_pid, ops._prompt_window = 100, 321
        with patch('win32gui.GetClientRect', return_value=(0, 0, 1920, 1080)), \
                patch('win32gui.ClientToScreen', return_value=(110, 220)) as convert:
            ops.click(10, 20)
        convert.assert_called_once_with(321, (10, 20))
        click.assert_called_once_with(321, 110, 220, expected_pid=100)

    @patch.object(recovery, 'click_screen_point')
    @patch.object(ql, 'find_game_window', return_value=321)
    @patch.object(ql, '_game_process_ids', return_value={100})
    def test_click_refuses_target_that_changed_after_activation(self, pids, find_window, click):
        ops = self._ops()
        ops._prompt_pid, ops._prompt_window = 99, 321
        with self.assertRaises(recovery.ScreenClickError):
            ops.click(10, 20)
        click.assert_not_called()

    @patch.object(recovery, 'click_screen_point')
    @patch.object(ql, 'find_game_window', return_value=321)
    @patch.object(ql, '_game_process_ids', return_value={100})
    def test_click_refuses_point_outside_the_client_area(self, pids, find_window, click):
        ops = self._ops()
        ops._prompt_pid, ops._prompt_window = 100, 321
        with patch('win32gui.GetClientRect', return_value=(0, 0, 100, 100)):
            for point in ((100, 50), (-1, 50), (50, 100), (float('nan'), 1)):
                with self.subTest(point=point), self.assertRaises(recovery.ScreenClickError):
                    ops.click(*point)
        click.assert_not_called()

    @patch.object(recovery, 'click_screen_point')
    @patch.object(ql, 'find_game_window', return_value=321)
    @patch.object(ql, '_game_process_ids', return_value={100, 101})
    def test_click_refuses_when_more_than_one_game_process_exists(self, pids, find_window, click):
        ops = self._ops()
        ops._prompt_pid, ops._prompt_window = 100, 321
        with self.assertRaises(RuntimeError), patch('win32gui.GetClientRect', return_value=(0, 0, 100, 100)):
            ops.click(10, 10)
        click.assert_not_called()

    @patch.object(ql, 'find_game_window', side_effect=RuntimeError('not unique'))
    @patch.object(ql, '_game_process_ids', return_value={100, 101})
    def test_window_for_one_pid_at_a_time_is_not_ambiguous(self, pids, find_window):
        ops = self._ops()
        find_window.side_effect = None
        find_window.return_value = 55
        # Two candidate windows are rejected; the ordinary two-PID scan asks
        # find_game_window separately for each PID.
        self.assertEqual(ops.window_for({100}), 55)
        find_window.assert_called_once_with(100)

    @patch.object(recovery, 'probe_game_lease', return_value='unknown')
    def test_unknown_process_liveness_is_not_treated_as_exited(self, probe):
        with self.assertRaises(RuntimeError):
            self._ops().pid_alive(10, 123.0)

    @patch('src.game_process_lease.remember_game_lease')
    @patch.object(ql, 'communicate')
    @patch.object(ql, 'is_game_running', return_value=False)
    def test_install_recovers_and_only_then_leases_the_new_pid(
            self, running, communicate, remember):
        controller = SimpleNamespace(
            start_device=Mock(return_value='original'),
            _wait_until_started_window_stable=Mock(return_value=True),
            _wait_until_device_ready=Mock(return_value=True),
            resize_to_requested_size=Mock(),
        )
        device = {'device': 'windows', 'connected': False}
        receipt = ql.GameLaunchReceipt(321, True, frozenset(), (100,))

        def launch(controller, dev):
            sink = ql._launch_receipt_sink.get()
            self.assertIsNotNone(sink)
            sink.append(receipt)

        result = HotUpdateResult(detected=True, recovered=True, new_pid=200, clicks=1)
        with patch.object(ql, '_launch_for_device', side_effect=launch), \
                patch('src.startup_recovery.run_startup_hot_update', return_value=result) as hot, \
                patch('ok.og.device_manager', SimpleNamespace(
                    get_preferred_device=lambda: device, uses_child_session=lambda: False)):
            ql.install_game_launch(controller)
            self.assertTrue(controller.start_device())
        self.assertEqual(controller._wait_until_started_window_stable.call_count, 2)
        # The initial window-stability gate precedes recovery; readiness is
        # checked once, against the replacement process after its own gate.
        self.assertEqual(controller._wait_until_device_ready.call_count, 1)
        remember.assert_called_once_with(200)
        communicate.starting_emulator.emit.assert_called_with(True, None, 0)

    def test_install_refuses_concurrent_start_before_any_launch(self):
        controller = SimpleNamespace(start_device=Mock(return_value='original'))
        self.assertTrue(ql._start_mutex.acquire(blocking=False))
        try:
            with patch.object(ql, 'communicate') as comm:
                ql.install_game_launch(controller)
                self.assertFalse(controller.start_device())
            comm.starting_emulator.emit.assert_called_once()
        finally:
            ql._start_mutex.release()

    @patch('src.game_process_lease.remember_game_lease')
    @patch.object(ql, 'communicate')
    @patch.object(ql, 'is_game_running', return_value=False)
    def test_install_does_not_lease_or_report_success_when_recovery_fails(
            self, running, communicate, remember):
        controller = SimpleNamespace(
            start_device=Mock(return_value='original'),
            _wait_until_started_window_stable=Mock(return_value=True),
            _wait_until_device_ready=Mock(return_value=True),
            resize_to_requested_size=Mock(),
        )
        device = {'device': 'windows', 'connected': False}
        receipt = ql.GameLaunchReceipt(321, True, frozenset(), (100,))

        def launch(controller, dev):
            ql._launch_receipt_sink.get().append(receipt)

        with patch.object(ql, '_launch_for_device', side_effect=launch), \
                patch('src.startup_recovery.run_startup_hot_update',
                      side_effect=HotUpdateError('旧进程仍存活，禁止补拉起')), \
                patch('ok.og.device_manager', SimpleNamespace(
                    get_preferred_device=lambda: device, uses_child_session=lambda: False)):
            ql.install_game_launch(controller)
            self.assertFalse(controller.start_device())
        remember.assert_not_called()
        controller.resize_to_requested_size.assert_not_called()
        self.assertTrue(communicate.starting_emulator.emit.call_args.args[0])
        self.assertIn('热更新恢复失败', communicate.starting_emulator.emit.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
