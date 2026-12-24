"""Card-game turn pilot: hand decisions, action confirmation and page loop."""
from __future__ import annotations

import re

try:  # imported as ``src.cardgame.pilot``
    from . import decision
    from .errors import CardGameExit, _Stop
    from .shared import (
        DISC_BTN,
        ME_BOX,
        OPP_BOX,
        PLAY_BTN,
        SHOP_NEXT,
        _ACTION_POLL,
        _CLICK_POLL,
        _DISCARD_SETTLE,
        _PLAY_SETTLE,
        _SETTLE_SLOW_POLL,
        _SETTLE_WARN_AFTER,
        _UNKNOWN_PAGE_POLL,
        _UNSURE_POLL,
        _UNSURE_READS,
        _campaign_page,
        _ocr_signature,
        _table_round_start,
        _table_victory_reward,
        _text,
        check_action,
        confident,
        hand_size,
    )
except ImportError:  # pragma: no cover - direct script-style import
    import decision  # type: ignore
    from errors import CardGameExit, _Stop  # type: ignore
    from shared import (  # type: ignore
        DISC_BTN,
        ME_BOX,
        OPP_BOX,
        PLAY_BTN,
        SHOP_NEXT,
        _ACTION_POLL,
        _CLICK_POLL,
        _DISCARD_SETTLE,
        _PLAY_SETTLE,
        _SETTLE_SLOW_POLL,
        _SETTLE_WARN_AFTER,
        _UNKNOWN_PAGE_POLL,
        _UNSURE_POLL,
        _UNSURE_READS,
        _campaign_page,
        _ocr_signature,
        _table_round_start,
        _table_victory_reward,
        _text,
        check_action,
        confident,
        hand_size,
    )


