import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import polib
from PySide6.QtCore import QCoreApplication, QLocale

import src.task_ui_i18n as task_ui_i18n
from src.task_ui_i18n import localize_task_text
from src.tasks.AutoBattleTask import AutoBattleTask
from src.tasks.AutoCardGameTask import AutoCardGameTask
from src.tasks.AutoCoffeeTask import AutoCoffeeTask
from src.tasks.AutoCollectCluesTask import AutoCollectCluesTask
from src.tasks.AutoDailyTask import AutoDailyTask
from src.tasks.AutoDodgeTask import AutoDodgeTask
from src.tasks.AutoEstateTask import AutoEstateTask
from src.tasks.AutoLoginTask import AutoLoginTask
from src.tasks.AutoRedeemCodeTask import AutoRedeemCodeTask
from src.tasks.AutoResolveTask import AutoResolveTask
from src.tasks.AutoSkipStoryTask import AutoSkipStoryTask
from src.tasks.AutoTrainingTask import AutoTrainingTask
from src.tasks.TaskProfileTask import TaskProfileTask
from src.tasks.DailyAssistanceTask import DailyAssistanceTask


ROOT = Path(__file__).resolve().parent.parent
TASKS = (
    AutoBattleTask,
    AutoCardGameTask,
    AutoCoffeeTask,
    AutoCollectCluesTask,
    AutoDailyTask,
    AutoDodgeTask,
    AutoEstateTask,
    AutoLoginTask,
    AutoRedeemCodeTask,
    AutoResolveTask,
    AutoSkipStoryTask,
    AutoTrainingTask,
    TaskProfileTask,
    DailyAssistanceTask,
)


