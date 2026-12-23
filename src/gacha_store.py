"""Local, per-account storage for Silver Palace gacha history."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from src import gacha_analysis
from src.config_guard import atomic_write_json

STORE_VERSION = 1


class GachaStoreError(RuntimeError):
    pass


def default_directory() -> Path:
    return Path(__file__).resolve().parent.parent / "reports" / "gacha"


class GachaStore:
    """One JSON file per UID under ``reports/gacha``.

    The UID is part of the file name but the file itself is only a local
    record. Nothing here reads game credentials or contacts the network.
    """

    def __init__(self, directory: Path | str | None = None):
        self.directory = Path(directory) if directory else default_directory()

    def _path(self, uid: str) -> Path:
        text = str(uid).strip()
        if not re.fullmatch(r"[0-9A-Za-z_-]{1,64}", text):
            raise GachaStoreError("UID 格式无效。")
        return self.directory / f"records_{text}.json"

    def accounts(self) -> list[str]:
        rows: list[tuple[str, str]] = []
        if not self.directory.exists():
            return []
        for path in self.directory.glob("records_*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                uid = str(data.get("uid") or "")
                if not uid:
                    continue
                self._path(uid)
                rows.append((str(data.get("updated_at") or ""), uid))
            except (OSError, ValueError, GachaStoreError):
                continue
        rows.sort(reverse=True)
        return [uid for _, uid in rows]

    def load(self, uid: str) -> list[dict]:
        path = self._path(uid)
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise GachaStoreError("本机抽卡记录文件已损坏，未覆盖原文件。") from exc
        if not isinstance(data, dict) or int(data.get("version") or 0) != STORE_VERSION:
            raise GachaStoreError("本机抽卡记录版本无法识别，未覆盖原文件。")
        if str(data.get("uid")) != str(uid) or not isinstance(data.get("records"), list):
            raise GachaStoreError("本机抽卡记录内容与账号不匹配。")
        records = [record for record in data["records"] if isinstance(record, dict)]
        records.sort(key=gacha_analysis.record_order_key)
        return records

    def save(self, uid: str, records: list[dict]) -> None:
        path = self._path(uid)
        ordered = sorted(records, key=gacha_analysis.record_order_key)
        document = {
            "version": STORE_VERSION, "uid": str(uid),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "records": ordered,
        }
        try:
            atomic_write_json(path, document)
        except OSError as exc:
            raise GachaStoreError("保存本机抽卡记录失败，请检查写入权限。") from exc

    def merge(self, uid: str, incoming: list[dict]) -> tuple[int, int]:
        existing = self.load(uid)
        merged, inserted = gacha_analysis.merge_records(existing, incoming)
        if inserted or not self._path(uid).exists():
            self.save(uid, merged)
        return inserted, len(merged)

    def export(self, uid: str, target: Path | str, records: list[dict] | None = None) -> Path:
        target = Path(target)
        records = self.load(uid) if records is None else records
        payload = gacha_analysis.build_export_payload(uid, records)
        try:
            atomic_write_json(target, payload)
        except OSError as exc:
            raise GachaStoreError("导出抽卡记录失败，请检查写入权限。") from exc
        return target

    def delete(self, uid: str) -> bool:
        path = self._path(uid)
        if not path.exists():
            return False
        path.unlink()
        return True
