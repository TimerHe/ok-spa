"""Shop phase for the card game: purchases, rerolls and bookkeeping."""
from __future__ import annotations

import re

import numpy as np
from PIL import Image, ImageOps

try:  # imported as ``src.cardgame.shop``
    from . import advise, decision, market, name_check
    from .errors import CardGameExit
    from .shared import (
        SHOP_NEXT,
        SHOP_REROLL,
        _SHOP_CLICK_SETTLE,
        _text,
        displayed_price,
    )
except ImportError:  # pragma: no cover - direct script-style import
    import advise  # type: ignore
    import decision  # type: ignore
    import market  # type: ignore
    import name_check  # type: ignore
    from errors import CardGameExit  # type: ignore
    from shared import (  # type: ignore
        SHOP_NEXT,
        SHOP_REROLL,
        _SHOP_CLICK_SETTLE,
        _text,
        displayed_price,
)

SLOTS = [(857, 476), (1397, 476), (857, 698), (1397, 698)]


def _reread(runner, region, target_cy):
    """OCR an enlarged crop and map its nearest line back to screen y."""
    if runner._last_frame is None:
        runner._screen()
    x1, y1, x2, y2 = (int(value) for value in region)
    raw = Image.fromarray(
        np.ascontiguousarray(runner._last_frame[y1:y2, x1:x2, ::-1]), "RGB"
    )
    raw = raw.resize((raw.width * 2, raw.height * 2), Image.Resampling.LANCZOS)
    lines = runner._ocr_image(raw) or []
    if not lines:
        return ""
    best = min(lines, key=lambda line: abs(y1 + float(line.get("cy", 0)) / 2 - target_cy))
    return str(best.get("t", ""))


def _parse_slot(runner, lines, x, y):
    """Read one E_s shop offer, retrying a partial/uncertain name at 2x."""
    from .es_value import MODELED

    known = set(MODELED) | set(market.LAGER)
    names = [
        line for line in lines
        if abs(line.get("cx", 1e9) - (x - 211)) <= 55
        and abs(line.get("cy", 1e9) - (y - 167)) <= 12
    ]
    if any(
        "暂无道具" in str(line.get("t", ""))
        for line in lines
        if x - 340 < line.get("cx", 1e9) < x + 95
        and y - 205 < line.get("cy", 1e9) < y + 25
    ):
        return None
    desc = "".join(
        str(line.get("t", "")).replace(" ", "")
        for line in lines
        if x - 294 < line.get("cx", 1e9) < x + 80
        and y - 150 < line.get("cy", 1e9) < y - 42
    )
    title = str(names[0].get("t", "")) if len(names) == 1 else ""
    name, why = name_check.shop_name(title, desc, known)
    hanzi = name_check.hanzi(title)
    partial = len(hanzi) < 2 or any(hanzi in known_name for known_name in known if known_name != hanzi)
    if name is None and (len(names) != 1 or partial or "unconfirmed" in why):
        reread = _reread(runner, (x - 290, y - 182, x - 130, y - 152), y - 167)
        name, why = name_check.shop_name(reread, desc, known)
    if name is None or name not in known:
        return None
    if name in market.LAGER and ("提升" not in desc or market.LAGER[name][0] not in desc):
        return None
    local, full = runner._price((x, y)), displayed_price(lines, x, y)
    if full and local not in (99, full):
        return None
    price = full or local
    if price is None or not 1 <= price <= 18:
        return None
    return dict(name=name, price=price, desc=desc, why=why)


def _es_ready(lines):
    text = _text(lines)
    return (
        "桌边服务" in text
        and "领取" not in text
        and "确认" not in text
        and any(
            str(line.get("t", "")).replace(" ", "") == "下一回合"
            and abs(line.get("cx", 1e9) - 1203) < 25
            and abs(line.get("cy", 1e9) - 967) < 20
            for line in lines
        )
    )


def _sell_price_crop(runner, button):
    """Fallback read for the refund digits immediately left of 出售."""
    if runner._last_frame is None:
        return None
    x, y = button["cx"], button["cy"]
    raw = Image.fromarray(
        np.ascontiguousarray(runner._last_frame[y - 14:y + 14, x - 84:x - 52, ::-1]), "RGB"
    )
    gray = ImageOps.autocontrast(raw.convert("L"))
    gray = gray.resize((gray.width * 5, gray.height * 5), Image.Resampling.LANCZOS)
    lines = runner._ocr_image(gray) or []
    if len(lines) == 1:
        text = str(lines[0].get("t", "")).strip()
        if re.fullmatch(r"[0-9]|1[0-9]", text):
            return int(text)
    return None


