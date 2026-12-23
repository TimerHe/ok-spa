"""Offline tests for the black-frame capture fallback."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import numpy as np

from src import capture_fallback
from src.capture_fallback import CaptureFallback, blank_frame, install_capture_fallback


def black_frame(width: int = 32, height: int = 18) -> np.ndarray:
    return np.zeros((height, width, 3), dtype=np.uint8)


def grey_frame(value: int = 120, width: int = 32, height: int = 18) -> np.ndarray:
    return np.full((height, width, 3), value, dtype=np.uint8)


def display_name(capture_id: str) -> str:
    """``get_name()`` text a capture class reports for a config identifier."""

    return capture_fallback.CAPTURE_IDENTITIES[capture_id][0]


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
    kwargs.setdefault("blank_min_seconds", 0.0)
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
            blank_min_seconds=0.0,
        )

        for _ in range(10):
            watcher.observe("WGC", black_frame())
        self.assertEqual(switch.calls, [])

    def test_odd_frames_never_raise(self):
        watcher = make_watcher(FakeSwitcher())

        for frame in (None, "text", 3, np.zeros((0, 0, 3), dtype=np.uint8)):
            self.assertIsNone(watcher.observe("WGC", frame))

    def test_frames_from_the_old_backend_are_ignored_while_switching(self):
        switch = FakeSwitcher()
        watcher = make_watcher(switch)

        for _ in range(3):
            watcher.observe("WGC", black_frame())
        self.assertEqual(switch.calls, ["BitBlt_RenderFull"])
        # set_capture() restarts capture asynchronously, so the old backend
        # keeps feeding frames for a while.  Judging them would immediately
        # exhaust the fallback on the backend that was just replaced.
        for _ in range(10):
            self.assertIsNone(watcher.observe("WGC", black_frame()))
        self.assertEqual(switch.calls, ["BitBlt_RenderFull"])
        self.assertEqual(watcher.switches, 1)

        self.assertIsNone(watcher.observe("BitBlt_RenderFull", black_frame()))
        self.assertIsNone(watcher.observe("BitBlt_RenderFull", black_frame()))
        self.assertEqual(watcher.observe("BitBlt_RenderFull", black_frame()), "BitBlt")

    def test_a_good_frame_from_the_new_backend_ends_the_wait(self):
        switch = FakeSwitcher()
        watcher = make_watcher(switch)

        for _ in range(3):
            watcher.observe("WGC", black_frame())
        self.assertIsNone(watcher.observe("BitBlt_RenderFull", grey_frame()))
        # The streak starts over on the new backend.
        self.assertIsNone(watcher.observe("BitBlt_RenderFull", black_frame()))
        self.assertIsNone(watcher.observe("BitBlt_RenderFull", black_frame()))
        self.assertEqual(switch.calls, ["BitBlt_RenderFull"])

    def test_a_short_burst_of_black_frames_does_not_switch(self):
        now = [0.0]
        switch = FakeSwitcher()
        watcher = make_watcher(switch, blank_min_seconds=1.0, clock=lambda: now[0])

        for _ in range(10):
            self.assertIsNone(watcher.observe("WGC", black_frame()))
        self.assertEqual(switch.calls, [])

        now[0] = 1.0
        self.assertEqual(watcher.observe("WGC", black_frame()), "BitBlt_RenderFull")
        self.assertEqual(switch.calls, ["BitBlt_RenderFull"])

    def test_a_new_bright_frame_restarts_the_time_window(self):
        now = [0.0]
        switch = FakeSwitcher()
        watcher = make_watcher(switch, blank_min_seconds=1.0, clock=lambda: now[0])

        watcher.observe("WGC", black_frame())
        now[0] = 0.9
        watcher.observe("WGC", black_frame())
        watcher.observe("WGC", grey_frame())
        now[0] = 5.0
        watcher.observe("WGC", black_frame())
        watcher.observe("WGC", black_frame())
        self.assertEqual(switch.calls, [])
        now[0] = 6.0
        self.assertEqual(watcher.observe("WGC", black_frame()), "BitBlt_RenderFull")

    def test_set_capture_runs_without_holding_the_watcher_lock(self):
        """set_capture stops/starts capture threads; holding the lock deadlocks."""

        lock_status: list[bool] = []
        switch = FakeSwitcher()
        watcher = make_watcher(switch)

        def switch_without_lock(name: str) -> bool:
            acquired = watcher._lock.acquire(blocking=False)
            lock_status.append(acquired)
            if acquired:
                watcher._lock.release()
            return switch(name)

        watcher._switch = switch_without_lock
        for _ in range(3):
            watcher.observe("WGC", black_frame())
        self.assertEqual(lock_status, [True])
        self.assertEqual(switch.calls, ["BitBlt_RenderFull"])

    def test_concurrent_observers_do_not_start_two_switches(self):
        switch = FakeSwitcher()
        watcher = make_watcher(switch)

        def call_switch(name: str) -> bool:
            # While set_capture is running, other capture threads can still
            # enter observe(); they must be ignored until it finishes.
            self.assertIsNone(watcher.observe("WGC", black_frame()))
            return switch(name)

        watcher._switch = call_switch
        for _ in range(3):
            watcher.observe("WGC", black_frame())
        self.assertEqual(switch.calls, ["BitBlt_RenderFull"])
        self.assertEqual(watcher.switches, 1)


class TestConfiguredBackends(unittest.TestCase):
    def test_reads_the_windows_capture_config_list(self):
        manager = FakeManager(methods=("WGC", "BitBlt_RenderFull", "BitBlt"))

        self.assertEqual(
            capture_fallback._configured_backends(manager),
            ["WGC", "BitBlt_RenderFull", "BitBlt"],
        )

    def test_accepts_a_single_configured_value_and_class_names(self):
        class Single:
            windows_capture_config = {"capture_method": "BitBlt_RenderFull"}

        class ClassName:
            windows_capture_config = {"capture_method": [type("WGC", (), {})]}

        self.assertEqual(
            capture_fallback._configured_backends(Single()), ["BitBlt_RenderFull"]
        )
        self.assertEqual(capture_fallback._configured_backends(ClassName()), ["WGC"])

    def test_falls_back_to_available_capture_methods_for_windows(self):
        class OnlyAvailable:
            windows_capture_config = {}

            def __init__(self):
                self.devices = []

            def available_capture_methods(self, device=None):
                self.devices.append(device)
                return ["WGC", "BitBlt"] if device == {"device": "windows"} else []

        manager = OnlyAvailable()

        self.assertEqual(
            capture_fallback._configured_backends(manager), ["WGC", "BitBlt"]
        )
        self.assertEqual(manager.devices, [{"device": "windows"}])

    def test_a_manager_without_the_surface_yields_no_names(self):
        class Bare:
            pass

        self.assertEqual(capture_fallback._configured_backends(Bare()), [])


class FakeCapture:
    def __init__(self, name):
        self.name = name

    def get_name(self):
        return self.name


class NotACapture:
    pass


class TestCaptureIdentity(unittest.TestCase):
    NAMES = ["WGC", "WGC_HDR", "BitBlt", "BitBlt_RenderFull", "ForegroundBitBlt", "DXGI"]

    def test_display_names_map_back_to_config_identifiers(self):
        for capture_id in self.NAMES:
            with self.subTest(capture_id=capture_id):
                self.assertEqual(
                    capture_fallback.capture_identity(
                        FakeCapture(display_name(capture_id)), self.NAMES
                    ),
                    capture_id,
                )

    def test_an_identifier_reported_directly_is_kept(self):
        self.assertEqual(
            capture_fallback.capture_identity(FakeCapture("BitBlt"), self.NAMES),
            "BitBlt",
        )

    def test_an_unconfigured_capture_keeps_its_display_name(self):
        capture = FakeCapture("Child Session")

        self.assertEqual(
            capture_fallback.capture_identity(capture, self.NAMES), "Child Session"
        )

    def test_a_capture_without_get_name_uses_its_class_name(self):
        self.assertEqual(capture_fallback.capture_identity(NotACapture(), []), "NotACapture")

    def test_watcher_identity_uses_its_own_candidates(self):
        watcher = make_watcher(FakeSwitcher())

        self.assertEqual(watcher.backend_identity(FakeCapture("BitBlt_True")), "BitBlt_RenderFull")


class FakeManager:
    """Mirror the ok-script 3.0.31 ``DeviceManager`` surface the adapter uses.

    Real layout: ``windows_capture_config`` holds the configured
    ``capture_method`` list, ``config['capture']`` is the saved selection, and
    ``available_capture_methods`` reads the former for a selected device.
    ``accept_switches=False`` simulates a manager that silently ignores the
    request, which real ``set_capture`` does when it refuses ``Child Session``.
    """

    def __init__(
        self,
        methods=("WGC", "BitBlt_RenderFull", "BitBlt"),
        *,
        captured=None,
        in_child_session=False,
        accept_switches=True,
    ):
        self.windows_capture_config = {
            "capture_method": list(methods),
            "interaction": ["Pynput"],
        }
        self.config = {"capture": captured, "interaction": "Pynput"}
        self.in_child_session = in_child_session
        self.child_session_config = None
        self.preferred_device = {"device": "windows"}
        self.accept_switches = accept_switches
        self.attempts: list[str] = []
        self.switched: list[str] = []
        self.restarts = 0
        self.available_calls: list = []

    def get_preferred_device(self):
        return self.preferred_device

    def available_capture_methods(self, device=None):
        device = device or self.get_preferred_device()
        self.available_calls.append(device)
        if not device or device.get("device") != "windows":
            return []
        configured = (self.windows_capture_config or {}).get("capture_method", [])
        methods = configured if isinstance(configured, list) else [configured]
        return [
            item.__name__ if isinstance(item, type) else str(item)
            for item in methods
            if item
        ]

    def set_capture(self, capture):
        self.attempts.append(capture)
        if self.in_child_session:
            return
        if self.config.get("capture") == capture:
            return
        if not self.accept_switches:
            return
        self.config["capture"] = capture
        self.switched.append(capture)
        self.restarts += 1


class FakeBase:
    frame_value = None
    backend_name = "Windows Graphics Capture"

    def __init__(self):
        self.frames = []

    def get_name(self):
        return self.backend_name

    def get_frame(self):
        return self.frame_value


def fresh_base(backend_name: str | None = None):
    """A capture base class the installer has not wrapped yet.

    ``install_capture_fallback`` patches the class it is given, so every test
    needs its own subclass: patching the shared ``FakeBase`` would leak one
    test's manager into the next one.
    """

    attrs = {}
    if backend_name is not None:
        attrs["backend_name"] = backend_name
    return type("FakeCaptureBase", (FakeBase,), attrs)


class TestInstallCaptureFallback(unittest.TestCase):
    def test_installer_is_idempotent_and_switches_after_black_frames(self):
        manager = FakeManager()
        base = fresh_base(display_name("WGC"))
        self.assertTrue(
            install_capture_fallback(base, manager=manager, blank_min_seconds=0.0)
        )

        original = base.get_frame
        self.assertTrue(install_capture_fallback(base, manager=manager))
        self.assertIs(base.get_frame, original)

        capture = base()
        capture.frame_value = black_frame()
        for _ in range(3):
            self.assertIs(capture.get_frame(), capture.frame_value)
        self.assertEqual(manager.switched, ["BitBlt_RenderFull"])
        self.assertEqual(manager.config["capture"], "BitBlt_RenderFull")

    def test_installer_accepts_a_manager_resolver(self):
        manager = FakeManager()
        calls: list[int] = []

        def resolver():
            calls.append(1)
            return manager

        base = fresh_base(display_name("WGC"))
        self.assertTrue(
            install_capture_fallback(base, manager=resolver, blank_min_seconds=0.0)
        )
        capture = base()
        capture.frame_value = black_frame()
        for _ in range(3):
            capture.get_frame()
        self.assertEqual(manager.switched, ["BitBlt_RenderFull"])
        # The resolver is consulted each frame so a recreated device manager
        # is picked up, but only one watcher is built for the same manager.
        self.assertEqual(len(calls), 3)

    def test_installer_retries_a_resolver_that_is_not_ready_yet(self):
        manager = FakeManager()
        calls: list[int] = []

        def resolver():
            calls.append(1)
            return manager if len(calls) >= 3 else None

        base = fresh_base(display_name("WGC"))
        self.assertTrue(
            install_capture_fallback(base, manager=resolver, blank_min_seconds=0.0)
        )
        capture = base()
        capture.frame_value = black_frame()
        capture.get_frame()
        capture.get_frame()
        self.assertEqual(manager.switched, [])
        for _ in range(3):
            capture.get_frame()
        self.assertEqual(manager.switched, ["BitBlt_RenderFull"])
        self.assertEqual(calls[:2], [1, 1])
        self.assertEqual(manager.attempts, ["BitBlt_RenderFull"])

    def test_installer_rebinds_when_the_device_manager_is_recreated(self):
        first = FakeManager()
        second = FakeManager()
        current = [first]
        base = fresh_base(display_name("WGC"))
        self.assertTrue(
            install_capture_fallback(
                base, manager=lambda: current[0], blank_min_seconds=0.0
            )
        )
        capture = base()
        capture.frame_value = black_frame()
        for _ in range(3):
            capture.get_frame()
        self.assertEqual(first.switched, ["BitBlt_RenderFull"])
        self.assertEqual(second.switched, [])

        current[0] = second
        for _ in range(3):
            capture.get_frame()
        self.assertEqual(second.switched, ["BitBlt_RenderFull"])

    def test_old_backend_frames_are_ignored_until_the_new_one_reports(self):
        manager = FakeManager()
        base = fresh_base(display_name("WGC"))
        self.assertTrue(
            install_capture_fallback(base, manager=manager, blank_min_seconds=0.0)
        )

        old = base()
        old.frame_value = black_frame()
        for _ in range(3):
            old.get_frame()
        self.assertEqual(manager.switched, ["BitBlt_RenderFull"])
        for _ in range(10):
            old.get_frame()
        self.assertEqual(manager.switched, ["BitBlt_RenderFull"])

        new = base()
        new.backend_name = display_name("BitBlt_RenderFull")
        new.frame_value = black_frame()
        for _ in range(3):
            new.get_frame()
        self.assertEqual(manager.switched, ["BitBlt_RenderFull", "BitBlt"])

    def test_a_switch_the_manager_ignores_is_reported_as_refused(self):
        manager = FakeManager(accept_switches=False)
        base = fresh_base(display_name("WGC"))
        self.assertTrue(
            install_capture_fallback(base, manager=manager, blank_min_seconds=0.0)
        )

        capture = base()
        capture.frame_value = black_frame()
        for _ in range(9):
            capture.get_frame()
        self.assertEqual(manager.switched, [])
        self.assertEqual(manager.attempts, ["BitBlt_RenderFull"])

    def test_child_session_does_not_switch(self):
        manager = FakeManager(in_child_session=True)
        base = fresh_base(display_name("WGC"))
        self.assertTrue(
            install_capture_fallback(base, manager=manager, blank_min_seconds=0.0)
        )

        capture = base()
        capture.frame_value = black_frame()
        for _ in range(6):
            capture.get_frame()
        self.assertEqual(manager.attempts, [])

    def test_installer_reports_missing_framework_surface(self):
        class NotCapture:
            pass

        self.assertFalse(install_capture_fallback(NotCapture, manager=FakeManager()))

    def test_registered_in_the_compatibility_facade(self):
        from src.compat.ok_script import INSTALLER_REGISTRY

        self.assertEqual(
            INSTALLER_REGISTRY["install_capture_fallback"], "src.capture_fallback"
        )
        self.assertTrue(callable(capture_fallback.install_capture_fallback))


class TestFallbackFor(unittest.TestCase):
    def test_missing_manager_yields_no_watcher(self):
        self.assertIsNone(
            capture_fallback._fallback_for(
                None, blank_run=1, blank_min_seconds=0.0, max_switches=2
            )
        )

    def test_manager_without_set_capture_yields_no_watcher(self):
        class Bare:
            windows_capture_config = {"capture_method": ["WGC"]}

        self.assertIsNone(
            capture_fallback._fallback_for(
                Bare(), blank_run=1, blank_min_seconds=0.0, max_switches=2
            )
        )

    def test_switch_reports_success_only_when_the_config_changed(self):
        manager = FakeManager()
        watcher = capture_fallback._fallback_for(
            manager, blank_run=1, blank_min_seconds=0.0, max_switches=2
        )
        self.assertIsNotNone(watcher)

        self.assertEqual(watcher.observe("WGC", black_frame()), "BitBlt_RenderFull")
        self.assertEqual(manager.config["capture"], "BitBlt_RenderFull")

        manager.accept_switches = False
        self.assertIsNone(watcher.observe("BitBlt_RenderFull", black_frame()))
        self.assertTrue(watcher.exhausted)
        self.assertEqual(manager.switched, ["BitBlt_RenderFull"])

    def test_child_session_is_disabled(self):
        manager = FakeManager(in_child_session=True)
        watcher = capture_fallback._fallback_for(
            manager, blank_run=1, blank_min_seconds=0.0, max_switches=2
        )

        for _ in range(5):
            watcher.observe("WGC", black_frame())
        self.assertEqual(manager.attempts, [])


class TestOkScriptCaptureContract(unittest.TestCase):
    """Pin the ok-script 3.0.31 facts the adapter relies on.

    The installer runs inside the compatibility facade very early, so these
    checks read the installed framework sources instead of importing them.
    """

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.find_spec("ok")
        locations = list(getattr(spec, "submodule_search_locations", None) or [])
        if not locations:
            raise unittest.SkipTest("ok-script is not installed")
        cls.ok_root = Path(locations[0])

    def _source(self, relative: str) -> str:
        path = self.ok_root / relative
        if not path.is_file():
            self.skipTest(f"ok-script {relative} is missing")
        return path.read_text(encoding="utf-8")

    def test_device_manager_config_attribute_and_switcher(self):
        source = self._source("device/DeviceManager.py")

        self.assertIn("self.windows_capture_config = windows_config", source)
        self.assertIn(
            "(self.windows_capture_config or {}).get('capture_method', [])", source
        )
        self.assertIn("def set_capture(self, capture):", source)
        self.assertIn('self.config.get("capture") != capture', source)

    def test_capture_identifiers_are_accepted_by_update_capture_method(self):
        source = self._source("device/capture_methods/update.py")

        for capture_id in capture_fallback.CAPTURE_IDENTITIES:
            with self.subTest(capture_id=capture_id):
                self.assertIn(f"'{capture_id}'", source)

    def test_display_names_match_the_capture_classes(self):
        expectations = {
            "device/capture_methods/windows_graphics.py": "Windows Graphics Capture",
            "device/capture_methods/windows_graphics_hdr.py": (
                "Windows Graphics Capture HDR"
            ),
            "device/capture_methods/desktop_duplication.py": (
                "Direct3D Desktop Duplication"
            ),
            "device/capture_methods/bitblt.py": "ForegroundBitBlt",
        }
        for relative, expected in expectations.items():
            with self.subTest(module=relative):
                self.assertIn(f'name = "{expected}"', self._source(relative))

        bitblt = self._source("device/capture_methods/bitblt.py")
        self.assertIn("return f'BitBlt_{render_full}'", bitblt)

    def test_every_identity_has_a_display_name(self):
        for capture_id, names in capture_fallback.CAPTURE_IDENTITIES.items():
            with self.subTest(capture_id=capture_id):
                self.assertTrue(names)


if __name__ == "__main__":
    unittest.main()
