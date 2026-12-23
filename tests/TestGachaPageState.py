import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


COMMON = textwrap.dedent(
    """
    import json
    import tempfile
    import threading
    import time

    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    from ok.ui.qt.common.config import Language, cfg
    cfg.language = Language.CHINESE_SIMPLIFIED
    import src.gacha_page as page_module
    from src.gacha_store import GachaStore
    from src.silver_gacha_api import SilverGachaError, SyncResult

    def pump():
        for _ in range(50):
            app.processEvents()
            time.sleep(0.005)
    """
)


class GachaPageStateTest(unittest.TestCase):
    """Exercise real Qt widgets and worker threads without showing a window."""

    def _run_script(self, body: str) -> None:
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run(
            [sys.executable, "-c", COMMON + textwrap.dedent(body)],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        self.assertEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    def test_corrupt_local_file_shows_error_and_is_not_overwritten(self):
        self._run_script(
            """
            with tempfile.TemporaryDirectory() as folder:
                folder = page_module.Path(folder)
                store = GachaStore(folder)
                original = json.dumps({
                    "version": 1, "uid": "10001", "records": [{"id": "broken"}],
                })
                path = folder / "records_10001.json"
                path.write_text(original, encoding="utf-8")
                accounts = store.accounts()
                assert accounts == ["10001"], accounts
                page = page_module.GachaPage(store)
                page.show()
                pump()
                assert "未覆盖原文件" in page.status.text(), page.status.text()
                assert "尚无本机记录" not in page.status.text(), page.status.text()
                assert path.read_text(encoding="utf-8") == original
                assert page.export_button.isEnabled() is False
                assert page.error_state.isVisible()
                for widget in (
                    page.stats_row, page.pool_header, page.pool_card,
                    page.events_header, page.event_card,
                ):
                    assert not widget.isVisible()
                for label in (
                    page.total_label, page.five_label, page.average_label,
                    page.average_up_label, page.limited_label,
                ):
                    assert label.text() == page_module.UNKNOWN, label.text()
                assert "读取失败" in page.limited_caption.text()
                assert page.remove_button.isEnabled()

                # Removing the bad file must recover the normal empty state,
                # not leave the error card or its redacted metrics behind.
                path.unlink()
                page.refresh()
                pump()
                assert not page.error_state.isVisible()
                assert page.stats_row.isVisible()
                assert page.total_label.text() == "0"
                assert "读取失败" not in page.limited_caption.text()
                assert page.export_button.isEnabled() is False
                page.shutdown()
            """
        )

    def test_unparseable_and_invalid_utf8_files_show_error_state(self):
        self._run_script(
            """
            for original in (b"{broken", b"\\xff\\xfe{broken"):
                with tempfile.TemporaryDirectory() as folder:
                    folder = page_module.Path(folder)
                    store = GachaStore(folder)
                    path = folder / "records_10001.json"
                    path.write_bytes(original)
                    assert store.accounts() == ["10001"], store.accounts()
                    page = page_module.GachaPage(store)
                    page.show()
                    pump()
                    assert "已损坏，未覆盖原文件" in page.status.text(), page.status.text()
                    assert "尚无本机记录" not in page.status.text(), page.status.text()
                    assert path.read_bytes() == original
                    assert page.export_button.isEnabled() is False
                    assert page.error_state.isVisible()
                    assert not page.stats_row.isVisible()
                    assert page.remove_button.isEnabled()
                    page.shutdown()
            """
        )

    def test_success_merges_and_reenables_controls(self):
        self._run_script(
            """
            row = {
                "id": "test-1", "pool_id": "2001", "pool_name": "限时剧目",
                "name": "测试角色", "item_type": "角色", "time": "2026-01-01 12:00:00",
                "level": 4, "rarity": 5, "is_up": True, "uid": "10001",
            }
            def fake_sync_all(*, progress, should_cancel):
                progress("正在读取官方抽卡记录 1/5…")
                return SyncResult(uid="10001", records=[row], errors=[])
            page_module.sync_all = fake_sync_all
            with tempfile.TemporaryDirectory() as folder:
                store = GachaStore(page_module.Path(folder))
                page = page_module.GachaPage(store)
                page.start_sync()
                worker = page._sync_worker
                assert worker is not None
                assert worker.wait(5000)
                pump()
                assert page._sync_worker is None
                assert "同步完成：读取 1 条，新增 1 条，本机共 1 条。" == page.status.text(), page.status.text()
                assert page.current_uid() == "10001"
                assert page.total_label.text() == "1"
                assert page.export_button.isEnabled() is True
                assert page.import_button.isEnabled() is True
                assert page.account_box.isEnabled() is True
                assert len(store.load("10001")) == 1
                page.shutdown()
            """
        )

    def test_partial_sync_keeps_records_and_names_failed_pool(self):
        self._run_script(
            """
            row = {
                "id": "test-1", "pool_id": "2001", "pool_name": "限时剧目",
                "name": "测试角色", "item_type": "角色", "time": "2026-01-01 12:00:00",
                "level": 4, "rarity": 5, "is_up": True, "uid": "10001",
            }
            def fake_sync_all(*, progress, should_cancel):
                return SyncResult(
                    uid="10001", records=[row],
                    errors=[{"pool_name": "限定剧目", "message": "网络超时"}],
                )
            page_module.sync_all = fake_sync_all
            with tempfile.TemporaryDirectory() as folder:
                store = GachaStore(page_module.Path(folder))
                page = page_module.GachaPage(store)
                page.start_sync()
                assert page._sync_worker is not None
                assert page._sync_worker.wait(5000)
                pump()
                assert page._sync_worker is None
                assert "以下卡池未成功：限定剧目。网络超时" in page.status.text(), page.status.text()
                assert "读取 1 条" in page.status.text()
                assert page.total_label.text() == "1"
                assert len(store.load("10001")) == 1
                page.shutdown()
            """
        )

    def test_cancel_waits_for_worker_and_keeps_existing_records(self):
        self._run_script(
            """
            started = threading.Event()
            def fake_sync_all(*, progress, should_cancel):
                progress("正在读取官方抽卡记录 1/5…")
                started.set()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if should_cancel():
                        raise SilverGachaError("cancelled")
                    time.sleep(0.005)
                raise AssertionError("cancel was not observed")
            page_module.sync_all = fake_sync_all
            with tempfile.TemporaryDirectory() as folder:
                store = GachaStore(page_module.Path(folder))
                page = page_module.GachaPage(store)
                page.start_sync()
                assert started.wait(3000), "worker did not start"
                page.start_sync()
                worker = page._sync_worker
                assert worker is not None
                assert worker.wait(5000)
                pump()
                assert page._sync_worker is None
                assert page.status.text() == "同步已取消，本机记录未改动。", page.status.text()
                assert page.import_button.isEnabled() is True
                assert page.account_box.isEnabled() is True
                assert page.sync_button.text() == "同步官方记录"
                assert store.accounts() == []
                page.shutdown()
            """
        )

    def test_sync_failure_reports_message_and_unlocks_page(self):
        self._run_script(
            """
            def fake_sync_all(*, progress, should_cancel):
                raise SilverGachaError("未找到国服登录数据")
            page_module.sync_all = fake_sync_all
            with tempfile.TemporaryDirectory() as folder:
                store = GachaStore(page_module.Path(folder))
                page = page_module.GachaPage(store)
                page.start_sync()
                assert page._sync_worker is not None
                assert page._sync_worker.wait(5000)
                pump()
                assert page._sync_worker is None
                assert page.status.text() == "同步失败：未找到国服登录数据", page.status.text()
                assert page.import_button.isEnabled() is True
                assert page.account_box.isEnabled() is True
                assert page.sync_button.text() == "同步官方记录"
                page.shutdown()
            """
        )


if __name__ == "__main__":
    unittest.main()
