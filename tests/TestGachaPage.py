import unittest

from src.gacha_page import (
    UNKNOWN,
    _number,
    display_event_rows,
    display_pool_rows,
    event_matches,
    event_result_key,
    filter_five_star_events,
    pity_text,
    responsive_columns,
)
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


class GachaResponsiveGridTest(unittest.TestCase):
    def test_grid_uses_the_widest_complete_candidate(self):
        self.assertEqual(
            responsive_columns(1414, 260, (3, 2, 1), spacing=12, preferred_width=300), 3,
        )
        self.assertEqual(
            responsive_columns(834, 236, (5, 3, 2, 1), spacing=10, preferred_width=160), 3,
        )

    def test_unsorted_duplicate_or_oversized_candidates_are_harmless(self):
        self.assertEqual(
            responsive_columns(700, 300, (1, 3, 2, 3, 0, -1), spacing=12, preferred_width=320), 2,
        )
        self.assertEqual(responsive_columns(2000, 10, (8, 6, 4, 2), spacing=0), 8)

    def test_minimum_width_wins_over_preference_and_falls_back_to_one_column(self):
        self.assertEqual(
            responsive_columns(450, 400, (2, 1), spacing=12, preferred_width=160), 1,
        )
        self.assertEqual(responsive_columns(0, 400, (3, 2, 1), spacing=12), 1)


class GachaEventFilterTest(unittest.TestCase):
    def setUp(self):
        self.events = [
            {"pool_id": "2001", "pool_name": "限时剧目·星夜", "name": "星辉旅人",
             "item_type": "角色", "time": "2026-10-03 21:00:00", "limited": True, "is_up": True},
            {"pool_id": "2001", "pool_name": "限时剧目·星夜", "name": "雾都旅人",
             "item_type": "角色", "time": "2026-10-02 20:00:00", "limited": True, "is_up": False},
            {"pool_id": "1002", "pool_name": "常驻星轨", "name": "群星动机",
             "item_type": "动机", "time": "2026-10-01 19:00:00", "limited": False, "is_up": False},
            {"pool_id": "3001", "pool_name": "Motive Banner", "name": "Ｎｉｇｈｔ 星光",
             "item_type": "Motive shard", "time": "2026-09-30 18:00:00",
             "limited": True, "is_up": True},
        ]

    def test_blank_filters_preserve_source_order_and_identity(self):
        result = filter_five_star_events(self.events)
        self.assertEqual(result, self.events)
        self.assertIsNot(result, self.events)
        self.assertEqual(filter_five_star_events(None), [])
        self.assertTrue(all(event_matches(event) for event in self.events))

    def test_search_is_unicode_and_case_insensitive_with_all_terms_required(self):
        # Full-width Latin, case folding, and whitespace normalisation make the
        # search forgiving without changing what is stored or displayed.
        self.assertEqual(
            filter_five_star_events(self.events, query="  night   ＳＨＡＲＤ "),
            [self.events[3]],
        )
        self.assertEqual(
            filter_five_star_events(self.events, query="星夜 旅人"),
            self.events[:2],
        )
        self.assertEqual(filter_five_star_events(self.events, query="星辉"), [self.events[0]])
        self.assertEqual(
            filter_five_star_events(self.events, query="2026-10 动机"),
            [self.events[2]],
        )
        self.assertEqual(filter_five_star_events(self.events, query="星夜 动机"), [])

    def test_pool_and_result_filters_keep_their_meaning(self):
        self.assertEqual(
            filter_five_star_events(self.events, pool_id="2001"), self.events[:2],
        )
        self.assertEqual(
            filter_five_star_events(self.events, result="up"), [self.events[0], self.events[3]],
        )
        self.assertEqual(
            filter_five_star_events(self.events, result="off"), [self.events[1]],
        )
        self.assertEqual(
            filter_five_star_events(self.events, result="standard"), [self.events[2]],
        )
        self.assertEqual(
            filter_five_star_events(self.events, pool_id="2001", result="up"),
            [self.events[0]],
        )
        self.assertEqual([event_result_key(event) for event in self.events], [
            "up", "off", "standard", "up",
        ])

    def test_unknown_pool_or_result_does_not_widen_the_match(self):
        self.assertEqual(filter_five_star_events(self.events, pool_id="9999"), [])
        self.assertEqual(filter_five_star_events(self.events, result="unknown"), [])
        self.assertFalse(event_matches({"limited": False, "is_up": True}, result="up"))


if __name__ == "__main__":
    unittest.main()