class TestTaskUiI18n(unittest.TestCase):
    def test_simplified_chinese_locale_detection(self):
        self.assertTrue(task_ui_i18n._uses_simplified_chinese(QLocale("zh_CN")))
        self.assertTrue(task_ui_i18n._uses_simplified_chinese(QLocale("zh_SG")))
        self.assertFalse(task_ui_i18n._uses_simplified_chinese(QLocale("zh_TW")))
        self.assertFalse(task_ui_i18n._uses_simplified_chinese(QLocale("zh_HK")))
        self.assertFalse(task_ui_i18n._uses_simplified_chinese(QLocale("en_US")))
        self.assertFalse(task_ui_i18n._uses_simplified_chinese(None))

    def test_profile_sentences_localize_their_step_names(self):
        cases = {
            "training was not confirmed finished; paused for you to check it.":
                "自动历练未确认完成，已暂停，请核对后再操作。",
            "coffee is unavailable or already running.": "咖啡工坊不可用或正在运行。",
            "A · training": "方案 A · 自动历练",
            "B · estate": "方案 B · 城市地产收益",
            "The saved progress is corrupt; check it by hand.": "方案进度已损坏，请人工核对。",
            "Choose a profile and an action first.": "请先选择方案和操作。",
            "Choose Start or Resume.": "请选择「开始」或「继续」。",
            "The plan is already complete.": "方案已完成。",
        }
        for english, chinese in cases.items():
            with self.subTest(text=english):
                self.assertEqual(localize_task_text(english), chinese)
        # An unknown step key keeps its plan id rather than disappearing.
        self.assertEqual(localize_task_text("A · mystery"), "方案 A · mystery")

    def test_translation_memories_match_their_catalogs(self):
        for locale in ("zh_CN", "en_US"):
            with self.subTest(locale=locale):
                po = ROOT / "i18n" / locale / "LC_MESSAGES" / "ok.po"
                mo = po.with_suffix(".mo")
                catalog = polib.pofile(str(po))
                self.assertEqual(mo.read_bytes(), catalog.to_binary())
                self.assertTrue(all(entry.msgstr for entry in catalog))

    def test_every_task_exposes_translated_metadata_labels_and_help(self):
        for task_class in TASKS:
            with self.subTest(task=task_class.__name__):
                task = task_class(Mock(), None)
                visible = [task.name, task.description]
                visible.extend(
                    key for key in task.default_config if not key.startswith("_")
                )
                visible.extend(task.config_description.values())
                for type_info in task.config_type.values():
                    visible.extend(type_info.get("options", ()))
                for source in visible:
                    with self.subTest(source=source):
                        translated = localize_task_text(source)
                        # Dungeon option values are Simplified Chinese game names
                        # because the live UI is Simplified Chinese. Their
                        # correct Chinese display text is intentionally
                        # unchanged; sentinel ASCII/translated labels still have
                        # to differ, and every visible string must be Chinese.
                        if not all("\u4e00" <= char <= "\u9fff" for char in source):
                            self.assertNotEqual(translated, source)
                        self.assertRegex(translated, r"[\u4e00-\u9fff]")

    def test_static_labels_and_dynamic_notifications(self):
        cases = {
            "Task Result": "任务结果",
            "Warning": "警告",
            "Error": "错误",
            "Log": "日志",
            "Waiting for Combat HUD": "等待战斗界面",
            "Resolve prompt icon detected; right-clicked to counter.":
                "检测到化解提示图标，已右键化解。",
            "Card Game run finished (all_cleared).": "红藤卡牌运行结束（全部通关）。",
            "Card Game stopped after an unexpected RuntimeError; check the game screen before retrying.":
                "红藤卡牌因意外错误 RuntimeError 停止；请检查游戏画面后重试。",
            "Coffee Workshop stopped after ValueError; check the game screen before retrying.":
                "咖啡工坊因意外错误 ValueError 停止；请检查游戏画面后重试。",
            "Dodge prompt icon detected; pressed shift to dodge.":
                "检测到闪避提示图标，已按下 shift 闪避。",
            "Clue at (960, 540) detected (confidence 0.91); clicked it to collect the clue.":
                "在 (960, 540) 检测到线索（置信度 0.91），已点击收集。",
            "Login screen detected (confidence 0.91); clicked the screen to enter the game.":
                "检测到登录界面（置信度 0.91），已点击屏幕进入游戏。",
            "Story dialogue subtitle detected (confidence 0.87); sent Space to advance the dialogue.":
                "检测到剧情对话字幕（置信度 0.87），已发送空格键推进对话。",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(localize_task_text(source), expected)

    def test_daily_assistance_uses_english_sources(self):
        cases = {
            "Start the activity claim from the world.": "请从大世界启动活跃度补领。",
            "Activity claim result was not confirmed.": "未确认活跃度补领结果。",
            "Activity check completed.": "活跃度检查完成。",
            "No free action was confirmed; skipped.": "未确认可用的免费操作，已跳过。",
            "The page changed; skipped.": "页面发生变化，已跳过。",
            "Monthly card receipt confirmed.": "已确认月卡奖励回执。",
            "Dispatch success confirmed.": "已确认派遣成功。",
            "Action result was not confirmed; verify it manually and do not click again.":
                "操作结果未确认，请人工核对，不重复点击。",
            "Select a daily assistance mode.": "请选择日常补领模式。",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                # The catalog stores English sources; only the Chinese UI
                # translates them, so a saved report stays readable.
                self.assertRegex(source, r"^[\x20-\x7e]+$")
                self.assertEqual(localize_task_text(source), expected)

    def test_daily_assistance_validation_is_localized(self):
        task = DailyAssistanceTask(Mock(), None)
        self.assertEqual(task.validate_config("Assistance Mode", "unknown"),
                         "Unknown assistance mode.")
        self.assertIsNone(task.validate_config("Assistance Mode", "Monthly Card"))
        with patch.object(task_ui_i18n, "uses_simplified_chinese_ui", return_value=True):
            self.assertEqual(task.validate("Assistance Mode", "unknown"),
                             (False, "未知补领模式。"))
        with patch.object(task_ui_i18n, "uses_simplified_chinese_ui", return_value=False):
            self.assertEqual(task.validate("Assistance Mode", "unknown"),
                             (False, "Unknown assistance mode."))

    def test_claim_summary_localizes_catalog_and_dynamic_results(self):
        for base, translated in (
            ("Coffee Workshop run finished.", "咖啡工坊营业已完成。"),
            ("Card Game run finished (all_cleared).", "红藤卡牌运行结束（全部通关）。"),
            ("Card Game campaign finished: all characters are cleared.", "红藤卡牌推关完成：所有角色均已通关。"),
        ):
            with self.subTest(base=base):
                self.assertEqual(localize_task_text(base), translated)
                for suffix in ("Verified claims: 1/2.", "已核实领奖 1/2 次。"):
                    self.assertEqual(localize_task_text(f"{base}  {suffix}"),
                                     f"{translated}  已核实领奖 1/2 次。")
        unrelated = "Other task finished.  Verified claims: 1/2."
        self.assertEqual(localize_task_text(unrelated), unrelated)

    def test_claim_budget_result_in_task_and_notification(self):
        for cls, driver, status, base in (
            (AutoCoffeeTask, "CoffeeEngine", True, "Coffee Workshop run finished."),
            (AutoCardGameTask, "CardGameRunner", "all_cleared", "Card Game campaign finished: all characters are cleared."),
            (AutoCardGameTask, "CardGameRunner", "single_done", "Card Game run finished (single_done)."),
        ):
            module = f"src.tasks.{cls.__name__}"
            for limit in (0, 2):
                with self.subTest(task=cls.__name__, status=status, limit=limit):
                    task = cls(Mock(), None)
                    task.config = {**task.default_config, "Reward Claim Limit": limit, "Claim Rewards": True}
                    task.info_set = Mock()
                    task.log_info = Mock()
                    with (patch(f"{module}.ClaimBudget") as budget,
                          patch(f"{module}.ensure_ready"), patch(f"{module}.{driver}") as engine,
                          patch(f"{module}.record_diagnostic")):
                        budget.return_value.limit = limit
                        budget.return_value.confirmed = 1
                        engine.return_value.run.return_value = status
                        self.assertTrue(task.run())
                    source = base + ("  Verified claims: 1/2." if limit else "")
                    task.info_set.assert_any_call("Task Result", source)
                    task.log_info.assert_called_once_with(source, notify=True)
                    translator = task_ui_i18n._TaskUiTranslator()
                    with patch.object(task_ui_i18n, "uses_simplified_chinese_ui", return_value=True):
                        self.assertEqual(translator.translate("app", source), localize_task_text(base)
                                         + ("  已核实领奖 1/2 次。" if limit else ""))
                    with patch.object(task_ui_i18n, "uses_simplified_chinese_ui", return_value=False):
                        self.assertIsNone(translator.translate("app", source))

    def test_estate_report_lines_are_translated_without_changing_values(self):
        source = (
            "Daily Automation · completed\n"
            "City Estate: verified.\n"
            "City Estate · foreground game window\n"
            "Read-only preview: ordinary income is claimable; ordinary income 1,000 / 2,000 "
            "(100 / 200/min), balance 5,000 / 6,000. Nothing was submitted.\n"
            "Ordinary income 1,000 / 2,000 cleared; balance 5,000 / 6,000 -> "
            "6,000 / 8,000, matching the preview; cooldown 05:30.\n"
            "Returned to the main screen."
        )
        expected_lines = (
            "一键日常 · 已完成",
            "城市地产：已核验。",
            "城市地产 · 前台游戏窗口",
            "只读预览：可领取普通收益；普通收益 1,000 / 2,000（100 / 200/分钟），"
            "余额 5,000 / 6,000。未提交领取。",
            "普通收益 1,000 / 2,000 已到账；余额 5,000 / 6,000 → 6,000 / 8,000，"
            "与预览一致；冷却 05:30。",
            "已返回主界面。",
        )
        self.assertEqual(localize_task_text(source).splitlines(), list(expected_lines))
        self.assertEqual(localize_task_text("Unknown technical text"), "Unknown technical text")
        self.assertEqual(localize_task_text(source + "\n"), localize_task_text(source) + "\n")

    def test_daily_step_results_line_names_every_step_and_keeps_its_state(self):
        source = (
            "Step results: City Estate income=completed; Roam rewards=failed; "
            "Detective Pass rewards=completed; Stage Plan rewards=blocked; "
            "Activity page claims=skipped; Mail claim-all=stopped; Auto Training=partial."
        )
        self.assertEqual(
            localize_task_text(source),
            "步骤结果：城市地产收益=已完成；城中漫游奖励=失败；"
            "侦探行令 · 纪事与行录=已完成；阶段计划奖励=已阻止；"
            "活动页领取=已跳过；邮件一键领取=已停止；自动历练=部分完成。",
        )
        # Unknown titles or states are passed through unchanged.
        self.assertEqual(
            localize_task_text("Step results: New step=mystery; Roam rewards=mystery."),
            "步骤结果：New step=mystery；城中漫游奖励=mystery。",
        )

    def test_real_task_validation_returns_chinese_only_at_display_boundary(self):
        cases = (
            (AutoBattleTask, "Combat HUD Threshold", True,
             "战斗界面阈值必须是 0.30 到 0.99 之间的数字。"),
            (AutoBattleTask, "Lock Button", "bad",
             "锁定按键必须是鼠标左键、中键或右键。"),
            (AutoDodgeTask, "Left", 0.8, "左边界必须小于右边界。"),
            (AutoDodgeTask, "Press Cooldown (s)", -1,
             "触发冷却必须在 0 到 10 秒之间。"),
            (AutoDodgeTask, "Dodge Key", "not a supported key",
             "闪避按键必须是单个字符或受支持的按键名（例如 shift）。"),
            (AutoSkipStoryTask, "Skip Story", 1, "跳过剧情必须是 true 或 false。"),
            (AutoEstateTask, "Step Timeout (s)", 1,
             "每步超时（秒）必须在 2 到 120 秒之间。"),
            (AutoCoffeeTask, "Mode", "Turbo", "模式必须是日常、速刷或峰值。"),
            (AutoCardGameTask, "Claim Rewards", 1, "领取奖励必须是 true 或 false。"),
            (AutoRedeemCodeTask, "Fetch Online Codes", 1,
             "联网获取兑换码必须是 true 或 false。"),
            (AutoRedeemCodeTask, "Custom Codes", 123, "补充兑换码必须是一行文本。"),
            (AutoRedeemCodeTask, "Custom Codes", "bad-code",
             "补充兑换码包含不支持的条目（bad-code）。每个兑换码必须为 4–32 位大写字母或数字。"),
        )
        with patch.object(task_ui_i18n, "uses_simplified_chinese_ui", return_value=True):
            for task_class, key, value, expected in cases:
                with self.subTest(task=task_class.__name__, key=key):
                    task = task_class(Mock(), None)
                    valid, message = task.validate(key, value)
                    self.assertFalse(valid)
                    self.assertEqual(message, expected)
                    self.assertRegex(task.validate_config(key, value), r"[A-Za-z]")
        with patch.object(task_ui_i18n, "uses_simplified_chinese_ui", return_value=False):
            task = AutoBattleTask(Mock(), None)
            self.assertEqual(
                task.validate("Combat HUD Threshold", True),
                (False, "Combat HUD Threshold must be a number between 0.30 and 0.99."),
            )

    def test_unexpected_exit_with_pending_record_is_localized(self):
        self.assertEqual(
            task_ui_i18n.localize_task_text(
                "Coffee Workshop stopped after RuntimeError; check the game screen "
                "before retrying. 请核对待核记录 charge-0001"),
            "咖啡工坊因意外错误 RuntimeError 停止；请检查游戏画面后重试。"
            "请核对待核记录 charge-0001。",
        )
        self.assertEqual(
            task_ui_i18n.localize_task_text(
                "Card Game stopped after an unexpected RuntimeError; check the game "
                "screen before retrying. 请核对待核记录 charge-0002"),
            "红藤卡牌因意外错误 RuntimeError 停止；请检查游戏画面后重试。"
            "请核对待核记录 charge-0002。",
        )

    def test_installed_qt_translator_localizes_app_context_only(self):
        self.assertIsNotNone(QCoreApplication.instance() or QCoreApplication([]))
        translator = task_ui_i18n.install_task_ui_i18n()
        self.assertIs(task_ui_i18n.install_task_ui_i18n(), translator)
        with patch.object(task_ui_i18n, "uses_simplified_chinese_ui", return_value=True):
            self.assertEqual(QCoreApplication.translate("app", "Task Result"), "任务结果")
            self.assertEqual(QCoreApplication.translate("app", "Waiting for Combat HUD"), "等待战斗界面")
            self.assertEqual(QCoreApplication.translate("app", "left"), "左键")
            self.assertEqual(QCoreApplication.translate("app", "Daily"), "日常")
            self.assertEqual(
                QCoreApplication.translate("app", "Daily Automation · completed"),
                "一键日常 · 已完成",
            )
            self.assertEqual(
                QCoreApplication.translate("not_app", "Task Result"), "Task Result"
            )
        with patch.object(task_ui_i18n, "uses_simplified_chinese_ui", return_value=False):
            self.assertEqual(QCoreApplication.translate("app", "Task Result"), "Task Result")


if __name__ == "__main__":
    unittest.main()
