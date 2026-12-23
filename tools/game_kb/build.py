"""解包《白银之城》版本资源包并生成红藤秘弈本地 SQLite 索引。

用法（在仓库根目录）::

    .\\.venv\\Scripts\\python.exe -m tools.game_kb build
    .\\.venv\\Scripts\\python.exe -m tools.game_kb build --zip D:\\path\\版本_xxx.zip --out D:\\ok-spa-gamedata

产物（默认在 ``D:\\ok-spa-gamedata\\<版本目录>\\``）::

    manifest.json          包指纹、解包文件数
    raw\\01_红藤秘弈\\...    配置表、脚本、界面与配置、图片、协议
    raw\\92_中文文本\\...     多语言文本表（仅保留中文相关表）
    kb.sqlite              只读知识索引（表定义/行、文本、Lua 常量与原型、UI 部件）
    kb.sqlite.tmp          构建中间文件，成功后原子替换

所有产物都在仓库外。重复执行时若 manifest 记录的 zip 指纹（大小 + SHA-256）
未变化则跳过解包，只重建索引。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

from . import SCHEMA_VERSION, luac
from .textutil import clean_rich_text, normalize_newlines

DEFAULT_DATA_DIR = Path(os.environ.get("OK_SPA_GAMEDATA") or r"D:\ok-spa-gamedata")
GROUPS = ("01_红藤秘弈", "92_中文文本")
CONFIG_SUBDIR = "配置表"
UI_SUBDIR = "界面与配置"
SCRIPT_SUBDIR = "脚本"
_FINGERPRINT_CHUNK = 4 * 1024 * 1024
_FILE_NAME_RE = re.compile(r"^(?P<logical>.+?)__(?P<hash>[0-9a-f]+)_(?P<variant>\d+)\.(?P<ext>[A-Za-z0-9]+)$")


# --------------------------------------------------------------------------- #
# 资源包定位与解包
# --------------------------------------------------------------------------- #
def resolve_archive_path(archive: str | os.PathLike | None = None) -> Path:
    """接受 zip 文件路径、文件夹或 None；文件夹取最近修改的 ``*.zip``。"""
    if archive is None:
        archive = DEFAULT_DATA_DIR
    path = Path(archive)
    if path.is_file():
        return path
    if not path.is_dir():
        raise FileNotFoundError(f"找不到资源包或目录: {path}")
    zips = sorted(path.glob("*.zip"), key=lambda p: p.stat().st_mtime)
    if not zips:
        raise FileNotFoundError(f"{path} 下没有 .zip 资源包")
    return zips[-1]


def _archive_layout(zf: zipfile.ZipFile) -> tuple[str, str]:
    """返回 (zip 内根前缀, 版本目录名)。"""
    for name in zf.namelist():
        marker = f"/{GROUPS[0]}/"
        if marker in name:
            root = name[: name.index(marker) + 1]  # 含结尾 /
            version = root.rstrip("/").rsplit("/", 1)[-1]
            if not version:
                raise ValueError(f"无法从 {name!r} 推断版本目录名")
            return root, version
    raise ValueError(f"资源包里没有 {GROUPS[0]}/ 目录，可能不是红藤秘弈数据包")


def _fingerprint(zip_path: Path) -> dict[str, object]:
    stat = zip_path.stat()
    digest = hashlib.sha256()
    with open(zip_path, "rb") as fh:
        while True:
            chunk = fh.read(_FINGERPRINT_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return {
        "name": zip_path.name,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "sha256": digest.hexdigest(),
    }


def ensure_extracted(
    zip_path: Path,
    data_dir: str | os.PathLike | None = None,
    *,
    force: bool = False,
    groups: tuple[str, ...] = GROUPS,
) -> tuple[Path, dict]:
    """必要时解包到 ``data_dir/<版本>/raw``，返回 (版本目录, manifest)。"""
    zip_path = Path(zip_path)
    base = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    with zipfile.ZipFile(zip_path) as zf:
        root, version = _archive_layout(zf)
        out_dir = base / version
        manifest_path = out_dir / "manifest.json"
        fp = _fingerprint(zip_path)
        if manifest_path.is_file() and not force:
            try:
                old = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                old = None
            if (
                isinstance(old, dict)
                and old.get("zip", {}).get("sha256") == fp["sha256"]
                and old.get("zip", {}).get("size") == fp["size"]
                and sorted(old.get("group_counts", {})) == sorted(groups)
                and (out_dir / "raw").is_dir()
            ):
                return out_dir, old

        raw_dir = out_dir / "raw"
        # 只清理本工具管理的 raw 目录；out_dir 由 base 与版本名拼出并做越界校验。
        base_resolved = base.resolve()
        if base_resolved not in out_dir.resolve().parents and out_dir.resolve() != base_resolved:
            raise ValueError(f"输出目录越界: {out_dir}")
        if raw_dir.exists():
            shutil.rmtree(raw_dir)
        raw_dir.mkdir(parents=True, exist_ok=True)

        counts: Counter[str] = Counter()
        total_bytes = 0
        for info in zf.infolist():
            name = info.filename
            if not name.startswith(root) or name.endswith("/"):
                continue
            rel = name[len(root):]
            parts = PurePosixPath(rel).parts
            if not parts or parts[0] not in groups:
                continue
            if any(part in ("..", "") for part in parts) or ":" in parts[0]:
                raise ValueError(f"可疑的压缩包条目: {name!r}")
            target = raw_dir.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            counts[parts[0]] += 1
            total_bytes += info.file_size

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "version": version,
        "extracted_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "zip": fp,
        "root_in_zip": root,
        "groups": list(groups),
        "group_counts": dict(sorted(counts.items())),
        "total_files": sum(counts.values()),
        "total_bytes": total_bytes,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_dir, manifest


# --------------------------------------------------------------------------- #
# SQLite 索引
# --------------------------------------------------------------------------- #
_SCHEMA_SQL = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE files(
    id INTEGER PRIMARY KEY,
    group_name TEXT NOT NULL,
    rel_path TEXT NOT NULL UNIQUE,
    logical_name TEXT NOT NULL,
    ext TEXT NOT NULL,
    content_hash TEXT,
    variant INTEGER,
    size_bytes INTEGER NOT NULL,
    width INTEGER,
    height INTEGER
);
CREATE INDEX idx_files_logical ON files(logical_name);
CREATE INDEX idx_files_ext ON files(ext);

CREATE TABLE cfg_tables(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT,
    schema_sql TEXT,
    file_id INTEGER NOT NULL,
    row_count INTEGER NOT NULL,
    columns_json TEXT
);
CREATE TABLE cfg_rows(
    table_id INTEGER NOT NULL,
    row_key TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY(table_id, row_key)
);

CREATE TABLE texts(
    name TEXT NOT NULL,
    id INTEGER NOT NULL,
    text TEXT NOT NULL,
    clean TEXT NOT NULL,
    variant_count INTEGER NOT NULL,
    PRIMARY KEY(name, id)
);
CREATE TABLE text_conflicts(
    name TEXT NOT NULL,
    id INTEGER NOT NULL,
    variants_json TEXT NOT NULL,
    PRIMARY KEY(name, id)
);

CREATE TABLE scripts(
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL UNIQUE,
    logical_name TEXT NOT NULL,
    source_path TEXT,
    n_protos INTEGER NOT NULL,
    n_instructions INTEGER NOT NULL
);
CREATE TABLE script_protos(
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    parent_path TEXT,
    line_defined INTEGER,
    last_line_defined INTEGER,
    num_params INTEGER,
    is_vararg INTEGER,
    max_stack INTEGER,
    n_instructions INTEGER,
    code BLOB,
    locals_json TEXT,
    upnames_json TEXT
);
CREATE INDEX idx_protos_file ON script_protos(file_id);
CREATE TABLE script_consts(
    proto_id INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    kind TEXT NOT NULL,
    text TEXT,
    num TEXT,
    PRIMARY KEY(proto_id, idx)
);
CREATE INDEX idx_consts_text ON script_consts(text);

CREATE TABLE ui_widgets(
    file_id INTEGER NOT NULL,
    logical_name TEXT NOT NULL,
    parent_name TEXT,
    widget_name TEXT,
    class_path TEXT,
    type_path TEXT
);
CREATE INDEX idx_ui_logical ON ui_widgets(logical_name);
CREATE INDEX idx_ui_widget ON ui_widgets(widget_name);
"""


