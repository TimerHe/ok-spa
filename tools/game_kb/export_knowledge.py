"""把索引里的红藤秘弈配置表整理成供 ok-spa 对照/消费的知识 JSON。

只做主数据整理：保留原始数值、清洗富文本、解析多语言文本、能确定填充值时给出
``display`` 展示文本；不猜数值含义，不自动"修正"官方表里占位符与参数对不上的行，
而是把它们列进 ``text_issues``（例如契机印记的 ``2000=20`` 编码、溢流的 {0} 缺省值）。

产物默认写到 ``<kb.sqlite 所在版本目录>/cardgame_knowledge.json``，留在仓库外，
不随 AGPL 代码一起分发（游戏文案属于游戏本体资源，需要时可在本机重新生成）。

用法::

    python -m tools.game_kb export-cardgame
    python -m tools.game_kb export-cardgame --dest D:\\path\\cardgame_knowledge.json
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from .textutil import clean_rich_text

KNOWLEDGE_SCHEMA = "ok-spa.cardgame.knowledge/1"
_PLACEHOLDER_RE = re.compile(r"\{(\d+)\}")

# kb 表名
JOKER_TABLE = "p_balatrojokerstable"
TAROT_TABLE = "p_balatrotarotstable"
PLANET_TABLE = "p_balatroplanetstable"
HAND_TABLE = "c_balatrohandstable"
BUFF_TABLE = "c_balatropokerbufftable"
CONST_TABLE = "c_balatroconstconfig"
RULES_TABLE = "p_balatroconst"
DECK_TABLE = "c_balatrodecktable"
EDITION_TABLE = "c_balatroeditionconstconfig"
PLAYER_TABLE = "c_balatroplayerdisplaytable"
# 拉格描述只写“提升 <牌型> 等级，+{0}传闻+{1}可信度”，数值来自对应牌型的成长列。
_PLANET_HAND_RE = re.compile(r"提升(.+?)等级")


class KnowledgeError(ValueError):
    """索引缺少必需的表，或行数据无法识别。"""


# --------------------------------------------------------------------------- #
# 基础读取与字段归一
# --------------------------------------------------------------------------- #
def _table_rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    row = conn.execute("SELECT id FROM cfg_tables WHERE name = ?", (table,)).fetchone()
    if row is None:
        raise KnowledgeError(f"索引缺少配置表: {table}")
    rows = conn.execute(
        "SELECT data_json FROM cfg_rows WHERE table_id = ?", (row[0],)
    ).fetchall()
    parsed = [json.loads(r[0]) for r in rows]
    return sorted(parsed, key=_row_sort_key)


def _row_sort_key(row: dict[str, Any]) -> tuple[int, str]:
    value = row.get("ID")
    try:
        return (0, f"{int(value):020d}")
    except (TypeError, ValueError):
        return (1, str(value))


def _texts(conn: sqlite3.Connection) -> dict[int, str]:
    """中文主表 id -> 清洗后文本，用于没有内嵌 ``_zh`` 字段的表。"""
    return {int(r[0]): r[1] for r in conn.execute("SELECT id, clean FROM texts WHERE name = 'c_zh'")}


def _as_list(value: Any) -> list[Any]:
    """官方表里 Param/BuyPrice 等列可能是标量、列表或 null，统一成列表。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _params(value: Any) -> list[str]:
    return [str(v) for v in _as_list(value)]


def _ints(value: Any) -> list[int]:
    return [int(v) for v in _as_list(value)]


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clean(value: Any) -> str:
    return clean_rich_text(str(value)) if value is not None else ""


def _resolve_text(row: dict[str, Any], texts: dict[int, str], field: str) -> str:
    """优先取表内嵌 ``<field>_zh``，否则按 ``<field>`` 的文本 id 去 texts 表查。"""
    inline = row.get(f"{field}_zh")
    if inline is not None and str(inline) != "":
        return clean_rich_text(str(inline))
    ref = row.get(field)
    ids = _as_list(ref)
    if len(ids) == 1:
        try:
            return texts.get(int(ids[0]), "")
        except (TypeError, ValueError):
            return ""
    return "\n".join(texts.get(_int(i, -1), "") for i in ids if str(i) != "")


def _is_number(text: str) -> bool:
    try:
        float(text)
    except (TypeError, ValueError):
        return False
    return True


