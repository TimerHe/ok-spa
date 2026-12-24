import os
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from src import child_session_safety as safety


def _snapshot(**overrides):
    snapshot = {
        "agent_session": 2,
        "window": {
            "hwnd": 1234,
            "visible": True,
            "minimized": False,
            "width": 1280,
            "height": 720,
            "session": 2,
        },
        "foreground_is_game": True,
        "foreground": {"title": "Silver Palace", "class": "UnityWndClass"},
        "user_controls": [],
    }
    snapshot.update(overrides)
    return snapshot


class TestSafetyDecision(unittest.TestCase):
    def test_probe_matches_framework_for_game_dialog_overlay_and_unrelated_window(self):
        from ok.child_session.agent_input import Input

        window = types.SimpleNamespace(hwnd=10, game_windows=lambda: {10, 30})
        processes = {10: 123, 20: 123, 30: 456, 40: 456}
        gui = types.SimpleNamespace(
            IsWindow=lambda _: True, IsWindowVisible=lambda _: True, IsIconic=lambda _: False,
            GetClientRect=lambda _: (0, 0, 1920, 1080), GetWindowText=lambda _: '',
            GetClassName=lambda _: '', GetAncestor=lambda h, _: h,
        )
        proc = types.SimpleNamespace(GetWindowThreadProcessId=lambda h: (1, processes[h]))
        with (patch.dict(sys.modules, win32gui=gui, win32process=proc),
              patch.object(safety, '_process_session', return_value=2),
              patch.object(safety, '_current_session', return_value=2),
              patch.object(safety, '_is_elevated', return_value=False),
              patch.object(safety, 'pressed_virtual_keys', return_value=[])):
            # Only exercise the framework predicate, never construct OS input controllers.
            agent_input = Input.__new__(Input)
            agent_input.window = window
            for hwnd, allowed in ((10, True), (20, True), (30, True), (40, False), (0, False)):
                with self.subTest(hwnd=hwnd):
                    gui.GetForegroundWindow = lambda: hwnd
                    probe = safety.read_probe(window)
                    self.assertEqual(agent_input._is_game(hwnd, window.hwnd), allowed)
                    self.assertEqual(probe['foreground_is_game'], allowed)
                    self.assertEqual(safety.decide_input('click', probe).allowed, allowed)
            # Unknown owner IDs are never evidence that two windows belong together.
            gui.GetForegroundWindow = lambda: 40
            processes[10] = processes[40] = 0
            self.assertFalse(safety.read_probe(window)['foreground_is_game'])

    def test_allows_click_on_visible_foreground_window(self):
        decision = safety.decide_input("click", _snapshot())
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.message, "")

    def test_denies_each_unsafe_window_state(self):
        cases = {
            "window_missing": _snapshot(window={"hwnd": 0}),
            "window_hidden": _snapshot(window={"hwnd": 1, "visible": False, "session": 2}),
            "window_minimized": _snapshot(
                window={"hwnd": 1, "visible": True, "minimized": True, "width": 10, "height": 10, "session": 2}
            ),
            "window_empty": _snapshot(
                window={"hwnd": 1, "visible": True, "minimized": False, "width": 0, "height": 720, "session": 2}
            ),
            "session_mismatch": _snapshot(
                window={"hwnd": 1, "visible": True, "minimized": False, "width": 10, "height": 10, "session": 3}
            ),
            "not_foreground": _snapshot(foreground_is_game=False),
            "user_control": _snapshot(user_controls=[0x41]),
        }
        for code, snapshot in cases.items():
            with self.subTest(code=code):
                decision = safety.decide_input("click", snapshot)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, code)
                self.assertTrue(decision.message.startswith(code))

    def test_release_and_non_input_commands_are_always_allowed(self):
        unsafe = _snapshot(window={"hwnd": 0}, foreground_is_game=False, user_controls=[0x41])
        for command in ("mouse_up", "key_up", "front", "window_info"):
            with self.subTest(command=command):
                self.assertTrue(safety.decide_input(command, unsafe).allowed)

    def test_user_controls_ignore_agent_held_keys_and_modifier_family(self):
        self.assertEqual(safety.user_controls([0x10, 0xA0, 0x41], [0x10]), [0x41])
        self.assertEqual(safety.user_controls([0x10, 0x11, 0x12], []), [0x10, 0x11, 0x12])
        self.assertEqual(safety.user_controls([1, 4], [1]), [4])


