"""Offline tests for the card-game runner.

No game, screen capture or real input is used: ``FakeSession`` implements the
frozen session protocol and advances a deterministic clock on click/sleep.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
from ok.task.exceptions import FinishedException, TaskDisabledException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.cardgame import advise, pilot, runner
from src.cardgame.runner import CardGameExit, CardGameRunner, DISC_BTN, FIX, PLAY_BTN


_ZERO_FRAME = np.zeros((1080, 1920, 3), dtype=np.uint8)


def L(text, cx=500, cy=500, x=None, y=None):
    """One normalized OCR line in 1920x1080 coordinates."""
    return {
        "t": text,
        "x": cx - 20 if x is None else x,
        "y": cy - 12 if y is None else y,
        "cx": cx,
        "cy": cy,
    }


def page(lines=(), on_click=None):
    return {"lines": list(lines), "on_click": on_click}


def hand_cards(n=5, selected=(), prefix=""):
    suits = "MRSF"
    ranks = "AKQJT"
    out = []
    for i in range(n):
        out.append({
            "card": ranks[i] + suits[i % 4],
            "rank_conf": 0.99,
            "suit_conf": 0.99,
            "x": 600 + 100 * i,
            "y": 900 + (0 if prefix else 0),
            "selected": i + 1 in selected,
        })
    return out


class FakeSession:
    """Protocol fake: scripted OCR pages, click handlers, monotonic fake clock."""

    def __init__(self, lines=(), state_dir=None):
        self.state_dir = state_dir
        self.frame = _ZERO_FRAME
        self.clock = 0.0
        self.clicks = []
        self.sleeps = []
        self.logs = []
        self.saves = []
        self.screen_calls = 0
        self.ocr_calls = 0
        self.screen_script = []
        self.ocr_handler = None
        self.unexpected = []
        self.set_page(lines)

    def set_page(self, value, on_click=None):
        if isinstance(value, dict):
            self.current = value
        else:
            self.current = page(value, on_click)

    def screen(self):
        self.screen_calls += 1
        if self.screen_script:
            item = self.screen_script.pop(0)
            if isinstance(item, BaseException):
                raise item
            if callable(item):
                return item()
        return self.frame

    def ocr(self, frame):
        self.ocr_calls += 1
        if self.ocr_handler is not None:
            return self.ocr_handler(frame)
        if isinstance(frame, np.ndarray) and frame.shape == (1080, 1920, 3):
            return [dict(item) for item in self.current["lines"]]
        return []

    def click(self, x, y, delay=0.7):
        assert delay >= 0
        self.clicks.append((x, y, delay))
        self.clock += delay
        handler = self.current.get("on_click")
        if handler is not None:
            handler(self, x, y)

    def sleep(self, seconds):
        assert seconds >= 0
        self.sleeps.append(seconds)
        self.clock += seconds

    def now(self):
        return self.clock

    def log(self, *args):
        self.logs.append(" ".join(str(arg) for arg in args))

    def save(self, frame, tag):
        self.saves.append((tag, getattr(frame, "shape", None)))

    def texts(self):
        return "\n".join(self.logs)


def click_transition(target, expected=None, fallback=None):
    """Return a click handler switching to ``target`` at ``expected`` coords."""
    def handler(fake, x, y):
        if expected is None or (x, y) == expected:
            fake.set_page(target)
        else:
            fake.unexpected.append((x, y))
            if fallback is not None:
                fallback(fake, x, y)
    return handler


class RunnerTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.s = FakeSession(state_dir=self.tmp)

    def new_runner(self, lines=None, *, session=None, **kwargs):
        s = session or self.s
        if lines is not None:
            s.set_page(lines)
        return CardGameRunner(s, **kwargs)


class ConfigAndStateTests(RunnerTestBase):
    def test_constructor_defaults_paths_and_validation(self):
        r = self.new_runner()
        self.assertFalse(r.rewards)
        self.assertEqual(r.mode, "campaign")
        self.assertEqual(r.state_dir, self.tmp)
        self.assertEqual(r.state_path, os.path.join(self.tmp, "state.json"))
        self.assertEqual(r.character_path, os.path.join(self.tmp, "character.json"))
        self.assertTrue(os.path.isdir(self.tmp))
        self.assertEqual(r.st["levels"], {})
        self.assertEqual(r.st["knowers"], [])
        self.assertEqual(r.st["targets"], {})
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.sleeps, [])

        for mode in ("", "endless", "CAMPAIGN"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                CardGameRunner(self.s, mode=mode)
        for kwargs in (
            {"pilot_idle_timeout": -0.1},
            {"idle_timeout": -1},
            {"max_losses": 0},
            {"max_errors": True},
            {"max_transient": -1},
            {"max_character_hops": 0},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                CardGameRunner(self.s, **kwargs)
        with self.assertRaises(TypeError):
            CardGameRunner(object())
        no_dir = FakeSession()
        with self.assertRaises(ValueError):
            CardGameRunner(no_dir)

    def test_explicit_state_path_and_missing_directory_are_supported(self):
        path = os.path.join(self.tmp, "nested", "deeper", "custom-state.json")
        r = CardGameRunner(self.s, state_path=path)
        self.assertTrue(os.path.isdir(os.path.dirname(path)))
        self.assertEqual(r.state_path, os.path.abspath(path))
        self.assertEqual(r.state_dir, os.path.dirname(os.path.abspath(path)))
        self.assertEqual(r.character_path, os.path.join(r.state_dir, "character.json"))

    def test_state_roundtrip_atomic_write_and_new_run_reset(self):
        seed = {
            "levels": {"同族": [60, 4]},
            "knowers": [{"id": "moon", "name": "金月之冠"}],
            "seals": [{"name": "炼金"}],
            "last_discards": 1,
            "max_disc": 4,
            "max_plays": 5,
            "slots": 6,
            "targets": {"5": {"1": 500}},
            "owned": ["金月之冠"],
            "no_face": False,
        }
        state_path = os.path.join(self.tmp, "state.json")
        with open(state_path, "w", encoding="utf-8-sig") as f:
            json.dump(seed, f, ensure_ascii=False)
        with open(os.path.join(self.tmp, "character.json"), "w", encoding="utf-8") as f:
            json.dump({"no_face": True}, f)

        r = self.new_runner()
        self.assertEqual(r.st["levels"], {"同族": [60, 4]})
        self.assertEqual(r.st["last_discards"], 1)
        r._new_run()

        self.assertEqual(r.st["levels"], {})
        self.assertEqual(r.st["knowers"], [])
        self.assertEqual(r.st["seals"], [])
        self.assertEqual(r.st["last_discards"], 3)
        self.assertEqual(r.st["max_disc"], 4)
        self.assertEqual(r.st["max_plays"], 5)
        self.assertEqual(r.st["slots"], 6)
        self.assertEqual(r.st["targets"], {"5": {"1": 500}})
        self.assertIs(r.st["no_face"], True)
        self.assertNotIn("owned", r.st)
        with open(state_path, encoding="utf-8") as f:
            stored = json.load(f)
        self.assertEqual(stored["targets"], {"5": {"1": 500}})
        self.assertEqual(stored["levels"], {})
        self.assertIs(stored["no_face"], True)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["character.json", "state.json"])

        reloaded = CardGameRunner(FakeSession(state_dir=self.tmp))
        self.assertEqual(reloaded.st["targets"], {"5": {"1": 500}})
        self.assertEqual(reloaded.st["max_plays"], 5)
        self.assertIs(reloaded.st["no_face"], True)

    def test_corrupt_state_and_character_files_are_reported(self):
        with open(os.path.join(self.tmp, "state.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
        with self.assertRaisesRegex(CardGameExit, "状态文件无法读取"):
            CardGameRunner(self.s)
        os.unlink(os.path.join(self.tmp, "state.json"))
        with open(os.path.join(self.tmp, "character.json"), "w", encoding="utf-8") as f:
            f.write("[]")
        r = CardGameRunner(self.s)
        with self.assertRaisesRegex(CardGameExit, "角色规则文件格式错误"):
            r._new_run()


class CampaignSafetyTests(RunnerTestBase):
    def test_stuck_loss_cannot_cycle_between_claim_and_retry(self):
        self.s.set_page([L("领取奖励", 840, 760), L("跳过", 706, 989),
                         L("重新挑战", 700, 900), L("竞秘失败"), L("5/300", 1600, 80)])
        runner = self.new_runner(rewards=True, mode="campaign", max_losses=5)
        with self.assertRaises(CardGameExit):
            runner.run()
        self.assertEqual(self.s.clicks, [(840.0, 760.0, 0.0)])
        self.assertIn("过场未确认", self.s.texts())
        self.assertTrue(self.s.saves)
        with self.assertRaises(CardGameExit):
            runner._click(700, 900)
        self.assertEqual(len(self.s.clicks), 1)

    def test_unreadable_balance_skips_without_claiming(self):
        self.s.set_page([L("领取奖励", 840, 760), L("跳过", 706, 989)])
        runner = self.new_runner(rewards=True, mode="single")
        with self.assertRaisesRegex(CardGameExit, "过场未确认"):
            runner.run()
        self.assertIsNotNone(runner._unconfirmed)
        self.assertEqual(self.s.sleeps, [0.12] * 19)
        self.assertEqual(self.s.clicks, [(706.0, 989.0, 0.0)])
        self.assertIsNone(CardGameRunner._stamina([L("20/300", 1600, 80), L("2/300", 1600, 80)]))

    def test_balance_must_stay_stable_until_claim(self):
        for values in ([], ["4/300"], ["5/300", "4/300"], ["6/300"]):
            with self.subTest(values=values):
                base = [L("领取奖励", 840, 760), L("跳过", 706, 989)]
                pages = [base + [L("5/300", 1600, 80)], base + [L(v, 1600, 80) for v in values]]
                self.s.ocr_handler = lambda _: pages.pop(0)
                with self.assertRaisesRegex(CardGameExit, "行程读数变化"):
                    self.new_runner(rewards=True).run()
                self.assertEqual(self.s.clicks, [])

    def test_loading_then_missing_label_does_not_authorize_retry(self):
        self.s.set_page([L("挑战", *FIX["挑战"])], click_transition(page([L("加载中")])))
        with self.assertRaisesRegex(CardGameExit, "过场未确认"):
            self.new_runner().run()
        self.assertEqual(len(self.s.clicks), 1)

    def test_control_reappearing_after_deadline_cannot_authorize_retry(self):
        start = [L("开始竞秘", 1500, 900)]
        self.s.ocr_handler = lambda _: [] if self.s.clicks and self.s.clock <= .12 else start
        runner = self.new_runner()
        runner._look()
        with self.assertRaisesRegex(CardGameExit, "过场未确认"):
            runner._campaign_click(*FIX["开始竞秘"], wait=.1, action="开始竞秘", retry=True)
        self.assertEqual(len(self.s.clicks), 1)

    def test_start_retry_uses_actual_label_and_not_nearest_text(self):
        self.s.set_page([L("开始竞秘", 1500, 900), L("其他", *FIX["开始竞秘"])])
        with self.assertRaisesRegex(CardGameExit, "过场未确认"):
            self.new_runner().run()
        self.assertEqual([c[:2] for c in self.s.clicks], [FIX["开始竞秘"]] * 2)

    def test_no_retry_after_control_moves_or_purchase_prompt_appears(self):
        for changed in ([L("挑战", 100, 100)], [L("挑战", *FIX["挑战"]), L("购买")]):
            session = FakeSession(state_dir=self.tmp)
            session.set_page([L("挑战", *FIX["挑战"])], click_transition(page(changed)))
            with self.assertRaisesRegex(CardGameExit, "过场未确认"):
                CardGameRunner(session).run()
            self.assertEqual(len(session.clicks), 1)

    def test_unconfirmed_survives_reset_and_cannot_be_overwritten(self):
        runner = self.new_runner([L("领取奖励", 840, 760), L("跳过", 706, 989)])
        runner._look()
        with self.assertRaisesRegex(CardGameExit, "过场未确认"):
            runner._campaign_click(840, 760, action="领取奖励", retry=True)
        previous = runner._unconfirmed
        runner._new_run()
        with self.assertRaisesRegex(CardGameExit, "过场未确认"):
            runner._campaign_click(706, 989, action="跳过")
        self.assertIs(runner._unconfirmed, previous)
        self.assertEqual(len(self.s.clicks), 1)

    def test_stuck_continue_retries_only_once(self):
        self.s.set_page([L("点击空白处继续", *FIX["继续"])])
        with self.assertRaisesRegex(CardGameExit, "过场未确认"):
            self.new_runner().run()
        self.assertEqual(len(self.s.clicks), 2)

    def test_settlement_retries_once_when_unconfirmed(self):
        self.s.set_page([L("红藤尽头"), L("结算", *FIX["结算"])])
        with self.assertRaisesRegex(CardGameExit, "过场未确认"):
            self.new_runner().run()
        self.assertEqual(len(self.s.clicks), 2)

    def test_template_54_summary_keeps_table_labels_but_clicks_settlement(self):
        self.s.set_page([
            L("[秘密线索]获得", 1376, 458),
            L("竞秘成功", 447, 521),
            L("胜利奖励", 1314, 505),
            L("剩余出牌次数", 1335, 535),
            L("回合14/14", 444, 575),
            L("结算", *FIX["结算"]),
            L("红藤尽头", 1219, 970),
        ])
        r = self.new_runner(mode="pilot")
        r.st["cur_round"] = "14/14"
        self.assertEqual(r.run(), "idle")
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.texts().count("胜利 14/14"), 0)
        self.assertEqual(self.s.texts().count("交回推关流程"), 1)

        with self.assertRaisesRegex(CardGameExit, "过场未确认"):
            self.new_runner().run()
        self.assertEqual([click[:2] for click in self.s.clicks], [FIX["结算"]])

    def test_12_round_summary_handed_back_even_if_ocr_misses_one_control(self):
        # Actual OCR from a 12/12 红藤尽头 summary: the reward title was
        # misread ("小胜利奖动"), but the settlement button and the end label
        # were readable.  Neither control alone may let the stale table labels
        # send the pilot back to clicking the table's old reward position.
        base = [
            L("[秘密线索]获得", 1360, 458),
            L("竞秘成功", 447, 521),
            L("小胜利奖动", 1314, 505),
            L("剩余出牌次数", 1335, 535),
            L("回合12/12", 444, 575),
            L("额外线索（最高5）", 1345, 565),
        ]
        for missing in ("结算", "红藤尽头"):
            with self.subTest(missing=missing):
                session = FakeSession(state_dir=tempfile.mkdtemp(dir=self.tmp))
                summary = base + [
                    line for label, line in (
                        ("结算", L("结算", *FIX["结算"])),
                        ("红藤尽头", L("红藤尽头", 1219, 970)),
                    ) if label != missing
                ]
                session.set_page(page(summary, on_click=lambda *_:
                    self.fail("终局摘要被当成桌内奖励并点击")))
                r = CardGameRunner(session, mode="pilot", pilot_idle_timeout=2.0)
                r.st["cur_round"] = "12/12"
                self.assertEqual(r.run(), "idle")
                self.assertEqual(session.clicks, [])
                self.assertEqual(session.texts().count("胜利 12/12"), 0)
                self.assertEqual(session.texts().count("交回推关流程"), 1)

    def test_character_selection_uses_continue_game_before_win_labels(self):
        selection = page([
            L("红藤秘弈", 145, 49),
            L("关卡选择", 159, 76),
            L("难度VII", 1492, 157),
            L("红藤尽头", 1769, 157),
            L("竞秘奖励", 1510, 781),
            L("结算", 1556, 989),
            L("继续游戏", 1776, 989),
        ])
        selection["on_click"] = click_transition(
            page([L("准备出牌", 960, 500)]), expected=(1776.0, 989.0))
        self.s.set_page(selection)
        r = self.new_runner(mode="campaign")
        state = {"last": None, "losses": 0, "tried": False}
        self.assertIsNone(r._campaign_body(state))
        self.assertEqual(self.s.clicks, [(1776.0, 989.0, 0.0)])
        self.assertEqual(self.s.unexpected, [])

    def test_character_selection_waiting_for_continue_does_not_click_win_labels(self):
        self.s.set_page([
            L("关卡选择", 159, 76), L("红藤尽头", 1769, 157),
            L("结算", 1556, 989),
        ])
        r = self.new_runner(mode="campaign")
        with self.assertRaisesRegex(CardGameExit, "选关界面未识别继续游戏"):
            r._campaign_body({"last": None, "losses": 0, "tried": False})
        self.assertEqual(self.s.clicks, [])

    def test_rewards_false_skips_claim_and_single_ends_after_skip(self):
        self.s.set_page([L("领取奖励", 840, 760), L("跳过", 706, 989)],
                        click_transition(page([L("重新挑战"), L("退出")])))
        r = self.new_runner(rewards=False, mode="single")
        self.assertEqual(r.run(), "single_done")
        self.assertEqual(self.s.clicks, [(706.0, 989.0, 0.0)])
        self.assertIn("跳过领奖", self.s.texts())
        self.assertNotIn((840.0, 760.0, 0.0), self.s.clicks)
        self.assertEqual(self.s.sleeps, [0.12] * 2)
        self.assertIsNone(r._unconfirmed)

    def test_rewards_true_claims_once_then_single_returns_after_settlement(self):
        after_claim = page([L("重新挑战", 700, 900), L("退出", 900, 900)])
        reward_page = page([L("领取奖励", 840, 760), L("跳过", 706, 989), L("5/300", 1600, 80)])
        reward_page["on_click"] = click_transition(after_claim, expected=(840.0, 760.0))
        self.s.set_page(reward_page)
        r = self.new_runner(rewards=True, mode="single")
        self.assertEqual(r.run(), "single_done")
        self.assertEqual(self.s.clicks, [(840.0, 760.0, 0.0)])
        # One preflight balance check and two receipt frames.
        self.assertEqual(self.s.sleeps, [0.12] * 3)
        self.assertIn("尝试领取奖励", self.s.texts())
        self.assertEqual(self.s.unexpected, [])

    def test_rewards_true_does_not_claim_below_five_stamina(self):
        self.s.set_page([
            L("竞秘失败", 960, 300), L("4/300", 1600, 80),
            L("重新挑战", 700, 900), L("领取奖励", 840, 760), L("跳过", 706, 989),
        ])
        r = self.new_runner(rewards=True, mode="single")
        self.assertEqual(r.run(), "single_done")
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.sleeps, [])
        self.assertNotIn("尝试领取奖励", self.s.texts())

    def test_reward_claim_refill_popup_is_cancelled_and_never_confirmed(self):
        popup = page([
            L("购买铁币", 960, 400), L("确认", 700, 900),
            L("取消", 788, 763),
        ])
        reward_page = page([
            L("领取奖励", 840, 760), L("跳过", 706, 989),
            L("5/300", 1600, 80),
        ])
        done = page([L("重新挑战"), L("退出")])

        def on_click(fake, x, y):
            if (x, y) == (840.0, 760.0):
                fake.set_page(popup)
            elif (x, y) == (788.0, 763.0):
                fake.set_page(reward_page)
            elif (x, y) == (706.0, 989.0):
                fake.set_page(done)
            else:
                fake.unexpected.append((x, y))

        reward_page["on_click"] = on_click
        popup["on_click"] = on_click
        self.s.set_page(reward_page)
        r = self.new_runner(rewards=True, mode="single")
        self.assertEqual(r.run(), "single_done")
        self.assertEqual(self.s.clicks, [
            (840.0, 760.0, 0.0),  # one claim attempt
            (788.0, 763.0, 0.0),  # popup: cancel only
            (706.0, 989.0, 0.0),  # tried=True: skip without a second claim
        ])
        self.assertEqual(self.s.unexpected, [])
        self.assertTrue(any("取消补充，不购买" in log for log in self.s.logs))
        self.assertFalse(any((x, y) == (700.0, 900.0) for x, y, _ in self.s.clicks))
        # Both the reward popup and its cancel transition are observed before
        # the old timeout budget, so no blind animation delay is needed.
        self.assertEqual(self.s.sleeps, [0.12] * 7)

    def test_refill_popup_without_cancel_stops_and_clicks_nothing(self):
        for words in (
            ["补充", "确认", "购买"],
            ["行程不足", "购买铁币"],
            ["铁币不足", "确认"],
        ):
            with self.subTest(words=words):
                s = FakeSession([L(word, 800, 700) for word in words], state_dir=self.tmp)
                r = CardGameRunner(s, rewards=True)
                with self.assertRaisesRegex(CardGameExit, "未识别取消，不购买"):
                    r.run()
                self.assertEqual(s.clicks, [])
                self.assertEqual(s.sleeps, [])

    def test_tried_refill_popup_after_reward_only_cancels(self):
        popup = page([L("购买", 960, 400), L("取消", 788, 763), L("确认", 700, 900)])
        reward_page = page([L("领取奖励", 840, 760), L("跳过", 706, 989), L("5/300", 1600, 80)])
        done = page([L("重新挑战"), L("退出")])

        def on_click(fake, x, y):
            if (x, y) == (840.0, 760.0):
                fake.set_page(popup)
            elif (x, y) == (788.0, 763.0):
                fake.set_page(reward_page)
            elif (x, y) == (706.0, 989.0):
                fake.set_page(done)
            else:
                fake.unexpected.append((x, y))

        reward_page["on_click"] = on_click
        popup["on_click"] = on_click
        self.s.set_page(reward_page)
        r = self.new_runner(rewards=True, mode="single")
        self.assertEqual(r.run(), "single_done")
        self.assertEqual(self.s.clicks, [(840.0, 760.0, 0.0), (788.0, 763.0, 0.0), (706.0, 989.0, 0.0)])
        self.assertEqual(self.s.unexpected, [])

    def test_red_vine_end_only_uses_fixed_settle_button(self):
        end_page = page([L("红藤尽头", 400, 300), L("结算", 900, 800)])
        settlement = page([
            L("竞秘失败", 960, 300), L("重新挑战", 700, 900),
            L("领取奖励", 840, 760), L("跳过", 706, 989),
        ])
        end_page["on_click"] = click_transition(settlement, expected=(699.0, 969.0))
        self.s.set_page(end_page)
        r = self.new_runner(rewards=False, mode="single")
        self.assertEqual(r.run(), "single_done")
        self.assertEqual(self.s.clicks, [(699.0, 969.0, 0.0)])
        self.assertFalse(any((x, y) == (400.0, 300.0) for x, y, _ in self.s.clicks))
        self.assertEqual(self.s.unexpected, [])
        self.assertIn("通关，点结算", self.s.texts())

    def test_red_vine_end_without_settle_button_stops_without_any_click(self):
        # The fixed settle button must be visible; the big logo text alone is
        # not something to click.  No reward/skip OCR here, so a static fake
        # page cannot advance and the runner must time out without any input.
        self.s.set_page([L("红藤尽头", 400, 300), L("非结算提示", 500, 500)])
        r = self.new_runner(
            rewards=False, mode="campaign", pilot_idle_timeout=1.0,
            idle_timeout=3.0, max_character_hops=2,
        )
        with self.assertRaisesRegex(CardGameExit, "长时间无进展|长时间无可操作按钮"):
            r.run()
        self.assertEqual(self.s.clicks, [])
        self.assertNotIn("尝试领取奖励", self.s.texts())

    def test_settlement_page_missing_buttons_is_a_safe_stop(self):
        self.s.set_page([L("领取奖励", 840, 760)])  # neither retry nor skip
        r = self.new_runner(mode="campaign")
        with self.assertRaisesRegex(CardGameExit, "结算按钮未确认"):
            r.run()
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.sleeps, [])


class ExceptionAndRetryTests(RunnerTestBase):
    def test_task_cancellation_is_terminal_not_a_retryable_error(self):
        for error_type in (TaskDisabledException, FinishedException):
            with self.subTest(error=error_type.__name__):
                self.s = FakeSession(state_dir=self.tmp)
                error = error_type()
                self.s.screen_script = [error]
                runner = self.new_runner(mode="campaign")
                with self.assertRaises(error_type) as caught:
                    runner.run()
                self.assertIs(caught.exception, error)
                self.assertEqual(self.s.screen_calls, 1)
                self.assertEqual(self.s.sleeps, [])
                self.assertEqual(self.s.clicks, [])
                self.assertFalse(any("异常" in log for log in self.s.logs))
                self.assertEqual(len(self.s.logs), 1)  # only the normal start banner

    def test_stop_exception_is_propagated_by_campaign_without_retry(self):
        err = CardGameExit("F8 停止")
        self.s.screen_script = [err]
        r = self.new_runner(mode="campaign")
        with self.assertRaises(CardGameExit) as ctx:
            r.run()
        self.assertIs(ctx.exception, err)
        self.assertEqual(self.s.screen_calls, 1)
        self.assertEqual(self.s.sleeps, [])
        self.assertEqual(self.s.clicks, [])

    def test_stop_exception_is_propagated_by_pilot(self):
        err = CardGameExit("用户已停止")
        self.s.screen_script = [err]
        r = self.new_runner(mode="pilot")
        with self.assertRaises(CardGameExit) as ctx:
            r.run()
        self.assertIs(ctx.exception, err)
        self.assertEqual(self.s.clicks, [])

    def test_transient_focus_error_retries_then_handles_page(self):
        self.s.screen_script = [CardGameExit("鼠标被占用"), CardGameExit("窗口未激活")]
        self.s.set_page([L("领取奖励", 840, 760), L("跳过", 706, 989)],
                        click_transition(page([L("重新挑战"), L("退出")])))
        r = self.new_runner(mode="single")
        self.assertEqual(r.run(), "single_done")
        self.assertEqual(self.s.clicks, [(706.0, 989.0, 0.0)])
        self.assertEqual(self.s.sleeps, [1.5, 1.5] + [0.12] * 2)
        self.assertTrue(any("重试" in log for log in self.s.logs))

    def test_transient_focus_errors_stop_after_limit(self):
        self.s.frame = _ZERO_FRAME
        self.s.screen_script = [CardGameExit("鼠标被占用")] * 3
        r = self.new_runner(mode="single", max_transient=2)
        with self.assertRaisesRegex(CardGameExit, "一直无法切到前台"):
            r.run()
        self.assertEqual(self.s.screen_calls, 3)
        self.assertEqual(self.s.sleeps, [1.5, 1.5])
        self.assertEqual(self.s.clicks, [])

    def test_wrong_frame_size_is_fatal_not_retried(self):
        self.s.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        r = self.new_runner(mode="campaign")
        with self.assertRaisesRegex(CardGameExit, "最小化或尺寸变化"):
            r.run()
        self.assertEqual(self.s.screen_calls, 1)
        self.assertEqual(self.s.sleeps, [])
        self.assertEqual(self.s.clicks, [])

    def test_template_systemexit_is_converted_to_user_exit(self):
        self.s.set_page([L("回合1/5", 900, 150), L("出牌", 1400, 300), L("对方", 1700, 300), L("弃牌", 400, 300)])
        r = self.new_runner(mode="pilot")
        with mock.patch.object(runner.recog, "read_hand", side_effect=SystemExit("模板缺失：缺少点数 K 的可用模板")):
            with self.assertRaises(CardGameExit) as ctx:
                r.run()
        self.assertIsInstance(ctx.exception, CardGameExit)
        self.assertIn("模板缺失", str(ctx.exception))
        self.assertEqual(self.s.clicks, [])

    def test_generic_errors_are_counted_then_capped(self):
        self.s.screen_script = [RuntimeError("boom")] * 3
        r = self.new_runner(mode="single", max_errors=3)
        with self.assertRaisesRegex(CardGameExit, "异常过多"):
            r.run()
        self.assertEqual(self.s.screen_calls, 3)
        self.assertEqual(self.s.sleeps, [2.0, 2.0])
        self.assertEqual(self.s.clicks, [])


class CharacterSwitchTests(RunnerTestBase):
    def test_done_text_requires_equal_positive_counts(self):
        for text, expected in (
            ("已通关8/8", True),
            ("已通关 8/8", True),
            ("已通 8／8", True),
            ("已通关3/3", True),
            ("已通.?3／3", True),
            ("已通关18/18", True),
            ("已通关0/0", False),
            ("已通关7/8", False),
            ("已通关8/9", False),
            ("已通关8/80", False),
        ):
            with self.subTest(text=text):
                self.assertIs(runner._cleared(text), expected)

    def test_partial_clear_keeps_challenging_current_character(self):
        self.s.set_page([L("挑战", 1600, 900), L("已通关 7/8", 500, 250)])
        r = self.new_runner(mode="campaign")
        state = {"losses": 0, "errors": 0, "last": None, "tried": False}
        with mock.patch.object(r, "_campaign_click") as click:
            self.assertIsNone(r._campaign_body(state))
        click.assert_called_once_with(1680, 950, 5, action="挑战", retry=True)
        self.assertNotIn("角色全通", self.s.texts())

    def test_8_of_8_clears_characters_then_stops_when_all_unlocked_done(self):
        locked = page([L("未解锁", 900, 700), L("解锁条件", 900, 800)])
        third = page([L("挑战", 1600, 900), L("已通关 8/8", 500, 250)])
        second = page([L("挑战", 1600, 900), L("已通 8／8", 500, 250)])
        first = page([L("挑战", 1600, 900), L("已通关8/8", 500, 250)])
        first["on_click"] = click_transition(second, expected=(1844.0, 530.0))
        second["on_click"] = click_transition(third, expected=(1844.0, 530.0))
        third["on_click"] = click_transition(locked, expected=(1844.0, 530.0))
        self.s.set_page(first)
        r = self.new_runner(mode="campaign")
        self.assertEqual(r.run(), "all_cleared")
        self.assertEqual(self.s.clicks, [
            (1844.0, 530.0, 1.65), (1844.0, 530.0, 1.65), (1844.0, 530.0, 1.65),
        ])
        self.assertEqual(self.s.unexpected, [])
        self.assertIn("STOP 下一个角色未解锁，全部角色已打完", self.s.texts())

    def test_8_of_8_switches_to_next_character_that_still_needs_challenges(self):
        second = page([L("挑战", 1600, 900), L("已通关 7/8", 500, 250)])
        first = page([L("挑战", 1600, 900), L("已通关8/8", 500, 250)])
        first["on_click"] = click_transition(second, expected=(1844.0, 530.0))
        self.s.set_page(first)
        r = self.new_runner(mode="campaign")
        state = {"losses": 0, "errors": 0, "last": None, "tried": False}
        with mock.patch.object(r, "_campaign_click") as click:
            self.assertIsNone(r._campaign_body(state))
            self.assertIn("角色全通，切到下一个角色", self.s.texts())
            self.assertIsNone(r._campaign_body(state))
        click.assert_called_once_with(1680, 950, 5, action="挑战", retry=True)
        self.assertEqual(self.s.clicks, [(1844.0, 530.0, 1.65)])
        self.assertEqual(self.s.unexpected, [])

    def test_challenge_after_a_win_waits_for_the_button_before_clicking_again(self):
        self.s.set_page([L("红藤秘弈", 145, 49), L("挑战", 1678, 946)])
        r = self.new_runner(mode="campaign")
        state = {"losses": 0, "errors": 0, "last": "win", "tried": False}

        def click_after_wait(*args, **kwargs):
            self.assertEqual(self.s.sleeps, [runner._POST_WIN_CHALLENGE_DELAY])

        with mock.patch.object(r, "_campaign_click", side_effect=click_after_wait) as click:
            self.assertIsNone(r._campaign_body(state))
        click.assert_called_once_with(1680, 950, 5, action="挑战", retry=True)
        self.assertIn("等待挑战按钮响应", self.s.texts())

    def test_stop_after_one_returns_cleared_without_switching(self):
        done_page = page([L("挑战", 1600, 900), L("已通关 3/3", 500, 250)])
        self.s.set_page(done_page)
        r = self.new_runner(mode="campaign", stop_after_one=True)
        state = {"losses": 0, "errors": 0, "last": None, "tried": False}
        self.assertEqual(r._campaign_body(state), "character_cleared")
        self.assertEqual(self.s.clicks, [])

    def test_kurati_character_is_recorded_and_sets_only_the_moon_feather_rule(self):
        char_page = page([L("库拉蒂", 500, 250), L("挑战", 1600, 900)])
        self.s.set_page(char_page)
        r = self.new_runner(mode="campaign", prefer_flush=True)
        state = {"losses": 0, "errors": 0, "last": None, "tried": False}
        with mock.patch.object(r, "_campaign_click") as click:
            self.assertIsNone(r._campaign_body(state))
        click.assert_called_once_with(1680, 950, 5, action="挑战", retry=True)
        with open(os.path.join(self.tmp, "character.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"no_face": False, "moon_feather": True})
        r._new_run()
        self.assertTrue(r.st["prefer_flush"])

    def test_flush_preference_is_only_applied_to_moon_feather_runs(self):
        r = self.new_runner(mode="campaign", prefer_flush=True)
        r._new_run()
        self.assertFalse(r.st.get("prefer_flush", False))
        r._write_character({"no_face": False, "moon_feather": True})
        r._new_run()
        self.assertIs(r.st["prefer_flush"], True)

    def test_right_arrow_uses_fixed_coordinate_and_switches_to_next_character(self):
        next_page = page([L("挑战", 1600, 900), L("角色二", 400, 200)])
        done_page = page([L("挑战", 1600, 900), L("已通关 3/3", 500, 250)])
        done_page["on_click"] = click_transition(next_page, expected=(1844.0, 530.0))
        self.s.set_page(done_page)
        r = self.new_runner(mode="campaign")
        self.assertEqual(r._switch_character(), "switched")
        self.assertEqual(self.s.clicks, [(1844.0, 530.0, 1.65)])
        self.assertEqual(self.s.sleeps, [1.5])
        self.assertEqual(self.s.unexpected, [])

    def test_switch_skips_multiple_done_characters_and_stops_at_locked(self):
        locked = page([L("未解锁", 900, 700), L("解锁条件", 900, 800)])
        third = page([L("挑战", 1600, 900), L("已通 3／3", 500, 250),
                      L("未解锁", 900, 700)])  # locked check has priority over 挑战
        second = page([L("挑战", 1600, 900), L("已通关3/3", 500, 250)])
        first = page([L("挑战", 1600, 900), L("已通关3/3", 500, 250)])
        first["on_click"] = click_transition(second, expected=(1844.0, 530.0))
        second["on_click"] = click_transition(third, expected=(1844.0, 530.0))
        third["on_click"] = click_transition(locked)
        self.s.set_page(first)
        r = self.new_runner(mode="campaign")
        self.assertEqual(r._switch_character(), "all_cleared")
        self.assertEqual(self.s.clicks, [
            (1844.0, 530.0, 1.65), (1844.0, 530.0, 1.65),
        ])
        self.assertEqual(self.s.unexpected, [])

    def test_switch_waits_for_slide_animation_before_giving_up(self):
        # A page whose 挑战 button only appears after the slide has settled.
        loaded = page([L("挑战", 1600, 900), L("角色二", 400, 200)])
        blank = page([L("加载中", 960, 540)])

        def on_click(fake, x, y):
            fake.set_page(blank)
            fake.pending_after_sleep = loaded

        original_sleep = self.s.sleep

        def sleep(seconds):
            original_sleep(seconds)
            pending = getattr(self.s, "pending_after_sleep", None)
            if pending is not None:
                self.s.pending_after_sleep = None
                self.s.set_page(pending)

        self.s.sleep = sleep
        done_page = page([L("挑战", 1600, 900), L("已通关 3/3", 500, 250)])
        done_page["on_click"] = on_click
        self.s.set_page(done_page)
        r = self.new_runner(mode="campaign")
        self.assertEqual(r._switch_character(), "switched")
        self.assertEqual(self.s.clicks, [(1844.0, 530.0, 1.65)])
        self.assertEqual(self.s.sleeps, [1.5])

    def test_switch_exhaustion_saves_best_effort_debug_and_raises(self):
        done = page([L("挑战", 1600, 900), L("已通关 3/3", 500, 250)])
        self.s.set_page(done)
        r = self.new_runner(mode="campaign", max_character_hops=2)
        with self.assertRaisesRegex(CardGameExit, "切换下一个角色失败"):
            r._switch_character()
        self.assertEqual(self.s.clicks, [(1844.0, 530.0, 1.65), (1844.0, 530.0, 1.65)])
        self.assertEqual(self.s.saves, [("char_done", (1080, 1920, 3))])

    def test_switch_ignores_debug_save_failure(self):
        done = page([L("挑战", 1600, 900), L("已通关 3/3", 500, 250)])
        self.s.set_page(done)

        def bad_save(frame, tag):
            raise OSError("disk full")

        self.s.save = bad_save
        r = self.new_runner(mode="campaign", max_character_hops=1)
        with self.assertRaisesRegex(CardGameExit, "切换下一个角色失败"):
            r._switch_character()

    def test_character_page_saves_no_face_then_start_click_creates_new_run(self):
        settlement = page([
            L("竞秘失败", 960, 300), L("领取奖励", 840, 760),
            L("跳过", 706, 989), L("重新挑战", 700, 900),
        ])
        start_page = page([L("开始竞秘", 1500, 900)])
        start_page["on_click"] = click_transition(settlement, expected=(1666.0, 986.0))
        char_page = page([L("没有人物", 500, 300), L("挑战", 1600, 900)])
        char_page["on_click"] = click_transition(start_page, expected=(1680.0, 950.0))
        self.s.set_page(char_page)
        r = self.new_runner(mode="single")
        r.st["levels"] = {"同族": [60, 4]}
        r.st["knowers"] = [{"id": "moon", "name": "金月之冠"}]
        self.assertEqual(r.run(), "single_done")
        self.assertEqual(self.s.clicks, [(1680.0, 950.0, 0.0), (1666.0, 986.0, 0.0)])
        self.assertEqual(self.s.unexpected, [])
        with open(os.path.join(self.tmp, "character.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"no_face": True})
        self.assertIs(r.st["no_face"], True)
        self.assertEqual(r.st["levels"], {})
        self.assertEqual(r.st["knowers"], [])
        # Start is identified by the branch label despite its offset.
        self.assertEqual(self.s.sleeps[:4], [0.12] * 4)
        with open(r.state_path, encoding="utf-8") as f:
            self.assertIs(json.load(f)["no_face"], True)

    def test_loss_retry_relaunches_new_run_and_resets_tried(self):
        retry_page = page([L("竞秘失败", 960, 300), L("领取奖励", 840, 760),
                           L("跳过", 706, 989), L("重新挑战", 700, 900)])
        after_retry = page([L("开始竞秘", 1500, 900)])
        # Campaign's retry button uses the OCR centre, not a fixed coordinate.
        retry_page["on_click"] = click_transition(after_retry, expected=(700.0, 900.0))
        self.s.set_page(retry_page)
        r = self.new_runner(mode="campaign")
        r.st["levels"] = {"同族": [60, 4]}
        r.st["knowers"] = [{"id": "moon", "name": "金月之冠"}]
        r.st["targets"] = {"5": {"1": 500}}
        # The next lobby page is handled by the campaign, then the test stops
        # the run by making the next screen a manual stop.
        after_retry["on_click"] = lambda fake, x, y: fake.screen_script.append(CardGameExit("F8 停止"))
        with self.assertRaises(CardGameExit) as ctx:
            r.run()
        self.assertEqual(str(ctx.exception), "F8 停止")
        self.assertEqual(self.s.clicks[0], (700.0, 900.0, 0.0))
        self.assertEqual(r.st["levels"], {})
        self.assertEqual(r.st["knowers"], [])
        self.assertEqual(r.st["targets"], {"5": {"1": 500}})


class PilotInvariantTests(RunnerTestBase):
    def test_kuxiu_growth_is_rewarded_once_for_the_same_round(self):
        victory = page([L("胜利奖励", 960, 200), L("秘密线索", 960, 300)])
        self.s.set_page(victory)
        r = self.new_runner(mode="single")
        r.st.update({
            "cur_round": "2/3",
            "disc": 3,
            "knowers": [{"id": "kuxiu", "name": "苦修", "mult": 1}],
        })
        for _ in range(2):
            with mock.patch("src.cardgame.pilot._campaign_page", side_effect=[False, True]), \
                    mock.patch.object(r, "_table_click") as click:
                self.assertEqual(r.pilot.run(), "idle")
            click.assert_called_once()
        self.assertEqual(r.st["knowers"][0]["mult"], 1.3)
        self.assertEqual(r.st["rewarded_round"], "2/3")

    def test_campaign_rechecks_summary_and_lobby_after_loading_frames(self):
        # The first OCR read after each transition is an animation. The next
        # page must reach the campaign even if the pilot got there first.
        pages = [
            [L("竞秘成功"), L("竞秘者沙龙12/12"), L("点击空白处继续", *FIX["继续"])],
            [L("挑 战", *FIX["挑战"])],
            [L("关卡选择"), L("新难度解锁"), L("开始竞秘", *FIX["开始竞秘"])],
        ]
        reads = [0] * len(pages)

        def read(_frame):
            index = len(self.s.clicks)
            if index == len(pages):
                raise TaskDisabledException()
            reads[index] += 1
            return [L("加载中")] if reads[index] <= 3 else pages[index]

        self.s.ocr_handler = read
        with self.assertRaises(TaskDisabledException):
            self.new_runner().run()
        self.assertEqual([(x, y) for x, y, _ in self.s.clicks],
                         [FIX["继续"], FIX["挑战"], FIX["开始竞秘"]])
        self.assertLess(self.s.clock, 5)
        self.assertNotIn("无法确认界面", self.s.texts())

    def test_action_wait_recognizes_campaign_without_replaying_the_hand(self):
        r = self.new_runner()
        r.st["plays"] = 2
        for label in ("竞秘成功", "点击任意处继续", "挑战", "开始竞秘"):
            with self.subTest(label=label):
                self.s.ocr_handler = mock.Mock(side_effect=[[], [L(label)], AssertionError("missed page")])
                r._settle_action("play")
                self.assertEqual(r._pilot_run(), "idle")
                self.assertEqual(self.s.ocr_handler.call_count, 2)
                self.assertEqual(self.s.clicks, [])

    def test_pilot_ignores_ambiguous_challenge_or_continue_text(self):
        r = self.new_runner([L("挑战记录"), L("回合2/6"), L("点击空白处继续")],
                            mode="pilot", pilot_idle_timeout=0.5)
        self.assertEqual(r.run(), "idle")
        self.assertGreaterEqual(self.s.clock, 0.5)
        self.assertEqual(self.s.clicks, [])

    def _hand_runner(self, mode="single"):
        self.s.set_page([L("回合1/5", 900, 150)])
        return self.new_runner(mode=mode)

    def test_pilot_refill_prompt_cancels_ocr_button_and_returns_idle(self):
        self.s.set_page([L("购买铁币", 960, 400), L("确认", 700, 900), L("取消", 788, 763)])
        r = self.new_runner(mode="pilot")
        self.assertEqual(r.run(), "idle")
        self.assertEqual(self.s.clicks, [(788.0, 763.0, 0.2), (788.0, 763.0, 0.2)])
        self.assertFalse(any((x, y) == (700.0, 900.0) for x, y, _ in self.s.clicks))
        self.assertIn("取消补充提示点击后画面未确认", self.s.texts())
        self.assertIn("停止，补充提示", self.s.texts())

    def test_pilot_returns_to_campaign_on_reward_and_never_clicks_it(self):
        self.s.set_page([L("领取奖励", 840, 760), L("跳过", 706, 989), L("重新挑战", 700, 900)])
        r = self.new_runner(mode="pilot")
        self.assertEqual(r.run(), "idle")
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.sleeps, [])

    def test_pilot_click_dismisses_victory_reward_before_returning_to_campaign(self):
        summary = page([
            L("竞秘成功", 960, 250), L("领取奖励", 840, 760),
            L("跳过", 706, 989),
        ])
        reward = page([
            L("[秘密线索]获得", 960, 200), L("竞秘成功", 960, 250),
            L("胜利奖励", 960, 300), L("剩余出牌次数", 960, 350),
            L("回合1/14", 960, 400), L("点击空白处继续", 960, 500),
        ], click_transition(summary, expected=(960.0, 250.0)))
        self.s.set_page(reward)
        r = self.new_runner(mode="pilot", pilot_idle_timeout=2.0)
        r.st["cur_round"] = "1/14"

        self.assertEqual(r._pilot_run(), "idle")

        self.assertEqual(self.s.clicks, [(960.0, 250.0, 0.2)])
        self.assertEqual(self.s.texts().count("交回推关流程"), 1)
        self.assertEqual(self.s.texts().count("胜利 1/14"), 1)
        self.assertEqual(self.s.clock, 0.44)

    def test_pilot_recognizes_victory_reward_when_some_labels_are_missing(self):
        for label, lines in (
            ("剩余次数未识别", [
                L("[秘密线索]获得"), L("竞秘成功"), L("胜利奖励"),
                L("回合1/14"), L("点击空白处继续"),
            ]),
            ("奖励标题未识别", [
                L("竞秘成功"), L("回合2/14"), L("点击空白处继续"),
            ]),
        ):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                session = FakeSession(state_dir=tmp)
                summary = page([L("竞秘成功"), L("领取奖励", 840, 760)])
                session.set_page(page(
                    lines,
                    click_transition(summary, expected=(960.0, 250.0)),
                ))
                runner_under_test = CardGameRunner(
                    session, mode="pilot", pilot_idle_timeout=2.0,
                )
                self.assertEqual(runner_under_test._pilot_run(), "idle")
                self.assertEqual(session.clicks, [(960.0, 250.0, 0.2)])
                self.assertEqual(session.texts().count("交回推关流程"), 1)

    def test_pilot_clicks_round_start_when_header_shows_red_vine_end_difficulty(self):
        # Actual OCR logged at 2026-12-24 17:22:40: at difficulty VII the
        # in-table round-start header prints "红藤尽头" under the round count,
        # the same difficulty name used by the campaign summary and lobby.
        # The table screen still shows 回合开始 and 对手得分, so the pilot must
        # dismiss it instead of handing it back to the campaign as a summary.
        round_start = page([
            L("红蔷薇", 1671, 525),
            L("回合开始", 523, 643),
            L("对手得分", 1706, 650),
            L("16000", 2055, 649),
            L("回合13/20", 519, 715),
            L("红藤尽头", 520, 772),
            L("胜利奖励", 1708, 744),
        ])
        round_start["on_click"] = click_transition(
            page([L("准备出牌", 960, 500)]), expected=(960.0, 300.0))
        self.s.set_page(round_start)
        r = self.new_runner(mode="pilot", pilot_idle_timeout=2.0)
        r.st["cur_round"] = "13/20"

        self.assertEqual(r.run(), "idle")

        self.assertEqual(self.s.clicks, [(960.0, 300.0, 0.2)])
        self.assertEqual(self.s.unexpected, [])
        self.assertEqual(self.s.texts().count("交回推关流程"), 0)
        self.assertEqual(self.s.texts().count("胜利 13/20"), 0)
        self.assertIn("停止，无法确认界面", self.s.texts())
        self.assertEqual(r.st["banner"], "13/20")

    def test_pilot_unknown_page_times_out_without_clicks(self):
        self.s.set_page([L("未知界面", 500, 500)])
        r = self.new_runner(mode="pilot", pilot_idle_timeout=2.0)
        self.assertEqual(r.run(), "idle")
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.sleeps, [0.28] * 8)  # faster polls, same 2 s idle deadline
        self.assertIn("停止，无法确认界面", self.s.texts())

    def test_pilot_rejects_unstable_short_hand_after_eight_reads(self):
        r = self._hand_runner(mode="pilot")
        short = hand_cards(4)
        with mock.patch.object(r, "_hand", return_value=(self.s.frame, short)):
            for _episode in range(2):
                for _ in range(7):
                    r._pilot_hand([], {"round": "1/5"})
                    self.assertEqual(r.st["unsure"], _ + 1)
                with self.assertRaisesRegex(CardGameExit, "手牌不确定"):
                    r._pilot_hand([], {"round": "1/5"})
                # The failed read ends its own streak; the retry gets all eight
                # reads again instead of failing on its very first poll.
                self.assertEqual(r.st["unsure"], 0)
        self.assertEqual(self.s.sleeps, [0.35] * 14)
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.saves, [("hand_unsure", self.s.frame.shape)] * 2)

    def test_uncertain_hand_logs_card_and_confidences_then_saves_frame(self):
        r = self._hand_runner(mode="pilot")
        bad = hand_cards(5)
        bad[3]["card"] = "9R"
        bad[3]["rank_conf"] = 0.23
        bad[3]["suit_conf"] = 1.0
        with mock.patch.object(r, "_hand", return_value=(self.s.frame, bad)):
            for _ in range(7):
                r._pilot_hand([], {"round": "1/5"})
                self.assertIsNone(r.st.get("selecting"))
            with self.assertRaisesRegex(CardGameExit, "手牌不确定"):
                r._pilot_hand([], {"round": "1/5"})
        text = self.s.texts()
        self.assertIn("手牌识别", text)
        self.assertIn("低置信位置", text)
        self.assertIn("(4, '9R', 0.23, 1.0)", text)
        self.assertIn("全部牌", text)
        self.assertIn("9R 0.23/1.0", text)
        self.assertEqual(self.s.saves, [("hand_unsure", self.s.frame.shape)])
        self.assertEqual(self.s.clicks, [])

    def test_target_is_re_read_and_never_synthesized(self):
        r = self._hand_runner()
        cards = hand_cards(5)
        with mock.patch.object(r, "_hand", return_value=(self.s.frame, cards)), \
             mock.patch.object(r, "_num", side_effect=[100, 500]), \
             mock.patch.object(r, "_read_num", side_effect=[499, None, 498, 497]) as reread:
            with self.assertRaisesRegex(CardGameExit, "目标分未确认"):
                r._pilot_hand([], {"round": "1/5"})
        self.assertEqual(reread.call_args_list, [mock.call(runner.OPP_BOX, grab=True)] * 4)
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(r.st["targets"], {})
        self.assertNotIn("verified_target", r.st)
        self.assertNotIn("selecting", r.st)
        self.assertEqual(self.s.sleeps, [])

    def test_own_score_is_re_read_before_accepting_it(self):
        r = self._hand_runner()
        cards = hand_cards(5)
        calls = []

        def reread(box, grab=True):
            calls.append((box, grab))
            return 500 if box == runner.OPP_BOX else 499

        with mock.patch.object(r, "_hand", return_value=(self.s.frame, cards)), \
             mock.patch.object(r, "_num", side_effect=[100, 500]), \
             mock.patch.object(r, "_read_num", side_effect=reread):
            with self.assertRaisesRegex(CardGameExit, "我方分数未确认"):
                r._pilot_hand([], {"round": "1/5"})
        self.assertEqual(calls, [(runner.OPP_BOX, True), (runner.ME_BOX, True)])
        self.assertEqual(r.st["verified_target"], 500)
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.sleeps, [])

    def test_changed_hand_before_play_aborts_without_selecting_or_clicking(self):
        r = self._hand_runner()
        cards = hand_cards(5)
        changed = list(reversed(hand_cards(5)))
        best = {"牌型": "同族", "分数": 50}

        def fake_hand(stable=True):
            return self.s.frame, (cards if stable else changed)

        with mock.patch.object(r, "_hand", side_effect=fake_hand), \
             mock.patch.object(r, "_num", side_effect=[100, 500]), \
             mock.patch.object(r, "_read_num", side_effect=[500, 100]), \
             mock.patch.object(r, "_money", return_value=10), \
             mock.patch.object(pilot.decision, "choose_play", return_value=("play", [1], best)):
            with self.assertRaisesRegex(CardGameExit, "手牌变化"):
                r._pilot_hand([], {"round": "1/5"})
        self.assertEqual(self.s.clicks, [])
        self.assertNotIn("selecting", r.st)
        self.assertEqual(self.s.sleeps, [])
        self.assertEqual(r.st["pred"], 0)

    def test_selection_already_exact_returns_without_clicks(self):
        r = self._hand_runner()
        cards = hand_cards(5, selected=(1, 3))
        with mock.patch.object(r, "_hand", return_value=(self.s.frame, cards)):
            r._select([1, 3])
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.sleeps, [0.14, 0.09])

    def test_selection_mismatch_never_clicks_play_or_discard(self):
        r = self._hand_runner()
        cards = hand_cards(5)  # nothing is selected, so exact selection never happens
        with mock.patch.object(r, "_hand", return_value=(self.s.frame, cards)):
            with self.assertRaisesRegex(CardGameExit, "选中不符"):
                r._select([1, 3])
        self.assertTrue(self.s.clicks)
        self.assertTrue(all((x, y) not in (PLAY_BTN, DISC_BTN) for x, y, _ in self.s.clicks))
        # Three attempts toggle 1 and 3; the fourth is used only for the final check.
        self.assertEqual(len(self.s.clicks), 6)

    def test_pilot_shop_buys_verified_lager_upgrade_and_saves_state(self):
        shop_page = page([
            L("桌边服务", 900, 120), L("下一回合", 1203, 967),
            L("知情者0/6", 300, 300),
        ])
        after_buy = page([L("新的回合", 900, 300)])
        shop_page["on_click"] = click_transition(after_buy, expected=(857.0, 476.0))
        self.s.set_page(shop_page)
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        r.st["played"] = {"同族": 2}
        row = (8, "同心拉格", 857, 476, None)
        with mock.patch.object(runner.market, "offers", return_value=[row]), \
             mock.patch.object(r, "_money", side_effect=[100, 100, 93]), \
             mock.patch.object(r, "_price", return_value=7) as price:
            self.assertEqual(r.run(), "idle")
        price.assert_called_with((857, 476))
        self.assertEqual(self.s.clicks, [(857.0, 476.0, 0.35)])
        self.assertEqual(self.s.unexpected, [])
        base = advise.BASE["同族"]
        self.assertEqual(r.st["levels"]["同族"], [base[0] + 15, base[1] + 3])
        self.assertEqual(r.st["owned"], ["同心拉格"])
        self.assertIsNone(r.st["pending"])
        self.assertEqual(self.s.sleeps, [0.3])  # the stable balance read; click delay is in the fake click
        with open(r.state_path, encoding="utf-8") as f:
            stored = json.load(f)
        self.assertEqual(stored["owned"], ["同心拉格"])
        self.assertEqual(stored["levels"]["同族"], [base[0] + 15, base[1] + 3])

    def test_pilot_shop_does_not_record_upgrade_when_money_check_fails(self):
        shop_page = page([
            L("桌边服务", 900, 120), L("下一回合", 1203, 967),
            L("知情者0/6", 300, 300),
        ])
        self.s.set_page(shop_page)
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        r.st["played"] = {"同族": 2}
        row = (8, "同心拉格", 857, 476, None)
        with mock.patch.object(runner.market, "offers", return_value=[row]), \
             mock.patch.object(r, "_money", side_effect=[100, 100] + [None] * 9), \
             mock.patch.object(r, "_price", return_value=7):
            self.assertEqual(r.run(), "idle")
        self.assertEqual(self.s.clicks, [(857.0, 476.0, 0.35)])
        self.assertEqual(r.st["levels"], {})
        self.assertEqual(r.st["owned"], [])
        self.assertIsNone(r.st["pending"])
        self.assertEqual(self.s.sleeps, [0.3, 0.25, 0.3, 0.35, 0.45, 0.55, 0.7, 0.9, 1.0])
        self.assertIn("交易待核实", self.s.texts())

    def test_pilot_shop_successful_next_round_clicks_fixed_button(self):
        next_page = page([L("领取奖励", 840, 760), L("跳过", 706, 989), L("重新挑战", 700, 900)])
        shop_page = page([
            L("桌边服务", 900, 120), L("下一回合", 1203, 967),
            L("知情者1/6", 300, 300),
        ])
        shop_page["on_click"] = click_transition(next_page, expected=(1203.0, 967.0))
        self.s.set_page(shop_page)
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        with mock.patch.object(r, "_money", return_value=100):
            self.assertEqual(r.run(), "idle")
        self.assertEqual(self.s.clicks, [(1203.0, 967.0, 0.2)])
        self.assertEqual(self.s.unexpected, [])
        self.assertEqual(len(r.st["knowers"]), 1)  # unknown extra knower placeholder
        self.assertEqual(r.st["slots"], 6)
        # Balance stability (.3 s), then two frames confirm the shop controls
        # disappeared; the former blind 1.3 s animation pause is no longer paid.
        self.assertEqual(self.s.sleeps, [0.3, 0.12, 0.12])


class OcrAdapterTests(RunnerTestBase):
    def test_read_num_sends_in_memory_bgr_crop_and_parses_digits(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame[0:40, 0:80] = (10, 20, 30)  # BGR
        self.s.frame = frame
        seen = []

        def ocr(image):
            seen.append((image.shape, image.dtype, image[5, 5].tolist()))
            return [{"t": " 1,234 ", "x": 0, "y": 0, "cx": 1, "cy": 1}]

        self.s.ocr_handler = ocr
        r = self.new_runner(mode="pilot")
        self.assertEqual(r._read_num((0, 0, 80, 40)), 1234)
        self.assertEqual(seen, [((40, 80, 3), np.dtype("uint8"), [10, 20, 30])])
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.sleeps, [])

    def test_read_num_threshold_fallback_uses_rendered_canvas(self):
        self.s.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        shapes = []

        def ocr(image):
            shapes.append(image.shape)
            if image.shape == (40, 80, 3):
                return []
            if image.shape == (160, 500, 3):
                return [{"t": "Gold 88", "x": 0, "y": 0, "cx": 1, "cy": 1}]
            return []

        self.s.ocr_handler = ocr
        r = self.new_runner(mode="pilot")
        self.assertEqual(r._read_num((0, 0, 80, 40)), 88)
        self.assertEqual(shapes, [(40, 80, 3), (160, 500, 3)])

    def test_read_num_returns_none_when_all_variants_are_unreadable(self):
        self.s.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.s.ocr_handler = lambda image: []
        r = self.new_runner(mode="pilot")
        self.assertIsNone(r._read_num((0, 0, 80, 40)))

    def test_price_uses_one_autocontrasted_crop_and_strict_single_digit_line(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame[476 - 12:476 + 12, 857 - 36:857 - 5] = 255
        frame[476 - 12:476 + 12, 857 - 36:857 - 20] = 0
        self.s.frame = frame
        r = self.new_runner(mode="pilot")
        r._screen()
        shapes = []
        replies = iter([
            [{"t": "7"}],
            [{"t": " 18 "}],
            [{"t": "19"}],
            [],
            [{"t": "7"}, {"t": "8"}],
        ])
        first_image = []

        def ocr(image):
            shapes.append(image.shape)
            self.assertEqual(image.dtype, np.uint8)
            self.assertEqual(image.shape[2], 3)
            self.assertEqual(image.shape, (120, 155, 3))
            # _ocr_image converts RGB back to BGR for the session protocol;
            # autocontrast produces a neutral grayscale image.
            self.assertTrue(np.array_equal(image[..., 0], image[..., 1]))
            self.assertTrue(np.array_equal(image[..., 0], image[..., 2]))
            if not first_image:
                first_image.append(image.copy())
            return next(replies)

        r.session.ocr_handler = ocr
        self.assertEqual(r._price((857, 476)), 7)
        self.assertLess(first_image[0][:, :40].mean(), first_image[0][:, 80:].mean())
        self.assertEqual(r._price((857, 476)), 18)
        self.assertEqual(r._price((857, 476)), 99)
        self.assertEqual(r._price((857, 476)), 99)
        self.assertEqual(r._price((857, 476)), 99)
        self.assertEqual(shapes, [(120, 155, 3)] * 5)
        self.assertEqual(self.s.saves, [])  # no temp-image saving through session.save

    def test_status_parser_reads_round_counts_and_fullwidth_slash(self):
        status, _ = CardGameRunner._status([
            L("回合 2／6"), L("出牌 3"), L("弃牌：2"), L("对方 500"), L("我方：120"),
        ])
        self.assertEqual(status["round"], "2/6")
        self.assertEqual(status["plays"], "3")
        self.assertEqual(status["discards"], "2")
        self.assertEqual(status["opp"], "500")
        self.assertEqual(status["me"], "120")

    def test_stamina_requires_top_right_300_bar(self):
        lines = [L("4/300", 1600, 80), L("9/300", 1600, 200), L("5/300", 600, 80)]
        self.assertEqual(CardGameRunner._stamina(lines), 4)
        self.assertIsNone(CardGameRunner._stamina([L("301/300", 1600, 80)]))
        self.assertIsNone(CardGameRunner._stamina([L("x/300", 1600, 80)]))


class HandAndActionGuardTests(RunnerTestBase):
    def _runner(self):
        self.s.set_page([L("回合1/5", 900, 150)])
        return self.new_runner(mode="pilot")

    def test_visible_hand_counter_mismatch_blocks_planning(self):
        r = self._runner()
        cards = hand_cards(5)
        with mock.patch.object(r, "_hand", return_value=(self.s.frame, cards)), \
             mock.patch.object(pilot.decision, "choose_play") as choose:
            r._pilot_hand([L("6/12", 965, 1005)], {"round": "1/5"})
        choose.assert_not_called()
        self.assertEqual(r.st["unsure"], 1)
        self.assertEqual(self.s.sleeps, [0.35])
        self.assertEqual(self.s.clicks, [])

    def test_target_suspect_is_recovered_only_by_independent_majority(self):
        r = self._runner()
        self.s.current["on_click"] = lambda fake, x, y: fake.set_page([
            L("胜利奖励", 960, 300), L("秘密线索", 960, 400),
        ])
        cards = hand_cards(5)
        best = {"牌型": "同族", "分数": 50}
        with mock.patch.object(r, "_hand", return_value=(self.s.frame, cards)), \
             mock.patch.object(r, "_select") as select, \
             mock.patch.object(r, "_num", side_effect=[100, 500]), \
             mock.patch.object(r, "_read_num", side_effect=[499, 500, 499, 500, 100]) as reread, \
             mock.patch.object(r, "_money", return_value=10), \
             mock.patch.object(pilot.decision, "choose_play", return_value=("play", [1], best)):
            r._pilot_hand([], {"round": "1/5"})
        self.assertEqual(
            reread.call_args_list,
            [mock.call(runner.OPP_BOX, grab=True)] * 4 + [mock.call(runner.ME_BOX, grab=True)],
        )
        self.assertEqual(r.st["verified_round"], "1/5")
        self.assertEqual(r.st["verified_target"], 500)
        select.assert_called_once_with([1], before=cards)
        self.assertEqual(self.s.clicks, [(float(PLAY_BTN[0]), float(PLAY_BTN[1]), 0.2)])
        self.assertIn("目标复读", self.s.texts())

    def test_invalid_strategy_index_never_selects_or_clicks(self):
        r = self._runner()
        cards = hand_cards(5)
        best = {"牌型": "同族", "分数": 50}
        with mock.patch.object(r, "_hand", return_value=(self.s.frame, cards)), \
             mock.patch.object(r, "_select") as select, \
             mock.patch.object(r, "_num", side_effect=[100, 500]), \
             mock.patch.object(r, "_read_num", side_effect=[500, 100]), \
             mock.patch.object(r, "_money", return_value=10), \
             mock.patch.object(pilot.decision, "choose_play", return_value=("discard", [1, 1], best)):
            with self.assertRaisesRegex(CardGameExit, "选牌指令异常，未点击"):
                r._pilot_hand([], {"round": "1/5"})
        select.assert_not_called()
        self.assertEqual(self.s.clicks, [])
        self.assertNotIn("selecting", r.st)
        self.assertEqual(r.st["pred"], 0)

    def test_newly_selected_card_during_planning_aborts_without_action(self):
        r = self._runner()
        cards = hand_cards(5)
        again = hand_cards(5, selected=(2,))
        best = {"牌型": "同族", "分数": 50}

        def fake_hand(stable=True):
            return self.s.frame, (cards if stable else again)

        with mock.patch.object(r, "_hand", side_effect=fake_hand), \
             mock.patch.object(r, "_select") as select, \
             mock.patch.object(r, "_num", side_effect=[100, 500]), \
             mock.patch.object(r, "_read_num", side_effect=[500, 100]), \
             mock.patch.object(r, "_money", return_value=10), \
             mock.patch.object(pilot.decision, "choose_play", return_value=("play", [1], best)):
            with self.assertRaisesRegex(CardGameExit, "手牌变化"):
                r._pilot_hand([], {"round": "1/5"})
        select.assert_not_called()
        self.assertEqual(self.s.clicks, [])
        self.assertNotIn("selecting", r.st)

    def test_unconfirmed_play_click_retries_once_then_accepts_the_result(self):
        old_lines = [
            L("回合1/5", 900, 150), L("出牌3", 1400, 250), L("弃牌3", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        new_lines = [dict(item) for item in old_lines]
        new_lines[1]["t"] = "出牌2"
        waiting = page(old_lines)
        clicks_at_play = []

        def on_click(fake, x, y):
            if (x, y) == PLAY_BTN:
                clicks_at_play.append(fake.clock)
                if len(clicks_at_play) == 2:
                    waiting["lines"] = new_lines

        waiting["on_click"] = on_click
        self.s.set_page(waiting)
        r = self.new_runner(mode="pilot")
        cards = hand_cards(5)
        best = {"牌型": "同族", "分数": 50}
        status = r._status(old_lines)[0]
        with mock.patch.object(r, "_hand", return_value=(self.s.frame, cards)), \
             mock.patch.object(r, "_select"), \
             mock.patch.object(r, "_num", side_effect=[100, 500]), \
             mock.patch.object(r, "_read_num", return_value=100), \
             mock.patch.object(r, "_verify_target", return_value=500), \
             mock.patch.object(pilot.decision, "choose_play", return_value=("play", [1], best)):
            self.assertIsNone(r.pilot.hand(old_lines, status))

        self.assertEqual(self.s.clicks, [
            (float(PLAY_BTN[0]), float(PLAY_BTN[1]), 0.2),
            (float(PLAY_BTN[0]), float(PLAY_BTN[1]), 0.2),
        ])
        self.assertEqual(r.st["plays"], 2)
        self.assertIn("出牌点击后画面未变化，重试点击（第2次）", self.s.texts())
        self.assertNotIn("未生效", self.s.texts())


class ShopVerificationTests(RunnerTestBase):
    ROW = (8, "同心拉格", 857, 476, None)

    def _shop_page(self, *extra):
        return page([
            L("桌边服务", 900, 120), L("下一回合", 1203, 967),
            L("知情者0/6", 300, 300), *extra,
        ])

    def test_displayed_price_is_used_when_local_price_is_unreadable(self):
        shop = self._shop_page(L("7", 835, 476))
        shop["on_click"] = click_transition(page([L("新的回合", 900, 300)]), expected=(857.0, 476.0))
        self.s.set_page(shop)
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        r.st["played"] = {"同族": 2}
        with mock.patch.object(runner.market, "offers", return_value=[self.ROW]), \
             mock.patch.object(r, "_money", side_effect=[100, 100, 93]), \
             mock.patch.object(r, "_price", return_value=99):
            self.assertEqual(r.run(), "idle")
        self.assertEqual(self.s.clicks, [(857.0, 476.0, 0.35)])
        self.assertEqual(r.st["owned"], ["同心拉格"])
        self.assertEqual(r.st["levels"]["同族"], [advise.BASE["同族"][0] + 15, advise.BASE["同族"][1] + 3])
        self.assertEqual(self.s.unexpected, [])

    def test_displayed_price_conflict_with_local_read_skips_offer(self):
        shop = self._shop_page(L("7", 835, 476))
        self.s.set_page(shop)
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        r.st["played"] = {"同族": 2}
        with mock.patch.object(runner.market, "offers", return_value=[self.ROW]), \
             mock.patch.object(r, "_money", return_value=100), \
             mock.patch.object(r, "_price", return_value=8), \
             mock.patch.object(r, "_next_round_btn", return_value=False) as next_round:
            self.assertFalse(r._shop(shop))
        next_round.assert_called_once()
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(r.st["owned"], [])
        self.assertEqual(r.st["levels"], {})
        self.assertIn("价格不一致，跳过", self.s.texts())

    def test_changed_displayed_price_on_confirmation_page_skips_offer(self):
        shop = self._shop_page(L("7", 835, 476))
        confirmation = self._shop_page(L("12", 835, 476))
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        r.st["played"] = {"同族": 2}
        with mock.patch.object(r, "_look", side_effect=[shop["lines"], confirmation["lines"]]), \
             mock.patch.object(runner.market, "offers", return_value=[self.ROW]), \
             mock.patch.object(r, "_money", return_value=100), \
             mock.patch.object(r, "_price", return_value=7), \
             mock.patch.object(r, "_next_round_btn", return_value=False):
            self.assertFalse(r._shop(shop["lines"]))
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(r.st["owned"], [])
        self.assertIn("价格不一致，跳过", self.s.texts())

    def test_confirmation_page_requires_both_price_reads_to_agree(self):
        shop = self._shop_page(L("7", 835, 476))
        confirmation = self._shop_page(L("7", 835, 476))
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        r.st["played"] = {"同族": 2}
        with mock.patch.object(r, "_look", side_effect=[shop["lines"], confirmation["lines"]]), \
             mock.patch.object(runner.market, "offers", return_value=[self.ROW]), \
             mock.patch.object(r, "_money", return_value=100), \
             mock.patch.object(r, "_price", side_effect=[7, 8]), \
             mock.patch.object(r, "_next_round_btn", return_value=False):
            self.assertFalse(r._shop(shop["lines"]))
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(r.st["owned"], [])
        self.assertIn("价格不一致，跳过", self.s.texts())

        # An unreadable confirmation-side price with no displayed backup is
        # not enough to pay either.
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        r.st["played"] = {"同族": 2}
        confirmation = self._shop_page()
        with mock.patch.object(r, "_look", side_effect=[shop["lines"], confirmation["lines"]]), \
             mock.patch.object(runner.market, "offers", return_value=[self.ROW]), \
             mock.patch.object(r, "_money", return_value=100), \
             mock.patch.object(r, "_price", side_effect=[7, 99]), \
             mock.patch.object(r, "_next_round_btn", return_value=False):
            self.assertFalse(r._shop(shop["lines"]))
        self.assertEqual(self.s.clicks, [])
        self.assertIn("价格不一致，跳过", self.s.texts())

    def test_missing_or_impossible_knower_counts_skip_trading(self):
        no_count = page([L("桌边服务", 900, 120), L("下一回合", 1203, 967)])
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        with mock.patch.object(r, "_look", return_value=no_count["lines"]), \
             mock.patch.object(r, "_money") as money, \
             mock.patch.object(r, "_next_round_btn") as next_btn:
            self.assertTrue(r._shop(no_count["lines"]))
        money.assert_not_called()
        next_btn.assert_not_called()
        self.assertEqual(self.s.clicks, [])
        self.assertIn("知情者数量未确认，跳过交易", self.s.texts())

        for count in ("知情者0/12", "知情者7/6"):
            with self.subTest(count=count):
                lines = page([
                    L("桌边服务", 900, 120), L("下一回合", 1203, 967), L(count, 300, 300),
                ])
                r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
                slots = r.st["slots"]
                with mock.patch.object(r, "_look", return_value=lines["lines"]), \
                     mock.patch.object(r, "_money") as money, \
                     mock.patch.object(r, "_next_round_btn") as next_btn:
                    self.assertTrue(r._shop(lines["lines"]))
                money.assert_not_called()
                next_btn.assert_not_called()
                self.assertEqual(r.st["slots"], slots)
                self.assertEqual(r.st.get("knowers"), [])
                self.assertEqual(self.s.clicks, [])
                self.assertIn("知情者数量不符，跳过交易", self.s.texts())

    def test_stable_money_requires_two_identical_in_range_reads(self):
        r = self.new_runner(mode="pilot")
        with mock.patch.object(r, "_money", side_effect=[100, 100]):
            self.assertEqual(r._stable_money(), 100)
        for reads in ([100, 93], [None, None], [151, 151], [-1, -1]):
            with self.subTest(reads=reads):
                with mock.patch.object(r, "_money", side_effect=reads):
                    self.assertIsNone(r._stable_money())
        self.assertEqual(self.s.sleeps, [0.3] * 5)

    def test_shop_with_unstable_balance_stops_before_any_trade(self):
        shop = self._shop_page()
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        r.st["played"] = {"同族": 2}
        with mock.patch.object(r, "_look", return_value=shop["lines"]), \
             mock.patch.object(r, "_money", side_effect=[100, 90, None, None]), \
             mock.patch.object(runner.market, "offers") as offers:
            self.assertFalse(r._shop(shop["lines"]))
        offers.assert_not_called()
        self.assertEqual(self.s.clicks, [])
        self.assertEqual(self.s.sleeps, [0.3, 0.8, 0.3])
        self.assertIn("停止，钱读不到", self.s.texts())

    def test_reroll_must_match_expected_balance_and_cost_increments(self):
        change = self._shop_page(L("更换", 748, 967))
        settled = self._shop_page()
        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        r.st["played"] = {"同族": 2}
        with mock.patch.object(r, "_look", side_effect=[change["lines"], change["lines"], settled["lines"]]), \
             mock.patch.object(runner.market, "offers", return_value=[]), \
             mock.patch.object(
                 r, "_money",
                 side_effect=[100, 100, 96, 96, 96, 96, 96, 91, 91, 91, 91, 91],
             ), \
             mock.patch.object(r, "_next_round_btn", return_value=True) as next_btn:
            self.assertTrue(r._shop(change["lines"]))
        next_btn.assert_called_once_with(settled["lines"])
        self.assertEqual(self.s.clicks, [(748.0, 967.0, 0.35), (748.0, 967.0, 0.35)])
        self.assertEqual(self.s.sleeps, [0.3] * 5)
        self.assertNotIn("更换未确认", self.s.texts())

        r = self.new_runner(mode="pilot", pilot_idle_timeout=5.0)
        before = list(self.s.clicks)
        with mock.patch.object(r, "_look", return_value=change["lines"]), \
             mock.patch.object(runner.market, "offers", return_value=[]), \
             mock.patch.object(r, "_money", side_effect=[100, 100] + [93] * 9), \
             mock.patch.object(r, "_next_round_btn", return_value=True) as next_btn:
            self.assertFalse(r._shop(change["lines"]))
        next_btn.assert_not_called()
        self.assertEqual(self.s.clicks, before + [(748.0, 967.0, 0.35)])
        self.assertIn("更换未确认", self.s.texts())

    def test_settled_balance_waits_through_animation_until_expected(self):
        r = self.new_runner(mode="pilot")
        with mock.patch.object(r, "_money", side_effect=[None, None, None, 26]) as read:
            self.assertEqual(r._settled_balance(26), 26)
        self.assertEqual(read.call_count, 4)
        self.assertEqual(self.s.sleeps, [0.25, 0.3, 0.35])

    def test_settled_balance_never_infers_missing_money_from_offer_disappearance(self):
        r = self.new_runner(mode="pilot")
        with mock.patch.object(r, "_money", side_effect=[None] * 9) as read:
            self.assertIsNone(r._settled_balance(26))
        self.assertEqual(read.call_count, 9)
        self.assertEqual(self.s.sleeps, [0.25, 0.3, 0.35, 0.45, 0.55, 0.7, 0.9, 1.0])
        self.assertEqual(self.s.clicks, [])

    def test_balance_click_retries_only_after_two_unchanged_readings(self):
        r = self.new_runner(mode="pilot")
        with mock.patch.object(r, "_click") as click, \
             mock.patch.object(r, "_settled_balance", side_effect=[100, 93]) as settled:
            self.assertEqual(r._balance_click(857, 476, 100, 93, name="购买"), 93)
        self.assertEqual(click.call_count, 2)
        self.assertEqual(settled.call_args_list, [mock.call(93), mock.call(93)])
        self.assertIn("购买点击后余额未变化，重试点击（第2次）", self.s.texts())

    def test_balance_click_never_retries_after_changed_or_unreadable_balance(self):
        for after in (87, None):
            with self.subTest(after=after):
                self.s = FakeSession(state_dir=self.tmp)
                r = self.new_runner(mode="pilot")
                with mock.patch.object(r, "_click") as click, \
                     mock.patch.object(r, "_settled_balance", return_value=after):
                    self.assertEqual(r._balance_click(857, 476, 100, 93, name="购买"), after)
                self.assertEqual(click.call_count, 1)
                self.assertNotIn("重试点击", self.s.texts())

    def test_balance_click_stops_after_second_unchanged_click(self):
        r = self.new_runner(mode="pilot")
        with mock.patch.object(r, "_click") as click, \
             mock.patch.object(r, "_settled_balance", return_value=100):
            self.assertEqual(r._balance_click(857, 476, 100, 93, name="购买"), 100)
        self.assertEqual(click.call_count, 2)
        self.assertEqual(self.s.texts().count("购买点击后余额未变化"), 1)


class RecognitionAndValidationHelperTests(unittest.TestCase):
    def test_hand_counter_location_format_and_range(self):
        self.assertEqual(runner.hand_size([L("5/12", 965, 1005)]), 5)
        self.assertEqual(runner.hand_size([L("10／12", 1045, 1005)]), 10)
        self.assertEqual(runner.hand_size([L("12/12", 965, 980)]), 12)
        for bad in (
            L("4/12", 965, 1005), L("13/12", 965, 1005), L("5/4", 965, 1005),
            L("5/12", 965, 979), L("5/12", 1046, 1005), L("5/12 张", 965, 1005),
        ):
            with self.subTest(line=bad):
                self.assertIsNone(runner.hand_size([bad]))

    def test_confident_requires_minimum_count_and_thresholds(self):
        cards = hand_cards(5)
        self.assertTrue(runner.confident(cards))
        self.assertTrue(runner.confident(cards, 5))
        self.assertFalse(runner.confident(cards, 6))
        self.assertFalse(runner.confident(hand_cards(4)))
        low_rank = hand_cards(5)
        low_rank[2]["rank_conf"] = 0.79
        self.assertFalse(runner.confident(low_rank))
        low_suit = hand_cards(5)
        low_suit[2]["suit_conf"] = 0.59
        self.assertFalse(runner.confident(low_suit))
        low_rank[2]["rank_conf"] = 0.8
        low_suit[2]["suit_conf"] = 0.6
        self.assertTrue(runner.confident(low_rank))
        self.assertTrue(runner.confident(low_suit))

    def test_check_action_rejects_bad_indices_types_and_duplicate_positions(self):
        bad = [
            ("discard", [1], 0), ("play", [1, 1], 2), ("play", [0], 2),
            ("play", [11], 2), ("play", [], 2), ("play", [1, 2, 3, 4, 5, 6], 1),
            ("other", [1], 3), ("play", [True], 2), ("play", "1", 2), ("play", None, 2),
        ]
        for action, idx, discards in bad:
            with self.subTest(action=action, idx=idx), self.assertRaisesRegex(CardGameExit, "选牌指令异常"):
                runner.check_action(action, idx, 10, discards)
        runner.check_action("play", [1, 3, 5, 8, 10], 10, 0)
        runner.check_action("discard", [10], 10, 1)

    def test_displayed_price_labels_positions_and_ambiguity(self):
        for line, expected in (
            (L("7", 835, 476), 7), (L("18", 835, 476), 18),
            (L("5|购买", 857, 476), 5), (L("5丨购买", 857, 476), 5),
            (L("值5|购买", 857, 476), 5),
            (L("购买", 857, 476), None), (L("31购买", 857, 476), None),
            (L("15元", 835, 476), None), (L("5|更换", 835, 476), None),
            (L("7", 835, 464), 7), (L("7", 835, 463), None), (L("7", 900, 476), None),
        ):
            with self.subTest(line=line):
                self.assertEqual(runner.displayed_price([line], 857, 476), expected)
        ambiguous = [L("7", 835, 476), L("8|购买", 860, 476)]
        self.assertIsNone(runner.displayed_price(ambiguous, 857, 476))


class AdaptiveWaitTests(RunnerTestBase):
    def test_action_returns_as_soon_as_ocr_acknowledges_and_reuses_the_read(self):
        for action, old_status, new_status in (
            ("play", L("出牌1", 1400, 250), L("出牌0", 1400, 250)),
            ("discard", L("弃牌2", 400, 250), L("弃牌1", 400, 250)),
        ):
            with self.subTest(action=action):
                self.s = FakeSession(state_dir=self.tmp)
                r = self.new_runner(mode="pilot")
                acknowledged = page([L("回合1/5", 900, 150), new_status])
                old_page = page([
                    L("回合1/5", 900, 150), old_status,
                    L("出牌", 1400, 300), L("弃牌", 400, 300),
                ])
                old_page["on_click"] = lambda fake, x, y: fake.set_page(acknowledged)
                self.s.set_page(old_page)
                # _settle_action runs after the local remaining count is
                # decremented, so only the new count is an acknowledgement.
                r.st.update(plays=0 if action == "play" else 1, disc=1 if action == "discard" else 2)
                self.s.sleeps.clear()
                r._click(*PLAY_BTN, 0.2)

                r._settle_action(action)

                self.assertEqual(self.s.sleeps, [0.12])
                self.assertEqual(self.s.screen_calls, 1)
                # The acknowledged frame is handed to the strategy loop once;
                # it is not thrown away and immediately captured again.
                self.assertEqual(r._look(), acknowledged["lines"])
                self.assertEqual(self.s.screen_calls, 1)
                r._look()
                self.assertEqual(self.s.screen_calls, 2)

    def test_slow_play_acknowledgement_waits_without_failing_or_clicking_again(self):
        """Real scoring animations hid the new count beyond the old 2.4 s limit."""
        r = self.new_runner(mode="pilot")
        r.st.update(plays=3, disc=1)
        old_lines = [
            L("回合1/12", 900, 150), L("出牌4", 1400, 250), L("弃牌1", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        new_lines = [
            L("回合1/12", 900, 150), L("出牌3", 1400, 250), L("弃牌1", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        # Simulate OCR only becoming readable about 3.6 s after the click.
        self.s.ocr_handler = lambda frame: [dict(item) for item in (old_lines if self.s.clock < 3.6 else new_lines)]

        r._settle_action("play")

        self.assertEqual(self.s.clicks, [])
        self.assertGreaterEqual(self.s.clock, 3.6)
        self.assertLess(self.s.clock, 3.6 + runner._ACTION_POLL)
        self.assertEqual(self.s.sleeps, [runner._ACTION_POLL] * 30)
        self.assertEqual(r._next_lines, new_lines)
        self.assertNotIn("异常", self.s.texts())

    def test_play_acknowledgement_after_9_12_20_or_30_seconds_clicks_only_once(self):
        """The clicked action is observed, never clicked again, even when slow."""
        old_lines = [
            L("回合1/12", 900, 150), L("出牌4", 1400, 250), L("弃牌1", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        new_lines = [
            L("回合1/12", 900, 150), L("出牌3", 1400, 250), L("弃牌1", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        for confirmed_at in (9.0, 12.0, 20.0, 30.0):
            with self.subTest(confirmed_at=confirmed_at):
                self.s = FakeSession(state_dir=self.tmp)
                r = self.new_runner(mode="pilot")
                r.st.update(plays=3, disc=1)
                fake = self.s
                fake.ocr_handler = lambda frame: [
                    dict(item) for item in (old_lines if fake.clock < confirmed_at else new_lines)
                ]

                fake.click(*PLAY_BTN, 0.2)
                r._settle_action("play")

                self.assertEqual(len(fake.clicks), 1)
                self.assertGreaterEqual(fake.clock, confirmed_at)
                self.assertLess(fake.clock, confirmed_at + runner._SETTLE_SLOW_POLL)
                self.assertEqual(r._next_lines, new_lines)
                self.assertTrue(set(fake.sleeps) <= {runner._ACTION_POLL, runner._SETTLE_SLOW_POLL})
                if confirmed_at > runner._PLAY_SETTLE + 0.2:
                    self.assertIn(runner._SETTLE_SLOW_POLL, fake.sleeps)
                    self.assertIn("改为低频观察", fake.texts())
                else:
                    self.assertNotIn(runner._SETTLE_SLOW_POLL, fake.sleeps)
                self.assertNotIn("警告", fake.texts())
                self.assertNotIn("异常", fake.texts())

    def test_discard_uses_short_normal_phase_then_low_frequency_polling(self):
        r = self.new_runner(mode="pilot")
        r.st.update(plays=3, disc=2)
        old_lines = [
            L("回合1/12", 900, 150), L("出牌3", 1400, 250), L("弃牌3", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        new_lines = [
            L("回合1/12", 900, 150), L("出牌3", 1400, 250), L("弃牌2", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        self.s.ocr_handler = lambda frame: [
            dict(item) for item in (old_lines if self.s.clock < 8.2 else new_lines)
        ]

        self.s.click(*DISC_BTN, 0.2)
        r._settle_action("discard")

        self.assertEqual(len(self.s.clicks), 1)
        self.assertEqual(self.s.sleeps.count(runner._ACTION_POLL), 25)
        self.assertEqual(self.s.sleeps.count(runner._SETTLE_SLOW_POLL), 5)
        self.assertGreaterEqual(self.s.clock, 8.2)
        self.assertLess(self.s.clock, 8.2 + runner._SETTLE_SLOW_POLL)
        self.assertEqual(r._next_lines, new_lines)
        self.assertIn("弃牌仍在等待结果，改为低频观察", self.s.texts())
        self.assertNotIn("警告", self.s.texts())

    def test_warning_after_sixty_seconds_keeps_observing_until_late_acknowledgement(self):
        r = self.new_runner(mode="pilot")
        r.st.update(plays=3, disc=1)
        old_lines = [
            L("回合1/12", 900, 150), L("出牌4", 1400, 250), L("弃牌1", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        new_lines = [
            L("回合1/12", 900, 150), L("出牌3", 1400, 250), L("弃牌1", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        self.s.ocr_handler = lambda frame: [
            dict(item) for item in (old_lines if self.s.clock < 75.0 else new_lines)
        ]

        self.s.click(*PLAY_BTN, 0.2)
        r._settle_action("play")

        self.assertEqual(len(self.s.clicks), 1)
        self.assertGreaterEqual(self.s.clock, 75.0)
        self.assertLess(self.s.clock, 75.0 + runner._SETTLE_SLOW_POLL)
        self.assertEqual(r._next_lines, new_lines)
        self.assertEqual(self.s.sleeps.count(runner._ACTION_POLL), 84)
        self.assertGreaterEqual(self.s.sleeps.count(runner._SETTLE_SLOW_POLL), 64)
        self.assertEqual(self.s.texts().count("改为低频观察"), 1)
        self.assertEqual(self.s.texts().count("警告："), 1)
        self.assertIn("警告：出牌结果等待已超过60秒，继续低频观察", self.s.texts())
        self.assertNotIn("异常", self.s.texts())

    def test_missing_button_ocr_is_not_acknowledgement_and_wait_never_reclicks(self):
        r = self.new_runner(mode="pilot")
        r.st.update(plays=0, disc=2)
        old_lines = [
            L("回合1/5", 900, 150), L("出牌1", 1400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]

        class _StopWatching(Exception):
            pass

        def still_unconfirmed(frame):
            if self.s.clock >= 65.0:
                raise _StopWatching
            return [dict(item) for item in old_lines]

        self.s.ocr_handler = still_unconfirmed
        self.s.click(*PLAY_BTN, 0.2)
        with self.assertRaises(_StopWatching):
            r._settle_action("play")

        self.assertEqual(len(self.s.clicks), 1)
        self.assertGreaterEqual(self.s.clock, 65.0)
        self.assertEqual(self.s.sleeps.count(runner._ACTION_POLL), 84)
        self.assertGreater(self.s.sleeps.count(runner._SETTLE_SLOW_POLL), 50)
        self.assertIsNone(r._next_lines)
        self.assertIn("警告：出牌结果等待已超过60秒，继续低频观察", self.s.texts())
        self.assertNotIn("异常", self.s.texts())

    def test_exhausted_final_discard_without_readable_zero_confirms_once_after_normal_wait(self):
        old_lines = [
            L("回合5/14", 900, 150), L("出牌4", 1400, 250), L("弃牌1", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        common_new_lines = [
            L("回合5/14", 900, 150), L("出牌4", 1400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]
        for exhausted_label in (L("弃牌", 400, 250), None):
            with self.subTest(exhausted_label=exhausted_label):
                self.s = FakeSession(state_dir=self.tmp)
                fake = self.s
                r = self.new_runner(mode="pilot")
                r.st.update(plays=4, disc=0)
                new_lines = [dict(item) for item in common_new_lines]
                if exhausted_label is not None:
                    new_lines.insert(2, dict(exhausted_label))
                # The local count is already zero after the final discard.
                # OCR only drops the digit once the discard animation ends.
                fake.ocr_handler = lambda frame: [
                    dict(item) for item in (old_lines if fake.clock < 0.6 else new_lines)
                ]

                fake.click(*DISC_BTN, 0.2)
                r._settle_action("discard")

                self.assertEqual(len(fake.clicks), 1)
                self.assertGreaterEqual(fake.clock, 0.2 + runner._DISCARD_SETTLE)
                self.assertLess(fake.clock, 0.2 + runner._DISCARD_SETTLE + runner._ACTION_POLL)
                self.assertEqual(r._next_lines, new_lines)
                self.assertIn("弃牌次数已耗尽，最后一次弃牌按0次确认", fake.texts())
                self.assertNotIn("仍在等待结果", fake.texts())
                self.assertNotIn("警告", fake.texts())
                self.assertNotIn("异常", fake.texts())

    def test_missing_discard_counter_is_not_success_while_plays_remain_or_table_is_unconfirmed(self):
        table_without_counter = [
            L("回合5/14", 900, 150), L("出牌4", 1400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]

        class _StopWatching(Exception):
            pass

        for remaining, lines in (
            (1, table_without_counter),
            (0, [L("回合5/14", 900, 150), L("出牌4", 1400, 250)]),
            (0, [L("回合5/14", 900, 150), L("出牌3", 1400, 250),
                 L("对方", 1700, 300), L("回合", 500, 150)]),
        ):
            with self.subTest(remaining=remaining, lines=[item["t"] for item in lines]):
                self.s = FakeSession(state_dir=self.tmp)
                fake = self.s
                r = self.new_runner(mode="pilot")
                r.st.update(plays=4 if remaining == 0 else 3, disc=remaining)

                def still_unconfirmed(frame):
                    if fake.clock >= 65.0:
                        raise _StopWatching
                    return [dict(item) for item in lines]

                fake.ocr_handler = still_unconfirmed
                fake.click(*DISC_BTN, 0.2)
                with self.assertRaises(_StopWatching):
                    r._settle_action("discard")

                self.assertEqual(len(fake.clicks), 1)
                self.assertGreaterEqual(fake.clock, 65.0)
                self.assertIsNone(r._next_lines)
                self.assertNotIn("弃牌次数已耗尽", fake.texts())
                self.assertIn("警告：弃牌结果等待已超过60秒", fake.texts())
                self.assertNotIn("异常", fake.texts())

    def test_unconfirmed_play_is_not_retried_by_campaign_and_user_stop_still_works(self):
        r = self.new_runner(mode="campaign")
        r.st.update(plays=0, disc=2)
        old_lines = [
            L("回合1/12", 900, 150), L("出牌1", 1400, 250), L("弃牌2", 400, 250),
            L("对方", 1700, 300), L("回合", 500, 150),
        ]

        def unconfirmed_until_user_stops(frame):
            if self.s.clock >= 65.0:
                raise KeyboardInterrupt
            return [dict(item) for item in old_lines]

        self.s.ocr_handler = unconfirmed_until_user_stops

        def run_pilot():
            self.s.click(*PLAY_BTN, 0.2)
            r._settle_action("play")
            return "idle"

        with mock.patch.object(r, "_pilot_run", side_effect=run_pilot):
            with self.assertRaisesRegex(CardGameExit, "用户已停止（F8）"):
                r.run()
        # One initial PLAY click, then observation only: no generic-error retry
        # sleep (2 s), no new strategy round, and no second PLAY click.
        self.assertEqual(len(self.s.clicks), 1)
        self.assertGreaterEqual(self.s.clock, 65.0)
        self.assertIn(runner._SETTLE_SLOW_POLL, self.s.sleeps)
        self.assertNotIn("本轮异常", self.s.texts())
        self.assertIn("警告：出牌结果等待已超过60秒", self.s.texts())

    def test_campaign_click_requires_two_consecutive_confirmations(self):
        r = self.new_runner(mode="campaign")
        old_page = page([L("挑战", 1600, 900)])
        self.s.set_page(old_page)
        r._look()
        new_lines = [L("开始竞秘", 1500, 900)]
        answers = [new_lines, old_page["lines"], new_lines, new_lines]
        self.s.ocr_handler = lambda frame: answers.pop(0)
        self.s.sleeps.clear()

        r._campaign_click(1600, 900, wait=5, action="挑战")

        self.assertEqual(self.s.sleeps, [0.12] * 4)
        self.assertEqual(self.s.clicks, [(1600.0, 900.0, 0.0)])
        self.assertEqual(r._look(), new_lines)

    def test_campaign_click_without_expected_label_stops_before_input(self):
        r = self.new_runner(mode="campaign")
        self.s.set_page([L("跳过", 706, 989)])
        r._look()
        self.s.sleeps.clear()

        with self.assertRaisesRegex(CardGameExit, "未识别操作目标"):
            r._campaign_click(800, 900, wait=4, action="挑战", retry=True)
        self.assertEqual(self.s.sleeps, [])
        self.assertEqual(self.s.clicks, [])

    def test_campaign_click_does_not_trust_a_missing_label_alone(self):
        r = self.new_runner(mode="campaign")
        waiting = page([L("挑战", 1600, 900), L("红藤尽头", 900, 120)])
        still_same_page = page([L("红藤尽头", 900, 120)])
        waiting["on_click"] = lambda fake, x, y: fake.set_page(still_same_page)
        self.s.set_page(waiting)
        r._look()
        self.s.sleeps.clear()

        with self.assertRaisesRegex(CardGameExit, "过场未确认"):
            r._campaign_click(1600, 900, wait=2, action="挑战", retry=True)

        # No new page text appeared: an OCR-dropped button could still be the
        # old screen, so keep polling for the original 1.1 s timeout window.
        self.assertEqual(self.s.sleeps, [0.12] * 10)
        self.assertEqual(self.s.clicks, [(1600.0, 900.0, 0.0)])
        self.assertIsNone(r._next_lines)

    def test_table_click_waits_for_two_frames_without_its_marker(self):
        r = self.new_runner(mode="pilot")
        waiting = page([L("回合开始", 960, 300)])
        ready = page([L("准备出牌", 960, 300)])
        waiting["on_click"] = lambda fake, x, y: fake.set_page(ready)
        self.s.set_page(waiting)
        r._look()
        self.s.sleeps.clear()

        r._table_click(960, 300, ("回合开始",), 0.9)

        self.assertEqual(self.s.clicks, [(960.0, 300.0, 0.2)])
        self.assertEqual(self.s.sleeps, [0.12, 0.12])
        self.assertEqual(r._look(), ready["lines"])
        self.assertEqual(self.s.screen_calls, 4)

    def test_table_click_retries_once_after_full_timeout_when_marker_stays_visible(self):
        r = self.new_runner(mode="pilot")
        self.s.set_page(page([L("回合开始", 960, 300)]))
        self.s.sleeps.clear()

        with self.assertRaisesRegex(CardGameExit, "桌面点击未生效"):
            r._table_click(960, 300, ("回合开始",), 0.9)

        # Each click gets the full observation window; only a completely
        # unchanged screen gets the one retry, then the task stops.
        self.assertEqual(self.s.clicks, [(960.0, 300.0, 0.2), (960.0, 300.0, 0.2)])
        self.assertEqual(self.s.sleeps, [0.12] * 16)
        self.assertEqual(self.s.texts().count("桌面点击后画面未变化，重试点击（第2次）"), 1)
        self.assertEqual(r._next_lines, [L("回合开始", 960, 300)])

    def test_table_click_does_not_retry_when_the_screen_changed_unexpectedly(self):
        r = self.new_runner(mode="pilot")
        waiting = page([L("回合开始", 960, 300)])

        def on_click(fake, x, y):
            fake.current["lines"] = [L("回合开始", 960, 300), L("加载中", 960, 400)]

        waiting["on_click"] = on_click
        self.s.set_page(waiting)
        with self.assertRaisesRegex(CardGameExit, "桌面点击未生效"):
            r._table_click(960, 300, ("回合开始",), 0.9)

        self.assertEqual(self.s.clicks, [(960.0, 300.0, 0.2)])
        self.assertIn("桌面点击后画面已变化但未到预期状态，停止重试", self.s.texts())
        self.assertNotIn("重试点击（第2次）", self.s.texts())


if __name__ == "__main__":
    unittest.main(verbosity=2)