def _sale_button(runner, popup, row_y, name, held):
    """Return the verified 出售 button for this held-knower popup."""
    text = "".join(str(line.get("t", "")).replace(" ", "") for line in popup)
    if market.sale_status({"desc": text}) is False:
        return None
    buttons = [
        line for line in popup
        if abs(line.get("cx", 1e9) - 511) < 24
        and abs(line.get("cy", 1e9) - row_y) <= 26
        and str(line.get("t", "")).strip() in ("出售", "卖出")
    ]
    if len(buttons) != 1:
        return None
    button = buttons[0]
    titles = [
        str(line.get("t", "")).replace(" ", "")
        for line in popup
        if abs(line.get("cx", 1e9) - 548) < 40
        and abs(line.get("cy", 1e9) - button.get("cy", 1e9) - 43) < 13
    ]
    desc = "".join(
        str(line.get("t", ""))
        for line in sorted(
            (
                line for line in popup
                if 430 < line.get("cx", 1e9) < 630
                and line.get("cx", 1e9) - 9 * len(str(line.get("t", "")).replace(" ", "")) < 500
                and button.get("cy", 1e9) + 75 < line.get("cy", 1e9) < button.get("cy", 1e9) + 200
            ),
            key=lambda line: (line.get("cy", 1e9), line.get("cx", 1e9)),
        )
    )
    got, why = name_check.held_name(titles[0] if len(titles) == 1 else "", desc, held)
    if got is None:
        reread = _reread(
            runner,
            (button.get("cx", 0) - 20, button.get("cy", 0) + 26, button.get("cx", 0) + 90, button.get("cy", 0) + 60),
            button.get("cy", 0) + 43,
        )
        got, why = name_check.held_name(reread, desc, held)
    if got != name:
        runner._log("出售核对", name, why, "| 描述", desc[:40])
    return button if got == name else None


def _sell_knower(runner, st, index, money, item_price):
    """Sell exactly one verified instance; any ambiguous UI state is a stop."""
    from .es_value import ValueShop

    knower = st["knowers"][index]
    name = knower["name"]
    expected = ValueShop.refund(knower)
    if expected is None or money + expected < item_price:
        return False
    lines = runner._look()
    label = next(
        (
            line for line in lines
            if "知情者" in str(line.get("t", ""))
            and line.get("cx", 1e9) < 500
            and line.get("cy", 1e9) < 400
        ),
        None,
    )
    y0 = label.get("cy", 0) + 48 if label else None
    if y0 is None or not 245 <= y0 <= 310:
        return False
    held = [item["name"] for item in st["knowers"]]
    pitch = 63 if len(held) <= 5 else 55
    for row in sorted(range(len(held)), key=lambda item: abs(item - index)):
        row_y = y0 + row * pitch
        _, lines = runner._click_verified(
            340,
            row_y,
            lambda fresh: any(
                str(line.get("t", "")).strip() in ("出售", "卖出")
                for line in fresh
            ),
            name="选择知情者",
            timeout=1.2,
            delay=0.2,
            poll=0.25,
            before=lines,
        )
        popup = [
            line for line in lines
            if 400 < line.get("cx", 1e9) < 610 and row_y - 75 < line.get("cy", 1e9) < row_y + 230
        ]
        button = _sale_button(runner, popup, row_y, name, held)
        if button:
            prices = []
            for line in popup:
                text = str(line.get("t", "")).strip()
                if (
                    abs(line.get("cx", 1e9) - 442) < 20
                    and abs(line.get("cy", 1e9) - button.get("cy", 1e9)) < 18
                    and re.fullmatch(r"\+?\d{1,2}", text)
                ):
                    prices.append(int(text.lstrip("+")))
            shown = prices[0] if len(prices) == 1 else _sell_price_crop(runner, button)
            if shown == expected:
                _, lines = runner._click_verified(
                    button["cx"],
                    button["cy"],
                    lambda fresh: not any(
                        str(line.get("t", "")).strip() in ("出售", "卖出")
                        for line in fresh
                    ),
                    name="出售",
                    timeout=1.5,
                    delay=0.2,
                    poll=0.25,
                    before=lines,
                    confirm_reads=2,
                )
                after = runner._settled_balance(money + shown)
                lines = runner._look()
                count = re.search(r"知情者(\d+)/(\d+)", _text(lines))
                if (
                    after != money + shown
                    or not count
                    or int(count[1]) != len(st["knowers"]) - 1
                ):
                    raise CardGameExit("出售结果未确认，停止")
                st["knowers"].pop(index)
                if name in st.get("owned", []):
                    st["owned"].remove(name)
                runner._save_state()
                runner._log("出售", name, "返还", shown, "余额", after)
                return True
        ok, lines = runner._click_verified(
            1700,
            160,
            lambda fresh: _es_ready(fresh)
            and not any(
                str(line.get("t", "")).strip() in ("出售", "卖出")
                for line in fresh
            ),
            name="关闭出售弹窗",
            timeout=1.5,
            delay=0.2,
            poll=0.25,
            before=lines,
            confirm_reads=2,
        )
        if not ok:
            raise CardGameExit("出售弹窗未关闭，停止")
        if button:
            break
    runner._log("取消换卡，名称或售价未确认", name)
    return False


