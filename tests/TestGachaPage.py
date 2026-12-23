import unittest

from src.gacha_page import UNKNOWN, _number, display_event_rows, display_pool_rows, pity_text
from src.ui_text import tr as _tr


def pool_stats(status="ok", current=3, hard=80, average=62.5):
    return {
        "pool_name": "测试池", "pulls": 20, "five_stars": 2, "up_five_stars": 1,
        "four_stars": 5, "status": status, "current_pity": current,
        "hard_pity": hard, "average_five_stars": average,
    }


class GachaPageFormattingTest(unittest.TestCase):
    def test_average_keeps_two_decimals(self):
        self.assertEqual(_number(62.5), "62.50")
        self.assertEqual(_number(0), "0.00")
        self.assertEqual(_number(None), UNKNOWN)

    def test_pity_never_presents_missing_history_as_exact(self):
        self.assertEqual(pity_text(pool_stats(status="empty")), UNKNOWN)
        self.assertEqual(pity_text(pool_stats(status="invalid")), _tr("记录异常", "Invalid records"))
        self.assertEqual(
            pity_text(pool_stats(status="lower_bound", current=40)),
            _tr("≥{n}（缺更早记录）", "≥{n} (earlier history may be missing)").format(n=40),
        )

    def test_pity_shows_hard_limit_and_debut_completion(self):
        self.assertEqual(pity_text(pool_stats(status="ok", current=3, hard=80)), "3 / 80")
        self.assertEqual(pity_text(pool_stats(status="ok", current=0, hard=None)), "0")
        self.assertEqual(
            pity_text(pool_stats(status="debut_limit", current=0, hard=50)),
            _tr("0 / 50（已达上限）", "0 / 50 (limit reached)"),
        )

    def test_pool_rows_use_the_formatters(self):
        rows = display_pool_rows({"pools": [pool_stats()]})
        self.assertEqual(
            rows, [["测试池", "20", "2", "1", "5", "3 / 80", "62.50"]],
        )

    def test_event_rows_mark_up_off_rate_and_standard(self):
        events = [
            {"limited": True, "is_up": True, "time": "2026-01-01 00:00:00",
             "pool_name": "UP 池", "name": "角色甲", "item_type": "角色",
             "five_pity": 20, "up_pity": 20},
            {"limited": True, "is_up": False, "time": "2026-01-02 00:00:00",
             "pool_name": "UP 池", "name": "角色乙", "item_type": "角色",
             "five_pity": 80, "up_pity": 80},
            {"limited": False, "is_up": False, "time": "2026-01-03 00:00:00",
             "pool_name": "常驻池", "name": "角色丙", "item_type": "角色",
             "five_pity": 10, "up_pity": None},
        ]
        rows = display_event_rows({"five_star_events": events})
        self.assertEqual(rows[0][4], _tr("UP", "UP"))
        self.assertEqual(rows[1][4], _tr("未UP", "Off-rate"))
        self.assertEqual(rows[2][4], _tr("常驻", "Standard"))
        self.assertEqual(rows[2][6], UNKNOWN)
        self.assertTrue(all(len(row) == 7 for row in rows))


if __name__ == "__main__":
    unittest.main()