class CardGamePilot:
    """Play the current match using the runner's OCR/input/state primitives."""

    def __init__(self, runner):
        self.runner = runner

    def settle_action(self, action, *, retry_after=None, baseline=None):
        """Wait until OCR acknowledges the clicked action.

        An unchanged old frame still showing the same remaining plays/discards is
        not an acknowledgement. Polling ends as soon as the new count or a named
        page appears. Keep normal polling during the initial grace period, then
        switch to low-frequency observation. Without ``retry_after`` this is a
        pure wait and reaching the warning threshold only logs a warning. The
        hand click passes ``retry_after`` and the pre-click OCR signature: at
        that point it returns ``'unchanged'`` only when the screen never moved
        (so the caller may retry once), or ``'changed'`` when OCR changed but
        did not reach an acknowledged state (so the caller must stop). Pause
        and stop still propagate immediately.

        The final discard is the one exception to requiring a readable new count:
        when the local discard count has reached zero, the game can stop showing
        a digit while the active table remains. Two stable reads after the normal
        grace period confirm that exhausted state; missing counts with discards
        remaining are never treated as success.
        """
        r = self.runner
        st = r.st
        key, target = ("plays", st.get("plays")) if action == "play" else ("discards", st.get("disc"))
        name = "出牌" if action == "play" else "弃牌"
        started = r.session.now()
        slow_at = started + (_PLAY_SETTLE if action == "play" else _DISCARD_SETTLE)
        warn_at = started + _SETTLE_WARN_AFTER
        slow_logged = False
        warn_logged = False
        exhausted_reads = 0
        moved_reads = 0
        moved = False
        deadline = started + retry_after if retry_after is not None else None
        r._sleep(_ACTION_POLL)
        while True:
            lines = r._look()
            if baseline is not None:
                if _ocr_signature(lines) == baseline:
                    moved_reads = 0
                else:
                    moved_reads += 1
                    if moved_reads >= 2:
                        moved = True
            text = _text(lines)
            status, _ = r._status(lines)
            acknowledged = status.get(key, "") == str(target)
            # A clearly different, named page (victory/shop/next round/summary)
            # also acknowledges the action.  Missing one OCR label is NOT
            # evidence of a transition: transient OCR noise must not return an
            # old hand to the strategy loop where it could be clicked again.
            page_changed = _campaign_page(lines, text) or any(
                marker in text for marker in ("胜利奖励", "桌边服务", "回合开始")
            )
            now = r.session.now()
            # When the last discard is spent, the table may still be active but
            # stop exposing a readable "0" for the discarded counter. Accept
            # that exhausted state only after the normal grace period, with two
            # consecutive reads whose plays count and table markers still match
            # the local state. A missing counter for any other discard is not
            # evidence of success.
            exhausted_ack = False
            if action == "discard" and target == 0 and status.get("discards") is None:
                table_still_matches = (
                    status.get("plays") == str(st.get("plays"))
                    and "出牌" in text
                    and "回合" in text
                    and ("对方" in text or "火漆" in text)
                )
                exhausted_reads = exhausted_reads + 1 if table_still_matches else 0
                exhausted_ack = exhausted_reads >= 2 and now >= slow_at
            else:
                exhausted_reads = 0
            if acknowledged or page_changed or exhausted_ack:
                r._next_lines = lines
                if exhausted_ack and not acknowledged and not page_changed:
                    r._log("弃牌次数已耗尽，最后一次弃牌按0次确认")
                return "confirmed"
            if not slow_logged and now >= slow_at:
                slow_logged = True
                r._log(
                    f"{name}仍在等待结果，改为低频观察"
                    + ("（画面未变化将重试）" if deadline is not None else f"（不会重复{name}）")
                )
            if not warn_logged and now >= warn_at:
                warn_logged = True
                r._log(
                    f"警告：{name}结果等待已超过{int(_SETTLE_WARN_AFTER)}秒，"
                    f"继续低频观察"
                )
            if deadline is not None and now >= deadline:
                r._next_lines = lines
                return "changed" if moved else "unchanged"
            r._sleep(_SETTLE_SLOW_POLL if slow_logged else _ACTION_POLL)

    def wait_markers_gone(self, markers, timeout):
        """Wait for two frames that no longer contain any of ``markers``."""
        r = self.runner
        deadline = r.session.now() + timeout
        missing = 0
        while True:
            r._sleep(_CLICK_POLL)
            lines = r._look()
            text = _text(lines)
            if not any(marker in text for marker in markers):
                missing += 1
                if missing >= 2:
                    r._next_lines = lines
                    return True
            else:
                missing = 0
            if r.session.now() >= deadline:
                return False

    def table_click(self, x, y, markers, timeout):
        """Click a table control, verify its marker disappears, retrying once.

        The original delay is retained as the worst-case timeout.  If a label
        remains readable and nothing else changed, click again after the full
        observation window. A changed but unexpected page is not clicked again.
        """
        r = self.runner
        before = r._look()
        ok, _ = r._click_verified(
            x,
            y,
            lambda lines: not any(marker in _text(lines) for marker in markers),
            name="桌面",
            timeout=timeout,
            delay=0.2,
            before=before,
            confirm_reads=2,
        )
        if not ok:
            raise _Stop(f"桌面点击未生效：等待“{'/'.join(markers)}”消失失败")

    def hand(self, ls, status):
        """Port of pilot.hand: play or discard one confirmed hand."""
        r = self.runner
        st = r.st
        rnd = status.get("round") or st.get("banner")
        if not rnd:
            raise CardGameExit("回合未识别")
        if st.get("selecting"):
            reset = next(
                (
                    line for line in ls
                    if str(line.get("t", "")).strip() == "重置"
                    and abs(line.get("cx", 1e9) - 350) < 65
                    and abs(line.get("cy", 1e9) - 810) < 40
                ),
                None,
            )
            if reset:
                r._log("选牌异常，重置后重新识别")
                ok, _ = r._click_verified(
                    reset["cx"],
                    reset["cy"],
                    lambda lines: not any(
                        str(line.get("t", "")).strip() == "重置"
                        and abs(line.get("cx", 1e9) - reset["cx"]) < 65
                        and abs(line.get("cy", 1e9) - reset["cy"]) < 40
                        for line in lines
                    ),
                    name="重置选牌",
                    timeout=1.5,
                    delay=0.2,
                    before=ls,
                    confirm_reads=2,
                )
                if not ok:
                    raise _Stop("重置选牌点击未生效")
            st.pop("selecting", None)
            r._save_state()
            return None
        frame, hand = r._hand()
        expected = hand_size(ls)
        if not confident(hand, expected):
            st["unsure"] = st.get("unsure", 0) + 1
            if st["unsure"] < _UNSURE_READS:
                r._sleep(_UNSURE_POLL)
                return None
            r._log(
                "手牌识别",
                len(hand),
                "界面张数",
                expected,
                "低置信位置",
                [(i, card.get("card"), card["rank_conf"], float(card["suit_conf"])) for i, card in enumerate(hand, 1)
                 if card["rank_conf"] < 0.8 or card["suit_conf"] < 0.6],
                "全部牌",
                [f"{card.get('card')} {card['rank_conf']}/{card['suit_conf']}" for card in hand],
            )
            r._save_debug(frame, "hand_unsure")
            # This error ends the current reading streak.  The campaign loop will
            # retry this failed round, and that retry deserves the full budget of
            # fresh reads; carrying 8 forward made every following poll fail
            # immediately and exhausted max_errors in a few seconds.
            st["unsure"] = 0
            raise CardGameExit("手牌不确定")
        st["unsure"] = 0
        if any(card.get("selected") for card in hand):
            raise CardGameExit("已选牌，检查状态")

        cards = [card["card"] for card in hand]
        if st.get("cur_round") != rnd:
            st.update(
                cur_round=rnd,
                disc=st.get("max_disc", 3),
                plays=st.get("max_plays", 3),
                pred=0,
                seen=[],
            )
        for key, target in (("plays", "plays"), ("discards", "disc")):
            value = status.get(key, "")
            if value.isdigit() and 0 <= int(value) <= 7:
                st[target] = int(value)
        if st.get("plays", 0) < 1:
            raise CardGameExit("无出牌次数")

        me = r._num(ME_BOX)
        round_no, total_rounds = rnd.split("/")
        opp = r._num(OPP_BOX)
        # A boss can exceed the previous target by several times. Never synthesize a score.
        if st.get("verified_round") != rnd or opp != st.get("verified_target"):
            previous = st.get("verified_target") if st.get("verified_round") != rnd else None
            opp = r._verify_target(opp, previous, status.get("opp"))
            st.update(verified_round=rnd, verified_target=opp)
            r._log("目标已核对", rnd, opp)
        if me is None or me != st.get("pred", 0):
            check_me = r._read_num(ME_BOX, grab=True)
            if me is None or check_me != me:
                raise CardGameExit("我方分数未确认")
        if me >= opp:
            st["won_wait"] = st.get("won_wait", 0) + 1
            if st["won_wait"] > 10:
                raise CardGameExit("分数异常（我方>=对方但没出胜利画面）")
            r._sleep(1.2)
            return None
        st["won_wait"] = 0
        st["last_play"] = st.get("plays") == 1
        st.setdefault("targets", {}).setdefault(total_rounds, {})[round_no] = opp

        if getattr(r, "experimental_strategy", False):
            # Upstream E_s records the enhanced-only hand/money baseline.
            if st.get("balance_round") != rnd:
                money = r._money()
                st["money"] = money if money is not None and 0 <= money <= 150 else None
                st["balance_round"] = rnd
            if not st.get("seen"):
                st["base_hand"] = max(
                    1, len(cards) - sum(k.get("name") == "特权" for k in st.get("knowers", []))
                )
                st["max_plays"] = st.get("plays")
            action, idx, best = decision.choose_play(cards, st, opp - me, enhanced=True)
        else:
            # Silver GUI/default: verified selection plus the classic planner.
            action, idx, best = decision.choose_play(cards, st, opp - me)
        check_action(action, idx, len(cards), st["disc"])
        r._log(rnd, me, "/", opp, "出弃", st["plays"], st["disc"], " ".join(cards), best["牌型"], best["分数"], action, idx)
        # Never act on a number/hand that changed while we were planning.
        again = r._hand(False)[1]
        if (
            not confident(again, len(cards))
            or any(card.get("selected") for card in again)
            or [card["card"] for card in again] != cards
        ):
            raise CardGameExit("手牌变化")
        st["selecting"] = True
        r._save_state()
        r._select(idx, before=again)
        st.pop("selecting", None)
        before = r._look()
        action_name = "出牌" if action == "play" else "弃牌"
        if action == "play":
            r._click(*PLAY_BTN, 0.2)
            for knower in st.get("knowers", []):
                if knower.get("name") == "双射之冠" and best["牌型"] in ("成对", "双发", "三方", "三二互证", "四家族"):
                    knower["red"] = knower.get("red", 0) + 8
                if knower.get("name") == "饱和集" and len(best.get("计分牌", [])) == 5:
                    knower["red"] = knower.get("red", 0) + 4
            st["pred"] = me + best["分数"]
            st["plays"] -= 1
            st.setdefault("played", {})
            st["played"][best["牌型"]] = st["played"].get(best["牌型"], 0) + 1
        else:
            r._click(*DISC_BTN, 0.2)
            st["disc"] = st.get("disc", 0) - 1
        st.setdefault("seen", []).extend(cards[i - 1] for i in idx)
        st["last_discards"] = st["disc"]
        r._save_state()
        for attempt in range(2):
            if attempt:
                r._log(f"{action_name}点击后画面未变化，重试点击（第{attempt + 1}次）")
                r._click(*(PLAY_BTN if action == "play" else DISC_BTN), 0.2)
            outcome = self.settle_action(
                action,
                retry_after=_PLAY_SETTLE if action == "play" else _DISCARD_SETTLE,
                baseline=_ocr_signature(before),
            )
            if outcome == "confirmed":
                return None
            if outcome == "changed":
                raise _Stop(f"{action_name}点击后画面已变化但未确认，停止重试")
        raise _Stop(f"{action_name}点击未生效，重试后仍未确认")

    def run(self):
        """Port of pilot.run's page state machine.

        Returns ``'idle'`` when the pilot reaches a campaign-owned page
        (settlement, lobby, reward, refill) or cannot confirm the page for
        ``pilot_idle_timeout`` seconds.  It deliberately never clicks any
        settlement, reward, refill or endless choice itself.
        """
        r = self.runner
        st = r.st
        idle = r.session.now()
        t = ""
        while r.session.now() - idle < r.pilot_idle_timeout:
            ls = r._look()
            t = _text(ls)
            if "购买铁币" in t or "补充" in t or "行程不足" in t:
                cancel = next((line for line in ls if str(line.get("t", "")).strip() == "取消"), None)
                if cancel:
                    ok, _ = r._click_verified(
                        cancel["cx"],
                        cancel["cy"],
                        lambda lines: not any(
                            marker in _text(lines)
                            for marker in ("购买铁币", "补充", "行程不足")
                        ),
                        name="取消补充提示",
                        timeout=1.5,
                        delay=0.2,
                        before=ls,
                        confirm_reads=2,
                    )
                    if not ok:
                        r._log("取消补充提示点击后画面未确认")
                r._log("停止，补充提示")
                return "idle"
            if _campaign_page(ls, t):
                r._log("交回推关流程", t[:250])
                return "idle"
            if "桌边服务" in t and "下一回合" in t:
                if not r._shop(ls):
                    return "idle"
                r._table_click(*SHOP_NEXT, ("下一回合", "桌边服务"), 1.3)
            elif _table_round_start(t):
                match = re.search(r"回合(\d+/\d+)", t)
                if match:
                    st["banner"] = match[1]
                r._table_click(960, 300, ("回合开始",), 0.9)
            elif _table_victory_reward(t):
                if st.get("cur_round") != st.get("rewarded_round"):
                    for knower in st.get("knowers", []):
                        if knower.get("name") == "苦修" and st.get("disc", 0) >= 3:
                            knower["mult"] = round(knower.get("mult", 1) + 0.3, 2)
                    st["rewarded_round"] = st.get("cur_round")
                    r._save_state()
                r._log("胜利", st.get("cur_round"))
                # clue/victory page: skip at once, then wait until the reward
                # heading is really gone instead of always sleeping a full second
                r._table_click(960, 250, ("胜利奖励", "秘密线索"), 1.0)
            elif ("出牌" in t or "弃牌" in t) and ("对方" in t or "火漆" in t) and "回合" in t:
                status, _ = r._status(ls)
                r._pilot_hand(ls, status)
            else:
                r._sleep(_UNKNOWN_PAGE_POLL)
                continue
            idle = r.session.now()
        r._log("停止，无法确认界面", t[:300])
        return "idle"