def _png_size(data: bytes) -> tuple[int | None, int | None]:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        return width, height
    return None, None


def _classify(rel: str) -> dict:
    """由 raw 下的相对路径（GROUP/子目录/.../文件名）解析文件元信息。"""
    parts = rel.split("/")
    group_name = parts[0]
    filename = parts[-1]
    stem = filename.rsplit(".", 1)[0]
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    match = _FILE_NAME_RE.match(filename)
    if match:
        logical, content_hash, variant = match.group("logical"), match.group("hash"), int(match.group("variant"))
    else:
        logical, content_hash, variant = stem, None, None
    return {
        "group_name": group_name,
        "logical_name": logical,
        "ext": ext,
        "content_hash": content_hash,
        "variant": variant,
        "subdir": parts[1] if len(parts) > 2 else "",
    }


def _scan_files(raw_dir: Path) -> list[dict]:
    entries: list[dict] = []
    for path in sorted(raw_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(raw_dir).as_posix()
        meta = _classify(rel)
        meta["rel_path"] = rel
        meta["abs_path"] = path
        meta["size_bytes"] = path.stat().st_size
        entries.append(meta)
    return entries


def _build_texts(conn: sqlite3.Connection, entries: list[dict]) -> dict[str, int]:
    """合并 92_中文文本 的多份同内容变体：多数文本为规范文本，分歧另表记录。"""
    # name -> id -> [(rel_path, text)]
    collected: dict[str, dict[int, list[tuple[str, str]]]] = defaultdict(lambda: defaultdict(list))
    for entry in entries:
        if entry["group_name"] != "92_中文文本" or entry["ext"] != "json":
            continue
        try:
            obj = json.loads(entry["abs_path"].read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(obj, dict):
            continue
        name = obj.get("Name")
        rows = obj.get("Rows")
        if not isinstance(name, str) or not isinstance(rows, dict):
            continue
        bucket = collected[name]
        for key, row in rows.items():
            if not isinstance(row, dict):
                continue
            text = row.get("TransInfo")
            if not isinstance(text, str):
                continue
            try:
                text_id = int(row.get("ID", key))
            except (TypeError, ValueError):
                continue
            bucket[text_id].append((entry["rel_path"], text))

    text_rows: list[tuple] = []
    conflict_rows: list[tuple] = []
    for name, ids in collected.items():
        for text_id, samples in ids.items():
            # 同一文本表内多个物理副本可能给出相同文本；按归一化换行后的文本计数。
            by_norm: dict[str, list[str]] = defaultdict(list)
            for rel, text in samples:
                by_norm[normalize_newlines(text)].append(rel)
            canonical = sorted(by_norm, key=lambda s: (-len(by_norm[s]), s))[0]
            text_rows.append((name, text_id, canonical, clean_rich_text(canonical), len(samples)))
            if len(by_norm) > 1:
                variants = {norm: sorted(set(rels)) for norm, rels in sorted(by_norm.items())}
                conflict_rows.append((name, text_id, json.dumps(variants, ensure_ascii=False)))
    conn.executemany("INSERT INTO texts(name,id,text,clean,variant_count) VALUES(?,?,?,?,?)", text_rows)
    conn.executemany("INSERT INTO text_conflicts(name,id,variants_json) VALUES(?,?,?)", conflict_rows)
    return {
        "text_tables": len(collected),
        "text_rows": len(text_rows),
        "text_conflicts": len(conflict_rows),
    }


def _build_config_tables(conn: sqlite3.Connection, entries: list[dict], file_ids: dict[str, int]) -> int:
    count = 0
    for entry in entries:
        if entry["group_name"] != GROUPS[0] or entry["subdir"] != CONFIG_SUBDIR or entry["ext"] != "json":
            continue
        raw = json.loads(entry["abs_path"].read_text(encoding="utf-8-sig"))
        name = raw.get("Name") or entry["logical_name"]
        rows = raw.get("Rows") or {}
        first = next((v for v in rows.values() if isinstance(v, dict)), {})
        cur = conn.execute(
            "INSERT INTO cfg_tables(name,kind,schema_sql,file_id,row_count,columns_json) VALUES(?,?,?,?,?,?)",
            (
                name,
                raw.get("Kind"),
                raw.get("Schema"),
                file_ids[entry["rel_path"]],
                len(rows),
                json.dumps(list(first.keys()), ensure_ascii=False),
            ),
        )
        table_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO cfg_rows(table_id,row_key,data_json) VALUES(?,?,?)",
            [(table_id, str(k), json.dumps(v, ensure_ascii=False, separators=(",", ":"))) for k, v in rows.items()],
        )
        count += 1
    return count


def _build_scripts(conn: sqlite3.Connection, entries: list[dict], file_ids: dict[str, int]) -> dict[str, int]:
    n_scripts = n_protos = n_instrs = 0
    for entry in entries:
        if entry["group_name"] != GROUPS[0] or entry["subdir"] != SCRIPT_SUBDIR or entry["ext"] != "luac":
            continue
        data = entry["abs_path"].read_bytes()
        try:
            top = luac.parse(data)
        except luac.LuacError as exc:  # 保留现场：标明失败文件后让构建失败
            raise luac.LuacError(f"{entry['rel_path']}: {exc}") from exc
        protos = list(top.walk())
        cur = conn.execute(
            "INSERT INTO scripts(file_id,logical_name,source_path,n_protos,n_instructions) VALUES(?,?,?,?,?)",
            (
                file_ids[entry["rel_path"]],
                entry["logical_name"],
                entry["rel_path"],
                len(protos),
                sum(len(p.code) for _, p in protos),
            ),
        )
        script_id = cur.lastrowid
        for path, proto in protos:
            parent = path.rsplit(".", 1)[0] if "." in path else None
            cur2 = conn.execute(
                "INSERT INTO script_protos(file_id,path,parent_path,line_defined,last_line_defined,num_params,"
                "is_vararg,max_stack,n_instructions,code,locals_json,upnames_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    script_id,
                    path,
                    parent,
                    proto.line_defined,
                    proto.last_line_defined,
                    proto.num_params,
                    int(proto.is_vararg),
                    proto.max_stack,
                    len(proto.code),
                    struct.pack(f"<{len(proto.code)}I", *proto.code) if proto.code else b"",
                    json.dumps([n for n, _, _ in proto.local_vars], ensure_ascii=False),
                    json.dumps(proto.upvalue_names, ensure_ascii=False),
                ),
            )
            proto_id = cur2.lastrowid
            rows = []
            for idx, const in enumerate(proto.constants):
                if const.kind == "str":
                    rows.append((proto_id, idx, "str", const.value, None))
                elif const.kind in ("int", "float"):
                    rows.append((proto_id, idx, const.kind, None, repr(const.value)))
            conn.executemany("INSERT INTO script_consts(proto_id,idx,kind,text,num) VALUES(?,?,?,?,?)", rows)
        n_scripts += 1
        n_protos += len(protos)
        n_instrs += sum(len(p.code) for _, p in protos)
    return {"scripts": n_scripts, "protos": n_protos, "instructions": n_instrs}


