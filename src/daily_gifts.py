"""Opt-in daily partner gifts, using the existing daily task's guarded input."""
from copy import deepcopy

from src import gift_plan as plan, keybindings
from src.daily import ModuleResult
from src.daily_gift_reader import GiftReader, Page
from src.daily_rewards import DailyRewardsRunner, RewardsError, _is_stopped_error
from src.pending_charges import default_ledger

#: Ledger blocking group shared by partner-gift and gift-restock records.
GIFT_GROUP = "partner_gifts"


class GiftRunner(DailyRewardsRunner):
    PROFILE_TIMEOUT = 20
    SEEK_DELAY = .15
    SEEK_LOCKED_LIMIT = 12

    def __init__(self, session, reader=None, ledger=None, **kwargs):
        super().__init__(session, reader=reader or GiftReader(getattr(session, "task", None)), **kwargs)
        self.ledger = ledger if ledger is not None else default_ledger()
        self.pending = ""
        self.spent = 0
        self.sent = 0
        self.shared_left = None
        self.locked_seen = set()
        self.progress = {}

    def _progress(self, name, status):
        if self.progress.get(name) == status:
            return
        self.progress[name] = status
        task = getattr(self.session, "task", None)
        if task is not None:
            task.info_set(plan.PROGRESS_KEY, self.progress.copy())
        if isinstance(status, int) and status:
            self._note(f"{name}已赠礼{'零一二三'[status]}次。")

    def _see(self, *kinds, timeout=10, predicate=None):
        def read(image):
            if "world" in kinds and self._is_world(image):
                return Page("world")
            page = self.reader.read(image)
            if page and page.kind in kinds and (predicate is None or predicate(page)):
                return page
            return None

        return self._stable(read, f"未能核实页面或结果（{' / '.join(kinds)}），已停止。", timeout)

    def _back(self):
        self._press(keybindings.key_for("back"))

    def _menu_from_world(self):
        # A previous flow may have left the game inside a story instance.  Leave
        # its pause overlay / in-instance HUD first, then continue as usual.
        self._leave_instance(self._capture())
        self._see("world")
        self._back()
        self._see("menu")

    def _leave(self, page):
        # Never send an escape on an unknown page or a pending transaction.
        for _ in range(6):
            if page.kind == "world":
                return
            if page.kind == "visitor":
                self._click(*page.button)
            elif page.kind == "bag":
                if self.reader.read(self._capture()) != page:
                    raise RewardsError("关闭前赠礼页面已变化。")
                self._click(1231, 41)
            elif page.kind in {"menu", "profile", "offer", "exchange", "shop", "listing", "locked"}:
                self._back()
            else:
                break
            page = self._see("world", "visitor", "menu", "profile", "exchange", "shop", "listing", "locked",
                             predicate=lambda new: new.kind != page.kind)
        raise RewardsError("无法确认已返回主界面。")

    def _find(self, name):
        self._menu_from_world()
        self._click(757, 382)
        page = self._see("profile", "locked", timeout=self.PROFILE_TIMEOUT)
        # E may wrap or stop at the far end. In the latter case walk back
        # with Q. Never treat the previous portrait as the requested one.
        # A locked partner shows a banner instead of the profile stats and
        # has no readable name, so keep pressing E past it until a named
        # portrait appears; the locked count bounds the walk.
        for key in ("e", "q"):
            seen = set()
            locked = 0
            while len(seen) < 60:
                if page.kind == "profile" and page.name == name:
                    return page
                if page.kind == "locked":
                    self._record_locked()
                    locked += 1
                    if locked > self.SEEK_LOCKED_LIMIT:
                        break
                elif page.name in seen:
                    break
                else:
                    seen.add(page.name)
                self._press(key)
                self._wait(self.SEEK_DELAY)
                page = self._see("profile", "locked", timeout=self.PROFILE_TIMEOUT)
            if page.kind == "profile" and page.name == name:
                return page
        self._leave(page)
        return None

    def _record_locked(self):
        """Keep the skipped locked partner in the report for the user."""
        detail = self.reader.locked_detail(self._capture())
        if detail in self.locked_seen:
            return
        self.locked_seen.add(detail)
        self._note(f"未解锁的同谋（{detail}），已跳过。" if detail else "未解锁的同谋，已跳过。")

    def _open_bag(self, name):
        profile = self._find(name)
        if not profile:
            self._note(f"{name} · 未在同谋列表中找到，跳过。")
            return None
        if profile.level >= 10:
            self._note(f"{name} · 默契已达 10 级，跳过。")
            self._leave(profile)
            return None
        self._click(547, 192)
        page = self._see("office", "interact", "talk", "visitor", timeout=45)
        if page.kind == "office":
            if page.name != name:
                raise RewardsError("返回事务所提示中的同谋不一致。")
            self._click(*page.button)
            page = self._see("interact", "talk", "visitor", timeout=60)
        for _ in range(5):
            if page.kind != "interact":
                break
            self._check()
            self.session.scroll(720, 351, -1)
            self._wait(.3)
            page = self._see("interact", "talk", "visitor")
        if page.kind == "interact":
            raise RewardsError("向下滚动 5 次后仍选中互动，未按交互键。")
        if page.kind == "talk":
            self._press(keybindings.key_for("interact"))
            page = self._see("visitor")
        if (page.name, page.level) != (name, profile.level):
            raise RewardsError("访客姓名或默契等级与侧写不一致。")
        self._press(keybindings.key_for("interact"))
        bag = self._see("bag")
        if (bag.name, bag.level) != (name, profile.level):
            raise RewardsError("赠礼页同谋或等级已变更。")
        return bag

    def _dispatch(self, kind, page, detail, verify):
        self._check()
        if self.reader.read(self._capture()) != page:
            raise RewardsError("提交前页面已变化，未点击。")
        self.pending = self.ledger.begin(
            kind, task="AutoDailyTask", detail=detail, group=GIFT_GROUP)["id"]
        if not self.ledger.mark_dispatched(self.pending):
            raise RewardsError("无法记录派发状态，未点击。")
        self._click(*page.button)
        receipt = verify()
        if not self.ledger.settle(self.pending):
            raise RewardsError("核销失败，已停止。")
        self.pending = ""
        return receipt

    def _send_batch(self, bag, row, purchased=None):
        allowed = [plan.quality(purchased)] if purchased else row["allow"]
        limit = 1 if purchased else bag.counts.needed(row["goal"])
        choices = [tile for tier in ("purple", "gold") if tier in allowed
                   for tile in bag.tiles if tile.tier == tier]
        chosen = {}
        gifts = []
        for tile in choices:
            while len(gifts) < limit:
                previous, stock = chosen.get(tile.x, (0, None))
                if previous == stock:
                    break
                self._click(tile.x, 594)
                selected = self._see("selected", predicate=lambda p: p.stacks != tuple(sorted(chosen.items())))
                current = dict(selected.stacks)
                amount, available = current.get(tile.x, (0, 0))
                if (selected.name != bag.name or selected.counts != bag.counts
                        or not bag.level <= selected.level <= 10
                        or amount != previous + 1 or available < amount
                        or (stock is not None and stock != available)
                        or current != {**chosen, tile.x: (amount, available)}
                        or not any(t.x == tile.x and t.tier == tile.tier for t in selected.tiles)):
                    raise RewardsError("选礼后同谋、次数、品质或选中数量发生变化。")
                if purchased and selected.item != purchased:
                    self._click(991, 658)
                    if self._see("bag") != bag:
                        raise RewardsError("未能确认已取消选礼。")
                    break
                chosen = current
                gifts.append(tile.tier)
            if len(gifts) == limit:
                break
        if not gifts:
            return None
        count = len(gifts)
        expected = plan.Counts(bag.counts.left - count, bag.counts.shared - count)
        receipt = self._dispatch(
            "partner_gift", selected,
            dict(partner=bag.name, qualities=gifts, quantity=count, left=bag.counts.left,
                 shared=bag.counts.shared),
            lambda: self._gift_receipt(bag, expected))
        self.sent += count
        self._note(f"{bag.name} · 已核实赠送 {count} 份，今日全员还可送 {expected.shared} 份。")
        return receipt

    def _gift_receipt(self, bag, expected):
        def matches(page):
            return (page.name == bag.name and bag.level <= page.level <= 10
                    and (page.kind != "bag" or page.counts == expected))

        page = self._see("bag", "gift_dialog", timeout=30, predicate=matches)
        if page.kind == "gift_dialog":
            if self.reader.read(self._capture()) == page:
                self._click(*page.button)
            page = self._see("bag", "visitor", "world", timeout=30, predicate=matches)
            if page.kind == "world":
                page = self._open_bag(bag.name)
                if not page or not matches(page):
                    raise RewardsError("退出赠礼后未能核对剩余次数，未重复赠送。")
            elif page.kind == "visitor":
                self._press(keybindings.key_for("interact"))
                page = self._see("bag", predicate=matches)
        return page

    def _restock(self, bag, row, remaining):
        # A missing tile alone never proves a shortage. Require zero owned
        # on the exact offer, and verify both the inventory and the debit.
        items = [i for i in plan.options(row["name"]) if plan.quality(i) in row["allow"]
                 and plan.PRICES[plan.quality(i)] <= remaining]
        if not items:
            self._note(f"{bag.name} · 未授权补买或预算不足，跳过。")
            self._leave(bag)
            return None
        item = min(items, key=lambda i: plan.PRICES[plan.quality(i)])
        price = plan.PRICES[plan.quality(item)]
        self._leave(bag)
        self._menu_from_world()
        self._click(979, 382)
        offer = self._see("exchange", "listing")
        if offer.kind == "exchange":
            self._click(*offer.button)
            offer = self._see("listing", "offer")
        if offer.kind == "listing":
            buttons = dict(offer.tiles)
            if item not in buttons:
                self._note(f"{bag.name} · 内幕交换未找到 {item}，跳过。")
                self._leave(offer)
                return None
            self._click(*buttons[item])
            offer = self._see("offer")
        if offer.item != item or offer.price != price:
            raise RewardsError("内幕交换的礼物或价格不匹配。")
        if offer.stock != 0 or offer.balance < price:
            self._note(f"{bag.name} · 已有库存或古董币不足，跳过补买。")
            self._leave(offer)
            return None
        receipt = self._dispatch(
            "gift_purchase", offer, dict(partner=bag.name, item=item, price=price, balance=offer.balance),
            lambda: self._see("offer", predicate=lambda p: p.item == item and p.price == price
                              and p.stock == 1 and p.balance == offer.balance - price))
        self.spent += price
        self._note(f"{bag.name} · 已核实补买 {item} × 1，花费 {price} 古董币。")
        self._leave(receipt)
        return item

    def _recipient(self, row, budget):
        name = row["name"]
        bag = self._open_bag(name)
        if not bag:
            return
        goal = row["goal"]
        if self.shared_left is not None and bag.counts.shared != self.shared_left:
            raise RewardsError("切换同谋后共享次数发生变化，停止赠礼。")
        self.shared_left = bag.counts.shared
        if bag.counts.left < 3:
            self._progress(name, 3 - bag.counts.left)
        while bag.level < 10 and bag.counts.needed(goal):
            receipt = self._send_batch(bag, row)
            if receipt is None:
                self._note(f"{name} · 背包没有可用的授权礼物。")
                remaining = budget - self.spent
                item = self._restock(bag, row, remaining)
                if not item:
                    return
                reopened = self._open_bag(name)
                if not reopened or reopened.counts != bag.counts or reopened.level != bag.level:
                    raise RewardsError("补买后同谋或剩余次数变化，已停止。")
                receipt = self._send_batch(reopened, row, purchased=item)
                if receipt is None:
                    raise RewardsError("未找到刚补买的礼物，不再购买。")
            bag = receipt
            self.shared_left = bag.counts.shared
            self._progress(name, 3 - bag.counts.left)
        self._note(f"{name} · 默契 {bag.level} 级，今日已赠 {3 - bag.counts.left}/{goal}，"
                   f"全员剩余 {bag.counts.shared}。")
        self._leave(bag)

    def run(self, config):
        value = plan.tier_plan(deepcopy(config.get(plan.PLAN_KEY, plan.defaults())))
        status = "completed"
        reason = ""
        try:
            if error := plan.invalid(value):
                raise RewardsError(error)
            if (config.get("Read Only (No Claim)", True) is not False
                    or config.get(plan.SWITCH) is not True or not value["rows"]):
                status, reason = "not_applicable", "同谋赠礼未开启、未配置收礼人或处于只读模式。"
            else:
                state = self.ledger.snapshot()
                waiting = state.pending if state.corrupt else state.blocking_for(GIFT_GROUP)
                if state.corrupt or waiting:
                    self.pending = ", ".join(r["id"] for r in waiting)
                    raise RewardsError("待核账本存在未决记录或不可读。")
                self.progress = {row["name"]: "pending" for row in value["rows"]}
                for row in value["rows"]:
                    name = row["name"]
                    if self.shared_left == 0:
                        self._note("今日全员赠礼次数已用尽，结束赠礼。")
                        break
                    self._progress(name, "running")
                    try:
                        self._recipient(row, plan.maximum(value))
                    except Exception:
                        if self.progress[name] == "running":
                            self._progress(name, "blocked")
                        raise
                    if self.progress[name] == "running":
                        self._progress(name, "skipped")
        except Exception as exc:
            status = "stopped" if _is_stopped_error(exc, self.session) else "blocked"
            reason = str(exc) if isinstance(exc, RewardsError) else f"同谋赠礼异常（{type(exc).__name__}）。"
            if self.pending:
                reason += f" 待核记录 {self.pending}，请手动核对。"
        summary = f"同谋赠礼 · 已核实 {self.sent} 份，已花费 {self.spent} 古董币。"
        return ModuleResult(
            module="partner_gifts", status=status, success=status == "completed",
            outcome=status, returned_home=status == "completed",
            notes=list(self.report.notes),
            report="\n".join(filter(None, [summary, *self.report.notes, reason])),
            reasons={"gifts": reason} if reason else {})
