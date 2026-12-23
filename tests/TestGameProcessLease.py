import os
import unittest
from unittest.mock import Mock, patch

import psutil

from src import game_process_lease as lease


class TestGameProcessLease(unittest.TestCase):
    def setUp(self):
        lease.clear_game_lease()

    def tearDown(self):
        lease.clear_game_lease()

    def test_no_lease_until_this_process_records_one(self):
        self.assertIsNone(lease.current_game_lease())
        self.assertIsNone(lease.probe_game_lease(None))

    def test_remember_requires_readable_identity_and_replaces_atomically(self):
        with patch.object(lease, "_read_process_identity", return_value=(1000.5, r"C:\Game\game.exe")):
            first = lease.remember_game_lease(101)
        self.assertEqual(first, lease.GameProcessLease(101, 1000.5, r"C:\Game\game.exe"))
        self.assertIs(lease.current_game_lease(), first)

        with patch.object(lease, "_read_process_identity", return_value=(2000.25, r"C:\Game\game.exe")):
            second = lease.remember_game_lease(202)
        self.assertEqual(second.pid, 202)
        self.assertEqual(lease.current_game_lease(), second)
        self.assertNotEqual(first, lease.current_game_lease())

    def test_unreadable_identity_returns_none_and_does_not_create_lease(self):
        with patch.object(lease, "_read_process_identity", return_value=None):
            self.assertIsNone(lease.remember_game_lease(101))
        self.assertIsNone(lease.current_game_lease())

    def test_invalid_pid_is_not_recorded(self):
        for pid in (0, -1, None, "abc"):
            with self.subTest(pid=pid), patch.object(lease, "_read_process_identity") as read:
                self.assertIsNone(lease.remember_game_lease(pid))
                read.assert_not_called()
        self.assertIsNone(lease.current_game_lease())

    def test_probe_alive_when_pid_and_create_time_match(self):
        process = Mock()
        process.create_time.return_value = 1000.5
        process.status.return_value = psutil.STATUS_RUNNING
        item = lease.GameProcessLease(101, 1000.5, "game.exe")
        with patch.object(lease.psutil, "Process", return_value=process):
            self.assertEqual(lease.probe_game_lease(item), "alive")

    def test_probe_exited_on_no_process_or_reused_pid(self):
        item = lease.GameProcessLease(101, 1000.5, "game.exe")
        with patch.object(lease.psutil, "Process", side_effect=psutil.NoSuchProcess(101)):
            self.assertEqual(lease.probe_game_lease(item), "exited")
        process = Mock()
        process.create_time.return_value = 2000.5
        with patch.object(lease.psutil, "Process", return_value=process):
            self.assertEqual(lease.probe_game_lease(item), "exited")

    def test_probe_unknown_on_access_denied_or_os_error(self):
        item = lease.GameProcessLease(101, 1000.5, "game.exe")
        with patch.object(lease.psutil, "Process", side_effect=psutil.AccessDenied(101)):
            self.assertEqual(lease.probe_game_lease(item), "unknown")
        with patch.object(lease.psutil, "Process", side_effect=OSError("probe failed")):
            self.assertEqual(lease.probe_game_lease(item), "unknown")
        process = Mock()
        process.create_time.side_effect = OSError("gone")
        with patch.object(lease.psutil, "Process", return_value=process):
            self.assertEqual(lease.probe_game_lease(item), "unknown")


if __name__ == "__main__":
    unittest.main()
