"""Offline tests for the black-frame capture fallback."""

from __future__ import annotations

import unittest

import numpy as np

from src import capture_fallback
from src.capture_fallback import CaptureFallback, blank_frame, install_capture_fallback


def black_frame(width: int = 32, height: int = 18) -> np.ndarray:
    return np.zeros((height, width, 3), dtype=np.uint8)


def grey_frame(value: int = 120, width: int = 32, height: int = 18) -> np.ndarray:
    return np.full((height, width, 3), value, dtype=np.uint8)


class TestBlankFrame(unittest.TestCase):
    def test_pure_black_is_blank(self):
        self.assertTrue(blank_frame(black_frame()))

    def test_near_black_noise_is_blank(self):
        frame = np.random.RandomState(0).randint(0, 12, (18, 32, 3)).astype(np.uint8)
        self.assertTrue(blank_frame(frame))

    def test_alpha_channel_does_not_hide_a_black_bgr_image(self):
        frame = np.zeros((18, 32, 4), dtype=np.uint8)
        frame[:, :, 3] = 255
        self.assertTrue(blank_frame(frame))

    def test_normal_frame_is_not_blank(self):
        self.assertFalse(blank_frame(grey_frame()))
        self.assertFalse(blank_frame(grey_frame(30)))

    def test_missing_and_odd_input_is_not_blank(self):
        self.assertFalse(blank_frame(None))
        self.assertFalse(blank_frame(np.zeros((0, 0, 3), dtype=np.uint8)))
        self.assertFalse(blank_frame("not a frame"))
        # A single-channel all-zero image still looks like a failed capture.
        self.assertTrue(blank_frame(np.zeros((18, 32), dtype=np.uint8)))
        self.assertFalse(blank_frame(np.full((18, 32), 200, dtype=np.uint8)))


class FakeSwitcher:
    def __init__(self, accepted=True, error=None):
        self.calls: list[str] = []
        self.accepted = accepted
        self.error = error

    def __call__(self, name: str) -> bool:
        self.calls.append(name)
        if self.error is not None:
            raise self.error
        return self.accepted


def make_watcher(switch, candidates=None, **kwargs) -> CaptureFallback:
    if candidates is None:
        candidates = ["WGC", "BitBlt_RenderFull", "BitBlt"]
    return CaptureFallback(switch, candidates=lambda: list(candidates), **kwargs)


class TestCaptureFallbackSwitching(unittest.TestCase):
    def test_a_run_of_black_frames_switches_to_the_next_backend(self):
        switch = FakeSwitcher()
        watcher = make_watcher(switch)

        self.assertIsNone(watcher.observe("WGC", black_frame()))
        self.assertIsNone(watcher.observe("WGC", black_frame()))
        self.assertEqual(switch.calls, [])
        self.assertEqual(watcher.observe("WGC", black_frame()), "BitBlt_RenderFull")
        self.assertEqual(switch.calls, ["BitBlt_RenderFull"])
        self.assertEqual(watcher.switches, 1)
        self.assertEqual(watcher.observe("BitBlt_RenderFull", black_frame()), None)

    def test_a_good_frame_resets_the_run(self):
        switch = FakeSwitcher()
        watcher = make_watcher(switch)

        watcher.observe("WGC", black_frame())
        watcher.observe("WGC", black_frame())
        watcher.observe("WGC", grey_frame())
        watcher.observe("WGC", black_frame())
        watcher.observe("WGC", black_frame())
        self.assertEqual(switch.calls, [])
        self.assertEqual(watcher.observe("WGC", black_frame()), "BitBlt_RenderFull")

    def test_each_switch_moves_one_step_further_along_the_config(self):
        switch = FakeSwitcher()
        watcher = make_watcher(switch)

        for _ in range(3):
            watcher.observe("WGC", black_frame())
        for _ in range(3):
            watcher.observe("BitBlt_RenderFull", black_frame())
        self.assertEqual(switch.calls, ["BitBlt_RenderFull", "BitBlt"])
        for _ in range(3):
            self.assertIsNone(watcher.observe("BitBlt", black_frame()))
        self.assertTrue(watcher.exhausted)
        self.assertEqual(switch.calls, ["BitBlt_RenderFull", "BitBlt"])
        self.assertEqual(watcher.switches, 2)

    def test_tried_backends_are_not_reused(self):
        switch = FakeSwitcher()
        watcher = make_watcher(switch, candidates=["WGC", "BitBlt"])

        for _ in range(3):
            watcher.observe("WGC", black_frame())
        self.assertEqual(switch.calls, ["BitBlt"])
        for _ in range(3):
            watcher.observe("BitBlt", black_frame())
        self.assertEqual(switch.calls, ["BitBlt"])
        self.assertTrue(watcher.exhausted)

    def test_max_switches_caps_the_work(self):
        switch = FakeSwitcher()
        watcher = make_watcher(switch, max_switches=1)

        for _ in range(3):
            watcher.observe("WGC", black_frame())
        for _ in range(3):
            watcher.observe("BitBlt_RenderFull", black_frame())
        self.assertEqual(switch.calls, ["BitBlt_RenderFull"])
        self.assertTrue(watcher.exhausted)

    def test_a_single_configured_backend_exhausts_without_switching(self):
        switch = FakeSwitcher()
        watcher = make_watcher(switch, candidates=["WGC"])

        for _ in range(3):
            watcher.observe("WGC", black_frame())
        self.assertEqual(switch.calls, [])
        self.assertTrue(watcher.exhausted)

    def test_refused_and_failing_switches_do_not_raise(self):
        refused = make_watcher(FakeSwitcher(accepted=False))
        for _ in range(3):
            refused.observe("WGC", black_frame())
        self.assertTrue(refused.exhausted)

        broken = make_watcher(FakeSwitcher(error=RuntimeError("capture restart failed")))
        for _ in range(3):
            broken.observe("WGC", black_frame())
        self.assertTrue(broken.exhausted)
        self.assertEqual(broken.switches, 0)

    def test_disabled_watcher_never_switches(self):
        switch = FakeSwitcher()
        watcher = CaptureFallback(
            switch,
            candidates=lambda: ["WGC", "BitBlt"],
            enabled=lambda: False,
        )

        for _ in range(10):
            watcher.observe("WGC", black_frame())
        self.assertEqual(switch.calls, [])

    def test_odd_frames_never_raise(self):
        watcher = make_watcher(FakeSwitcher())

        for frame in (None, "text", 3, np.zeros((0, 0, 3), dtype=np.uint8)):
            self.assertIsNone(watcher.observe("WGC", frame))


