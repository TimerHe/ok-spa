"""Daily partner gifts. The catalogue restricts permission, never proves ownership."""
from __future__ import annotations

from dataclasses import dataclass

PLAN_KEY = "Partner Gift Plan"
PROGRESS_KEY = "Partner Gift Progress"
SWITCH = "Send Partner Gifts"
BLUE = "blue"
PRICES = {"purple": 2000, "gold": 10000}
# Reference prices only. Never accept a different price at checkout.
PURPLE = {
    "大耳兔牛奶糖": "汀思黎 阿芙 咯噔队长 馨西亚二世",
    "花边杂志": "菲斯 格林 尔阁 库拉蒂",
    "科学尖端(合订本)": "汀思黎 法索 灰姑娘",
    "观叶植物": "考狄莱 古科 红蔷薇",
    "自律机械猫咪玩偶": "梭闪 阿芙 劳伦 馨西亚二世",
    "复古唱片": "摩戈 蓝舌 尔阁 边沁",
    "珐琅怀表": "法索 边沁 雷可司",
    "好运护符": "库拉蒂",
    "魔术扑克牌": "蓝舌 格林 咯噔队长",
}
GOLD = {
    "永生花束": "摩戈 灰姑娘", "柔蜜金酒": "劳伦 尔阁 红蔷薇",
    "小型训练器械组": "梭闪 库拉蒂 雷可司", "袖珍液银卡尺": "汀思黎 咯噔队长 古科",
    "观赏型液银生物": "法索 阿芙 古科", "关键情报": "蓝舌 劳伦 边沁",
    "限量口红": "考狄莱 菲斯 摩戈 红蔷薇", "精致的异国衣装": "考狄莱 格林 灰姑娘",
    "珍稀热带水果": "菲斯 梭闪 馨西亚二世",
}
CATALOG = {**PURPLE, **GOLD}
PARTNERS = sorted({name for names in CATALOG.values() for name in names.split()})


def quality(item):
    if item in PRICES or item == BLUE:
        return item
    return "gold" if item in GOLD else "purple"


def options(name):
    return [item for item, names in CATALOG.items() if name in names.split()]


def tier_plan(value):
    if isinstance(value, dict) and isinstance(value.get("rows"), list):
        for row in value["rows"]:
            if not isinstance(row, dict) or not isinstance(row.get("allow"), list):
                continue
            items = [item for item in row["allow"] if item != BLUE]
            valid = (*PRICES, *options(row.get("name")))
            if all(item in valid for item in items):
                row["allow"] = list(dict.fromkeys(quality(item) for item in items))
    return value


def default_row(name):
    return {"name": name, "goal": 3, "allow": ["purple"]}


def defaults():
    return {"rows": [], "restock": False, "budget": 0}


def invalid(plan):
    if not (isinstance(plan, dict) and isinstance(plan.get("rows"), list)
            and type(plan.get("restock")) is bool and type(plan.get("budget")) is int
            and 0 <= plan["budget"] <= 120000):
        return "Invalid partner gift settings."
    seen = set()
    for row in plan["rows"]:
        if not (isinstance(row, dict) and row.get("name") in PARTNERS
                and row["name"] not in seen and type(row.get("goal")) is int
                and 1 <= row["goal"] <= 3 and isinstance(row.get("allow"), list)
                and all(item in (BLUE, *PRICES, *options(row["name"])) for item in row["allow"])):
            return "Invalid partner, daily target or gift permission."
        seen.add(row["name"])
    return None


def maximum(plan):
    if not plan["restock"]:
        return 0
    costs = []
    for row in plan["rows"]:
        price = max((PRICES.get(quality(i), 0) for i in row["allow"]), default=0)
        costs.extend([price] * row["goal"])
    return min(plan["budget"], sum(sorted(costs, reverse=True)[:12]))


@dataclass(frozen=True)
class Counts:
    left: int
    shared: int

    def needed(self, goal):
        return max(0, min(self.shared, self.left, goal - (3 - self.left)))
