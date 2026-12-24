import unittest
import logging
from pathlib import Path

import cv2
import numpy as np
from ok import Box
from onnxocr.onnx_paddleocr import ONNXPaddleOcr

from src.estate import ASSIST, ONE_KEY, REPORT, UNKNOWN
from src.estate_reader import (ASSIST_BUTTON_OFFSET, ASSIST_BUTTON_REGION, ONE_KEY_REGION,
                               REPORT_TITLE_REGION, EstateReader, assist_prompt_button,
                               button_point, client, milestone_layout_unknown, numbers)


def box(x, y, name, width=40, height=20):
    return Box(x, y, width, height, 0.95, name)


class TestEstateReaderHelpers(unittest.TestCase):
    def test_client_normalizes_16_9_and_refuses_other_aspects(self):
        self.assertEqual(client(np.zeros((720, 1280, 3), dtype=np.uint8)).shape[:2], (1080, 1920))
        self.assertEqual(client(np.zeros((1440, 2560, 3), dtype=np.uint8)).shape[:2], (1080, 1920))
        self.assertIsNone(client(np.zeros((800, 1280, 3), dtype=np.uint8)))
        self.assertIsNone(client(None))

    def test_numbers_require_one_unambiguous_value_in_the_column(self):
        words = [box(100, 150, "33"), box(100, 150, "5")]
        self.assertIsNone(numbers(words, 78, 135, 230, 171))
        self.assertEqual(numbers([box(100, 150, "1,234")], 78, 135, 230, 171), 1234)
        self.assertIsNone(numbers([box(100, 150, "33?")], 78, 135, 230, 171))
        self.assertIsNone(numbers([box(100, 180, "33")], 78, 135, 230, 171))  # wrong row

    def test_button_point_must_be_unique_and_inside_its_region(self):
        target = (317, 96, 428, 129)
        good = box(350, 100, "当前可领取", 60, 16)
        self.assertEqual(button_point([good], "当前可领取", target), (380, 108))
        self.assertIsNone(button_point([good, box(352, 101, "当前可领取", 60, 16)],
                                       "当前可领取", target))
        self.assertIsNone(button_point([box(10, 10, "当前可领取")], "当前可领取", target))
        self.assertIsNone(button_point([good], "当前可领取收益", target))

    def test_mid_rearrange_milestone_panel_is_never_readable(self):
        self.assertTrue(milestone_layout_unknown([box(30, 250, "里程碑")]))
        self.assertFalse(milestone_layout_unknown([box(30, 250, "里程碑"), box(90, 380, "可获得奖励")]))
        self.assertFalse(milestone_layout_unknown([box(30, 250, "里程碑"), box(90, 300, "某一行")]))

    def test_assist_prompt_button_is_derived_from_its_unique_text_box(self):
        prompt = box(1572, 156, "协助完成,可领取奖励", width=204, height=25)
        expected = (round(1572 + 204 * ASSIST_BUTTON_OFFSET), round(156 + 12.5))
        self.assertEqual(assist_prompt_button([prompt]), expected)
        left, top, right, bottom = ASSIST_BUTTON_REGION
        self.assertTrue(left < expected[0] < right and top < expected[1] < bottom)
        for name in ("协助完成，可领取奖励", "协助完成可领取奖励", "协助完成, 可领取奖励"):
            with self.subTest(name=name):
                self.assertEqual(assist_prompt_button([box(1572, 156, name, 204, 25)]), expected)
        self.assertEqual(
            assist_prompt_button([box(1574, 159, "协助完成,可领取奖励", 202, 20)]),
            (1841, 169),
        )
        self.assertIsNone(assist_prompt_button([]))
        self.assertIsNone(assist_prompt_button([prompt, box(1574, 156, "协助完成,可领取奖励", 204, 25)]))
        self.assertIsNone(assist_prompt_button([box(1572, 156, "协助完成,可领取", 160, 25)]))
        self.assertIsNone(assist_prompt_button([box(1400, 156, "协助完成,可领取奖励", 204, 25)]))


