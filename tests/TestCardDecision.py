"""Regression guards for the explicit classic / E_s strategy boundary."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from src.cardgame import decision


class StrategyDecisionTests(unittest.TestCase):
    def test_play_defaults_to_classic_and_only_uses_es_when_enabled(self):
        cards, state, need = ["sentinel-cards"], {"sentinel": "state"}, 17
        with patch.object(decision.strategy, "plan", return_value="classic") as classic, \
                patch.object(decision.es_play, "choose", return_value="es") as es:
            self.assertEqual(decision.choose_play(cards, state, need), "classic")
            classic.assert_called_once_with(cards, state, need)
            es.assert_not_called()

            classic.reset_mock()
            self.assertEqual(
                decision.choose_play(cards, state, need, enhanced=True), "es")
            es.assert_called_once_with(cards, state, need)
            classic.assert_not_called()

    def test_shop_mode_requires_the_explicit_switch(self):
        for cur_round in (None, "", "1/14", "7/14", "13/14"):
            with self.subTest(cur_round=cur_round):
                self.assertEqual(
                    decision.shop_mode(False, cur_round), decision.CLASSIC)

    def test_shop_mode_accepts_only_complete_rounds_one_through_thirteen(self):
        for n in (1, 7, 13):
            with self.subTest(n=n):
                self.assertEqual(
                    decision.shop_mode(True, f"{n}/14"), decision.ES)
        for cur_round in (None, "", "0/14", "14/14", "15/14", "1/15",
                          "1/140", "01/14", "1/14 extra", "1/14\n", " 1/14 ", 1):
            with self.subTest(cur_round=cur_round):
                self.assertEqual(
                    decision.shop_mode(True, cur_round), decision.CLASSIC)


if __name__ == "__main__":
    unittest.main()