def _build_ui_widgets(conn: sqlite3.Connection, entries: list[dict], file_ids: dict[str, int]) -> int:
    rows: list[tuple] = []
    for entry in entries:
        if entry["group_name"] != GROUPS[0] or entry["subdir"] != UI_SUBDIR or entry["ext"] != "json":
            continue
        try:
            obj = json.loads(entry["abs_path"].read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        file_id = file_ids[entry["rel_path"]]
        logical = entry["logical_name"]
        for ext in obj.get("extensions", []) if isinstance(obj, dict) else []:
            data = ext.get("data") if isinstance(ext, dict) else None
            if not isinstance(data, dict) or "ChildUserWidgets" not in data:
                continue
            for child in data.get("ChildUserWidgets") or []:
                if not isinstance(child, dict):
                    continue
                rows.append(
                    (
                        file_id,
                        logical,
                        None,
                        child.get("VariableName"),
                        child.get("GenericClassPath"),
                        child.get("TypePath"),
                    )
                )
            for widget in data.get("Widgets") or []:
                if not isinstance(widget, dict):
                    continue
                rows.append(
                    (
                        file_id,
                        logical,
                        None,
                        widget.get("Name"),
                        widget.get("ClassPath"),
                        widget.get("TypePath"),
                    )
                )
    conn.executemany(
        "INSERT INTO ui_widgets(file_id,logical_name,parent_name,widget_name,class_path,type_path) VALUES(?,?,?,?,?,?)",
        rows,
    )
    return len(rows)


def build_database(out_dir: Path) -> Path:
    """扫描 ``out_dir/raw`` 生成 ``kb.sqlite``（原子替换）。"""
    raw_dir = out_dir / "raw"
    if not raw_dir.is_dir():
        raise FileNotFoundError(f"缺少解包目录: {raw_dir}")
    manifest_path = out_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}

    entries = _scan_files(raw_dir)
    target = out_dir / "kb.sqlite"
    tmp = out_dir / "kb.sqlite.tmp"
    if tmp.exists():
        tmp.unlink()
    conn = sqlite3.connect(tmp)
    stats: dict[str, object] = {}
    try:
        conn.executescript(_SCHEMA_SQL)
        conn.execute("PRAGMA synchronous=OFF")
        file_ids: dict[str, int] = {}
        rows = []
        for entry in entries:
            width = height = None
            if entry["ext"] == "png":
                width, height = _png_size(entry["abs_path"].read_bytes())
            rows.append(
                (
                    entry["group_name"],
                    entry["rel_path"],
                    entry["logical_name"],
                    entry["ext"],
                    entry["content_hash"],
                    entry["variant"],
                    entry["size_bytes"],
                    width,
                    height,
                )
            )
        conn.executemany(
            "INSERT INTO files(group_name,rel_path,logical_name,ext,content_hash,variant,size_bytes,width,height) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            rows,
        )
        for rel, fid in conn.execute("SELECT rel_path, id FROM files"):
            file_ids[rel] = fid
        stats["files"] = len(rows)
        stats.update(_build_texts(conn, entries))
        stats["cfg_tables"] = _build_config_tables(conn, entries, file_ids)
        stats["cfg_rows"] = conn.execute("SELECT COUNT(*) FROM cfg_rows").fetchone()[0]
        stats.update(_build_scripts(conn, entries, file_ids))
        stats["ui_widgets"] = _build_ui_widgets(conn, entries, file_ids)

        meta = {
            "schema_version": str(SCHEMA_VERSION),
            "version": str(manifest.get("version", out_dir.name)),
            "zip_name": str(manifest.get("zip", {}).get("name", "")),
            "zip_sha256": str(manifest.get("zip", {}).get("sha256", "")),
            "built_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "stats": json.dumps(stats, ensure_ascii=False),
        }
        conn.executemany("INSERT INTO meta(key,value) VALUES(?,?)", list(meta.items()))
        conn.commit()
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    except BaseException:
        conn.close()
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    conn.close()
    os.replace(tmp, target)
    return target