class CardGameShop:
    """Run one shop visit through the runner's OCR/click/state primitives."""

    def __init__(self, runner):
        self.runner = runner

    def run(self, ls):
        r = self.runner
        st = r.st
        if decision.shop_mode(getattr(r, "experimental_strategy", False), st.get("cur_round")) == decision.ES:
            return self._run_es(ls)
        rerolls = 0
        for turn in range(7):
            ls = r._look()
            t = _text(ls)
            if "桌边服务" not in t or "下一回合" not in t or "领取" in t or "确认" in t:
                return False
            count = re.search(r"知情者(\d+)/(\d+)", t)
            if not count:
                # Without the knower count a purchase cannot be accounted for.
                r._log("知情者数量未确认，跳过交易")
                return True
            n, slots = int(count[1]), int(count[2])
            if not 1 <= slots <= 9 or n > slots:
                r._log("知情者数量不符，跳过交易", count[0])
                return True
            knowers = st.setdefault("knowers", [])
            if n == len(knowers) + 1 and st.get("pending"):
                # Bought, but the script stopped before recording it.
                knowers.append(st["pending"])
                r._log("补记知情者", st["pending"].get("name"))
                st["pending"] = None
            while n > len(knowers):
                # Unknown extra knower: placeholder keeps play going.
                knowers.append(dict(id="named", name="未知知情者"))
                r._log("补记未知知情者")
            if n < len(knowers):
                st["knowers"] = knowers[:n]
                r._log("知情者按屏幕修正", count[1])
            if n != len(st.get("knowers", [])):
                r._log("知情者数量不符，跳过交易", count[0])
                return True
            st["slots"] = slots
            r._save_state()

            money = r._stable_money()
            if money is None:
                r._sleep(0.8)
                money = r._stable_money()  # label sometimes unreadable right after a purchase
            if money is None and turn > 0:
                return True  # already shopped this round: move on
            if money is None:
                r._log("停止，钱读不到", money)
                return False

            rows = market.offers(st, ls)
            if getattr(r, "experimental_strategy", False):
                rows = market.select_lagers(st, rows)
            r._log("商店", money, [l["t"] for l in ls if min(abs(l.get("cy", 1e9) - 309), abs(l.get("cy", 1e9) - 531)) < 10], [(row[0], row[1]) for row in rows])
            for w, n, x, y, rec in rows:
                local = r._price((x, y))
                full = displayed_price(ls, x, y)
                if full and local not in (99, full):
                    r._log("价格不一致，跳过", n, full, local)
                    continue
                cost = full or local
                if cost == 99:
                    r._log("价格未识别，跳过", n)
                    continue
                if cost > money or not 1 <= cost <= 18 or (money - cost < 5 and w < 10):
                    continue
                verify = r._look()
                if not r._offer_present(market.offers(st, verify), n, x, y) or "下一回合" not in _text(verify):
                    return False
                verified_full = displayed_price(verify, x, y)
                verified_local = r._price((x, y))
                if (verified_full not in (None, cost) or verified_local not in (99, cost)
                        or cost not in (verified_full, verified_local)):
                    r._log("价格不一致，跳过", n, cost, verified_full, verified_local)
                    continue
                st["pending"] = rec
                r._save_state()  # remembered in case stopped before purchase is recorded
                after = r._balance_click(
                    x, y, money, money - cost, name="购买"
                )
                if after != money - cost:
                    r._log("交易待核实", money, n, cost, after)
                    return False
                if rec:
                    st.setdefault("knowers", []).append(rec)
                else:
                    h, inc_b, inc_r = market.LAGER[n]
                    a, c = st.setdefault("levels", {}).get(h, advise.BASE[h])
                    st["levels"][h] = [a + inc_b, c + inc_r]
                st["pending"] = None
                st.setdefault("owned", []).append(n)
                r._save_state()
                r._log("买入", n, cost, after, rec)
                break
            else:
                if money >= 23 and turn < 3 and any(
                    str(line.get("t", "")).strip() == "更换"
                    and abs(line.get("cx", 1e9) - 748) < 25
                    and abs(line.get("cy", 1e9) - 967) < 25
                    for line in ls
                ):
                    expected = money - 4 - rerolls
                    # Each reroll costs one more than the previous: 4, 5, 6.
                    # Wait adaptively for the deduction, then still require a
                    # second equal read before treating the reroll as settled.
                    after = r._balance_click(
                        *SHOP_REROLL, money, expected, name="更换"
                    )
                    if after != expected or r._stable_money() != expected:
                        r._log("更换未确认")
                        return False
                    rerolls += 1
                    continue
                return r._next_round_btn(ls)
        return False

    def _run_es(self, ls):
        """E_s shop: verified purchases/swaps, higher-value offers and rerolls."""
        from .es_value import MODELED, TARGETS, ValueShop

        r = self.runner
        st = r.st
        rerolls = 0
        for _step in range(12):
            ls = r._look()
            if not _es_ready(ls):
                return False
            count = re.search(r"知情者(\d+)/(\d+)", _text(ls))
            if not count:
                r._log("知情者数量未确认，跳过交易")
                return True
            n, slots = int(count[1]), int(count[2])
            if not 1 <= slots <= 9 or n > slots:
                r._log("知情者数量不符，跳过交易", count[0])
                return True
            knowers = st.setdefault("knowers", [])
            if n == len(knowers) + 1 and st.get("pending"):
                knowers.append(st["pending"])
                r._log("补记知情者", st["pending"].get("name"))
                st["pending"] = None
            while n > len(knowers):
                knowers.append(dict(id="named", name="未知知情者"))
                r._log("补记未知知情者")
            if n < len(knowers):
                st["knowers"] = knowers[:n]
                r._log("知情者按屏幕修正", count[1])
            if n != len(st.get("knowers", [])):
                r._log("知情者数量不符，跳过交易", count[0])
                return True
            st["slots"] = slots
            r._save_state()
            money = r._stable_money()
            if money is None:
                money = r._stable_money()
            if money is None:
                r._log("停止，钱读不到", money)
                return False
            items = [_parse_slot(r, ls, *xy) for xy in SLOTS]
            try:
                rnd = int(str(st.get("cur_round", "1/3")).split("/")[0])
            except ValueError:
                rnd = 1
            policy = ValueShop(st, money, rnd, TARGETS)
            kind, slot, index = policy.choose(items, rerolls, allow_sell=r.allow_sell)
            r._log(
                "E_s商店", money,
                [(item["name"], item["price"]) for item in items if item],
                kind,
            )
            if kind == "leave":
                return True
            if kind == "reroll":
                if not any(
                    str(line.get("t", "")).strip() == "更换"
                    and abs(line.get("cx", 1e9) - 748) < 25
                    and abs(line.get("cy", 1e9) - 967) < 25
                    for line in ls
                ):
                    return True
                expected = money - 4 - rerolls
                after = r._balance_click(
                    *SHOP_REROLL, money, expected, name="更换"
                )
                if after != expected or r._stable_money() != expected:
                    r._log("更换未确认")
                    return False
                rerolls += 1
                continue
            item = items[slot]
            x, y = SLOTS[slot]
            if kind == "swap":
                if not r.allow_sell:
                    r._log("卖牌未开启，取消换卡", item["name"])
                    return _es_ready(r._look())
                if not _sell_knower(r, st, index, money, item["price"]):
                    return _es_ready(r._look())
                money = r._stable_money()
            ls = r._look()
            if not _es_ready(ls) or money is None or money < item["price"]:
                return False
            verify = _parse_slot(r, ls, x, y)
            if (
                not verify
                or verify["name"] != item["name"]
                or verify["price"] != item["price"]
            ):
                r._log("购买前核对失败", item["name"])
                return False
            rec = None if item["name"] in market.LAGER else policy.rec_for(item)
            st["pending"] = rec
            r._save_state()
            after = r._balance_click(
                x, y, money, money - item["price"], name="购买"
            )
            if after != money - item["price"]:
                r._log("交易待核实", money, item["name"], item["price"], after)
                return False
            if rec:
                st.setdefault("knowers", []).append(rec)
            else:
                host, blue, red = market.LAGER[item["name"]]
                base = st.setdefault("levels", {}).get(host, advise.BASE[host])
                st["levels"][host] = [base[0] + blue, base[1] + red]
            st["pending"] = None
            st.setdefault("owned", []).append(item["name"])
            r._save_state()
            r._log("买入", item["name"], item["price"], after, rec)
        return _es_ready(r._look())