# --------------------------------------------------------------------------- #
# 占位符渲染（只报告，不猜值）
# --------------------------------------------------------------------------- #
def placeholder_issues(description: str, values: Iterable[Any]) -> list[dict[str, Any]]:
    """对照 ``{n}`` 与已确定可用的填充值，返回缺失/非数值占位问题。"""
    strings = [str(v) for v in values]
    issues: list[dict[str, Any]] = []
    for index in sorted({int(m) for m in _PLACEHOLDER_RE.findall(description or "")}):
        if index >= len(strings):
            issues.append({"kind": "missing_param", "placeholder": index})
        elif not _is_number(strings[index]):
            issues.append(
                {"kind": "non_numeric_param", "placeholder": index, "value": strings[index]}
            )
    return issues


def render_display(description: str, values: Iterable[Any]) -> tuple[str | None, list[dict[str, Any]]]:
    """填充成功返回 (展示文本, [])；有任一占位符无法确定则返回 (None, 问题列表)。"""
    strings = [str(v) for v in values]
    issues = placeholder_issues(description, strings)
    if issues:
        return None, issues
    rendered = _PLACEHOLDER_RE.sub(lambda m: strings[int(m.group(1))], description or "")
    return rendered, []


def _issue(table: str, entry: dict[str, Any], values: list[str], issue: dict[str, Any]) -> dict[str, Any]:
    return {
        "table": table,
        "id": entry.get("id"),
        "name": entry.get("name"),
        "values": values,
        **issue,
    }


# --------------------------------------------------------------------------- #
# 各表整理
# --------------------------------------------------------------------------- #
def _constants(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"id": _int(r.get("ID")), "key": str(r.get("Key", "")), "value": r.get("Value")}
        for r in rows
    ]


def _editions(rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    return {str(r.get("Key", "")): [str(p) for p in _as_list(r.get("Value"))] for r in rows}


def _rules(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"id": _int(r.get("ID")), "key": str(r.get("Key", "")), "value": str(r.get("Value", ""))}
        for r in rows
    ]


def _decks(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """初始牌组：DeckID -> 每张牌的 (花色, 点数) 枚举值，顺序保持表内 ID 顺序。"""
    grouped: dict[int, list[dict[str, int]]] = {}
    for r in sorted(rows, key=lambda x: _int(x.get("ID"))):
        grouped.setdefault(_int(r.get("DeckID")), []).append(
            {"suit": _int(r.get("PokerSuit")), "point": _int(r.get("PokerPoint"))}
        )
    return [{"deck_id": deck_id, "cards": cards} for deck_id, cards in sorted(grouped.items())]


def _hands(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": _int(r.get("ID")),
            "type": _int(r.get("Type")),
            "priority": _int(r.get("Priority")),
            "min_cards": _int(r.get("MinumCardNum")),
            "base_chips": _int(r.get("Score")),
            "base_mult": _int(r.get("Rate")),
            "growth_chips": _int(r.get("GrowthScore")),
            "growth_mult": _int(r.get("GrowthRate")),
            "name": _clean(r.get("CaseName_zh")),
            "description": _clean(r.get("DescID_zh")),
            "case_name_id": str(r.get("CaseName", "")),
            "description_id": str(r.get("DescID", "")),
        }
        for r in rows
    ]


