"""只读查询红藤秘弈本地知识索引的命令行入口。

在仓库根目录运行 ``python -m tools.game_kb <子命令>``，常见用法::

    python -m tools.game_kb info
    python -m tools.game_kb tables balatro
    python -m tools.game_kb table p_balatroconst --key 1301
    python -m tools.game_kb text 1211403002
    python -m tools.game_kb search 守财奴
    python -m tools.game_kb script --grep UseCount
    python -m tools.game_kb disasm lc_B_T_HermitTarot
    python -m tools.game_kb widgets Balatro
    python -m tools.game_kb assets UMG_Balatro
    python -m tools.game_kb knowledge build
    python -m tools.game_kb knowledge search 守财奴 --limit 5
    python -m tools.game_kb knowledge get text/c_zh/1211403002
    python -m tools.game_kb knowledge outline

全部是只读查询（SQLite 以 mode=ro 打开），不会改动游戏、配置或索引。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import struct
import sys
from pathlib import Path

from . import luac
from .build import DEFAULT_DATA_DIR, build

_ESCAPE = "\\"


def resolve_db(data_dir: str | Path | None = None, db: str | Path | None = None) -> Path:
    if db is not None:
        path = Path(db)
        if not path.is_file():
            raise FileNotFoundError(f"索引不存在: {path}")
        return path
    base = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    candidates = sorted(base.glob("*/kb.sqlite"), key=lambda p: p.parent.name)
    if not candidates:
        raise FileNotFoundError(f"{base} 下没有 */kb.sqlite，请先运行 python -m tools.game_kb build")
    return candidates[-1]


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _like(text: str) -> str:
    """构造参数化的 LIKE 模式（配合 ESCAPE '\\'）。"""
    escaped = text.replace(_ESCAPE, _ESCAPE * 2).replace("%", _ESCAPE + "%").replace("_", _ESCAPE + "_")
    return f"%{escaped}%"


def _snippet(text: str, needle: str, width: int = 90) -> str:
    flat = " ".join(text.split())
    low, q = flat.lower(), needle.lower()
    pos = low.find(q) if q else -1
    if len(flat) <= width * 2:
        return flat
    if pos < 0:
        return flat[: width * 2] + "…"
    start = max(0, pos - width)
    end = min(len(flat), pos + len(needle) + width)
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


def _print_json(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=None, separators=(", ", ": ")))


# --------------------------------------------------------------------------- #
def cmd_info(args) -> int:
    db = resolve_db(args.data_dir, args.db)
    conn = _connect(db)
    try:
        meta = {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}
        print(f"索引: {db}")
        for key in ("version", "schema_version", "zip_name", "zip_sha256", "built_at"):
            if key in meta:
                print(f"{key}: {meta[key]}")
        if "stats" in meta:
            print("统计: " + json.dumps(json.loads(meta["stats"]), ensure_ascii=False))
        conflicts = conn.execute("SELECT name, COUNT(*) AS n FROM text_conflicts GROUP BY name ORDER BY name").fetchall()
        if conflicts:
            print("文本分歧: " + ", ".join(f"{r['name']}={r['n']}" for r in conflicts))
    finally:
        conn.close()
    return 0


def cmd_tables(args) -> int:
    conn = _connect(resolve_db(args.data_dir, args.db))
    try:
        sql = "SELECT id, name, kind, row_count, columns_json FROM cfg_tables"
        params: list = []
        if args.pattern:
            sql += " WHERE name LIKE ? ESCAPE ?"
            params += [_like(args.pattern), _ESCAPE]
        sql += " ORDER BY name"
        rows = conn.execute(sql, params).fetchall()
        if not rows:
            print("未找到配置表")
            return 1
        for row in rows:
            cols = json.loads(row["columns_json"] or "[]")
            print(f"{row['id']:>2}  {row['name']:<28} {row['kind'] or '':<16} rows={row['row_count']:<5} cols={'|'.join(cols)}")
    finally:
        conn.close()
    return 0


def cmd_table(args) -> int:
    conn = _connect(resolve_db(args.data_dir, args.db))
    try:
        table = conn.execute("SELECT * FROM cfg_tables WHERE name = ? COLLATE NOCASE", (args.name,)).fetchone()
        if table is None:
            like = conn.execute("SELECT name FROM cfg_tables WHERE name LIKE ? ESCAPE ? ORDER BY name", (_like(args.name), _ESCAPE)).fetchall()
            hint = "；相近: " + ", ".join(r["name"] for r in like) if like else ""
            print(f"未找到表 {args.name}{hint}", file=sys.stderr)
            return 1
        sql = "SELECT row_key, data_json FROM cfg_rows WHERE table_id = ?"
        params: list = [table["id"]]
        if args.key is not None:
            sql += " AND row_key = ?"
            params.append(str(args.key))
        if args.contains:
            sql += " AND data_json LIKE ? ESCAPE ?"
            params += [_like(args.contains), _ESCAPE]
        sql += " ORDER BY CAST(row_key AS INTEGER), row_key LIMIT ? OFFSET ?"
        params += [args.limit, args.offset]
        rows = conn.execute(sql, params).fetchall()
        if not rows:
            print(f"{table['name']}: 没有匹配的行")
            return 1
        selected = [c.strip() for c in args.columns.split(",") if c.strip()] if args.columns else None
        print(f"# {table['name']} ({table['kind']}) rows={table['row_count']} schema={table['schema_sql']}  [显示 {len(rows)} 行]")
        for row in rows:
            data = json.loads(row["data_json"])
            if selected:
                data = {k: data[k] for k in selected if isinstance(data, dict) and k in data}
            print(f"{row['row_key']}\t{json.dumps(data, ensure_ascii=False, separators=(',', ':'))}")
    finally:
        conn.close()
    return 0


def cmd_text(args) -> int:
    conn = _connect(resolve_db(args.data_dir, args.db))
    try:
        sql = "SELECT name, id, text, clean, variant_count FROM texts WHERE id = ?"
        params: list = [args.id]
        if args.name:
            sql += " AND name = ?"
            params.append(args.name)
        sql += " ORDER BY name"
        rows = conn.execute(sql, params).fetchall()
        if not rows:
            print(f"未找到文本 ID {args.id}")
            return 1
        for row in rows:
            print(f"[{row['name']}#{row['id']}] (variant_count={row['variant_count']})")
            print(row["text"])
            if args.clean and row["clean"] != row["text"]:
                print("--- 清洗后 ---")
                print(row["clean"])
        conflicts = conn.execute(
            "SELECT name, variants_json FROM text_conflicts WHERE id = ?" + (" AND name = ?" if args.name else ""),
            params,
        ).fetchall()
        for c in conflicts:
            variants = json.loads(c["variants_json"])
            print(f"--- {c['name']}#{args.id} 有 {len(variants)} 种不同文本（按归一化换行比较） ---")
            for idx, (text, sources) in enumerate(variants.items(), 1):
                src = ", ".join(Path(s).name for s in sources)
                print(f"  变体{idx} [{src}]: {text!r}")
    finally:
        conn.close()
    return 0


def cmd_search(args) -> int:
    conn = _connect(resolve_db(args.data_dir, args.db))
    pattern = _like(args.query)
    limit = args.limit
    total = 0
    try:
        # 1) 文本表
        sql = "SELECT name, id, clean FROM texts WHERE clean LIKE ? ESCAPE ?"
        params: list = [pattern, _ESCAPE]
        if args.name:
            sql += " AND name = ?"
            params.append(args.name)
        sql += " ORDER BY name, id LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        if rows:
            total += len(rows)
            print(f"[文本] 命中 {len(rows)} 条" + ("（仅显示前若干条）" if len(rows) == limit else ""))
            for row in rows:
                print(f"  {row['name']}#{row['id']}: {_snippet(row['clean'], args.query)}")
        # 2) 配置表行
        if not args.no_tables:
            rows = conn.execute(
                "SELECT t.name, r.row_key, r.data_json FROM cfg_rows r JOIN cfg_tables t ON t.id = r.table_id "
                "WHERE r.data_json LIKE ? ESCAPE ? ORDER BY t.name, CAST(r.row_key AS INTEGER), r.row_key LIMIT ?",
                (pattern, _ESCAPE, limit),
            ).fetchall()
            if rows:
                total += len(rows)
                print(f"[配置表] 命中 {len(rows)} 行" + ("（仅显示前若干条）" if len(rows) == limit else ""))
                for row in rows:
                    print(f"  {row['name']}[{row['row_key']}]: {_snippet(row['data_json'], args.query)}")
        # 3) 脚本常量
        if not args.no_scripts:
            rows = conn.execute(
                "SELECT s.logical_name, p.path, p.line_defined, c.text FROM script_consts c "
                "JOIN script_protos p ON p.id = c.proto_id JOIN scripts s ON s.id = p.file_id "
                "WHERE c.kind = 'str' AND c.text LIKE ? ESCAPE ? ORDER BY s.logical_name, p.path LIMIT ?",
                (pattern, _ESCAPE, limit),
            ).fetchall()
            if rows:
                total += len(rows)
                print(f"[脚本常量] 命中 {len(rows)} 条" + ("（仅显示前若干条）" if len(rows) == limit else ""))
                for row in rows:
                    print(f"  {row['logical_name']} proto={row['path']} (line {row['line_defined']}): {row['text']!r}")
        if not total:
            print(f"未找到包含 {args.query!r} 的内容")
            return 1
    finally:
        conn.close()
    return 0


def _script_proto_matches(conn, pattern: str, grep: str | None, limit: int) -> list[sqlite3.Row]:
    sql = (
        "SELECT s.logical_name, p.id AS proto_id, p.path, p.line_defined, p.last_line_defined, p.num_params, "
        "p.locals_json, p.upnames_json FROM scripts s JOIN script_protos p ON p.file_id = s.id "
        "WHERE s.logical_name LIKE ? ESCAPE ?"
    )
    params: list = [_like(pattern), _ESCAPE]
    if grep:
        g = _like(grep)
        sql += (
            " AND (p.locals_json LIKE ? ESCAPE ? OR p.upnames_json LIKE ? ESCAPE ? OR EXISTS ("
            "SELECT 1 FROM script_consts c WHERE c.proto_id = p.id AND c.text LIKE ? ESCAPE ?))"
        )
        params += [g, _ESCAPE, g, _ESCAPE, g, _ESCAPE]
    sql += " ORDER BY s.logical_name, p.path LIMIT ?"
    params.append(limit)
    return conn.execute(sql, params).fetchall()


def cmd_script(args) -> int:
    conn = _connect(resolve_db(args.data_dir, args.db))
    try:
        if args.grep:
            rows = _script_proto_matches(conn, args.pattern or "", args.grep, args.limit)
            if not rows:
                print(f"未找到匹配 {args.grep!r} 的脚本原型")
                return 1
            print(f"[脚本原型] {len(rows)} 个匹配" + ("（已截断到 limit）" if len(rows) >= args.limit else ""))
            for row in rows:
                consts = [
                    r["text"]
                    for r in conn.execute(
                        "SELECT text FROM script_consts WHERE proto_id = ? AND kind = 'str' ORDER BY idx LIMIT 40",
                        (row["proto_id"],),
                    )
                    if isinstance(r["text"], str)
                ]
                locals_ = json.loads(row["locals_json"] or "[]")
                upnames = [u for u in json.loads(row["upnames_json"] or "[]") if u]
                print(
                    f"  {row['logical_name']} proto={row['path']} lines={row['line_defined']}-{row['last_line_defined']} "
                    f"params={row['num_params']} locals={locals_} up={upnames}"
                )
                print(f"      consts={consts[:30]}")
            return 0

        sql = "SELECT logical_name, source_path, n_protos, n_instructions FROM scripts WHERE logical_name LIKE ? ESCAPE ? ORDER BY logical_name LIMIT ?"
        rows = conn.execute(sql, (_like(args.pattern or ""), _ESCAPE, args.limit)).fetchall()
        if not rows:
            print("未找到脚本")
            return 1
        for row in rows:
            print(f"{row['logical_name']:<42} protos={row['n_protos']:<4} instrs={row['n_instructions']}")
        print("提示: 用 --grep <函数名/常量/局部变量名> 定位具体原型，再用 disasm 查看指令。")
    finally:
        conn.close()
    return 0


def cmd_disasm(args) -> int:
    conn = _connect(resolve_db(args.data_dir, args.db))
    try:
        script = conn.execute("SELECT * FROM scripts WHERE logical_name = ? ORDER BY id LIMIT 1", (args.name,)).fetchone()
        if script is None:
            print(f"未找到脚本 {args.name}", file=sys.stderr)
            return 1
        proto = conn.execute(
            "SELECT * FROM script_protos WHERE file_id = ? AND path = ?", (script["id"], args.proto)
        ).fetchone()
        if proto is None:
            print(f"{args.name} 没有原型 {args.proto}", file=sys.stderr)
            return 1
        print(f"# {script['logical_name']} proto={proto['path']} lines={proto['line_defined']}-{proto['last_line_defined']} "
              f"params={proto['num_params']} vararg={proto['is_vararg']} maxstack={proto['max_stack']}")
        print("locals:", json.loads(proto["locals_json"] or "[]"))
        print("upvalue_names:", json.loads(proto["upnames_json"] or "[]"))
        consts = conn.execute("SELECT idx, kind, text, num FROM script_consts WHERE proto_id = ? ORDER BY idx", (proto["id"],)).fetchall()
        print("constants:")
        for c in consts:
            shown = repr(c["text"]) if c["kind"] == "str" else c["num"]
            print(f"  K[{c['idx']}] {c['kind']} {shown}")
        code = proto["code"] or b""
        instructions = struct.unpack(f"<{len(code) // 4}I", code) if code else ()
        print(f"instructions ({len(instructions)}):")
        for pc, instruction in enumerate(instructions):
            if pc >= args.limit:
                print(f"  … 还有 {len(instructions) - pc} 条（用 --limit 调整）")
                break
            fields = luac.decode_instruction(instruction)
            name = luac.instruction_name(instruction)
            print(f"  {pc:>4}  {name:<11} A={fields['A']:<4} B={fields['B']:<4} C={fields['C']:<4} "
                  f"k={fields['k']} Bx={fields['Bx']:<6} raw=0x{instruction:08x}")
    finally:
        conn.close()
    return 0


def cmd_widgets(args) -> int:
    conn = _connect(resolve_db(args.data_dir, args.db))
    try:
        pattern = _like(args.pattern)
        rows = conn.execute(
            "SELECT logical_name, widget_name, class_path, type_path FROM ui_widgets "
            "WHERE logical_name LIKE ? ESCAPE ? OR widget_name LIKE ? ESCAPE ? OR class_path LIKE ? ESCAPE ? "
            "ORDER BY logical_name, widget_name LIMIT ?",
            (pattern, _ESCAPE, pattern, _ESCAPE, pattern, _ESCAPE, args.limit),
        ).fetchall()
        if not rows:
            print("未找到界面部件")
            return 1
        for row in rows:
            cls = (row["class_path"] or "").rsplit(".", 1)[-1]
            print(f"{row['logical_name']:<44} {row['widget_name'] or '':<28} {cls}")
    finally:
        conn.close()
    return 0


def cmd_assets(args) -> int:
    conn = _connect(resolve_db(args.data_dir, args.db))
    try:
        rows = conn.execute(
            "SELECT rel_path, width, height, size_bytes FROM files WHERE ext = 'png' AND rel_path LIKE ? ESCAPE ? ORDER BY rel_path LIMIT ?",
            (_like(args.pattern), _ESCAPE, args.limit),
        ).fetchall()
        if not rows:
            print("未找到图片资源")
            return 1
        for row in rows:
            size = f"{row['width']}x{row['height']}" if row["width"] else "?"
            print(f"{size:>10}  {row['size_bytes']:>8} B  {row['rel_path']}")
    finally:
        conn.close()
    return 0


def cmd_export(args) -> int:
    from .export_knowledge import export_cardgame_knowledge

    db = resolve_db(args.data_dir, args.db)
    facts_dest = None
    if not args.no_facts:
        facts_dest = args.facts_dest or (
            Path(__file__).resolve().parents[2] / "src" / "cardgame" / "official_facts.json"
        )
    result = export_cardgame_knowledge(db, args.dest, facts_dest)
    print(json.dumps(result, ensure_ascii=False))
    return 0


# --------------------------------------------------------------------------- #
def resolve_knowledge_index(
    data_dir: str | Path | None = None,
    db: str | Path | None = None,
    index: str | Path | None = None,
) -> Path:
    """定位对话知识库索引：显式 --index，或 <索引所在版本目录>/knowledge/index.sqlite。"""
    if index is not None:
        path = Path(index)
        if not path.is_file():
            raise FileNotFoundError(f"对话知识库索引不存在: {path}（请先运行 python -m tools.game_kb knowledge build）")
        return path
    candidate = resolve_db(data_dir, db).parent / "knowledge" / "index.sqlite"
    if not candidate.is_file():
        raise FileNotFoundError(
            f"对话知识库索引不存在: {candidate}（请先运行 python -m tools.game_kb knowledge build）"
        )
    return candidate


def cmd_knowledge_build(args) -> int:
    from .conversation_kb import build_conversation_kb

    db = resolve_db(args.data_dir, args.db)
    result = build_conversation_kb(db, args.out, raw_dir=args.raw_dir)
    print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_knowledge_search(args) -> int:
    from .conversation_kb import search_knowledge

    index = resolve_knowledge_index(args.data_dir, args.db, args.index)
    results = search_knowledge(
        index,
        args.query,
        limit=args.limit,
        category=args.category,
        topic=args.topic,
        all_terms=args.all,
        substring=args.substring,
    )
    if not results:
        print(f"未找到与 {args.query!r} 相关的分块")
        return 1
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=1))
        return 0
    print(f"命中 {len(results)} 个分块（最多 {args.limit} 条；加 --json 查看完整内容）")
    for item in results:
        print()
        print(f"[{item['category']}/{item['subcategory']}] {item['title']}")
        print(f"  id={item['id']}  score={item['score']}  来源={item['source']}")
        print(f"  {item['snippet']}")
    return 0


def cmd_knowledge_get(args) -> int:
    from .conversation_kb import get_chunk

    index = resolve_knowledge_index(args.data_dir, args.db, args.index)
    chunk = get_chunk(index, args.id)
    if chunk is None:
        print(f"未找到分块 {args.id}")
        return 1
    if args.json:
        print(json.dumps(chunk, ensure_ascii=False, indent=1))
        return 0
    print(chunk["content"])
    print()
    print(f"分块 {chunk['id']} · 类别 {chunk['category']}/{chunk['subcategory']} · 来源 {chunk['source']} · 标题 {chunk['title']}")
    return 0


def cmd_knowledge_outline(args) -> int:
    from .conversation_kb import outline_knowledge

    index = resolve_knowledge_index(args.data_dir, args.db, args.index)
    outline = outline_knowledge(index)
    if args.json:
        print(json.dumps(outline, ensure_ascii=False, indent=1))
        return 0
    manifest = outline.get("manifest") or {}
    source = manifest.get("source") or {}
    print(f"对话知识库共 {outline['total']} 个分块；来源版本 {source.get('version', '未知')}")
    for category, subs in outline["categories"].items():
        print(f"[{category}] {sum(subs.values())}")
        for sub, count in sorted(subs.items(), key=lambda kv: (-kv[1], kv[0])):
            print(f"    {sub}: {count}")
    return 0


def cmd_knowledge_stats(args) -> int:
    from .conversation_kb import stats_knowledge

    index = resolve_knowledge_index(args.data_dir, args.db, args.index)
    stats = stats_knowledge(index)
    print(json.dumps(stats, ensure_ascii=False, indent=1))
    return 0


# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=None, help="数据根目录（默认环境变量 OK_SPA_GAMEDATA 或 D:\\ok-spa-gamedata）")
    common.add_argument("--db", default=None, help="显式指定 kb.sqlite（默认取 data-dir 下最新版本）")

    parser = argparse.ArgumentParser(prog="python -m tools.game_kb", description="红藤秘弈本地数据知识库（只读查询）")
    parser.add_argument("--data-dir", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--db", default=None, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("build", help="解包资源包并重建索引")
    p.add_argument("--zip", default=None)
    p.add_argument("--out", default=None)
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=lambda a: build(a.zip, a.out, force=a.force) and 0)

    p = sub.add_parser("info", parents=[common], help="索引元信息与统计")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("tables", parents=[common], help="列出配置表")
    p.add_argument("pattern", nargs="?")
    p.set_defaults(func=cmd_tables)

    p = sub.add_parser("table", parents=[common], help="查看配置表行")
    p.add_argument("name")
    p.add_argument("--key")
    p.add_argument("--contains", help="只在序列化后的行 JSON 里找子串")
    p.add_argument("--columns", help="只显示这些逗号分隔的字段")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--offset", type=int, default=0)
    p.set_defaults(func=cmd_table)

    p = sub.add_parser("text", parents=[common], help="按文本 ID 查询中文文本及分歧")
    p.add_argument("id", type=int)
    p.add_argument("--name", help="文本表名，如 c_zh / c_task_zh / c_startup_zh / c_scenario_zh")
    p.add_argument("--clean", action="store_true", help="同时显示去标签后的文本")
    p.set_defaults(func=cmd_text)

    p = sub.add_parser("search", parents=[common], help="跨 文本/配置表/脚本常量 搜索子串")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=15)
    p.add_argument("--name", help="只搜指定文本表")
    p.add_argument("--no-tables", action="store_true")
    p.add_argument("--no-scripts", action="store_true")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("script", parents=[common], help="按名字列出脚本/原型，或按 --grep 查找")
    p.add_argument("pattern", nargs="?", default="")
    p.add_argument("--grep", help="在局部变量、upvalue 名、字符串常量里找子串")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_script)

    p = sub.add_parser("disasm", parents=[common], help="反汇编某个原型的指令")
    p.add_argument("name", help="脚本逻辑名，如 lc_B_T_HermitTarot")
    p.add_argument("--proto", default="0", help="原型路径，如 0 或 0.3")
    p.add_argument("--limit", type=int, default=400)
    p.set_defaults(func=cmd_disasm)

    p = sub.add_parser("widgets", parents=[common], help="查询 UMG 界面部件")
    p.add_argument("pattern")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_widgets)

    p = sub.add_parser("assets", parents=[common], help="查询图片资源尺寸")
    p.add_argument("pattern")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_assets)

    p = sub.add_parser("export-cardgame", parents=[common], help="从索引导出交叉对照用的红藤秘弈知识 JSON")
    p.add_argument("--dest", default=None, help="输出路径（默认 <索引所在版本目录>/cardgame_knowledge.json）")
    p.add_argument("--facts-dest", default=None, help="可入库的事实 JSON 路径（默认 src/cardgame/official_facts.json）")
    p.add_argument("--no-facts", action="store_true", help="只写完整知识，不更新仓库里的事实 JSON")
    p.set_defaults(func=cmd_export)

    knowledge = sub.add_parser("knowledge", help="对话知识库：构建、检索、查看分块")
    knowledge_sub = knowledge.add_subparsers(dest="knowledge_command", required=True)
    kindex = argparse.ArgumentParser(add_help=False)
    kindex.add_argument("--index", default=None, help="显式指定 index.sqlite（默认取版本目录下 knowledge/index.sqlite）")

    p = knowledge_sub.add_parser("build", parents=[common], help="从 kb.sqlite 与原始解包目录生成知识库")
    p.add_argument("--out", default=None, help="输出目录（默认 <索引所在版本目录>/knowledge）")
    p.add_argument("--raw-dir", default=None, help="原始解包目录（默认 <索引所在版本目录>/raw）")
    p.set_defaults(func=cmd_knowledge_build)

    p = knowledge_sub.add_parser("search", parents=[common, kindex], help="检索对话知识分块（FTS5，中文按二元组）")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--category", default=None, help="只看某个类别，如 cardgame / text / script / ui / protocol / assets")
    p.add_argument("--topic", default=None, help="只看某个子类别，如 小丑 / 牌型 / c_zh / 配置表:p_balatropveleveltable")
    p.add_argument("--all", action="store_true", help="所有词都必须命中（默认任一命中即可）")
    p.add_argument("--substring", action="store_true", help="跳过 FTS，直接按子串匹配")
    p.add_argument("--json", action="store_true", help="输出完整 JSON（含 content）")
    p.set_defaults(func=cmd_knowledge_search)

    p = knowledge_sub.add_parser("get", parents=[common, kindex], help="按分块 ID 取完整内容")
    p.add_argument("id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_knowledge_get)

    p = knowledge_sub.add_parser("outline", parents=[common, kindex], help="分类与子类别的分块统计")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_knowledge_outline)

    p = knowledge_sub.add_parser("stats", parents=[common, kindex], help="索引统计与 manifest")
    p.set_defaults(func=cmd_knowledge_stats)
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (FileNotFoundError, sqlite3.Error, ValueError, OSError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
