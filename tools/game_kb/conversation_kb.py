"""把整包解包资源整理成可供对话检索的"全量知识库"。

输入是 ``tools.game_kb build`` 生成的 ``kb.sqlite`` 与同目录下的 ``raw/`` 解包文件；
产物是一个独立目录（默认 ``<kb.sqlite 所在版本目录>/knowledge/``）：

- ``chunks.jsonl``：每行一个知识分块（文本、异文、配置、脚本、界面、协议、素材、总览）；
- ``index.sqlite``：``chunks`` 原文表 + FTS5 虚表，中文按二元组、英文按单词/驼峰切分；
- ``docs/``：可直接阅读的 Markdown 文档（按类别/脚本/界面/协议拆分）；
- ``disasm/``：每个脚本模块的完整 Luau 反汇编文本；
- ``README.md``、``manifest.json``：使用说明与数量核对。

所有产物都留在仓库外：游戏文案与素材属于游戏本体，不进版本库。
构建写入临时目录后整体替换，失败不会留下半成品。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import struct
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any

from . import luac
from .build import UI_SUBDIR
from .export_knowledge import (
    BUFF_TABLE,
    CONST_TABLE,
    DECK_TABLE,
    EDITION_TABLE,
    HAND_TABLE,
    JOKER_TABLE,
    PLANET_TABLE,
    PLAYER_TABLE,
    RULES_TABLE,
    TAROT_TABLE,
    build_knowledge,
)

SCHEMA = "ok-spa.gamedata.conversation/1"
_ASSET_BATCH = 60

_CORE_TABLES = {
    JOKER_TABLE, TAROT_TABLE, PLANET_TABLE, HAND_TABLE, BUFF_TABLE,
    CONST_TABLE, RULES_TABLE, DECK_TABLE, EDITION_TABLE, PLAYER_TABLE,
}

# --------------------------------------------------------------------------- #
# 分词：FTS5 用 unicode61 不切中文，这里把中文切成二元组、英文按单词/驼峰切分，
# 写入索引与查询共用同一个 tokenize()，保证查询词与索引词形态一致。
# --------------------------------------------------------------------------- #
_WORD_RE = re.compile(r"[A-Za-z0-9_]+|[^\W\d_]+")
_ASCII_PART_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
_CJK_SEG_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
_CJK_ANY_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def tokenize(text: str) -> list[str]:
    """把文本切成用于 FTS 的 token 列表（保持顺序、允许重复）。"""
    tokens: list[str] = []
    for run in _WORD_RE.findall(text or ""):
        if run.isascii():
            for part in run.split("_"):
                if not part:
                    continue
                for piece in _ASCII_PART_RE.findall(part):
                    tokens.append(piece.lower())
        else:
            for seg in _CJK_SEG_RE.findall(run):
                if len(seg) == 1:
                    tokens.append(seg)
                else:
                    tokens.extend(seg[i:i + 2] for i in range(len(seg) - 1))
            if not _CJK_ANY_RE.search(run):
                tokens.append(run.lower())
    return tokens


def _fts_query(tokens: list[str], require_all: bool) -> str:
    joiner = " AND " if require_all else " OR "
    return joiner.join('"' + t.replace('"', '""') + '"' for t in tokens)


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _snippet(content: str, needles: list[str], width: int = 70) -> str:
    flat = " ".join((content or "").split())
    if len(flat) <= width * 2:
        return flat
    low = flat.lower()
    pos, hit = -1, 0
    for needle in needles:
        if not needle:
            continue
        idx = low.find(needle.lower())
        if idx >= 0 and (pos < 0 or idx < pos):
            pos, hit = idx, len(needle)
    if pos < 0:
        return flat[: width * 2] + "…"
    start = max(0, pos - width)
    end = min(len(flat), pos + hit + width)
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


# --------------------------------------------------------------------------- #
# 索引写入
# --------------------------------------------------------------------------- #
_SCHEMA_SQL = """
PRAGMA journal_mode=OFF;
PRAGMA synchronous=OFF;
CREATE TABLE chunks(
    id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    title TEXT NOT NULL,
    source TEXT NOT NULL,
    content TEXT NOT NULL,
    meta_json TEXT NOT NULL
);
CREATE INDEX idx_chunks_category ON chunks(category, subcategory);
CREATE VIRTUAL TABLE chunks_fts USING fts5(
    id UNINDEXED, title, body, tokenize = 'unicode61 remove_diacritics 2'
);
"""


class _Writer:
    def __init__(self, tmp_dir: Path):
        self.conn = sqlite3.connect(tmp_dir / "index.sqlite")
        self.conn.executescript(_SCHEMA_SQL)
        self.jsonl = (tmp_dir / "chunks.jsonl").open("w", encoding="utf-8", newline="\n")
        self.counts: dict[str, int] = {}
        self.n = 0

    def add(self, id: str, category: str, subcategory: str, title: str, source: str,
            content: str, meta: dict[str, Any] | None = None) -> None:
        meta = meta or {}
        chunk = {
            "id": id, "category": category, "subcategory": subcategory,
            "title": title, "source": source, "content": content, "meta": meta,
        }
        self.jsonl.write(json.dumps(chunk, ensure_ascii=False) + "\n")
        self.conn.execute(
            "INSERT INTO chunks(id, category, subcategory, title, source, content, meta_json) "
            "VALUES(?,?,?,?,?,?,?)",
            (id, category, subcategory, title, source, content, json.dumps(meta, ensure_ascii=False)),
        )
        self.conn.execute(
            "INSERT INTO chunks_fts(id, title, body) VALUES(?,?,?)",
            (id, " ".join(tokenize(title)), " ".join(tokenize(content))),
        )
        self.counts[category] = self.counts.get(category, 0) + 1
        self.n += 1

    def close(self) -> None:
        self.jsonl.close()
        self.conn.commit()
        self.conn.close()


# --------------------------------------------------------------------------- #
# 卡牌数据（复用 export_knowledge.build_knowledge 的语义整理）
# --------------------------------------------------------------------------- #
def _val(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _desc_lines(label: str, template: Any, display: Any, desc_id: Any) -> list[str]:
    lines = [f"{label}模板: {template if template is not None else '—'}"]
    if display is not None:
        lines.append(f"{label}(已填充): {display}")
    else:
        lines.append(f"{label}(已填充): —（参数无法按模板填充，见「文本问题」分块）")
    if desc_id is not None:
        lines.append(f"描述文本ID: {desc_id}")
    return lines


def _add_cardgame(w: _Writer, conn: sqlite3.Connection) -> dict[str, int]:
    kb = build_knowledge(conn)

    def add(id: str, sub: str, title: str, content: str, table: str, meta: dict | None = None) -> None:
        w.add(id=id, category="cardgame", subcategory=sub, title=title, source=f"配置表 {table}",
              content=content, meta=meta or {"table": table})

    for c in kb["constants"]:
        add(f"cardgame/constants/{c['id']}", "常量", f"常量 {c['key']}",
            f"ID: {c['id']}\n键: {c['key']}\n值: {c['value']}", CONST_TABLE, {"id": c["id"]})
    for r in kb["rules"]:
        add(f"cardgame/rules/{r['id']}", "规则", f"规则 {r['key']}",
            f"ID: {r['id']}\n键: {r['key']}\n值: {r['value']}", RULES_TABLE, {"id": r["id"]})

    for h in kb["hands"]:
        content = "\n".join([
            f"名称: {h['name']}", f"ID: {h['id']}", f"类型: {h['type']}", f"优先级: {h['priority']}",
            f"最少牌数: {h['min_cards']}", f"基础传闻: {h['base_chips']}", f"基础可信度: {h['base_mult']}",
            f"每级传闻成长: {h['growth_chips']}", f"每级可信度成长: {h['growth_mult']}",
            f"牌型说明: {h.get('description') or '—'}",
            f"名称文本ID: {h.get('case_name_id') or '—'}", f"说明文本ID: {h.get('description_id') or '—'}",
        ])
        add(f"cardgame/hands/{h['id']}", "牌型", f"牌型 {h['name']}", content, HAND_TABLE, {"id": h["id"]})

    for j in kb["jokers"]:
        lines = [f"名称: {j['name']}", f"ID: {j['id']}", f"类型: {j['type']}", f"品质: {j['quality']}"]
        lines += _desc_lines("说明", j.get("description"), j.get("display"), j.get("description_id"))
        lines += [f"参数: {_val(j.get('params'))}", f"购买价格(五档): {_val(j.get('buy_prices'))}",
                  f"出售价格(五档): {_val(j.get('sell_prices'))}"]
        add(f"cardgame/jokers/{j['id']}", "小丑", f"小丑 {j['name']}", "\n".join(lines), JOKER_TABLE,
            {"id": j["id"]})

    for t in kb["tarots"]:
        lines = [f"名称: {t['name']}", f"ID: {t['id']}", f"类型: {t['type']}", f"品质: {t['quality']}"]
        lines += _desc_lines("说明", t.get("description"), t.get("display"), t.get("description_id"))
        lines += [f"参数: {_val(t.get('params'))}", f"买价: {_val(t.get('buy_price'))}",
                  f"卖价: {_val(t.get('sell_price'))}", f"可用次数: {_val(t.get('use_count'))}"]
        add(f"cardgame/tarots/{t['id']}", "塔罗", f"塔罗 {t['name']}", "\n".join(lines), TAROT_TABLE,
            {"id": t["id"]})

    for p in kb["planets"]:
        lines = [f"名称: {p['name']}", f"ID: {p['id']}", f"类型: {p['type']}", f"品质: {p['quality']}",
                 f"对应牌型: {p.get('hand') or '—'}", f"目标牌型枚举: {_val(p.get('target_hand_type'))}"]
        lines += _desc_lines("说明", p.get("description"), p.get("display"), p.get("description_id"))
        lines += [f"参数: {_val(p.get('params'))}", f"买价: {_val(p.get('buy_price'))}",
                  f"卖价: {_val(p.get('sell_price'))}", f"升级: +{p.get('growth_chips')}传闻，+{p.get('growth_mult')}可信度"]
        add(f"cardgame/planets/{p['id']}", "拉格", f"拉格 {p['name']}", "\n".join(lines), PLANET_TABLE,
            {"id": p["id"]})

    for b in kb["buffs"]:
        descs, displays, ids = b.get("descriptions") or [], b.get("displays") or [], b.get("description_ids") or []
        lines = [f"名称: {b['name']}", f"ID: {b['id']}", f"类型: {b['type']}", f"参数: {_val(b.get('params'))}"]
        lines.append(f"说明模板({len(descs)}):")
        lines += [f"  {i}. {t}" for i, t in enumerate(descs, 1)] or ["  （无）"]
        lines.append(f"说明(已填充)({len(displays)}):")
        lines += [f"  {i}. {t}" for i, t in enumerate(displays, 1)] or ["  （无）"]
        if ids:
            lines.append("描述文本ID: " + ", ".join(str(x) for x in ids))
        add(f"cardgame/buffs/{b['id']}", "印记", f"印记 {b['name']}", "\n".join(lines), BUFF_TABLE,
            {"id": b["id"]})

    for pl in kb["players"]:
        lines = [f"名称: {pl['name']}", f"ID: {pl['id']}", f"角色ID: {pl.get('character_id')}",
                 f"排序: {pl.get('sort')}", f"效果: {pl.get('effect') or '—'}",
                 f"解锁条件: {pl.get('unlock') or '（无）'}"]
        add(f"cardgame/players/{pl['id']}", "角色", f"角色 {pl['name']}", "\n".join(lines), PLAYER_TABLE,
            {"id": pl["id"]})

    for d in kb["decks"]:
        cards = d.get("cards") or []
        lines = [f"牌组ID: {d['deck_id']}", f"牌数: {len(cards)}",
                 "牌列表（suit/point 为官方枚举值，不猜测其花色/点数映射）:"]
        lines += [f"  - suit={c.get('suit')} point={c.get('point')}" for c in cards]
        add(f"cardgame/decks/{d['deck_id']}", "牌组", f"牌组 {d['deck_id']}", "\n".join(lines), DECK_TABLE,
            {"deck_id": d["deck_id"]})

    for key, mats in (kb.get("editions") or {}).items():
        lines = [f"镀闪类型: {key}", f"材质路径({len(mats)}):"] + [f"  - {m}" for m in mats]
        add(f"cardgame/editions/{key}", "镀闪", f"镀闪 {key}", "\n".join(lines), EDITION_TABLE, {"key": key})

    for idx, issue in enumerate(kb.get("text_issues") or [], 1):
        lines = ["文本占位符问题（官方说明模板与参数不完全对应，原样列出、不做猜测修正）",
                 f"表: {issue.get('table')}", f"行ID: {issue.get('id')}", f"名称: {issue.get('name')}",
                 f"类型: {issue.get('kind')}", f"占位符: {{{issue.get('placeholder')}}}",
                 f"涉及值: {_val(issue.get('values'))}", f"首个问题值: {issue.get('value')}"]
        add(f"cardgame/text-issues/{idx}", "文本问题", f"文本问题 {issue.get('table')}#{issue.get('id')} {issue.get('name')}",
            "\n".join(lines), str(issue.get("table") or ""), {"id": issue.get("id"), "kind": issue.get("kind")})

    # 全部 17 张配置表的总览；核心表已在上面按条目整理，其余表逐行成块。
    tables = conn.execute(
        "SELECT t.id, t.name, t.kind, t.schema_sql, t.row_count, t.columns_json, f.rel_path "
        "FROM cfg_tables t LEFT JOIN files f ON f.id = t.file_id ORDER BY t.name"
    ).fetchall()
    row_chunks = 0
    for t in tables:
        name = t["name"]
        cols = json.loads(t["columns_json"] or "[]")
        lines = [f"配置表: {name}", f"结构名: {t['schema_sql'] or '—'}", f"类型: {t['kind'] or '—'}",
                 f"行数: {t['row_count']}", f"列({len(cols)}): {', '.join(cols) or '—'}"]
        if t["rel_path"]:
            lines.append(f"源文件: {t['rel_path']}")
        if name in _CORE_TABLES:
            lines.append("说明: 本表已按条目整理为独立分块（小丑/塔罗/拉格/牌型/印记/角色/牌组/常量/规则/镀闪），本块仅作表结构索引。")
        else:
            lines.append(f"说明: 每行另有独立分块，可用 --topic 配置表:{name} 或知识提纲检索。")
        add(f"cardgame/tables/{name}", "配置表", f"配置表 {name}", "\n".join(lines), name, {"table": name})
        if name in _CORE_TABLES:
            continue
        rows = conn.execute(
            "SELECT row_key, data_json FROM cfg_rows WHERE table_id = ? ORDER BY CAST(row_key AS INTEGER), row_key",
            (t["id"],),
        ).fetchall()
        for row in rows:
            try:
                data = json.loads(row["data_json"])
            except json.JSONDecodeError:
                data = row["data_json"]
            label = ""
            if isinstance(data, dict):
                for key in ("Name_zh", "CardName_zh", "CaseName_zh", "Name", "Key", "DropID", "ID"):
                    value = data.get(key)
                    if isinstance(value, (str, int)) and str(value).strip():
                        label = " ".join(str(value).split())[:40]
                        break
            title = f"{name} 行 {row['row_key']}" + (f" {label}" if label else "")
            content = f"配置表: {name}\n行键: {row['row_key']}\n\n" + json.dumps(data, ensure_ascii=False, indent=2)
            add(f"cardgame/table-rows/{name}/{row['row_key']}", f"配置表:{name}", title, content, name,
                {"table": name, "row_key": row["row_key"]})
            row_chunks += 1
    return {"tables": len(tables), "row_chunks": row_chunks}


# --------------------------------------------------------------------------- #
# 中文文本与异文
# --------------------------------------------------------------------------- #
def _add_texts(w: _Writer, conn: sqlite3.Connection) -> dict[str, int]:
    conflict_rows = conn.execute("SELECT name, id, variants_json FROM text_conflicts ORDER BY name, id").fetchall()
    conflict_counts: dict[tuple[str, int], int] = {}
    variants_by_key: list[tuple[str, int, int, list[tuple[str, list[str]]]]] = []
    for row in conflict_rows:
        variants = json.loads(row["variants_json"] or "{}")
        pairs = [(text, list(sources or [])) for text, sources in variants.items()]
        conflict_counts[(row["name"], int(row["id"]))] = len(pairs)
        variants_by_key.append((row["name"], int(row["id"]), len(pairs), pairs))

    text_rows = conn.execute(
        "SELECT name, id, clean, variant_count FROM texts ORDER BY name, id"
    ).fetchall()
    for row in text_rows:
        clean = row["clean"] or ""
        flat = " ".join(clean.split())
        preview = (flat[:28] + "…") if len(flat) > 28 else (flat or "（空）")
        conflicts = conflict_counts.get((row["name"], int(row["id"])), 0)
        w.add(
            id=f"text/{row['name']}/{row['id']}", category="text", subcategory=row["name"],
            title=f"文本 {row['name']}#{row['id']} {preview}", source=f"文本表 {row['name']}",
            content=clean if clean.strip() else "（空文本）",
            meta={"table": row["name"], "id": int(row["id"]), "variant_count": row["variant_count"],
                  "conflicts": conflicts},
        )

    n_variants = 0
    for name, row_id, total, pairs in variants_by_key:
        for idx, (text, sources) in enumerate(pairs, 1):
            content = text + "\n\n来源文件:\n" + "\n".join(f"- {s}" for s in sources)
            w.add(
                id=f"text-conflict/{name}/{row_id}/{idx}", category="text-conflict", subcategory=name,
                title=f"文本异文 {name}#{row_id} 变体{idx}", source=sources[0] if sources else f"文本表 {name}",
                content=content,
                meta={"table": name, "id": row_id, "variant_index": idx, "variants": total, "sources": sources},
            )
            n_variants += 1
    return {"rows": len(text_rows), "conflicts": len(conflict_rows), "conflict_variants": n_variants}


# --------------------------------------------------------------------------- #
# 脚本：模块概览 + 每原型摘要 + 完整反汇编（docs/disasm 文本）
# --------------------------------------------------------------------------- #
def _short(value: str) -> str:
    return value.rsplit(".", 1)[-1] if value else value


def _disasm_text(name: str, proto: sqlite3.Row, consts: list[sqlite3.Row]) -> str:
    lines = [
        f"# {name} proto={proto['path']} lines={proto['line_defined']}-{proto['last_line_defined']} "
        f"params={proto['num_params']} vararg={proto['is_vararg']} maxstack={proto['max_stack']} "
        f"instrs={proto['n_instructions']}",
        "locals: " + json.dumps(json.loads(proto["locals_json"] or "[]"), ensure_ascii=False),
        "upvalues: " + json.dumps(json.loads(proto["upnames_json"] or "[]"), ensure_ascii=False),
        "constants:",
    ]
    for c in consts:
        shown = json.dumps(c["text"], ensure_ascii=False) if c["kind"] == "str" else c["num"]
        lines.append(f"  K[{c['idx']}] {c['kind']} {shown}")
    lines.append(f"instructions ({proto['n_instructions']}):")
    code = proto["code"] or b""
    instructions = struct.unpack(f"<{len(code) // 4}I", code) if code else ()
    for pc, instruction in enumerate(instructions):
        fields = luac.decode_instruction(instruction)
        lines.append(
            f"  {pc:>4}  {luac.instruction_name(instruction):<11} A={fields['A']:<4} B={fields['B']:<4} "
            f"C={fields['C']:<4} k={fields['k']} Bx={fields['Bx']:<6} raw=0x{instruction:08x}"
        )
    return "\n".join(lines) + "\n"


def _proto_summary(name: str, proto: sqlite3.Row, consts: list[sqlite3.Row]) -> str:
    strs = [c for c in consts if c["kind"] == "str"]
    nums = [c for c in consts if c["kind"] != "str"]
    lines = [
        f"脚本: {name}",
        f"原型路径: {proto['path']}",
        f"父原型路径: {proto['parent_path'] or '—'}",
        f"源码行: {proto['line_defined']}-{proto['last_line_defined']}",
        f"参数个数: {proto['num_params']}（变长参数: {'是' if proto['is_vararg'] else '否'}）",
        f"max_stack: {proto['max_stack']}",
        f"指令数: {proto['n_instructions']}",
        "局部变量: " + json.dumps(json.loads(proto["locals_json"] or "[]"), ensure_ascii=False),
        "Upvalue 名: " + json.dumps(json.loads(proto["upnames_json"] or "[]"), ensure_ascii=False),
        f"字符串常量 ({len(strs)}):",
    ]
    lines += [f"  [{c['idx']}] {json.dumps(c['text'], ensure_ascii=False)}" for c in strs] or ["  （无）"]
    lines.append(f"数值常量 ({len(nums)}):")
    lines += [f"  [{c['idx']}] {c['kind']} {c['num']}" for c in nums] or ["  （无）"]
    lines.append(f"完整反汇编: disasm/{name}.txt 中的原型 {proto['path']}")
    return "\n".join(lines)


def _add_scripts(w: _Writer, conn: sqlite3.Connection, disasm_dir: Path) -> dict[str, int]:
    rows = conn.execute(
        "SELECT id, file_id, logical_name, source_path, n_protos, n_instructions FROM scripts "
        "ORDER BY logical_name, n_instructions DESC, id"
    ).fetchall()
    groups: OrderedDict[str, list[sqlite3.Row]] = OrderedDict()
    for row in rows:
        groups.setdefault(row["logical_name"], []).append(row)
    disasm_dir.mkdir(parents=True, exist_ok=True)
    n_protos_total = 0
    for name, group in groups.items():
        canon, variants = group[0], [g["source_path"] for g in group[1:]]
        src = canon["source_path"]
        protos = conn.execute(
            "SELECT * FROM script_protos WHERE file_id = ? ORDER BY id", (canon["id"],)
        ).fetchall()
        consts_by_proto: dict[str, list[sqlite3.Row]] = {}
        for proto in protos:
            consts_by_proto[proto["path"]] = conn.execute(
                "SELECT idx, kind, text, num FROM script_consts WHERE proto_id = ? ORDER BY idx", (proto["id"],)
            ).fetchall()

        module_lines = [
            f"脚本模块: {name}", f"源文件: {src}", f"变体数: {1 + len(variants)}",
            f"原型数: {canon['n_protos']}", f"指令总数: {canon['n_instructions']}",
        ]
        if variants:
            module_lines.append("说明: 存在同逻辑名的多份文件，这里取指令总数最多的一份；其他变体见下。")
            module_lines += [f"  - 变体: {v}" for v in variants]
        else:
            module_lines.append("说明: 只有一份文件。")
        top_consts = consts_by_proto.get("0", [])
        top_strs = [c for c in top_consts if c["kind"] == "str"]
        module_lines.append(f"顶层原型字符串常量 ({len(top_strs)}):")
        module_lines += [f"  - {json.dumps(c['text'], ensure_ascii=False)}" for c in top_strs[:80]] or ["  （无）"]
        if len(top_strs) > 80:
            module_lines.append(f"  … 其余 {len(top_strs) - 80} 个见原型 0 分块")
        module_lines.append(f"原型清单({len(protos)}):")
        for p in protos:
            n_consts = len(consts_by_proto[p["path"]])
            module_lines.append(
                f"  [{p['path']}] 行 {p['line_defined']}-{p['last_line_defined']} 参数={p['num_params']} "
                f"指令={p['n_instructions']} 常量={n_consts}"
            )
        w.add(
            id=f"script/{name}", category="script", subcategory="module", title=f"脚本 {name}",
            source=src, content="\n".join(module_lines),
            meta={"script": name, "protos": canon["n_protos"], "instructions": canon["n_instructions"],
                  "variants": variants},
        )

        sections: list[str] = []
        for proto in protos:
            consts = consts_by_proto[proto["path"]]
            w.add(
                id=f"script/{name}/{proto['path']}", category="script", subcategory="proto",
                title=f"脚本 {name} · 原型 {proto['path']}",
                source=f"{src} (proto {proto['path']})", content=_proto_summary(name, proto, consts),
                meta={"script": name, "path": proto["path"], "line_defined": proto["line_defined"],
                      "last_line_defined": proto["last_line_defined"], "n_instructions": proto["n_instructions"]},
            )
            sections.append(_disasm_text(name, proto, consts))
        (disasm_dir / f"{name}.txt").write_text("\n".join(sections), encoding="utf-8", newline="\n")
        n_protos_total += len(protos)
    return {"files": len(rows), "canonical": len(groups), "protos": n_protos_total, "disasm_files": len(groups)}


# --------------------------------------------------------------------------- #
# 界面蓝图
# --------------------------------------------------------------------------- #
def _ui_content(name: str, canon: sqlite3.Row, variants: list[sqlite3.Row], raw_dir: Path) -> tuple[str, dict]:
    raw_path = raw_dir / canon["rel_path"]
    if not raw_path.is_file():
        raise FileNotFoundError(f"原始解包文件缺失: {raw_path}")
    doc = json.loads(raw_path.read_text(encoding="utf-8-sig"))
    exts = doc.get("extensions") or []
    types = [str(e.get("type") or "?") for e in exts]
    parser = next((e for e in exts if e.get("type") == "SP.UserWidgetParser"), None)
    parser_data = (parser or {}).get("data") or {}
    widgets = parser_data.get("Widgets") or []
    children = parser_data.get("ChildUserWidgets") or []

    lines = [
        f"界面蓝图: {name}",
        f"蓝图资源: {doc.get('widgetBlueprintPath') or '—'}",
        f"生成类: {doc.get('widgetGeneratedClassPath') or '—'}",
        f"最后编译(UTC): {doc.get('lastCompiledAtUtc') or '—'}",
        f"扩展解析器: {', '.join(types) or '—'}",
        f"源文件: {canon['rel_path']}",
        f"变体数: {1 + len(variants)}（取体积最大的一份蓝图）",
    ]
    if variants:
        lines += [f"  - 变体: {v['rel_path']}" for v in variants]
    if parser is None:
        lines.append("控件: 该蓝图不含 SP.UserWidgetParser 控件树（仅含导航/音频/动画等扩展）。")
    else:
        lines.append(f"控件({len(widgets)}):")
        if not widgets:
            lines.append("  （无）")
        for widget in widgets:
            wname = widget.get("Name") or widget.get("VariableName") or "?"
            cls = str(widget.get("ClassPath") or "")
            props: list[str] = []
            for interest in widget.get("Interests") or []:
                prop = str(interest.get("Property") or "")
                if prop and prop not in props:
                    props.append(prop)
            line = f"  - {wname}: {cls}"
            if props:
                shown = ", ".join(props[:12]) + (" …" if len(props) > 12 else "")
                line += f"  [绑定: {shown}]"
            lines.append(line)
        lines.append(f"嵌套子界面({len(children)}):")
        if not children:
            lines.append("  （无）")
        for child in children:
            lines.append(
                f"  - {child.get('VariableName') or '?'}: {child.get('GenericClassPath') or '—'} "
                f"({child.get('TypePath') or '—'})"
            )
    meta = {"name": name, "widgets": len(widgets), "children": len(children),
            "variant_count": 1 + len(variants), "extensions": types, "rel_path": canon["rel_path"]}
    return "\n".join(lines), meta


def _add_ui(w: _Writer, conn: sqlite3.Connection, raw_dir: Path) -> dict[str, int]:
    rows = conn.execute(
        "SELECT id, logical_name, rel_path, size_bytes FROM files "
        "WHERE ext = 'json' AND rel_path LIKE ? ORDER BY logical_name, size_bytes DESC, id",
        (f"%/{UI_SUBDIR}/%",),
    ).fetchall()
    groups: OrderedDict[str, list[sqlite3.Row]] = OrderedDict()
    for row in rows:
        groups.setdefault(row["logical_name"], []).append(row)
    n_widgets = 0
    for name, group in groups.items():
        canon, variants = group[0], group[1:]
        content, meta = _ui_content(name, canon, variants, raw_dir)
        w.add(
            id=f"ui/{name}", category="ui", subcategory="screen", title=f"界面 {name}",
            source=canon["rel_path"], content=content, meta=meta,
        )
        n_widgets += meta["widgets"]
    return {"screens": len(groups), "widgets": n_widgets}


# --------------------------------------------------------------------------- #
# 协议
# --------------------------------------------------------------------------- #
_DEF_RE = re.compile(r"(?m)^[ \t]*(message|enum|service)\s+([A-Za-z_]\w*)\s*\{")


def _match_brace(text: str, start: int) -> int:
    """从 start 处的 '{' 开始找配对的 '}'（跳过字符串与注释）；找不到返回 -1。"""
    depth, i, n = 0, start, len(text)
    in_str: str | None = None
    line_comment = block_comment = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if line_comment:
            if ch == "\n":
                line_comment = False
            i += 1
            continue
        if block_comment:
            if ch == "*" and nxt == "/":
                block_comment = False
                i += 2
            else:
                i += 1
            continue
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            block_comment = True
            i += 2
            continue
        if ch in "\"'":
            in_str = ch
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _proto_defs(text: str) -> tuple[list[tuple[str, str, str]], list[tuple[int, int]]]:
    defs: list[tuple[str, str, str]] = []
    spans: list[tuple[int, int]] = []
    for match in _DEF_RE.finditer(text):
        if spans and match.start() < spans[-1][1]:
            continue  # 嵌套定义已包含在外层分块里
        kind, name = match.group(1), match.group(2)
        open_idx = text.find("{", match.start())
        close_idx = _match_brace(text, open_idx)
        end = (close_idx + 1) if close_idx >= 0 else len(text)
        spans.append((match.start(), end))
        defs.append((kind, name, text[match.start():end].rstrip()))
    return defs, spans


def _proto_header(text: str, spans: list[tuple[int, int]]) -> str:
    parts: list[str] = []
    prev = 0
    for start, end in spans:
        parts.append(text[prev:start])
        parts.append("\n")
        prev = end
    parts.append(text[prev:])
    header = "".join(parts)
    header = re.sub(r"[ \t]+\n", "\n", header)
    return re.sub(r"\n{3,}", "\n\n", header).strip()


def _add_protocol(w: _Writer, conn: sqlite3.Connection, raw_dir: Path) -> dict[str, int]:
    rows = conn.execute(
        "SELECT logical_name, rel_path FROM files WHERE ext = 'proto' ORDER BY logical_name, rel_path"
    ).fetchall()
    n_defs = 0
    for row in rows:
        stem = row["logical_name"]
        raw_path = raw_dir / row["rel_path"]
        if not raw_path.is_file():
            raise FileNotFoundError(f"原始解包文件缺失: {raw_path}")
        text = raw_path.read_text(encoding="utf-8-sig")
        defs, spans = _proto_defs(text)
        header = _proto_header(text, spans)
        def_lines = [f"定义清单({len(defs)}):"] + [
            f"  - {kind} {name} → 分块 protocol/{stem}/{name}" for kind, name, _ in defs
        ]
        header_content = header + "\n\n" + "\n".join(def_lines)
        w.add(
            id=f"protocol/{stem}", category="protocol", subcategory="header", title=f"协议 {stem} 总览",
            source=row["rel_path"], content=header_content,
            meta={"stem": stem, "file": row["rel_path"],
                  "definitions": [{"kind": k, "name": n} for k, n, _ in defs]},
        )
        for kind, name, block in defs:
            w.add(
                id=f"protocol/{stem}/{name}", category="protocol", subcategory=kind,
                title=f"协议 {stem} · {kind} {name}", source=f"{row['rel_path']} ({name})", content=block,
                meta={"stem": stem, "file": row["rel_path"], "kind": kind, "name": name},
            )
            n_defs += 1
    return {"files": len(rows), "definitions": n_defs}


# --------------------------------------------------------------------------- #
# 图片等素材清单
# --------------------------------------------------------------------------- #
def _add_assets(w: _Writer, conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT logical_name, rel_path, width, height, size_bytes FROM files WHERE ext = 'png' ORDER BY rel_path"
    ).fetchall()
    for start in range(0, len(rows), _ASSET_BATCH):
        batch = rows[start:start + _ASSET_BATCH]
        number = start // _ASSET_BATCH + 1
        lines = [
            f"{r['logical_name']} | {r['width'] or '?'}x{r['height'] or '?'} | {r['size_bytes']} | {r['rel_path']}"
            for r in batch
        ]
        w.add(
            id=f"assets/png/{number}", category="assets", subcategory="png",
            title=f"图片资源清单（PNG）第 {number} 批", source="文件清单 files(png)",
            content="\n".join(lines), meta={"batch": number, "count": len(batch)},
        )
    return {"png": len(rows)}


# --------------------------------------------------------------------------- #
# 总览与构建
# --------------------------------------------------------------------------- #
_USAGE = [
    "检索: python -m tools.game_kb knowledge search <关键词> [--category 类别] [--topic 子类别] [--limit N] [--all|--substring] [--json]",
    "读取: python -m tools.game_kb knowledge get <分块ID> [--json]",
    "提纲: python -m tools.game_kb knowledge outline",
    "统计: python -m tools.game_kb knowledge stats",
]


def _overview_content(meta: dict[str, str], counts: dict[str, int], coverage: dict[str, Any]) -> str:
    lines = [
        "红藤秘弈全量对话知识库（资源包总览）",
        f"来源版本: {meta.get('version', '')}",
        f"原始包: {meta.get('zip_name', '')}",
        f"原始包 SHA-256: {meta.get('zip_sha256', '')}",
        f"kb 统计: {meta.get('stats', '')}",
        "",
        f"分块总数: {sum(counts.values())}",
        "分类统计:",
    ]
    lines += [f"  - {k}: {v}" for k, v in counts.items()]
    lines += ["", "覆盖核对:"] + [f"  - {k}: {v}" for k, v in coverage.items()]
    lines += ["", "使用方式（在仓库根目录运行）:"] + [f"  {line}" for line in _USAGE]
    return "\n".join(lines)


def build_conversation_kb(db_path: str | Path, out_dir: str | Path | None = None,
                          raw_dir: str | Path | None = None) -> dict[str, Any]:
    """从 kb.sqlite 与 raw/ 生成对话知识库目录，返回摘要。"""
    from .conversation_docs import write_chunk_docs, write_overview_docs

    db_path = Path(db_path)
    if not db_path.is_file():
        raise FileNotFoundError(f"索引不存在: {db_path}")
    version_dir = db_path.parent
    raw = Path(raw_dir) if raw_dir is not None else version_dir / "raw"
    if not raw.is_dir():
        raise FileNotFoundError(f"原始解包目录不存在: {raw}（界面蓝图与协议原文需要它，可用 --raw-dir 指定）")
    out = Path(out_dir) if out_dir is not None else version_dir / "knowledge"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / (out.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)

    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        meta = {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}
        w = _Writer(tmp)
        try:
            cg = _add_cardgame(w, conn)
            tx = _add_texts(w, conn)
            sc = _add_scripts(w, conn, tmp / "disasm")
            ui = _add_ui(w, conn, raw)
            pr = _add_protocol(w, conn, raw)
            assets = _add_assets(w, conn)
            coverage = {
                "text_rows": tx["rows"], "text_conflicts": tx["conflicts"],
                "conflict_variants": tx["conflict_variants"],
                "cfg_tables": cg["tables"], "cfg_rows": conn.execute("SELECT COUNT(*) FROM cfg_rows").fetchone()[0],
                "cfg_row_chunks": cg["row_chunks"],
                "scripts_files": sc["files"], "scripts_canonical": sc["canonical"], "script_protos": sc["protos"],
                "ui_screens": ui["screens"],
                "ui_widgets": conn.execute("SELECT COUNT(*) FROM ui_widgets").fetchone()[0],
                "protocol_files": pr["files"], "protocol_definitions": pr["definitions"],
                "assets_png": assets["png"],
            }
            counts = dict(w.counts)
            counts["overview"] = 1
            w.add(
                id="overview/pack", category="overview", subcategory="资源包", title="红藤秘弈资源包总览",
                source="kb.sqlite meta", content=_overview_content(meta, counts, coverage),
                meta={"version": meta.get("version", ""), "zip_sha256": meta.get("zip_sha256", "")},
            )
        finally:
            w.close()

        index_path = tmp / "index.sqlite"
        manifest: dict[str, Any] = {
            "schema": SCHEMA,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "source": {
                "version": meta.get("version", ""), "zip_name": meta.get("zip_name", ""),
                "zip_sha256": meta.get("zip_sha256", ""),
            },
            "stats": {
                "chunks": w.n, "categories": dict(w.counts), "docs": 0,
                "disasm_files": sc["disasm_files"], "index_bytes": index_path.stat().st_size,
                "chunks_jsonl_bytes": (tmp / "chunks.jsonl").stat().st_size,
            },
            "coverage": coverage,
        }
        write_chunk_docs(tmp)
        docs = list((tmp / "docs").rglob("*.md"))
        manifest["stats"]["docs"] = len(docs) + 1  # 另有 docs/00-概览.md
        (tmp / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                           encoding="utf-8", newline="\n")
        write_overview_docs(tmp, manifest)
    except BaseException:
        conn.close()
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    conn.close()

    old = out.parent / (out.name + ".old")
    if old.exists():
        shutil.rmtree(old)
    if out.exists():
        os.replace(out, old)
    try:
        os.replace(tmp, out)
    except OSError:
        if old.exists() and not out.exists():
            os.replace(old, out)
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)
    return {"out": str(out), "schema": SCHEMA, "stats": manifest["stats"], "coverage": coverage}


# --------------------------------------------------------------------------- #
# 只读检索 API
# --------------------------------------------------------------------------- #
def _open_index(index_path: str | Path) -> sqlite3.Connection:
    path = Path(index_path)
    if not path.is_file():
        raise FileNotFoundError(f"对话知识库索引不存在: {path}（请先运行 python -m tools.game_kb knowledge build）")
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _row_to_result(row: sqlite3.Row, needles: list[str], score: float) -> dict[str, Any]:
    return {
        "id": row["id"], "category": row["category"], "subcategory": row["subcategory"],
        "title": row["title"], "source": row["source"], "score": round(float(score), 4),
        "snippet": _snippet(row["content"], needles), "content": row["content"],
        "meta": json.loads(row["meta_json"] or "{}"),
    }


def _longest_needle(query: str) -> str:
    pieces = [p for p in re.findall(r"[A-Za-z0-9_]+|[^\W\d_]+", query) if p.strip()]
    return max(pieces, key=len) if pieces else query


def search_knowledge(index_path: str | Path, query: str, *, limit: int = 8, category: str | None = None,
                     topic: str | None = None, all_terms: bool = False,
                     substring: bool = False) -> list[dict[str, Any]]:
    """在对话知识库中检索；中文二元组/英文单词走 FTS5，无命中或 substring=True 时按子串回退。"""
    q = " ".join((query or "").split())
    if not q:
        raise ValueError("查询词不能为空")
    limit = max(1, int(limit))
    tokens = list(dict.fromkeys(tokenize(q)))
    conn = _open_index(index_path)
    try:
        rows: list[sqlite3.Row] = []
        if not substring and tokens:
            sql = (
                "SELECT c.id, c.category, c.subcategory, c.title, c.source, c.content, c.meta_json, "
                "bm25(chunks_fts, 0.0, 4.0, 1.0) AS score "
                "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.id WHERE chunks_fts MATCH ?"
            )
            params: list[Any] = [_fts_query(tokens, all_terms)]
            if category:
                sql += " AND c.category = ?"
                params.append(category)
            if topic:
                sql += " AND c.subcategory = ?"
                params.append(topic)
            sql += " ORDER BY score, c.id LIMIT ?"
            params.append(limit)
            rows = conn.execute(sql, params).fetchall()
        if not rows:
            base = (
                "SELECT c.id, c.category, c.subcategory, c.title, c.source, c.content, c.meta_json, 0.0 AS score "
                "FROM chunks c WHERE "
            )
            if all_terms and not substring and len(tokens) > 1:
                # AND 语义下的回退必须要求每个词都出现，不能退化成只找一个最长片段
                clauses = []
                params = []
                for token in tokens:
                    pattern = _like_pattern(token)
                    clauses.append("(c.title LIKE ? ESCAPE '\\' OR c.content LIKE ? ESCAPE '\\')")
                    params += [pattern, pattern]
                sql = base + " AND ".join(clauses)
            else:
                needle = q if substring else _longest_needle(q)
                pattern = _like_pattern(needle)
                sql = base + "(c.title LIKE ? ESCAPE '\\' OR c.content LIKE ? ESCAPE '\\')"
                params = [pattern, pattern]
            if category:
                sql += " AND c.category = ?"
                params.append(category)
            if topic:
                sql += " AND c.subcategory = ?"
                params.append(topic)
            sql += " ORDER BY c.rowid LIMIT ?"
            params.append(limit)
            rows = conn.execute(sql, params).fetchall()
        needles = [q] + tokens
        return [_row_to_result(row, needles, row["score"]) for row in rows]
    finally:
        conn.close()


def get_chunk(index_path: str | Path, chunk_id: str) -> dict[str, Any] | None:
    conn = _open_index(index_path)
    try:
        row = conn.execute("SELECT * FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"], "category": row["category"], "subcategory": row["subcategory"],
            "title": row["title"], "source": row["source"], "content": row["content"],
            "meta": json.loads(row["meta_json"] or "{}"),
        }
    finally:
        conn.close()


def outline_knowledge(index_path: str | Path) -> dict[str, Any]:
    conn = _open_index(index_path)
    try:
        rows = conn.execute(
            "SELECT category, subcategory, COUNT(*) AS n FROM chunks GROUP BY category, subcategory "
            "ORDER BY category, subcategory"
        ).fetchall()
        tree: dict[str, dict[str, int]] = OrderedDict()
        for row in rows:
            tree.setdefault(row["category"], {})[row["subcategory"]] = row["n"]
        manifest = None
        manifest_path = Path(index_path).parent / "manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        return {"total": sum(sum(topics.values()) for topics in tree.values()), "categories": tree,
                "manifest": manifest}
    finally:
        conn.close()


def stats_knowledge(index_path: str | Path) -> dict[str, Any]:
    outline = outline_knowledge(index_path)
    return {"total": outline["total"], "categories": outline["categories"], "manifest": outline["manifest"]}