def _buffs(rows: list[dict[str, Any]], texts: dict[int, str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    items: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for r in rows:
        params = _params(r.get("Param"))
        desc_ids = [str(x) for x in _as_list(r.get("DescID"))]
        descriptions: list[str] = []
        displays: list[str | None] = []
        for x in desc_ids:
            text = _resolve_text({"DescID": x}, texts, "DescID")
            if not text:
                continue
            descriptions.append(text)
            display, found = render_display(text, params)
            displays.append(display)
            issues.extend(_issue(BUFF_TABLE, {"id": _int(r.get("ID")), "name": _clean(r.get("CaseName_zh"))}, params, i) for i in found)
        items.append(
            {
                "id": _int(r.get("ID")),
                "type": _int(r.get("Type")),
                "params": params,
                "name": _clean(r.get("CaseName_zh")),
                "descriptions": descriptions,
                "displays": displays,
                "description_ids": desc_ids,
            }
        )
    return items, issues


def _jokers(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    items: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for r in rows:
        desc = _clean(r.get("DescID_zh"))
        params = _params(r.get("Param"))
        display, found = render_display(desc, params)
        entry = {
            "id": _int(r.get("ID")),
            "type": _int(r.get("Type")),
            "quality": _int(r.get("Quality")),
            "buy_prices": _ints(r.get("BuyPrice")),
            "sell_prices": _ints(r.get("SellPrice")),
            "params": params,
            "name": _clean(r.get("CardName_zh")),
            "description": desc,
            "display": display,
            "description_id": str(r.get("DescID", "")),
        }
        items.append(entry)
        issues.extend(_issue(JOKER_TABLE, entry, params, i) for i in found)
    return items, issues


def _tarots(rows: list[dict[str, Any]], texts: dict[int, str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """塔罗牌描述里的 {0} 是目标张数，来自 UseCount；Param 是效果量级，不进文案。"""
    items: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for r in rows:
        desc = _resolve_text(r, texts, "DescID")
        params = _params(r.get("Param"))
        use_count = r.get("UseCount")
        values = _params(use_count)
        display, found = render_display(desc, values)
        entry = {
            "id": _int(r.get("ID")),
            "type": _int(r.get("Type")),
            "quality": _int(r.get("Quality")),
            "buy_price": _int(r.get("BuyPrice"), -1),
            "sell_price": _int(r.get("SellPrice"), -1),
            "use_count": _int(use_count) if use_count is not None else None,
            "params": params,
            "name": _clean(r.get("CardName_zh")),
            "description": desc,
            "display": display,
            "description_id": str(r.get("DescID", "")),
        }
        items.append(entry)
        issues.extend(_issue(TAROT_TABLE, entry, values, i) for i in found)
    return items, issues


def _planets(
    rows: list[dict[str, Any]], texts: dict[int, str], hands: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """拉格用 TargetHandType 指向牌型；描述里的 {0}/{1} 是该牌型的成长传闻/成长可信度。"""
    by_name = {h["name"]: h for h in hands}
    by_type = {h["type"]: h for h in hands}
    items: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for r in rows:
        desc = _resolve_text(r, texts, "DescID")
        params = _params(r.get("Param"))
        target_types = _ints(r.get("TargetHandType"))
        hand = by_type.get(target_types[0]) if target_types else None
        if hand is None:
            match = _PLANET_HAND_RE.search(desc)
            hand = by_name.get(match.group(1)) if match else None
        values = _params([hand["growth_chips"], hand["growth_mult"]]) if hand else _params(r.get("Param"))
        display, found = render_display(desc, values)
        entry = {
            "id": _int(r.get("ID")),
            "type": _int(r.get("Type")),
            "quality": _int(r.get("Quality")),
            "buy_price": _int(r.get("BuyPrice"), -1),
            "sell_price": _int(r.get("SellPrice"), -1),
            "params": params,
            "name": _clean(r.get("CardName_zh")),
            "target_hand_type": target_types,
            "hand": hand["name"] if hand else None,
            "growth_chips": hand["growth_chips"] if hand else None,
            "growth_mult": hand["growth_mult"] if hand else None,
            "description": desc,
            "display": display,
            "description_id": str(r.get("DescID", "")),
        }
        items.append(entry)
        issues.extend(_issue(PLANET_TABLE, entry, values, i) for i in found)
    return items, issues


def _players(rows: list[dict[str, Any]], texts: dict[int, str]) -> list[dict[str, Any]]:
    return [
        {
            "id": _int(r.get("ID")),
            "character_id": _int(r.get("CharacterID")),
            "sort": _int(r.get("Sort")),
            "name": _resolve_text(r, texts, "EffectName"),
            "effect": _resolve_text(r, texts, "EffectDesc"),
            "unlock": _resolve_text(r, texts, "UnlockDesc"),
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# 导出入口
# --------------------------------------------------------------------------- #
def build_knowledge(conn: sqlite3.Connection, version_dir: str = "") -> dict[str, Any]:
    """由已打开的索引连接组装完整知识（含清洗后的官方文案，留在本机使用）。"""
    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    stats = json.loads(meta.get("stats") or "{}")
    texts = _texts(conn)
    hands = _hands(_table_rows(conn, HAND_TABLE))
    buffs, buff_issues = _buffs(_table_rows(conn, BUFF_TABLE), texts)
    jokers, joker_issues = _jokers(_table_rows(conn, JOKER_TABLE))
    tarots, tarot_issues = _tarots(_table_rows(conn, TAROT_TABLE), texts)
    planets, planet_issues = _planets(_table_rows(conn, PLANET_TABLE), texts, hands)
    issues = buff_issues + joker_issues + tarot_issues + planet_issues
    return {
        "schema": KNOWLEDGE_SCHEMA,
        "source": {
            "version": meta.get("version", version_dir),
            "archive": meta.get("zip_name", ""),
            "sha256": meta.get("zip_sha256", ""),
            "kb_schema_version": _int(meta.get("schema_version"), 0),
            "kb_built_at": meta.get("built_at", ""),
            "kb_stats": stats,
        },
        "constants": _constants(_table_rows(conn, CONST_TABLE)),
        "rules": _rules(_table_rows(conn, RULES_TABLE)),
        "decks": _decks(_table_rows(conn, DECK_TABLE)),
        "editions": _editions(_table_rows(conn, EDITION_TABLE)),
        "hands": hands,
        "buffs": buffs,
        "jokers": jokers,
        "tarots": tarots,
        "planets": planets,
        "players": _players(_table_rows(conn, PLAYER_TABLE), texts),
        "text_issues": issues,
    }


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


def build_official_facts(knowledge: dict[str, Any]) -> dict[str, Any]:
    """从完整知识里剔出可随代码分发的"事实"：名字、数值、价格、参数，不含官方文案。"""
    return {
        "schema": "ok-spa.cardgame.official-facts/1",
        "source": {
            "version": knowledge["source"]["version"],
            "sha256": knowledge["source"]["sha256"],
        },
        "constants": {c["key"]: c["value"] for c in knowledge["constants"]},
        "rules": {r["key"]: r["value"] for r in knowledge["rules"]},
        "decks": [
            {"deck_id": d["deck_id"], "cards": [[c["suit"], c["point"]] for c in d["cards"]]}
            for d in knowledge["decks"]
        ],
        "editions": sorted(knowledge["editions"]),
        "hands": [
            {
                k: h[k]
                for k in (
                    "name",
                    "type",
                    "min_cards",
                    "base_chips",
                    "base_mult",
                    "growth_chips",
                    "growth_mult",
                )
            }
            for h in knowledge["hands"]
        ],
        "buffs": [
            {"id": b["id"], "name": b["name"], "type": b["type"], "params": b["params"]}
            for b in knowledge["buffs"]
        ],
        "jokers": [
            {
                k: j[k]
                for k in ("id", "name", "type", "quality", "buy_prices", "sell_prices", "params")
            }
            for j in knowledge["jokers"]
        ],
        "tarots": [
            {
                k: t[k]
                for k in ("id", "name", "type", "quality", "buy_price", "sell_price", "use_count", "params")
            }
            for t in knowledge["tarots"]
        ],
        "planets": [
            {
                k: p[k]
                for k in (
                    "id", "name", "type", "quality", "buy_price", "sell_price",
                    "target_hand_type", "hand", "growth_chips", "growth_mult",
                )
            }
            for p in knowledge["planets"]
        ],
        "players": [
            {"character_id": p["character_id"], "name": p["name"], "sort": p["sort"]}
            for p in knowledge["players"]
        ],
        "text_issues": [
            {k: i[k] for k in ("table", "id", "kind", "placeholder") if k in i}
            for i in knowledge["text_issues"]
        ],
    }


def export_cardgame_knowledge(
    db_path: str | Path,
    dest: str | Path | None = None,
    facts_dest: str | Path | None = None,
) -> dict[str, Any]:
    """读取 kb.sqlite，写出知识 JSON；给出 ``facts_dest`` 时另写可入库的事实 JSON。"""
    db = Path(db_path)
    if not db.is_file():
        raise FileNotFoundError(f"索引不存在: {db}")
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        payload = build_knowledge(conn, db.parent.name)
    finally:
        conn.close()

    out = Path(dest) if dest is not None else db.parent / "cardgame_knowledge.json"
    _write_json(out, payload)
    summary: dict[str, Any] = {
        "dest": str(out),
        "counts": {
            "constants": len(payload["constants"]),
            "rules": len(payload["rules"]),
            "decks": len(payload["decks"]),
            "editions": len(payload["editions"]),
            "hands": len(payload["hands"]),
            "buffs": len(payload["buffs"]),
            "jokers": len(payload["jokers"]),
            "tarots": len(payload["tarots"]),
            "planets": len(payload["planets"]),
            "players": len(payload["players"]),
            "text_issues": len(payload["text_issues"]),
        },
        "text_issues": payload["text_issues"],
    }
    if facts_dest is not None:
        facts_out = Path(facts_dest)
        _write_json(facts_out, build_official_facts(payload))
        summary["facts_dest"] = str(facts_out)
    return summary
