"""Pure Silver Palace gacha-history normalisation, import, export and stats.

No UI, filesystem or network code lives here. The store and page build on the
same functions, so imports, official syncs and tests share one definition of
ordering, identity and pity.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8), name="Asia/Shanghai")
MAX_IMPORT_BYTES = 20 * 1024 * 1024
MAX_RECORDS = 100_000
MAX_UID_LENGTH = 64
MAX_NAME_LENGTH = 100
MAX_ITEM_TYPE_LENGTH = 40
MAX_POOL_ID_LENGTH = 80
MAX_POOL_NAME_LENGTH = 80
LEVEL_RARITY = {0: 3, 1: 4, 2: 4, 3: 5, 4: 5}
LEVEL_IS_UP = {0: False, 1: False, 2: True, 3: False, 4: True}

# Display order and the limits used by the game's own record page. We only
# use these for analysis; a hard limit is not a claim about drop probability.
POOL_DEFS: dict[str, dict] = {
    "2001": {"name": "限时剧目", "kind": "character", "hard_pity": 100, "basis": "up", "has_up": True},
    "1001": {"name": "固定剧目", "kind": "character", "hard_pity": 80, "basis": "any", "has_up": False},
    "3001": {"name": "限时独白", "kind": "motive", "hard_pity": 80, "basis": "up", "has_up": True},
    "1002": {"name": "固定独白", "kind": "motive", "hard_pity": 80, "basis": "any", "has_up": False},
    "4001": {"name": "首演剧目", "kind": "character", "hard_pity": 50, "basis": "any", "has_up": False},
}
POOL_ORDER = tuple(POOL_DEFS)
_ALIASES = {
    "2001": "2001", "限时剧目": "2001", "限時劇目": "2001",
    "limited-time repertoire": "2001", "limited feature": "2001",
    "1001": "1001", "固定剧目": "1001", "固定劇目": "1001",
    "standard repertoire": "1001", "permanent feature": "1001",
    "3001": "3001", "限时独白": "3001", "限時獨白": "3001",
    "limited-time monologue": "3001", "limited monologue": "3001",
    "1002": "1002", "固定独白": "1002", "固定獨白": "1002",
    "standard monologue": "1002", "permanent monologue": "1002",
    "4001": "4001", "首演剧目": "4001", "首演劇目": "4001",
    "debut performance": "4001", "debut feature": "4001",
}


class GachaFormatError(ValueError):
    """A user-presentable invalid-record error."""


def _parse_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value in (0, 1):
            return bool(value)
        raise GachaFormatError("UP 标记只能是 0 或 1。")
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "y", "是", "up"}:
        return True
    if text in {"false", "0", "no", "n", "否", "非up"}:
        return False
    raise GachaFormatError("UP 标记无法识别。")


def parse_time(value) -> datetime:
    """Parse a record time and return an aware Beijing-time datetime."""

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        stamp = float(value)
        if stamp > 1e12:
            stamp /= 1000.0
        try:
            return datetime.fromtimestamp(stamp, tz=CST)
        except (OverflowError, OSError, ValueError) as exc:
            raise GachaFormatError("时间戳无效。") from exc
    if not isinstance(value, str) or not value.strip():
        raise GachaFormatError("缺少抽卡时间。")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    parsed = None
    try:
        parsed = datetime.fromisoformat(text.replace("/", "-"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y%m%d%H%M%S"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        raise GachaFormatError("抽卡时间格式无法识别。")
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=CST)
    return parsed.astimezone(CST)


def normalise_time(value) -> str:
    return parse_time(value).strftime("%Y-%m-%d %H:%M:%S")


def _pool_id(row: dict) -> str:
    for key in ("pool_id", "gacha_type", "gacha_id", "uigf_gacha_type"):
        value = row.get(key)
        if value not in (None, ""):
            text = str(value).strip()
            return _ALIASES.get(text) or _ALIASES.get(text.casefold(), text)
    name = str(row.get("pool_name") or row.get("poolName") or row.get("pool") or "").strip()
    return _ALIASES.get(name) or _ALIASES.get(name.casefold(), name)


def _pool_definition(pool_id: str, row: dict | None = None) -> dict:
    definition = POOL_DEFS.get(pool_id)
    if definition:
        return definition
    row = row or {}
    return {
        "name": str(row.get("pool_name") or row.get("poolName") or row.get("card_pool_type") or pool_id or "未知卡池"),
        "kind": "unknown", "hard_pity": None, "basis": "any", "has_up": False,
    }


def _level_from_row(row: dict, definition: dict) -> int:
    raw_level = row.get("level")
    raw_rarity = row.get("rarity", row.get("rank_type", row.get("quality_level")))
    has_up = row.get("is_up", row.get("isUp", row.get("up")))
    parsed_rarity = None
    if raw_rarity is not None:
        if isinstance(raw_rarity, bool):
            raise GachaFormatError("稀有度必须是 3、4 或 5。")
        try:
            parsed = float(raw_rarity)
            if not parsed.is_integer() or not 0 < parsed < 10:
                raise ValueError
            parsed_rarity = int(parsed)
        except (TypeError, ValueError) as exc:
            raise GachaFormatError("稀有度无法识别。") from exc
        if parsed_rarity not in (3, 4, 5):
            raise GachaFormatError("稀有度必须是 3、4 或 5。")
    parsed_up = _parse_bool(has_up) if has_up is not None else None
    if raw_level is not None:
        if isinstance(raw_level, bool):
            raise GachaFormatError("记录等级超出范围。")
        try:
            parsed_level = float(raw_level)
            if not parsed_level.is_integer() or not 0 <= parsed_level < 10:
                raise ValueError
            level = int(parsed_level)
        except (TypeError, ValueError) as exc:
            raise GachaFormatError("记录等级无法识别。") from exc
        if level not in LEVEL_RARITY:
            raise GachaFormatError("记录等级超出范围。")
        if parsed_rarity is not None and parsed_rarity != LEVEL_RARITY[level]:
            raise GachaFormatError("稀有度与记录等级不一致。")
        if parsed_up is not None and parsed_up != LEVEL_IS_UP[level]:
            raise GachaFormatError("UP 标记与记录等级不一致。")
    else:
        if parsed_rarity is None:
            raise GachaFormatError("缺少稀有度或记录等级。")
        if parsed_rarity == 3:
            level = 0
        else:
            is_up = bool(parsed_up)
            level = {(4, False): 1, (4, True): 2, (5, False): 3, (5, True): 4}[(parsed_rarity, is_up)]
    if definition["kind"] != "unknown" and not definition["has_up"] and LEVEL_IS_UP[level]:
        raise GachaFormatError("该卡池不应出现 UP 标记。")
    return level


def record_order_key(record: dict) -> tuple:
    return (record["time"], int(record.get("seen_order", 0)))


def finalise_ids(uid: str, records: list[dict]) -> list[dict]:
    """Assign deterministic IDs and a chronological ``seen_order``.

    Occurrence numbers are counted per identical (pool, second, item, type)
    group, so an older duplicate keeps its id when newer pulls arrive. This is
    what makes repeated official syncs and re-imports idempotent.
    """

    counts: dict[tuple, int] = {}
    result = []
    for index, source in enumerate(sorted(records, key=record_order_key)):
        record = dict(source)
        group = (record["pool_id"], record["time"], record["name"], record["item_type"])
        occurrence = counts.get(group, 0)
        counts[group] = occurrence + 1
        seed = "|".join((str(uid), *group, str(occurrence)))
        record["id"] = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:20]
        record["seen_order"] = index
        result.append(record)
    return result


def normalise_records(uid: str, rows: list[dict]) -> list[dict]:
    """Validate raw rows and return unique records in chronological order."""

    if (
        not uid
        or len(str(uid)) > MAX_UID_LENGTH
        or not re.fullmatch(r"[0-9A-Za-z_-]+", str(uid))
    ):
        raise GachaFormatError("UID 格式无效。")
    if not isinstance(rows, list):
        raise GachaFormatError("记录列表格式无效。")
    if len(rows) > MAX_RECORDS:
        raise GachaFormatError(f"记录数量超过 {MAX_RECORDS} 条上限。")
    prepared: list[dict] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise GachaFormatError(f"第 {index + 1} 条记录不是对象。")
        row_uid = row.get("uid")
        if row_uid not in (None, "") and str(row_uid) != str(uid):
            raise GachaFormatError("记录 UID 与账号不一致。")
        name = str(row.get("name") or row.get("item_name") or "").strip()
        if not name:
            raise GachaFormatError(f"第 {index + 1} 条记录缺少物品名称。")
        if len(name) > MAX_NAME_LENGTH:
            raise GachaFormatError(f"第 {index + 1} 条记录物品名称过长。")
        pool_id = _pool_id(row)
        if not pool_id:
            raise GachaFormatError(f"第 {index + 1} 条记录缺少卡池。")
        if len(pool_id) > MAX_POOL_ID_LENGTH:
            raise GachaFormatError(f"第 {index + 1} 条记录卡池编号过长。")
        definition = _pool_definition(pool_id, row)
        if len(definition["name"]) > MAX_POOL_NAME_LENGTH:
            raise GachaFormatError(f"第 {index + 1} 条记录卡池名称过长。")
        level = _level_from_row(row, definition)
        instant = parse_time(row.get("time", row.get("date", row.get("pulled_at", row.get("timestamp")))))
        raw_seen = row.get("seen_order")
        try:
            if isinstance(raw_seen, bool):
                raise ValueError
            tie_order = int(raw_seen) if raw_seen not in (None, "") else index
        except (TypeError, ValueError) as exc:
            raise GachaFormatError(f"第 {index + 1} 条记录顺序无法识别。") from exc
        item_type = str(row.get("item_type") or row.get("item_type_name") or "").strip()
        if len(item_type) > MAX_ITEM_TYPE_LENGTH:
            raise GachaFormatError(f"第 {index + 1} 条记录物品类型过长。")
        prepared.append({
            "pool_id": pool_id, "pool_name": definition["name"], "name": name,
            "item_type": item_type, "time": instant.strftime("%Y-%m-%d %H:%M:%S"),
            "rarity": LEVEL_RARITY[level], "level": level, "is_up": LEVEL_IS_UP[level],
            "_instant": instant.timestamp(), "_tie": tie_order, "_index": index,
        })
    if not prepared:
        return []
    # Sort by instant, then source ordering for records within one second.
    prepared.sort(key=lambda record: (record["_instant"], record["_tie"], record["_index"]))
    ordered = []
    for record in prepared:
        record.pop("_instant", None)
        record.pop("_tie", None)
        record.pop("_index", None)
        ordered.append(record)
    return finalise_ids(uid, ordered)


def merge_records(existing: list[dict], incoming: list[dict]) -> tuple[list[dict], int]:
    """Merge by stable ID; incoming matching records replace old copies."""

    merged = {record["id"]: dict(record) for record in existing if record.get("id")}
    inserted = 0
    for record in incoming:
        if record["id"] not in merged:
            inserted += 1
        merged[record["id"]] = dict(record)
    ordered = sorted(merged.values(), key=record_order_key)
    return ordered, inserted


def _summarise_pool(pool_id: str, definition: dict, records: list[dict]) -> dict:
    ordered = sorted(records, key=record_order_key)
    hard = definition.get("hard_pity")
    basis = definition.get("basis") or "any"
    any_counter = up_counter = pulls = 0
    any_anchor = up_anchor = False
    events: list[dict] = []
    four_stars = 0
    last_five_position = 0
    last_up_position = 0
    for record in ordered:
        pulls += 1
        any_counter += 1
        if basis == "up":
            up_counter += 1
        rarity = int(record["rarity"])
        if rarity == 4:
            four_stars += 1
        if rarity != 5:
            continue
        event = {
            "id": record["id"], "pool_id": pool_id, "pool_name": definition["name"],
            "name": record["name"], "item_type": record.get("item_type", ""), "time": record["time"],
            "is_up": bool(record["is_up"]), "five_pity": any_counter,
            "up_pity": up_counter if basis == "up" else None,
            "pool_pull": pulls, "limited": bool(definition["has_up"]),
        }
        events.append(event)
        last_five_position = pulls
        any_anchor = True
        any_counter = 0
        if basis == "up" and record["is_up"]:
            up_anchor = True
            last_up_position = pulls
            up_counter = 0
    five_stars = len(events)
    current = up_counter if basis == "up" else any_counter
    anchor = up_anchor if basis == "up" else any_anchor
    invalid = False
    if hard:
        # Reaching the limit on a pull is valid only when that pull performs
        # the reset required by this pool. For an UP-based pool a non-UP five
        # star at the boundary does not reset the UP counter.
        invalid = any(
            event["five_pity"] > hard
            or (event["up_pity"] is not None and event["up_pity"] > hard)
            or (
                event["up_pity"] is not None
                and event["up_pity"] == hard
                and not event["is_up"]
            )
            for event in events
        ) or current >= hard
    if invalid:
        status = "invalid"
    elif pool_id == "4001" and hard and pulls >= hard:
        status = "debut_limit"
    elif not anchor:
        status = "lower_bound" if records else "empty"
    else:
        status = "ok"
    up_five = sum(1 for event in events if event["is_up"])
    return {
        "pool_id": pool_id, "pool_name": definition["name"], "kind": definition["kind"],
        "has_up": bool(definition["has_up"]), "basis": basis, "hard_pity": hard,
        "pulls": pulls, "four_stars": four_stars, "five_stars": five_stars,
        "up_five_stars": up_five, "off_five_stars": five_stars - up_five,
        "current_pity": current, "pity_anchor": anchor, "status": status,
        "average_five_stars": (last_five_position / five_stars) if five_stars else None,
        "average_up_five_stars": (
            last_up_position / up_five if basis == "up" and up_five else None
        ),
        "last_five_position": last_five_position, "events": events,
    }


def summarise(records: list[dict]) -> dict:
    """Summarise all stored records without estimating drop rates."""

    grouped: dict[str, list[dict]] = {}
    for record in records or []:
        grouped.setdefault(str(record.get("pool_id", "")), []).append(record)
    pool_ids = [pool_id for pool_id in POOL_ORDER if pool_id in grouped]
    pool_ids.extend(sorted(pool_id for pool_id in grouped if pool_id not in POOL_DEFS))
    pool_stats = []
    events: list[dict] = []
    for pool_id in pool_ids:
        definition = _pool_definition(pool_id)
        stats = _summarise_pool(pool_id, definition, grouped[pool_id])
        pool_stats.append(stats)
        events.extend(stats.pop("events"))
        stats.pop("last_five_position", None)
    ordered_events = sorted(
        events, key=lambda event: (event["time"], event["pool_pull"]), reverse=True
    )
    five_stars = sum(stat["five_stars"] for stat in pool_stats)
    total_pulls = sum(stat["pulls"] for stat in pool_stats)
    completed_pulls = sum(
        stat["average_five_stars"] * stat["five_stars"]
        for stat in pool_stats if stat["average_five_stars"] is not None
    )
    completed_up_pulls = sum(
        stat["average_up_five_stars"] * stat["up_five_stars"]
        for stat in pool_stats if stat["average_up_five_stars"] is not None
    )
    limited = [event for event in events if event["limited"]]
    limited_up = sum(1 for event in limited if event["is_up"])
    limited_off = len(limited) - limited_up
    average_up_five_stars = None
    if limited_up:
        average_up_five_stars = completed_up_pulls / limited_up
    return {
        "total_pulls": total_pulls, "four_stars": sum(stat["four_stars"] for stat in pool_stats),
        "five_stars": five_stars, "limited_up": limited_up, "limited_off": limited_off,
        "limited_up_rate": (limited_up / len(limited)) if limited else None,
        "average_five_stars": (completed_pulls / five_stars) if five_stars else None,
        "average_up_five_stars": average_up_five_stars,
        "all_pulls_per_five": (total_pulls / five_stars) if five_stars else None,
        "pools": pool_stats, "five_star_events": ordered_events,
    }


def build_export_payload(uid: str, records: list[dict], *, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    ordered = sorted(records, key=record_order_key)
    return {
        "info": {
            "uid": str(uid), "lang": "zh-cn", "timezone": 8,
            "export_time": now.astimezone(CST).strftime("%Y-%m-%d %H:%M:%S"),
            "export_timestamp": int(now.timestamp()), "version": "v4.0",
            "export_app": "ok-spa", "export_app_version": "silver-gacha-1",
        },
        "silverpalace": [{
            "uid": str(uid), "timezone": 8, "lang": "zh-cn",
            "list": [{
                "uigf_gacha_type": item["pool_id"], "gacha_type": item["pool_id"],
                "gacha_id": item["pool_id"], "item_id": "", "count": "1",
                "time": item["time"], "name": item["name"], "item_type": item.get("item_type", ""),
                "rank_type": str(item["rarity"]), "id": item["id"], "level": str(item["level"]),
                "is_up": bool(item["is_up"]), "pool_name": item.get("pool_name", ""),
                "seen_order": str(item.get("seen_order", 0)),
            } for item in ordered],
        }],
    }


def _extract_section(payload, fallback_uid: str | None) -> tuple[str, list]:
    if isinstance(payload, list):
        if not fallback_uid:
            raise GachaFormatError("导入文件没有 UID，无法确定账号。")
        return str(fallback_uid), payload
    if not isinstance(payload, dict):
        raise GachaFormatError("文件内容不是有效的抽卡记录。")
    section = None
    for key in ("silverpalace", "silver_palace", "silver", "sp"):
        if key in payload:
            section = payload[key]
            break
    if isinstance(section, list):
        chosen = None
        if fallback_uid is not None:
            chosen = next((item for item in section if isinstance(item, dict) and str(item.get("uid")) == str(fallback_uid)), None)
        chosen = chosen or next((item for item in section if isinstance(item, dict)), None)
        if chosen is None:
            raise GachaFormatError("导入文件没有可用的账号记录。")
        section = chosen
    uid = None
    rows = None

    def take_rows(container: dict, keys: tuple[str, ...]) -> list | None:
        found = []
        for key in keys:
            if key not in container or container[key] is None:
                continue
            value = container[key]
            if not isinstance(value, list):
                raise GachaFormatError("导入文件里没有记录列表。")
            found.append(value)
        if not found:
            return None
        # 同一文件若重复写了记录容器（如 list 与 records），空列表不能让它
        # 回退到另一个容器；内容不一致时直接拒绝，内容相同的别名才接受。
        if any(value != found[0] for value in found[1:]):
            raise GachaFormatError("导入文件里存在多个不一致的记录列表。")
        return found[0]

    if isinstance(section, dict):
        uid = section.get("uid")
        rows = take_rows(section, ("list", "records"))
    elif section is not None:
        raise GachaFormatError("白银之城区段格式无效。")
    if rows is None:
        rows = take_rows(payload, ("list", "records", "log_data"))
        if rows is None and isinstance(payload.get("data"), dict):
            rows = take_rows(payload["data"], ("log_data", "list", "records"))
        uid = uid or payload.get("uid")
    if not isinstance(rows, list):
        raise GachaFormatError("导入文件里没有记录列表。")
    uid = uid or fallback_uid
    if not uid:
        raise GachaFormatError("导入文件没有 UID，无法确定账号。")
    return str(uid), rows


def parse_import(payload, fallback_uid: str | None = None) -> tuple[str, list[dict]]:
    """Accept an ok-spa export, a silverpalace UIGF-style package or a row list."""

    uid, rows = _extract_section(payload, fallback_uid)
    if not rows:
        raise GachaFormatError("导入文件里没有抽卡记录。")
    prepared = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise GachaFormatError(f"第 {index + 1} 条记录不是对象。")
        mapped = dict(row)
        if "item_name" in mapped and "name" not in mapped:
            mapped["name"] = mapped["item_name"]
        if "item_type_name" in mapped and "item_type" not in mapped:
            mapped["item_type"] = mapped["item_type_name"]
        if "rank_type" in mapped and "rarity" not in mapped:
            mapped["rarity"] = mapped["rank_type"]
        if "pulled_at" in mapped and "time" not in mapped:
            mapped["time"] = mapped["pulled_at"]
        if "date" in mapped and "time" not in mapped:
            mapped["time"] = mapped["date"]
        if "timestamp" in mapped and "time" not in mapped:
            mapped["time"] = mapped["timestamp"]
        if "card_pool_type" in mapped and not any(k in mapped for k in ("pool_id", "gacha_type", "gacha_id", "uigf_gacha_type")):
            mapped["pool_name"] = mapped.get("card_pool_type")
        prepared.append(mapped)
    try:
        return uid, normalise_records(uid, prepared)
    except GachaFormatError as exc:
        raise GachaFormatError(str(exc)) from exc
