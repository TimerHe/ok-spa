import json
import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
import zipfile

import cv2
import numpy as np

from ok.task.exceptions import TaskDisabledException

from src.error_screenshots import _prune_error_screenshots
from src.log_export import ERROR_SCREENSHOT_LIMIT, build_log_archive
from src.task_diagnostics import TaskDiagnosticsMixin
from src.task_failure_diagnostics import (
    _forget_recent_captures,
    capture_task_failure,
    has_recent_capture,
)


class _FrameTask:
    screen_width = 1920
    screen_height = 1080

    def __init__(self):
        self.frame = np.full((1080, 1920, 3), 255, dtype=np.uint8)
        self._okspa_failure_markers = [
            {"kind": "click", "point": [960, 540], "label": "click left target"},
            {"kind": "match", "box": [192, 108, 384, 216], "label": "template button"},
        ]


class TestTaskFailureDiagnostics(unittest.TestCase):
    def setUp(self):
        _forget_recent_captures()

    def test_saves_masked_annotated_screenshot_and_json_sidecar(self):
        task = _FrameTask()
        with TemporaryDirectory() as folder:
            record = capture_task_failure(
                task,
                code="test_fail",
                error="expected page not found",
                annotations=[{"box": [100, 100, 300, 200], "label": "explicit box"}],
                frame=task.frame,
                directory=folder,
                now=datetime(2026, 12, 21, 14, 0, 0),
            )
            self.assertIsNotNone(record)
            image = cv2.imread(str(record["image"]))
            self.assertEqual((720, 1280, 3), image.shape)
            metadata = json.loads(record["sidecar"].read_text(encoding="utf-8"))
            self.assertEqual("test_fail", metadata["failure_code"])
            self.assertEqual("_FrameTask", metadata["task"])
            self.assertIn("expected page not found", metadata["error"])
            self.assertEqual(3, len(metadata["annotations"]))
            click = metadata["annotations"][0]
            self.assertEqual([640.0, 360.0], click["point"])
            feature = metadata["annotations"][1]
            self.assertEqual([128.0, 72.0, 256.0, 144.0], feature["box"])
            explicit = metadata["annotations"][2]
            self.assertEqual([100.0, 100.0, 300.0, 200.0], explicit["box"])
            # The UID region was painted black before the boxes were drawn.
            self.assertLess(int(image[710, 30].max()), 5)
            # The top-left ``侧写`` label stays visible for daily gift OCR.
            self.assertGreaterEqual(int(image[32, 86].max()), 200)
            # Orange click crosshair and cyan feature box are really painted.
            orange = np.array([64, 159, 255], dtype=np.uint8)
            cyan = np.array([255, 220, 80], dtype=np.uint8)
            self.assertTrue(np.any(np.all(image == orange, axis=2)))
            self.assertTrue(np.any(np.all(image == cyan, axis=2)))

    def test_unhandled_task_exception_is_captured_once_with_recent_click(self):
        class Base:
            screen_width = 1920
            screen_height = 1080
            frame = np.full((1080, 1920, 3), 200, dtype=np.uint8)

            def click(self, x=-1, y=-1, **kwargs):
                return True

            def run(self):
                self.click(960, 540, name="target")
                raise ValueError("run failed")

        class Task(TaskDiagnosticsMixin, Base):
            pass

        with TemporaryDirectory() as folder, \
                patch("src.task_diagnostics.record_diagnostic"), \
                patch("src.task_failure_diagnostics.record_diagnostic"), \
                patch("src.task_failure_diagnostics._error_directory", return_value=Path(folder)):
            with self.assertRaisesRegex(ValueError, "run failed"):
                Task().run()
            images = list(Path(folder).glob("*.png"))
            sidecars = list(Path(folder).glob("*.json"))
            self.assertEqual(1, len(images))
            self.assertEqual(1, len(sidecars))
            metadata = json.loads(sidecars[0].read_text(encoding="utf-8"))
            self.assertEqual("unhandled_exception", metadata["failure_code"])
            self.assertIn("ValueError: run failed", metadata["error"])
            self.assertEqual("click", metadata["annotations"][0]["kind"])
            self.assertEqual([640.0, 360.0], metadata["annotations"][0]["point"])
            self.assertTrue(has_recent_capture("Task"))

    def test_explicit_failure_capture_is_not_duplicated_by_exception_wrapper(self):
        class Base:
            screen_width = 1920
            screen_height = 1080
            frame = np.full((1080, 1920, 3), 180, dtype=np.uint8)

            def run(self):
                self.capture_failure("奖励界面没有退出", code="exit_failed")
                raise RuntimeError("exit failed")

        class Task(TaskDiagnosticsMixin, Base):
            pass

        with TemporaryDirectory() as folder, \
                patch("src.task_diagnostics.record_diagnostic"), \
                patch("src.task_failure_diagnostics.record_diagnostic"), \
                patch("src.task_failure_diagnostics._error_directory", return_value=Path(folder)):
            with self.assertRaises(RuntimeError):
                Task().run()
            self.assertEqual(1, len(list(Path(folder).glob("*.png"))))
            self.assertEqual(1, len(list(Path(folder).glob("*.json"))))
            metadata = json.loads(next(Path(folder).glob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual("exit_failed", metadata["failure_code"])

    def test_task_disabled_is_not_an_error_screenshot(self):
        class Base:
            screen_width = 1920
            screen_height = 1080
            frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

            def run(self):
                raise TaskDisabledException()

        class Task(TaskDiagnosticsMixin, Base):
            pass

        with TemporaryDirectory() as folder, \
                patch("src.task_diagnostics.record_diagnostic"), \
                patch("src.task_failure_diagnostics.record_diagnostic"), \
                patch("src.task_failure_diagnostics._error_directory", return_value=Path(folder)):
            with self.assertRaises(TaskDisabledException):
                Task().run()
            self.assertEqual([], list(Path(folder).iterdir()))

    def test_missing_frame_returns_none_without_writing(self):
        class Empty:
            pass

        with TemporaryDirectory() as folder:
            self.assertIsNone(
                capture_task_failure(Empty(), code="no_frame", directory=folder)
            )
            self.assertEqual([], list(Path(folder).iterdir()))

    def test_prune_keeps_or_removes_image_and_sidecar_as_one_pair(self):
        with TemporaryDirectory() as folder:
            now = time.time()
            for index in range(3):
                stem = f"failure_{index}"
                for suffix in (".png", ".json"):
                    path = Path(folder) / (stem + suffix)
                    path.write_text("x", encoding="utf-8")
                    os.utime(path, (now - 100 + index, now - 100 + index))
            _prune_error_screenshots(folder, keep=2)
            names = sorted(path.name for path in Path(folder).iterdir())
            self.assertEqual(
                ["failure_1.json", "failure_1.png", "failure_2.json", "failure_2.png"],
                names,
            )

    def test_log_export_includes_image_and_sidecar_together_within_failure_limit(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            logs = root / "logs"
            error = root / "screenshots" / "error"
            logs.mkdir(parents=True)
            error.mkdir(parents=True)
            (logs / "ok-script.log").write_text("ERROR sample\n", encoding="utf-8")
            now = time.time()
            for index in range(ERROR_SCREENSHOT_LIMIT + 2):
                stem = f"failure_{index:02d}"
                png = error / (stem + ".png")
                sidecar = error / (stem + ".json")
                png.write_bytes(b"\x89PNG" + b"x" * 100)
                sidecar.write_text(json.dumps({"index": index}), encoding="utf-8")
                os.utime(png, (now - 1000 + index, now - 1000 + index))
                os.utime(sidecar, (now - 1000 + index, now - 1000 + index))
            result = build_log_archive(
                root / "export.zip",
                [(logs, "logs")],
                [(root / "screenshots", "screenshots")],
                max_bytes=1_000_000,
            )
            with zipfile.ZipFile(result.path) as archive:
                names = set(archive.namelist())
                manifest = archive.read("export_info.txt").decode("utf-8")
            error_names = sorted(name for name in names if name.startswith("screenshots/error/"))
            self.assertEqual(ERROR_SCREENSHOT_LIMIT * 2, len(error_names))
            self.assertEqual(ERROR_SCREENSHOT_LIMIT, sum(name.endswith(".png") for name in error_names))
            self.assertEqual(ERROR_SCREENSHOT_LIMIT, sum(name.endswith(".json") for name in error_names))
            for name in error_names:
                stem = name.rsplit(".", 1)[0]
                self.assertIn(stem + ".png", names)
                self.assertIn(stem + ".json", names)
            self.assertIn("error screenshot: screenshots/error/failure_09.png", manifest)
            self.assertIn("error diagnostic: screenshots/error/failure_09.json", manifest)
            self.assertNotIn("failure_00.png", manifest)


if __name__ == "__main__":
    unittest.main()