class TestEstateReaderRead(unittest.TestCase):
    def test_read_keeps_geometry_after_client_normalization(self):
        class Task:
            def next_frame(self):
                return np.zeros((720, 1280, 3), dtype=np.uint8)

            def ocr(self, **kwargs):
                return []

        reader = EstateReader(Task())

        reader.read()

        self.assertEqual(reader.last_geometry.client_size, (1280, 720))
        self.assertEqual(reader.last_geometry.content_rect, (0, 0, 1280, 720))


class StubReader(EstateReader):
    """EstateReader whose OCR results are supplied per scan region."""

    def __init__(self, scans):
        super().__init__(object())
        self.scans = scans

    def _scan(self, image, x, y, right, bottom, zoom=2, pad=False):
        return list(self.scans.get((x, y, right, bottom), []))


class TestEstateReaderAssistReport(unittest.TestCase):
    def read(self, scans):
        return StubReader(scans).read(np.zeros((1080, 1920, 3), dtype=np.uint8))

    def test_assist_report_is_recognized_with_its_unique_one_key_button(self):
        reading = self.read({
            REPORT_TITLE_REGION: [box(890, 216, "协助报告", 130, 46)],
            ONE_KEY_REGION: [box(1176, 971, "一键协助", 90, 35)],
        })
        self.assertEqual(reading.view.page, REPORT)
        self.assertEqual(reading.buttons, {ONE_KEY: (1221, 988)})
        self.assertEqual(reading.reason, "")

    def test_ambiguous_one_key_button_is_reported_as_none(self):
        reading = self.read({
            REPORT_TITLE_REGION: [box(890, 216, "协助报告", 130, 46)],
            ONE_KEY_REGION: [box(1176, 971, "一键协助", 90, 35),
                             box(1180, 971, "一键协助", 90, 35)],
        })
        self.assertEqual(reading.view.page, REPORT)
        self.assertIsNone(reading.buttons[ONE_KEY])

    def test_page_without_the_report_title_is_not_the_assist_report(self):
        reading = self.read({})
        self.assertEqual(reading.view.page, UNKNOWN)
        self.assertEqual(reading.reason, "page_unrecognized")

    def test_real_assist_reference_frames_produce_the_calibrated_points(self):
        root = Path(__file__).resolve().parents[1]
        prompt_frame = cv2.imread(str(root / "ok_templates" / "58.png"))
        report_frame = cv2.imread(str(root / "ok_templates" / "59.png"))
        if prompt_frame is None or report_frame is None:
            self.skipTest("local ok_templates/58.png and 59.png fixtures are unavailable")
        previous_disable_level = logging.root.manager.disable
        self.addCleanup(logging.disable, previous_disable_level)
        logging.disable(logging.CRITICAL)
        engine = ONNXPaddleOcr(use_angle_cls=False, logger=logging.getLogger("silent"))

        class Task:
            def ocr(self, frame=None, threshold=0.75, **kwargs):
                result = engine.ocr(frame, det=True, rec=True, cls=False)
                found = []
                for corners, (text, score) in (result[0] if result else []):
                    if score < threshold:
                        continue
                    xs = [float(point[0]) for point in corners]
                    ys = [float(point[1]) for point in corners]
                    found.append(Box(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys),
                                     float(score), str(text)))
                return found

        reader = EstateReader(Task(), 0.75)
        prompt = reader.read(prompt_frame)
        self.assertEqual(prompt.view.page, "ESTATE")
        self.assertIn(ASSIST, prompt.buttons)
        self.assertTrue(1810 < prompt.buttons[ASSIST][0] < 1870)
        self.assertTrue(150 < prompt.buttons[ASSIST][1] < 190)
        report = reader.read(report_frame)
        self.assertEqual(report.view.page, REPORT)
        self.assertIn(ONE_KEY, report.buttons)
        self.assertTrue(1176 <= report.buttons[ONE_KEY][0] <= 1262)
        self.assertTrue(971 <= report.buttons[ONE_KEY][1] <= 1005)


if __name__ == "__main__":
    unittest.main()