class TestControlResolution(unittest.TestCase):
    def test_keyboard_and_mouse_names_resolve_to_distinct_vks(self):
        self.assertEqual(safety.control_vk("key_down", "left"), 0x25)
        self.assertEqual(safety.control_vk("mouse_down", "left"), 1)
        self.assertEqual(safety.control_vk("mouse_down", "right"), 2)
        self.assertEqual(safety.control_vk("mouse_down", "middle"), 4)
        self.assertEqual(safety.control_vk("key_down", "mouse4"), 5)
        self.assertEqual(safety.control_vk("key_down", "w"), 0x57)
        self.assertEqual(safety.control_vk("key_down", "W"), 0x57)
        self.assertEqual(safety.control_vk("key_down", "f10"), 0x79)
        self.assertEqual(safety.control_vk("key_down", "shift"), 0xA0)
        self.assertEqual(safety.control_vk("key_down", "space"), 0x20)
        self.assertEqual(safety.control_vk("key_down", "Key.shift"), 0xA0)

    def test_unknown_key_returns_none(self):
        self.assertIsNone(safety.control_vk("key_down", "definitely-not-a-key"))


class TestSafetyState(unittest.TestCase):
    def test_tracks_mouse_and_keyboard_holds(self):
        state = safety.SafetyState()
        state.observe("mouse_down", {"key": "left"}, True)
        self.assertEqual(state.held_vks(), frozenset({1}))
        state.observe("mouse_up", {"key": "left"}, True)
        self.assertEqual(state.held_vks(), frozenset())

        state.observe("key_down", {"key": "shift"}, True)
        state.observe("key_down", {"key": "w"}, True)
        self.assertEqual(state.held_vks(), frozenset({0xA0, 0x57}))
        state.observe("key_up", {"key": "shift_l"}, True)
        self.assertEqual(state.held_vks(), frozenset({0x57}))

    def test_failed_command_does_not_change_held_state(self):
        state = safety.SafetyState()
        state.observe("mouse_down", {"key": "left"}, False)
        self.assertEqual(state.held_vks(), frozenset())
        state.observe("key_down", {"key": "w"}, True)
        state.observe("key_up", {"key": "w"}, False)
        self.assertEqual(state.held_vks(), frozenset({0x57}))

    def test_held_modifier_suppresses_family_members_in_decision(self):
        snapshot = _snapshot(user_controls=[0xA0, 0x41])
        self.assertFalse(safety.decide_input("click", snapshot, held_vks=[0x10]).allowed)
        snapshot["user_controls"] = [0xA0]
        self.assertTrue(safety.decide_input("click", snapshot, held_vks=[0x10]).allowed)


class TestGeneratedWrapper(unittest.TestCase):
    def test_wrapper_is_created_once_and_is_valid_python(self):
        with tempfile.TemporaryDirectory() as folder:
            path = safety.write_agent_wrapper(folder)
            self.assertTrue(os.path.isfile(path))
            self.assertTrue(path.endswith(os.path.join("cache", "child_session_agent.py")))
            with open(path, encoding="utf-8") as handle:
                source = handle.read()
            self.assertIn("install_agent_safety(__file__)", source)
            self.assertIn("from ok.child_session.agent import main", source)
            self.assertIn("SetProcessDpiAwareness(2)", source)
            self.assertIn("SetProcessDPIAware()", source)
            # DPI awareness must be set before ok-script can read window sizes.
            self.assertLess(
                source.index("SetProcessDpiAwareness(2)"),
                source.index("install_agent_safety(__file__)"),
            )
            self.assertLess(
                source.index("SetProcessDpiAwareness(2)"),
                source.index("from ok.child_session.agent import main"),
            )
            compile(source, path, "exec")
            first_mtime = os.stat(path).st_mtime_ns
            self.assertEqual(safety.write_agent_wrapper(folder), path)
            self.assertEqual(os.stat(path).st_mtime_ns, first_mtime)

    def test_patch_host_script_routes_all_launch_paths(self):
        class Host:
            @staticmethod
            def agent_script():
                return "stock.py"

        host = Host()
        safety._patch_host_script(host, "wrapper.py")
        self.assertEqual(host.agent_script(), "wrapper.py")
        self.assertEqual(host.agent_script._ok_spa_original(), "stock.py")
        first = host.agent_script
        safety._patch_host_script(host, "other.py")
        self.assertIs(host.agent_script, first)


