"""Integration guardrails for the opt-in E_s shop transaction flow."""

import unittest
from unittest import mock

from src.cardgame import shop
from src.cardgame.runner import CardGameRunner


def ready_lines(count, slots=3):
    return [
        {"t": "桌边服务", "cx": 950, "cy": 110},
        {"t": "下一回合", "cx": 1203, "cy": 967},
        {"t": f"知情者{count}/{slots}", "cx": 350, "cy": 210},
        {"t": "更换", "cx": 748, "cy": 967},
    ]


class FakeRunner:
    def __init__(self, money=20, allow_sell=True, balance_ok=True):
        self.money = money
        self.allow_sell = allow_sell
        self.balance_ok = balance_ok
        self.experimental_strategy = True
        self.st = {
            "cur_round": "1/14",
            "slots": 3,
            "knowers": [{"id": "crown", "name": "加冕"}],
            "levels": {},
            "owned": ["加冕"],
        }
        self.clicks = []
        self.logs = []
        self.saves = 0
        self._last_frame = None

    def _look(self):
        return ready_lines(len(self.st["knowers"]), self.st["slots"])

    def _stable_money(self):
        return self.money

    def _settled_balance(self, expected):
        if not self.balance_ok:
            return None
        self.money = expected
        return expected

    def _balance_click(self, x, y, before, expected, *, name, attempts=2):
        return CardGameRunner._balance_click(
            self, x, y, before, expected, name=name, attempts=attempts
        )

    def _click(self, x, y, delay=0.0):
        self.clicks.append((x, y, delay))

    def _log(self, *args):
        self.logs.append(args)

    def _save_state(self):
        self.saves += 1


class EsShopTests(unittest.TestCase):
    ITEMS = [{"name": "加冕", "price": 5, "desc": "计分时 +1", "why": "test"}]

    @mock.patch("src.cardgame.shop._parse_slot", return_value=ITEMS[0])
    @mock.patch("src.cardgame.es_value.ValueShop.choose")
    def test_reroll_verifies_the_discounted_balance(self, choose, _parse):
        runner = FakeRunner(money=20)
        choose.side_effect = [("reroll", None, None), ("leave", None, None)]
        self.assertTrue(shop.CardGameShop(runner).run([]))
        self.assertEqual(runner.clicks, [(748, 967, 0.35)])
        self.assertEqual(runner.money, 16)
        self.assertEqual(choose.call_args_list[0].kwargs["allow_sell"], True)
        self.assertEqual(choose.call_args_list[1].args[1], 1)

    @mock.patch("src.cardgame.shop._parse_slot", return_value=ITEMS[0])
    @mock.patch("src.cardgame.es_value.ValueShop.choose", return_value=("reroll", None, None))
    def test_unconfirmed_reroll_stops_before_a_second_click(self, _choose, _parse):
        runner = FakeRunner(money=20, balance_ok=False)
        self.assertFalse(shop.CardGameShop(runner).run([]))
        self.assertEqual(runner.clicks, [(748, 967, 0.35)])

    @mock.patch("src.cardgame.shop._parse_slot", return_value=ITEMS[0])
    @mock.patch("src.cardgame.es_value.ValueShop.choose", return_value=("swap", 0, 0))
    def test_selling_switch_blocks_the_swap_before_any_click(self, _choose, _parse):
        runner = FakeRunner(allow_sell=False)
        self.assertTrue(shop.CardGameShop(runner).run([]))
        self.assertEqual(runner.clicks, [])
        self.assertEqual(len(runner.st["knowers"]), 1)

    @mock.patch("src.cardgame.shop._parse_slot", return_value=ITEMS[0])
    @mock.patch("src.cardgame.es_value.ValueShop.choose")
    def test_purchase_records_the_knower_only_after_the_balance_matches(self, choose, _parse):
        runner = FakeRunner(money=20)
        choose.side_effect = [("buy", 0, None), ("leave", None, None)]
        self.assertTrue(shop.CardGameShop(runner).run([]))
        self.assertEqual(runner.clicks, [(857, 476, 0.35)])
        self.assertEqual(runner.money, 15)
        self.assertEqual(len(runner.st["knowers"]), 2)
        self.assertEqual(runner.st["owned"], ["加冕", "加冕"])
        self.assertIsNone(runner.st["pending"])

    @mock.patch("src.cardgame.shop._parse_slot", return_value=ITEMS[0])
    @mock.patch("src.cardgame.es_value.ValueShop.choose", return_value=("buy", 0, None))
    def test_failed_purchase_keeps_pending_for_recovery_and_does_not_append(self, _choose, _parse):
        runner = FakeRunner(money=20, balance_ok=False)
        self.assertFalse(shop.CardGameShop(runner).run([]))
        self.assertEqual(len(runner.clicks), 1)
        self.assertEqual(len(runner.st["knowers"]), 1)
        self.assertEqual(runner.st["pending"]["name"], "加冕")
        self.assertEqual(runner.st["owned"], ["加冕"])


if __name__ == "__main__":
    unittest.main()
