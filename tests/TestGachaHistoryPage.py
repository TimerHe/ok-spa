import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


COMMON = textwrap.dedent(
    """
    import time
    from datetime import datetime, timedelta

    from PySide6.QtWidgets import QApplication, QLabel

    app = QApplication([])
    import src.gacha_page as page_module
    from src.gacha_page import EVENT_PAGE_SIZE, GachaPage
    from src.gacha_visuals import GachaEmptyState, GachaEventRow
    from ok.ui.qt.common.config import Language, cfg
    from ok.ui.qt.kit.theme import Theme, theme

    cfg.language = Language.CHINESE_SIMPLIFIED
    theme.set_theme(Theme.LIGHT)

    def pump(rounds=30):
        for _ in range(rounds):
            app.processEvents()
            time.sleep(0.004)

    def make_records(total):
        rows = []
        start = datetime(2026, 1, 1, 12, 0, 0)
        for index in range(total):
            rows.append({
                "id": f"history-{index}", "pool_id": "2001", "pool_name": "限时剧目·星夜",
                "name": f"旅人{index:04d}", "item_type": "角色",
                "time": (start + timedelta(minutes=index)).strftime("%Y-%m-%d %H:%M:%S"),
                "level": 4, "rarity": 5, "is_up": index % 2 == 0, "uid": "10001",
                "seen_order": index,
            })
        return rows

    class FakeStore:
        def __init__(self, records):
            self.records = records

        def accounts(self):
            return ["10001"]

        def load(self, uid):
            return self.records
    """
)


class GachaHistoryPageTest(unittest.TestCase):
    """Exercise the real filtered/paged history in an offscreen Qt process."""

    def _run_script(self, body: str) -> None:
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run(
            [sys.executable, "-c", COMMON + textwrap.dedent(body)],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        self.assertEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    def test_history_is_paged_filterable_and_preserves_full_statistics(self):
        self._run_script(
            """
            page = GachaPage(FakeStore(make_records(95)))
            page.resize(1100, 1000)
            page.show()
            pump()

            # 95 records: only the first 40 are materialised; statistics still
            # describe every pull and do not change with any list operation.
            assert EVENT_PAGE_SIZE == 40
            assert len(page.event_rows) == 40
            assert len(page.findChildren(GachaEventRow)) == 40
            assert (page.total_label.text(), page.five_label.text()) == ("95", "95")
            first_button = page._event_load_more
            assert first_button is not None and first_button.isVisible()
            assert first_button.text() == "再显示 40 条", first_button.text()
            assert "显示 40 / 95" in page.events_header.count_pill.text()

            first_button.setFocus()
            pump()
            assert first_button.hasFocus() or page.focusWidget() is first_button
            first_button.click()
            pump()
            assert len(page.event_rows) == 80
            assert len(page.findChildren(GachaEventRow)) == 80
            # The same button (and its keyboard focus) survives appending rows.
            assert page._event_load_more is first_button
            assert first_button.isVisible()
            assert first_button.hasFocus() or page.focusWidget() is first_button
            assert first_button.text() == "再显示 15 条", first_button.text()
            assert "显示 80 / 95" in page.events_header.count_pill.text()

            first_button.click()
            pump()
            assert len(page.event_rows) == 95
            assert len(page.findChildren(GachaEventRow)) == 95
            assert page._event_load_more is None
            assert "95 条记录" in page.events_header.count_pill.text()

            scroll_bar = page.event_scroll.verticalScrollBar()
            scroll_bar.setValue(scroll_bar.maximum())
            pump()
            assert scroll_bar.maximum() > 0 and scroll_bar.value() == scroll_bar.maximum()

            # A query matching all 95 records rebuilds the same amount of data.
            # It must still take the reader back to the newest row.
            page.event_search.setText("旅人")
            pump()
            assert len(page._filtered_events) == 95
            assert len(page.event_rows) == 40
            assert scroll_bar.value() == 0
            assert (page.total_label.text(), page.five_label.text()) == ("95", "95")
            assert "显示 40 / 95" in page.events_header.count_pill.text()

            # No matches gets its own empty state, while the full statistics
            # and filters remain available for a quick reset.
            page.event_search.setText("不存在的角色zzz")
            pump()
            assert page._filtered_events == []
            assert page.event_rows == []
            assert page._event_load_more is None
            assert page.event_filters.isVisible()
            assert any(
                state.isVisible()
                and any("没有符合条件" in label.text() for label in state.findChildren(QLabel))
                for state in page.findChildren(GachaEmptyState)
            )
            assert page.reset_event_filters_button.isEnabled()
            assert (page.total_label.text(), page.five_label.text()) == ("95", "95")
            assert "匹配 0 条" in page.events_header.count_pill.text()

            page.reset_event_filters()
            pump()
            assert page.event_search.text() == ""
            assert page.event_result_filter.currentData() == "all"
            assert len(page.event_rows) == 40
            assert scroll_bar.value() == 0

            # Off-rate filtering keeps exactly the 47 matching records and
            # appends only the remaining 7 after the first page.
            page.event_result_filter.setCurrentIndex(page.event_result_filter.findData("off"))
            pump()
            assert len(page._filtered_events) == 47
            assert len(page.event_rows) == 40
            assert "显示 40 / 47" in page.events_header.count_pill.text()
            assert (page.total_label.text(), page.five_label.text()) == ("95", "95")
            page._event_load_more.click()
            pump()
            assert len(page.event_rows) == 47
            assert page._event_load_more is None
            assert "47 条" in page.events_header.count_pill.text()
            assert page._summary["total_pulls"] == 95

            page.shutdown()
            page.deleteLater()
            pump()
            """
        )

    def test_two_thousand_five_stars_never_materialise_the_whole_history(self):
        self._run_script(
            """
            page = GachaPage(FakeStore(make_records(2000)))
            page.resize(900, 1000)
            page.show()
            pump()
            assert len(page._summary["five_star_events"]) == 2000
            assert page.total_label.text() == "2000"
            assert len(page.event_rows) == 40
            assert len(page.findChildren(GachaEventRow)) == 40
            assert page._event_load_more is not None
            assert page._event_load_more.isVisible()
            assert "显示 40 / 2000" in page.events_header.count_pill.text()
            page.shutdown()
            """
        )


if __name__ == "__main__":
    unittest.main()
