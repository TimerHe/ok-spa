import unittest

import numpy as np
from ok import Box

from src.estate_reader import (EstateReader, button_point, client,
                               milestone_layout_unknown, numbers)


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


if __name__ == "__main__":
    unittest.main()
