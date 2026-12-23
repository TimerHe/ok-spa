import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import gacha_analysis as analysis
from src.gacha_store import GachaStore, GachaStoreError


def _record(index, level=0):
    return {
        "id": f"test-{index}", "pool_id": "2001", "pool_name": "限时剧目", "name": f"测试{index}",
        "item_type": "角色", "time": f"2026-01-{index:02d} 12:00:00",
        "level": level, "rarity": 3 if level == 0 else 5,
        "is_up": False, "uid": "10001",
    }


class TestGachaStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self._tmp.name)
        self.store = GachaStore(self.directory)

    def tearDown(self):
        self._tmp.cleanup()

    def test_save_load_roundtrip_orders_records(self):
        self.store.save("10001", [_record(2), _record(1)])
        loaded = self.store.load("10001")
        self.assertEqual([row["name"] for row in loaded], ["测试1", "测试2"])
        raw = json.loads((self.directory / "records_10001.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["version"], 1)
        self.assertEqual(raw["uid"], "10001")
        self.assertNotIn("token", json.dumps(raw).lower())

    def test_merge_is_idempotent_and_keeps_local_only_rows(self):
        inserted, total = self.store.merge("10001", [_record(1)])
        self.assertEqual((inserted, total), (1, 1))
        inserted, total = self.store.merge("10001", [_record(1), _record(2)])
        self.assertEqual((inserted, total), (1, 2))
        inserted, total = self.store.merge("10001", [_record(2)])
        self.assertEqual((inserted, total), (0, 2))
        self.assertEqual(self.store.accounts(), ["10001"])

    def test_accounts_keeps_corrupt_candidates_and_ignores_unsafe_names(self):
        self.store.save("10001", [_record(1)])
        (self.directory / "records_bad.json").write_text("{broken", encoding="utf-8")
        (self.directory / "records_array.json").write_text("[]", encoding="utf-8")
        (self.directory / "records_number.json").write_text("123", encoding="utf-8")
        (self.directory / "records_evil.json").write_text(
            json.dumps({"uid": "../escape", "records": []}), encoding="utf-8",
        )
        (self.directory / "records_invalid!name.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(
            self.store.accounts(), ["10001", "number", "evil", "bad", "array"],
        )

    def test_invalid_utf8_load_is_reported_as_corruption_and_preserved(self):
        path = self.directory / "records_10001.json"
        original = b"\xff\xfe{broken"
        path.write_bytes(original)
        self.assertEqual(self.store.accounts(), ["10001"])
        with self.assertRaisesRegex(GachaStoreError, "已损坏，未覆盖原文件") as caught:
            self.store.load("10001")
        self.assertNotIn("读取本机抽卡记录失败", str(caught.exception))
        self.assertEqual(path.read_bytes(), original)

    def test_load_reports_corrupt_file_without_overwriting_it(self):
        path = self.directory / "records_10001.json"
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(GachaStoreError):
            self.store.merge("10001", [_record(1)])
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")

    def test_load_distinguishes_io_failure_from_corruption_and_preserves_file(self):
        self.store.save("10001", [_record(1)])
        path = self.directory / "records_10001.json"
        before = path.read_text(encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=PermissionError("文件被占用")):
            with self.assertRaisesRegex(GachaStoreError, "读取本机抽卡记录失败") as caught:
                self.store.merge("10001", [_record(2)])
        self.assertNotIn("损坏", str(caught.exception))
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_load_validates_document_version_shape_and_records(self):
        path = self.directory / "records_10001.json"
        good = _record(1)
        bad_documents = [
            [], 123, {"uid": "10001", "records": [good]},
            {"version": None, "uid": "10001", "records": [good]},
            {"version": 2, "uid": "10001", "records": [good]},
            {"version": "1", "uid": "10001", "records": [good]},
            {"version": 1.0, "uid": "10001", "records": [good]},
            {"version": True, "uid": "10001", "records": [good]},
            {"version": 1, "uid": "另一个账号", "records": [good]},
            {"version": 1, "uid": "10001", "records": "bad"},
            {"version": 1, "uid": "10001", "records": [dict(good, time="")]},
            {"version": 1, "uid": "10001", "records": [dict(good, name="")]},
            {"version": 1, "uid": "10001", "records": [dict(good, rarity=99)]},
            {"version": 1, "uid": "10001", "records": [dict(good, level=True)]},
            {"version": 1, "uid": "10001", "records": [dict(good, uid="另一个账号")]},
            {"version": 1, "uid": "10001", "records": ["不是对象"]},
            {"version": 1, "uid": "10001", "records": [None]},
            {"version": 1, "uid": "10001", "records": [1]},
        ]
        for document in bad_documents:
            with self.subTest(document=document):
                raw = json.dumps(document, ensure_ascii=False)
                path.write_text(raw, encoding="utf-8")
                with self.assertRaises(GachaStoreError):
                    self.store.load("10001")
                self.assertEqual(path.read_text(encoding="utf-8"), raw)

    def test_save_and_merge_reject_bad_records_without_touching_disk(self):
        path = self.directory / "records_10001.json"
        bad = [dict(_record(1), pool_id=""), dict(_record(2), rarity=4.5)]
        for records in bad:
            with self.subTest(records=records), self.assertRaises(GachaStoreError):
                self.store.save("10001", records)
            self.assertFalse(path.exists())
        self.store.save("10001", [_record(1)])
        before = path.read_text(encoding="utf-8")
        for records in bad:
            with self.subTest(records=records), self.assertRaises(GachaStoreError):
                self.store.merge("10001", records)
            with self.subTest(records=records), self.assertRaises(GachaStoreError):
                self.store.save("10001", records)
            self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_delete_reports_file_lock_or_permission_failure(self):
        self.store.save("10001", [_record(1)])
        path = self.directory / "records_10001.json"
        with patch.object(Path, "unlink", side_effect=PermissionError("文件被占用")):
            with self.assertRaisesRegex(GachaStoreError, "删除本机抽卡记录失败"):
                self.store.delete("10001")
        self.assertTrue(path.exists())

    def test_invalid_uid_is_rejected(self):
        with self.assertRaises(GachaStoreError):
            self.store.save("../bad", [])
        with self.assertRaises(GachaStoreError):
            self.store.load("uid with spaces")

    def test_export_uses_public_payload_and_delete_is_local(self):
        self.store.save("10001", [_record(1)])
        target = self.directory / "export.json"
        self.assertEqual(self.store.export("10001", target), target)
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(payload["info"]["uid"], "10001")
        self.assertEqual(payload["info"]["version"], "v4.0")
        self.assertEqual(len(payload["silverpalace"]), 1)
        self.assertTrue(self.store.delete("10001"))
        self.assertFalse(self.store.delete("10001"))
        self.assertEqual(self.store.load("10001"), [])


if __name__ == "__main__":
    unittest.main()
