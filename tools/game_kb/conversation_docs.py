"""把对话知识库索引渲染为 Markdown 文档（供人直接阅读，也便于外部工具引用）。"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import OrderedDict
from pathlib import Path
from typing import Any

_CATEGORY_DESC = OrderedDict([
    ("overview", "资源包总览与检索说明"),
    ("cardgame", "红藤秘弈卡牌知识：规则、牌型、小丑、塔罗、拉格、印记、角色、牌组、常量、镀闪、文本问题、配置表"),
    ("text", "四张中文文本表（游戏 UI / 任务 / 剧情 / 启动）逐行成块"),
    ("text-conflict", "同一文本 ID 在不同源文件中的异文，每个变体一块"),
    ("script", "Luau 脚本模块概览与每个原型的摘要；完整反汇编在 disasm/"),
    ("ui", "UMG 界面蓝图：控件树、绑定属性、嵌套子界面"),
    ("protocol", "cs_balatro.proto 原文拆分：总览与逐条消息/枚举"),
    ("assets", "PNG 等图片资源清单（逻辑名、尺寸、体积、相对路径）"),
])


def _safe(name: str) -> str:
    cleaned = re.sub(r"[^\w.\-]+", "_", name, flags=re.UNICODE).strip("._")
    return cleaned or "x"


def _connect(out_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{(out_dir / 'index.sqlite').resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.rstrip() + "\n", encoding="utf-8", newline="\n")


def _section(chunk: sqlite3.Row) -> str:
    return (
        f"## {chunk['title']}\n\n{chunk['content']}\n\n"
        f"分块 `{chunk['id']}` · 来源 `{chunk['source']}`\n\n---\n\n"
    )


def _docs_cardgame(conn: sqlite3.Connection, docs: Path) -> None:
    rows = conn.execute("SELECT * FROM chunks WHERE category = 'cardgame' ORDER BY rowid").fetchall()
    if not rows:
        return
    groups: OrderedDict[str, list[sqlite3.Row]] = OrderedDict()
    for row in rows:
        groups.setdefault(row["subcategory"], []).append(row)
    out = docs / "cardgame"
    out.mkdir(parents=True, exist_ok=True)
    index_lines = [
        "# 卡牌数据文档索引", "",
        f"共 {len(rows)} 个分块，按主题拆分为 {len(groups)} 篇文档。每节对应一个知识分块，"
        "标题是中文名，正文是官方数值与说明；带 `{0}` 的模板与已填充说明并列给出，占位符对不上的行列在「文本问题」。", "",
        "| 主题 | 分块数 | 文档 |", "|---|---:|---|",
    ]
    for sub, items in groups.items():
        if sub == "配置表":
            filename = "tables.md"
        elif sub.startswith("配置表:"):
            filename = "rows_" + _safe(sub.split(":", 1)[1]) + ".md"
        else:
            filename = _safe(sub) + ".md"
        index_lines.append(f"| {sub} | {len(items)} | [{filename}]({filename}) |")
        body = [
            f"# 卡牌数据 · {sub}", "",
            "> 由 `tools.game_kb knowledge build` 从 kb.sqlite 自动生成；每节对应一个知识分块，可直接用于对照与检索。", "",
        ]
        body += [_section(chunk) for chunk in items]
        _write(out / filename, "\n".join(body))
    _write(out / "_index.md", "\n".join(index_lines))


def _docs_texts(conn: sqlite3.Connection, docs: Path) -> None:
    out = docs / "texts"
    out.mkdir(parents=True, exist_ok=True)
    stats: OrderedDict[str, dict[str, int]] = OrderedDict()
    for row in conn.execute("SELECT subcategory, content, meta_json FROM chunks WHERE category = 'text'"):
        meta = json.loads(row["meta_json"] or "{}")
        item = stats.setdefault(row["subcategory"], {"rows": 0, "chars": 0, "conflicted": 0})
        item["rows"] += 1
        item["chars"] += len(row["content"])
        if meta.get("conflicts"):
            item["conflicted"] += 1
    conflict_rows = conn.execute(
        "SELECT * FROM chunks WHERE category = 'text-conflict' ORDER BY rowid"
    ).fetchall()
    by_table: dict[str, int] = {}
    for row in conflict_rows:
        table = json.loads(row["meta_json"] or "{}").get("table") or row["subcategory"]
        by_table[table] = by_table.get(table, 0) + 1

    lines = [
        "# 中文文本表", "",
        "> 文本逐条成块（分块 ID 形如 `text/<文本表>/<ID>`）；本文档只列统计，完整文本在 `chunks.jsonl` / `index.sqlite`，"
        "用 `knowledge search` 或 `knowledge get text/<表>/<ID>` 读取。", "",
        "| 文本表 | 行数 | 字符数 | 有异文的行 | 异文变体分块 |", "|---|---:|---:|---:|---:|",
    ]
    for table, item in stats.items():
        lines.append(f"| {table} | {item['rows']} | {item['chars']} | {item['conflicted']} | {by_table.get(table, 0)} |")
    lines += [
        "",
        f"有异文的文本共 {len({(json.loads(r['meta_json'] or '{}').get('table'), json.loads(r['meta_json'] or '{}').get('id')) for r in conflict_rows})} 个 ID、"
        f"{len(conflict_rows)} 个变体分块，逐条列在 [_conflicts.md](_conflicts.md)。",
    ]
    _write(out / "_index.md", "\n".join(lines))

    groups: OrderedDict[tuple[str, int], list[sqlite3.Row]] = OrderedDict()
    for row in conflict_rows:
        meta = json.loads(row["meta_json"] or "{}")
        groups.setdefault((str(meta.get("table") or row["subcategory"]), int(meta.get("id") or 0)), []).append(row)
    body = [
        "# 中文文本异文", "",
        f"共 {len(groups)} 个有异文的文本 ID、{len(conflict_rows)} 个变体分块。原始包存在多份拆分文本时，"
        "同一 ID 的文本可能不一致；这里逐条列出并附来源文件，不做取舍。", "",
    ]
    for (table, row_id), items in groups.items():
        body.append(f"## {table}#{row_id}")
        body.append("")
        for item in items:
            meta = json.loads(item["meta_json"] or "{}")
            text = item["content"].split("\n\n来源文件:", 1)[0]
            body.append(f"### 变体 {meta.get('variant_index', '?')}")
            body.append("")
            body.append(text)
            body.append("")
            body.append("来源文件:")
            sources = meta.get("sources") or []
            body += [f"- {source}" for source in sources] or ["- （未知）"]
            body.append("")
            body.append(f"分块 `{item['id']}`")
            body.append("")
    _write(out / "_conflicts.md", "\n".join(body))


def _docs_scripts(conn: sqlite3.Connection, docs: Path) -> None:
    rows = conn.execute("SELECT * FROM chunks WHERE category = 'script' ORDER BY rowid").fetchall()
    if not rows:
        return
    out = docs / "scripts"
    out.mkdir(parents=True, exist_ok=True)
    modules: OrderedDict[str, sqlite3.Row] = OrderedDict()
    protos: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        meta = json.loads(row["meta_json"] or "{}")
        name = meta.get("script") or ""
        if row["subcategory"] == "module":
            modules[name] = row
        else:
            protos.setdefault(name, []).append(row)

    index_lines = [
        "# 脚本模块索引", "",
        f"共 {len(rows)} 个分块：{len(modules)} 个模块概览、{len(protos)} 组原型摘要；另有 {len(modules)} 份完整反汇编在 `disasm/<脚本名>.txt`。", "",
        "> 239 份脚本文件中有 15 组同逻辑名重名文件：每个模块取指令总数最多的一份作为规范内容，其余列在概览的「变体」里。", "",
        "| 脚本 | 原型数 | 指令数 | 变体数 | 模块分块 |", "|---|---:|---:|---:|---|",
    ]
    for name, module in modules.items():
        meta = json.loads(module["meta_json"] or "{}")
        variants = meta.get("variants") or []
        index_lines.append(
            f"| `{name}` | {meta.get('protos')} | {meta.get('instructions')} | {1 + len(variants)} | `{module['id']}` |"
        )
        body = [
            f"# 脚本 {name}", "",
            "> 模块概览、每个原型的摘要（行号、参数、常量、局部变量、upvalue）在此；完整字节码反汇编见 "
            f"`disasm/{name}.txt`。", "",
            "## 模块概览", "", module["content"], "",
            f"分块 `{module['id']}` · 来源 `{module['source']}`", "",
        ]
        for proto in protos.get(name, []):
            meta = json.loads(proto["meta_json"] or "{}")
            body += [f"## 原型 {meta.get('path')}", "", proto["content"], "",
                     f"分块 `{proto['id']}` · 来源 `{proto['source']}`", ""]
        _write(out / f"{_safe(name)}.md", "\n".join(body))
    _write(out / "_index.md", "\n".join(index_lines))


def _docs_ui(conn: sqlite3.Connection, docs: Path) -> None:
    rows = conn.execute("SELECT * FROM chunks WHERE category = 'ui' ORDER BY rowid").fetchall()
    if not rows:
        return
    out = docs / "ui"
    out.mkdir(parents=True, exist_ok=True)
    index_lines = [
        "# 界面蓝图索引", "",
        f"共 {len(rows)} 个 UMG 界面蓝图（83 份 JSON 中按逻辑名取体积最大的一份）。控件树与绑定属性来自 `SP.UserWidgetParser`，"
        "不含本地化文本（文本在 c_zh 等文本表里，通过文本 ID 关联）。", "",
        "| 界面 | 控件数 | 嵌套子界面 | 变体数 | 分块 |", "|---|---:|---:|---:|---|",
    ]
    for row in rows:
        meta = json.loads(row["meta_json"] or "{}")
        name = meta.get("name") or row["id"].split("/", 1)[-1]
        index_lines.append(
            f"| [{name}]({_safe(name)}.md) | {meta.get('widgets', 0)} | {meta.get('children', 0)} | "
            f"{meta.get('variant_count', 1)} | `{row['id']}` |"
        )
        body = [f"# {row['title']}", "", row["content"], "",
                f"分块 `{row['id']}` · 来源 `{row['source']}`"]
        _write(out / f"{_safe(name)}.md", "\n".join(body))
    _write(out / "_index.md", "\n".join(index_lines))


def _docs_protocol(conn: sqlite3.Connection, docs: Path) -> None:
    rows = conn.execute("SELECT * FROM chunks WHERE category = 'protocol' ORDER BY rowid").fetchall()
    if not rows:
        return
    out = docs / "protocol"
    out.mkdir(parents=True, exist_ok=True)
    groups: OrderedDict[str, list[sqlite3.Row]] = OrderedDict()
    for row in rows:
        meta = json.loads(row["meta_json"] or "{}")
        groups.setdefault(str(meta.get("stem") or ""), []).append(row)
    index_lines = [
        "# 协议文档索引", "",
        "| 协议文件 | 定义数 | 分块 |", "|---|---:|---|",
    ]
    for stem, items in groups.items():
        header = next((r for r in items if r["subcategory"] == "header"), items[0])
        defs = [r for r in items if r["subcategory"] != "header"]
        index_lines.append(f"| [{stem}]({_safe(stem)}.md) | {len(defs)} | `{header['id']}` |")
        body = [
            f"# 协议 {stem}", "",
            "> 由 `cs_balatro.proto` 原文拆分，行注释一并保留；每个 message/enum 一个分块。", "",
            "## 总览", "", header["content"], "",
            f"分块 `{header['id']}` · 来源 `{header['source']}`", "",
        ]
        for row in defs:
            meta = json.loads(row["meta_json"] or "{}")
            body += [f"## {meta.get('kind')} {meta.get('name')}", "", "```proto", row["content"], "```", "",
                     f"分块 `{row['id']}` · 来源 `{row['source']}`", ""]
        _write(out / f"{_safe(stem)}.md", "\n".join(body))
    _write(out / "_index.md", "\n".join(index_lines))


def _docs_assets(conn: sqlite3.Connection, docs: Path) -> None:
    rows = conn.execute("SELECT content FROM chunks WHERE category = 'assets' ORDER BY rowid").fetchall()
    if not rows:
        return
    out = docs / "assets"
    out.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for row in rows:
        lines += [line for line in row["content"].splitlines() if line.strip()]
    body = [
        "# 图片资源清单（PNG）", "",
        f"> 只列逻辑名、尺寸、体积与包内相对路径，不内嵌图片；共 {len(lines)} 项。图片属于游戏素材，留在 raw/ 内。", "",
        "| 逻辑名 | 尺寸 | 大小(字节) | 相对路径 |", "|---|---|---:|---|",
    ]
    for line in lines:
        parts = line.split(" | ", 3)
        if len(parts) != 4:
            continue
        cells = [p.replace("|", "\\|") for p in parts]
        body.append("| " + " | ".join(cells) + " |")
    _write(out / "png_catalog.md", "\n".join(body))


def write_chunk_docs(out_dir: str | Path) -> int:
    """在 out_dir/docs/ 下生成分类文档，返回写出的 Markdown 篇数。"""
    out_dir = Path(out_dir)
    docs = out_dir / "docs"
    if docs.exists():
        import shutil

        shutil.rmtree(docs)
    docs.mkdir(parents=True)
    conn = _connect(out_dir)
    try:
        _docs_cardgame(conn, docs)
        _docs_texts(conn, docs)
        _docs_scripts(conn, docs)
        _docs_ui(conn, docs)
        _docs_protocol(conn, docs)
        _docs_assets(conn, docs)
    finally:
        conn.close()
    return len(list(docs.rglob("*.md")))


def _overview_markdown(manifest: dict[str, Any]) -> str:
    stats = manifest["stats"]
    coverage = manifest["coverage"]
    source = manifest["source"]
    lines = [
        "# 红藤秘弈全量对话知识库", "",
        "> 由本地官方解包资源自动整理，供对话检索与人工查阅。游戏文案、界面文本与素材属于游戏本体，"
        "本目录必须留在仓库外（版本目录下的 `knowledge/`），不要提交到 ok-spa 仓库。", "",
        "- 生成时间: " + str(manifest.get("generated_at", "")),
        "- 来源版本: " + str(source.get("version", "")),
        "- 原始包: " + str(source.get("zip_name", "")) + "（SHA-256 `" + str(source.get("zip_sha256", "")) + "`）",
        f"- 分块总数: {stats.get('chunks')}",
        f"- 文档: {stats.get('docs')} 篇 Markdown（docs/，总览为本文件）",
        f"- 完整反汇编: {stats.get('disasm_files')} 份（disasm/）",
        f"- 索引: index.sqlite {stats.get('index_bytes')} 字节；chunks.jsonl {stats.get('chunks_jsonl_bytes')} 字节",
        "", "## 类别", "", "| 类别 | 分块数 | 内容 |", "|---|---:|---|",
    ]
    for category, count in (stats.get("categories") or {}).items():
        lines.append(f"| `{category}` | {count} | {_CATEGORY_DESC.get(category, '')} |")
    lines += ["", "## 覆盖核对", "", "| 项目 | 数量 |", "|---|---:|"]
    for key, value in coverage.items():
        lines.append(f"| `{key}` | {value} |")
    lines += [
        "", "## 目录", "",
        "```text",
        "knowledge/",
        "  README.md            本说明",
        "  manifest.json        机器可读的来源、统计与覆盖核对",
        "  chunks.jsonl         每行一个知识分块 {id, category, subcategory, title, source, content, meta}",
        "  index.sqlite         chunks 原文表 + FTS5 索引（只读查询）",
        "  docs/                分类 Markdown 文档（00-概览.md 与本文件内容一致）",
        "  disasm/              每个脚本模块的完整 Luau 反汇编文本",
        "```", "",
        "## 检索方式", "",
        "在仓库根目录运行（全部只读；`--json` 返回完整 content 供程序消费）：", "",
        "```powershell",
        "python -m tools.game_kb knowledge search 守财奴 --limit 5",
        "python -m tools.game_kb knowledge search 可用次数 --category script --limit 5",
        "python -m tools.game_kb knowledge search 重啸 --category text --json",
        "python -m tools.game_kb knowledge search \"提升成对等级\" --substring",
        "python -m tools.game_kb knowledge get text/c_zh/1211403002",
        "python -m tools.game_kb knowledge get cardgame/jokers/1 --json",
        "python -m tools.game_kb knowledge outline",
        "python -m tools.game_kb knowledge stats",
        "```", "",
        "检索规则：中文按相邻二元组、英文按单词与驼峰切分后查 FTS5（默认 OR，`--all` 为 AND）；"
        "只有单字或 FTS 无命中时回退为子串匹配（`--substring` 可强制子串）。"
        "`--category` 过滤类别，`--topic` 过滤子类别（如 `c_zh`、`小丑`、`配置表:p_balatropvefieldtable`）。", "",
        "## 说明与边界", "",
        "- 脚本没有实现完整 Lua 反编译：以模块概览、每原型摘要（行号、参数、局部变量、upvalue、全部常量）和完整反汇编字节码为证据；"
        "源码级语义需结合反汇编与常量推断，不做臆测。",
        "- 界面蓝图只含控件树、绑定属性、嵌套子界面与扩展解析器类型，不含本地化文案；文案通过文本 ID 在文本表中查。",
        "- 牌组列表的 `suit` / `point`、原型里的枚举数值均保留官方原始值，不猜测其映射。",
        "- 同一 ID 的中文文本在不同拆分源里不一致时，正文只给清洗后的主文本，异文单独成块（`text-conflict`）。",
        "- 原始解包文件与图片、脚本二进制都不复制进 knowledge/，只在 chunk 的 source / rel_path 中记录位置。", "",
    ]
    return "\n".join(lines)


def write_overview_docs(out_dir: str | Path, manifest: dict[str, Any]) -> None:
    """写 out_dir/README.md 与 out_dir/docs/00-概览.md。"""
    out_dir = Path(out_dir)
    text = _overview_markdown(manifest) + "\n"
    _write(out_dir / "README.md", text)
    _write(out_dir / "docs" / "00-概览.md", text)