class TestAgentAndHostPatches(unittest.TestCase):
    def test_agent_handle_refuses_unsafe_input_and_keeps_releases(self):
        calls = []

        class FakeWindow:
            hwnd = 1234

        class FakeAgent:
            def __init__(self):
                self.window = FakeWindow()
                self.log_lines = []
                self.exit_event = threading.Event()
                self.elevated = False
                self.project_dir = "project"

            def log(self, message):
                self.log_lines.append(message)

            def handle(self, cmd, req):
                calls.append((cmd, req))
                return {"ok": True}, None

            def restart(self):
                raise AssertionError("stock restart")

        def fake_relaunch(project_dir, log):
            return False

        def fake_run(project_dir, elevated_relaunch=False, any_session=False):
            raise AssertionError("stock run")

        fake_server = types.SimpleNamespace(
            Agent=FakeAgent,
            _relaunch_elevated=fake_relaunch,
            run=fake_run,
        )
        safety._patch_agent_server(fake_server, "wrapper.py")
        agent = FakeAgent()

        with patch.object(safety, "read_probe", return_value=_snapshot()):
            reply, _ = agent.handle("click", {"x": 10, "y": 20})
        self.assertEqual(reply, {"ok": True})
        self.assertEqual([name for name, _ in calls], ["click"])

        unsafe = _snapshot(foreground_is_game=False)
        with patch.object(safety, "read_probe", return_value=unsafe):
            reply, _ = agent.handle("click", {"x": 10, "y": 20})
            self.assertIn("not sent: not_foreground", reply["error"])
            reply, _ = agent.handle("mouse_up", {"key": "left"})
            self.assertEqual(reply, {"ok": True})
        self.assertEqual([name for name, _ in calls], ["click", "mouse_up"])

        with patch.object(safety, "read_probe", return_value=_snapshot()):
            reply, _ = agent.handle("key_down", {"key": "shift"})
            self.assertEqual(reply, {"ok": True})
        state = agent._ok_spa_safety_state
        self.assertIn(0xA0, state.held_vks())
        with patch.object(safety, "read_probe", return_value=unsafe):
            reply, _ = agent.handle("key_up", {"key": "shift"})
            self.assertEqual(reply, {"ok": True})
        self.assertNotIn(0xA0, state.held_vks())

        with patch.object(safety, "read_probe", return_value=_snapshot()):
            reply, _ = agent.handle("ok_probe", {})
        self.assertTrue(reply["ok"])
        self.assertIn("window", reply["probe"])
        self.assertEqual([name for name, _ in calls], ["click", "mouse_up", "key_down", "key_up"])

    def test_install_agent_safety_is_idempotent_and_restores_cleanly(self):
        from ok.child_session import agent_server, host

        originals = (
            host.agent_script,
            agent_server.Agent.handle,
            agent_server.Agent.restart,
            agent_server._relaunch_elevated,
            agent_server.run,
        )
        try:
            safety.install_agent_safety("wrapper.py")
            self.assertEqual(host.agent_script(), os.path.abspath("wrapper.py"))
            self.assertTrue(getattr(agent_server.Agent.handle, "_ok_spa_safety", False))
            self.assertTrue(getattr(agent_server.Agent.restart, "_ok_spa_safety", False))
            self.assertTrue(getattr(agent_server._relaunch_elevated, "_ok_spa_safety", False))
            self.assertTrue(getattr(agent_server.run, "_ok_spa_safety", False))
            handle = agent_server.Agent.handle
            run = agent_server.run
            safety.install_agent_safety("other.py")
            self.assertIs(agent_server.Agent.handle, handle)
            self.assertIs(agent_server.run, run)
        finally:
            (
                host.agent_script,
                agent_server.Agent.handle,
                agent_server.Agent.restart,
                agent_server._relaunch_elevated,
                agent_server.run,
            ) = originals

    def test_host_interaction_raises_only_for_probe_refusals(self):
        from ok.child_session.protocol import AgentError

        class FakeInteraction:
            def _call(self, cmd, **kwargs):
                return self.client.call(cmd, **kwargs)

        class Client:
            def __init__(self, error):
                self.error = error

            def call(self, cmd, **kwargs):
                if self.error:
                    raise AgentError(self.error)
                return {"ok": True}

        fake_module = types.SimpleNamespace(ChildSessionInteraction=FakeInteraction)
        with patch("ok.device.interaction_methods.child_session", fake_module, create=True):
            safety._install_interaction_errors()
            interaction = FakeInteraction()
            interaction.client = Client("not sent: user_control: the user is pressing a")
            with self.assertRaises(safety.ChildSessionInputRefused):
                interaction._call("click", x=1)
            interaction.client = Client("connection lost")
            self.assertIsNone(interaction._call("click", x=1))
            interaction.client = Client(None)
            self.assertEqual(interaction._call("click", x=1), {"ok": True})

    def test_requirements_cover_installed_patch_surfaces(self):
        for module_name, attributes in safety.CHILD_SESSION_SAFETY_REQUIREMENTS.items():
            module = __import__(module_name, fromlist=["*"])
            for attribute in attributes:
                with self.subTest(module=module_name, attribute=attribute):
                    value = module
                    for part in attribute.split("."):
                        value = getattr(value, part)
                    self.assertIsNotNone(value)


