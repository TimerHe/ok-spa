import json
import tempfile
import unittest
from pathlib import Path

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

    def test_accounts_ignores_corrupt_or_unsafe_files(self):
        self.store.save("10001", [_record(1)])
        (self.directory / "records_bad.json").write_text("{broken", encoding="utf-8")
        (self.directory / "records_evil.json").write_text(
            json.dumps({"uid": "../escape", "records": []}), encoding="utf-8",
        )
        self.assertEqual(self.store.accounts(), ["10001"])

    def test_load_reports_corrupt_file_without_overwriting_it(self):
        path = self.directory / "records_10001.json"
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(GachaStoreError):
            self.store.merge("10001", [_record(1)])
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")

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