class FakeManager:
    def __init__(self, methods=("WGC", "BitBlt_RenderFull", "BitBlt"), in_child_session=False):
        self.config = {"capture_method": list(methods)}
        self.in_child_session = in_child_session
        self.switched: list[str] = []

    def available_capture_methods(self):
        return list(self.config["capture_method"])

    def set_capture(self, name):
        self.switched.append(name)


class FakeBase:
    frame_value = None
    backend_name = "WGC"

    def __init__(self):
        self.frames = []

    def get_name(self):
        return self.backend_name

    def get_frame(self):
        return self.frame_value


def fresh_base(backend_name: str = "WGC"):
    """A capture base class the installer has not wrapped yet.

    ``install_capture_fallback`` patches the class it is given, so every test
    needs its own subclass: patching the shared ``FakeBase`` would leak one
    test's manager into the next one.
    """

    return type("FakeCaptureBase", (FakeBase,), {"backend_name": backend_name})


class TestInstallCaptureFallback(unittest.TestCase):
    def test_installer_is_idempotent_and_switches_after_black_frames(self):
        manager = FakeManager()
        base = fresh_base()
        self.assertTrue(install_capture_fallback(base, manager=manager))

        original = base.get_frame
        self.assertTrue(install_capture_fallback(base, manager=manager))
        self.assertIs(base.get_frame, original)

        capture = base()
        capture.frame_value = black_frame()
        for _ in range(3):
            self.assertIs(capture.get_frame(), capture.frame_value)
        self.assertEqual(manager.switched, ["BitBlt_RenderFull"])

        capture.frame_value = grey_frame()
        self.assertIs(capture.get_frame(), capture.frame_value)
        self.assertEqual(manager.switched, ["BitBlt_RenderFull"])

    def test_installer_accepts_a_manager_resolver(self):
        manager = FakeManager()
        calls: list[int] = []

        def resolver():
            calls.append(1)
            return manager

        base = fresh_base()
        self.assertTrue(install_capture_fallback(base, manager=resolver))
        capture = base()
        capture.frame_value = black_frame()
        for _ in range(3):
            capture.get_frame()
        self.assertEqual(manager.switched, ["BitBlt_RenderFull"])
        self.assertEqual(calls, [1])

    def test_child_session_does_not_switch(self):
        manager = FakeManager(in_child_session=True)
        base = fresh_base()
        self.assertTrue(install_capture_fallback(base, manager=manager))

        capture = base()
        capture.frame_value = black_frame()
        for _ in range(6):
            capture.get_frame()
        self.assertEqual(manager.switched, [])

    def test_installer_reports_missing_framework_surface(self):
        class NotACapture:
            pass

        self.assertFalse(install_capture_fallback(NotACapture, manager=FakeManager()))

    def test_registered_in_the_compatibility_facade(self):
        from src.compat.ok_script import INSTALLER_REGISTRY

        self.assertEqual(
            INSTALLER_REGISTRY["install_capture_fallback"], "src.capture_fallback"
        )
        self.assertTrue(callable(capture_fallback.install_capture_fallback))


if __name__ == "__main__":
    unittest.main()