# --------------------------------------------------------------------------- #
# 构建入口
# --------------------------------------------------------------------------- #
def build(
    archive: str | os.PathLike | None = None,
    data_dir: str | os.PathLike | None = None,
    *,
    force: bool = False,
    log=None,
) -> tuple[Path, dict]:
    """解包（必要时）并重建索引，返回 (版本目录, manifest)。"""
    log = log or (lambda msg: print(msg, flush=True))
    zip_path = resolve_archive_path(archive)
    log(f"资源包: {zip_path}")
    out_dir, manifest = ensure_extracted(zip_path, data_dir, force=force)
    log(f"版本目录: {out_dir}  (zip sha256 {manifest['zip']['sha256'][:12]}…)")
    log("解包文件: " + ", ".join(f"{k}={v}" for k, v in manifest.get("group_counts", {}).items()))
    db_path = build_database(out_dir)
    conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
    try:
        stats = json.loads(conn.execute("SELECT value FROM meta WHERE key='stats'").fetchone()[0])
    finally:
        conn.close()
    log("索引: " + json.dumps(stats, ensure_ascii=False))
    log(f"完成: {db_path}")
    return out_dir, manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="解包红藤秘弈资源包并生成 SQLite 索引")
    parser.add_argument("--zip", default=None, help="资源包 zip（默认取 D:\\ok-spa-gamedata 下最新的 zip）")
    parser.add_argument("--out", default=None, help="数据输出根目录（默认 D:\\ok-spa-gamedata）")
    parser.add_argument("--force", action="store_true", help="即使包指纹未变也重新解包")
    args = parser.parse_args(argv)
    try:
        build(args.zip, args.out, force=args.force)
    except (OSError, ValueError, zipfile.BadZipFile, luac.LuacError, sqlite3.Error) as exc:
        print(f"构建失败: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