class TestAgentElevationFallback(unittest.TestCase):
    """The sign-in autostart shortcut must never raise a UAC prompt in the
    child session; the host launches the real agent instead."""

    class FakeAgent:
        def handle(self, cmd, req):
            return {"ok": True}, None

        def restart(self):
            pass

    class FakeLog:
        def __init__(self, project_dir):
            self.project_dir = project_dir
            self.lines = []

        def __call__(self, message):
            self.lines.append(message)

    def _server(self, *, is_child=True, elevated=False, config=None, elevated_relaunch=False):
        calls = []
        logs = []

        class RecordingLog(self.FakeLog):
            def __init__(self, project_dir):
                super().__init__(project_dir)
                logs.append(self)

        def original_run(project_dir, elevated_relaunch=False, any_session=False):
            calls.append((project_dir, elevated_relaunch, any_session))
            return 7

        fake_win = types.SimpleNamespace(
            in_child_session=lambda: (is_child, "test"),
            is_elevated=lambda: elevated,
            current_session_id=lambda: 2,
        )
        fake_protocol = types.SimpleNamespace(
            read_json=lambda path: config,
            config_file=lambda project_dir: "agent-config.json",
        )
        server = types.SimpleNamespace(
            Agent=self.FakeAgent,
            AgentLog=RecordingLog,
            win_api=fake_win,
            protocol=fake_protocol,
            _relaunch_elevated=lambda project_dir, log: calls.append("uac") or True,
            run=original_run,
        )
        safety._patch_agent_server(server, "wrapper.py")
        return server, calls, logs

    def test_signin_fallback_exits_instead_of_asking_for_uac(self):
        for config in ({"elevate": True}, {}, None):
            with self.subTest(config=config):
                server, calls, logs = self._server(config=config)
                self.assertEqual(server.run("D:/project"), 0)
                self.assertEqual(calls, [])
                self.assertEqual(len(logs), 1)
                self.assertEqual(logs[0].project_dir, "D:/project")
                message = "\n".join(logs[0].lines)
                self.assertIn("will not relaunch through UAC", message)
                self.assertIn("waiting for the host", message)

    def test_host_launches_reach_the_stock_run(self):
        cases = (
            ("elevated launch", {"elevated_relaunch": True}),
            ("already elevated", {"elevated": True}),
            ("admin option off", {"config": {"elevate": False}}),
            ("not in a child session", {"is_child": False}),
        )
        for label, kwargs in cases:
            with self.subTest(case=label):
                server, calls, logs = self._server(**kwargs)
                self.assertEqual(server.run("D:/project", True, True), 7)
                self.assertEqual(calls, [("D:/project", True, True)])
                self.assertEqual(logs, [])

    def test_installed_agent_never_asks_for_uac_from_autostart(self):
        from ok.child_session import agent_server, host

        originals = (
            host.agent_script,
            agent_server.Agent.handle,
            agent_server.Agent.restart,
            agent_server._relaunch_elevated,
            agent_server.run,
        )
        logs = []
        try:
            self.assertTrue(safety.install_agent_safety("wrapper.py"))

            class RecordingLog(self.FakeLog):
                def __init__(self, project_dir):
                    super().__init__(project_dir)
                    logs.append(self)

            fake_win = types.SimpleNamespace(
                in_child_session=lambda: (True, "test"),
                is_elevated=lambda: False,
                current_session_id=lambda: 2,
            )
            fake_protocol = types.SimpleNamespace(
                read_json=lambda path: {"elevate": True},
                config_file=lambda project_dir: "agent-config.json",
            )
            with (
                patch.object(agent_server, "win_api", fake_win),
                patch.object(agent_server, "protocol", fake_protocol),
                patch.object(agent_server, "AgentLog", RecordingLog),
                patch.object(
                    agent_server,
                    "_relaunch_elevated",
                    side_effect=AssertionError("must not ask for UAC"),
                ) as relaunch,
                patch.object(
                    agent_server,
                    "_single_instance",
                    side_effect=AssertionError("must not serve"),
                ) as single_instance,
                patch.object(
                    agent_server,
                    "Agent",
                    side_effect=AssertionError("must not serve"),
                ) as agent_class,
            ):
                result = agent_server.run("D:/project")
            self.assertEqual(result, 0)
            relaunch.assert_not_called()
            single_instance.assert_not_called()
            agent_class.assert_not_called()
            self.assertEqual(len(logs), 1)
            self.assertIn("will not relaunch through UAC", "\n".join(logs[0].lines))
        finally:
            (
                host.agent_script,
                agent_server.Agent.handle,
                agent_server.Agent.restart,
                agent_server._relaunch_elevated,
                agent_server.run,
            ) = originals

    def test_installed_agent_serves_when_host_requests_elevation(self):
        from ok.child_session import agent_server, host

        originals = (
            host.agent_script,
            agent_server.Agent.handle,
            agent_server.Agent.restart,
            agent_server._relaunch_elevated,
            agent_server.run,
        )
        served = []

        class FakeAgent:
            def __init__(self, project_dir, log):
                served.append(("init", project_dir))

            def close_startup_apps(self):
                pass

            def dismiss_system_app_errors(self):
                pass

            def serve(self):
                served.append(("serve",))

        try:
            self.assertTrue(safety.install_agent_safety("wrapper.py"))
            fake_win = types.SimpleNamespace(
                in_child_session=lambda: (True, "test"),
                is_elevated=lambda: False,
                current_session_id=lambda: 2,
            )
            fake_protocol = types.SimpleNamespace(
                read_json=lambda path: {"elevate": True},
                config_file=lambda project_dir: "agent-config.json",
            )
            mutex = types.SimpleNamespace(Close=lambda: served.append(("closed",)))
            with (
                patch.object(agent_server, "win_api", fake_win),
                patch.object(agent_server, "protocol", fake_protocol),
                patch.object(agent_server, "AgentLog", self.FakeLog),
                patch.object(
                    agent_server,
                    "_relaunch_elevated",
                    side_effect=AssertionError("must not ask for UAC"),
                ) as relaunch,
                patch.object(agent_server, "_single_instance", return_value=mutex),
                patch.object(agent_server, "Agent", FakeAgent),
            ):
                result = agent_server.run("D:/project", elevated_relaunch=True)
            self.assertEqual(result, 0)
            relaunch.assert_not_called()
            self.assertIn(("init", "D:/project"), served)
            self.assertIn(("serve",), served)
            self.assertIn(("closed",), served)
        finally:
            (
                host.agent_script,
                agent_server.Agent.handle,
                agent_server.Agent.restart,
                agent_server._relaunch_elevated,
                agent_server.run,
            ) = originals


if __name__ == "__main__":
    unittest.main()
