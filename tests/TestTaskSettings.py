"""Tests for the compact task-oriented settings shown under Run -> Tasks."""
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class TestTaskSettingsPanel(unittest.TestCase):
    def test_every_public_default_setting_is_represented(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        import importlib
        from unittest.mock import Mock
        from PySide6.QtWidgets import QApplication
        from src.task_settings_panel import TASK_SETTINGS

        app = QApplication.instance() or QApplication([])
        for name, schema in TASK_SETTINGS.items():
            task_class = getattr(importlib.import_module('src.tasks.' + name), name)
            task = task_class(Mock(), None)
            public_keys = {key for key in task.default_config if not key.startswith('_')}
            panel_keys = {field['key'] for field in schema['fields']}
            self.assertEqual(panel_keys, public_keys, name)

        from src.daily_training_panel import DailyTrainingOptions
        from src.tasks.AutoTrainingTask import AutoTrainingTask

        training = AutoTrainingTask(Mock(), None)
        public_keys = {key for key in training.default_config if not key.startswith('_')}
        options = DailyTrainingOptions(training.default_config)
        visible_keys = {
            'Training Dungeon Category', 'Training Mode', 'Training Runs',
            'Training Claim Multiplier', 'Training Reserved Stamina',
            'Training Combat Timeout (s)', 'Training Queue Enabled', 'Training Queue',
        }
        # One key per dungeon category stores the selected dungeon when that
        # category is chosen; DailyTrainingOptions edits exactly these keys.
        from src import training_options
        self.assertEqual(
            public_keys,
            visible_keys | {training_options.FOLLOW_GOAL}
            | set(training_options.PICKER_CATEGORIES),
        )
        self.assertEqual(options.category_combo.count(), len(training_options.TRAINING_DUNGEON_CATEGORIES))
        from src.ui_text import tr
        for index, category in enumerate(training_options.TRAINING_DUNGEON_CATEGORIES):
            self.assertEqual(
                options.category_combo.option_note(index),
                tr(*training_options.option_note(category)),
            )

    def test_every_training_dungeon_choice_has_a_plain_language_note(self):
        from src import training_options

        choices = [
            *training_options.TRAINING_DUNGEON_CATEGORIES,
            *training_options.GOAL_MATERIALS,
            *(
                dungeon
                for category in training_options.SUPPORTED_CATEGORIES
                for dungeon in training_options.dungeons_in(category)
            ),
        ]
        for choice in choices:
            note = training_options.option_note(choice)
            self.assertIsNotNone(note, choice)
            self.assertTrue(note[0] and note[1], choice)
        for category in training_options.SUPPORTED_CATEGORIES:
            notes = [
                training_options.option_note(dungeon)[0]
                for dungeon in training_options.dungeons_in(category)
            ]
            self.assertEqual(len(notes), len(set(notes)), category)
        self.assertIsNone(training_options.option_note(training_options.CHOOSE))
        self.assertIsNone(training_options.option_note(training_options.GOAL_CHOOSE))

    def test_training_option_notes_delegate_paints_and_measures(self):
        from PySide6.QtCore import QRect, Qt
        from PySide6.QtGui import QPainter, QPixmap
        from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionViewItem

        QApplication.instance() or QApplication([])
        from src.annotated_combo import AnnotatedComboBox, _OptionNoteDelegate
        from src.daily_training_panel import DailyTrainingOptions

        options = DailyTrainingOptions({})
        combo = options.category_combo
        self.assertIsInstance(combo, AnnotatedComboBox)
        delegate = combo.view().itemDelegate()
        self.assertIsInstance(delegate, _OptionNoteDelegate)

        index = combo.model().index(1, combo.modelColumn())
        self.assertTrue(combo.option_note(1))
        option = QStyleOptionViewItem()
        option.rect = QRect(0, 0, 360, 30)
        option.font = combo.font()
        for state in (QStyle.StateFlag.State_None, QStyle.StateFlag.State_Selected):
            option.state = state
            pixmap = QPixmap(option.rect.size())
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            try:
                delegate.paint(painter, option, index)
            finally:
                painter.end()
            self.assertFalse(pixmap.isNull())
            self.assertGreater(delegate.sizeHint(option, index).width(), 0)

    def test_builtin_tasks_use_compact_settings_from_run_tasks(self):
        script = textwrap.dedent(
            r"""
            import os
            from types import SimpleNamespace
            from PySide6.QtCore import QCoreApplication, Qt
            from PySide6.QtWidgets import QApplication

            os.environ['QT_QPA_PLATFORM'] = 'offscreen'
            app = QApplication.instance() or QApplication([])
            from ok import og
            from ok.ui.qt.common.config import Language, cfg
            from ok.ui.qt.tasks import tasks_page
            from src.task_ui_i18n import _uses_simplified_chinese
            from src.task_settings_panel import (
                TASK_SETTINGS, CompactTaskSettings, TrainingTaskSettings,
                TRAINING_SUMMARY_ZH, TRAINING_SUMMARY_EN, create_task_settings_panel,
            )
            from src import training_options
            from src.hover_help import HelpCue

            cfg.language = Language.CHINESE_SIMPLIFIED
            QCoreApplication.translate = staticmethod(lambda context, text, *args: text)
            og.app = SimpleNamespace(tr=lambda text: text)
            og.executor = SimpleNamespace(
                waiting_for_task=lambda task: None,
                global_config=SimpleNamespace(get_all_visible_configs=lambda: []),
            )
            import src.ui_polish as polish
            polish.install_ui_polish()
            assert tasks_page.TaskDetail is polish._task_detail_class()[0]

            class Config(dict):
                def __init__(self, values):
                    super().__init__(values)
                    self.defaults = dict(values)

                def has_user_config(self):
                    return True

                def get_default(self, key):
                    return self.defaults[key]

                def reset_to_default(self):
                    self.clear()
                    self.update(self.defaults)

            def make_task(name, defaults=None):
                Task = type(name, (), {})
                task = Task()
                values = defaults or {}
                task.name = name
                task.description = 'Long raw technical description that should not replace the task summary.'
                task.default_config = dict(values)
                task.config = Config(values)
                task.config_type = {}
                task.config_description = {}
                task.enabled = False
                task.running = False
                task.paused = False
                task.info = {}
                task.is_custom = False
                task.show_create_shortcut = False
                task.validate_config = lambda key, value: None
                return task

            def defaults_for(schema):
                result = {}
                for spec in schema['fields']:
                    key, kind = spec['key'], spec['kind']
                    if kind == 'bool':
                        result[key] = True
                    elif kind == 'enum':
                        result[key] = spec['options'][0][0]
                    elif kind == 'text':
                        result[key] = 'shift'
                    else:
                        value = (spec['minimum'] + spec['maximum']) / 2
                        result[key] = int(value) if kind == 'int' else value
                result.update({'Left': .1, 'Top': .1, 'Right': .9, 'Bottom': .9})
                return result

            # All ten direct Run -> Tasks built-ins use the compact task panel,
            # not the generic technical ConfigForm.
            assert set(TASK_SETTINGS) == {
                'AutoBattleTask', 'AutoCardGameTask', 'AutoCoffeeTask',
                'AutoCollectCluesTask', 'AutoDodgeTask', 'AutoEstateTask',
                'AutoHotelTask', 'AutoLoginTask', 'AutoRedeemCodeTask',
                'AutoResolveTask', 'AutoSkipStoryTask',
                'TaskProfileTask',
                'DailyAssistanceTask',
            }
            for name, schema in TASK_SETTINGS.items():
                assert schema['summary_zh'] and schema['summary_en']
                for spec in schema['fields']:
                    assert spec['zh'] and spec['en'] != spec['key'], (name, spec['key'])
                    for language in ('zh', 'en'):
                        tip = spec[f'tip_{language}']
                        assert tip, (
                            name, spec['key'], 'every setting needs its own help', language)
                        assert len(tip) <= 140 and '\n' not in tip, (
                            name, spec['key'], 'help must be one short definition', tip)
                        stop = '。' if language == 'zh' else '.'
                        assert tip.endswith(stop) and tip.count(stop) == 1, (
                            name, spec['key'], 'define only the field itself, not extra rules', tip)
                for language in ('zh', 'en'):
                    tips = [spec[f'tip_{language}'] for spec in schema['fields']]
                    assert len(tips) == len(set(tips)), (
                        name, 'settings must not share one help tip', language)
                task = make_task(name, defaults_for(schema))
                panel = create_task_settings_panel(task)
                assert type(panel) is CompactTaskSettings, name
                # The kit QSS only makes a scroll-area widget named
                # scrollContents transparent instead of the dark default fill.
                assert panel.objectName() == 'scrollContents', name
                assert panel.summary == schema['summary_zh']
                assert list(panel.controls) == [spec['key'] for spec in schema['fields']]
                panel_cues = panel.findChildren(HelpCue)
                assert len(panel_cues) == len(schema['fields']), name
                assert {cue.objectName(): cue.toolTip() for cue in panel_cues} == {
                    panel._object_name(spec['key']) + 'Help': spec['tip_zh']
                    for spec in schema['fields']
                }, name
                for spec in schema['fields']:
                    key, widget = spec['key'], panel.controls[spec['key']]
                    original = task.config[key]
                    changes = []
                    record_change = lambda: changes.append(True)
                    panel.value_changed.connect(record_change)
                    if spec['kind'] == 'bool':
                        widget.setChecked(not original)
                        expected = not original
                    elif spec['kind'] == 'enum':
                        widget.setCurrentIndex((widget.currentIndex() + 1) % widget.count())
                        expected = widget.currentData()
                    elif spec['kind'] == 'text':
                        widget.setText('ctrl')
                        widget.editingFinished.emit()
                        expected = 'ctrl'
                    else:
                        expected = spec['minimum'] if original != spec['minimum'] else spec['minimum'] + spec['step']
                        widget.setValue(expected)
                    assert task.config[key] == expected, (name, key, task.config[key], expected)
                    assert changes, (
                        name, key, 'editing must notify the reset button',
                        original, task.config[key], expected, widget.value(),
                    )
                    panel.value_changed.disconnect()
                    panel.update_config()
                    task.config.reset_to_default()

            # Editing refreshes the Reset button; confirming restores both the
            # config and every compact control. Cancelling keeps the edit.
            battle = make_task('AutoBattleTask', defaults_for(TASK_SETTINGS['AutoBattleTask']))
            detail = tasks_page.TaskDetail()
            detail.show_task(battle, False)
            panel = detail.task_settings
            assert type(panel) is CompactTaskSettings
            assert panel.parent() is detail.form_scroll.viewport()
            assert panel.objectName() == 'scrollContents'
            assert detail.form is None
            assert detail.description_label.text() == TASK_SETTINGS['AutoBattleTask']['summary_zh']
            assert not detail.description_label.isHidden()
            assert panel.note_label.isHidden()
            assert detail.title_label.toolTip() == ''
            assert detail.reset_button.isHidden()
            lock = panel.controls['Auto Lock']
            controller = app._ok_spa_hover_help
            assert controller._resolve(detail.title_label) is None
            assert controller._resolve(lock) is None
            assert lock.toolTip() == ''
            lock_help = next(
                field['tip_zh'] for field in TASK_SETTINGS['AutoBattleTask']['fields']
                if field['key'] == 'Auto Lock'
            )
            lock_cue = detail.findChild(HelpCue, 'taskSetting_auto_lockHelp')
            assert lock_cue is not None and lock_cue.toolTip() == lock_help
            assert controller._resolve(lock_cue)[0] is lock_cue
            lock.setChecked(False)
            assert battle.config['Auto Lock'] is False
            assert not detail.reset_button.isHidden(), 'compact edits must expose Reset'
            old_confirm = polish._confirm_dialog
            polish._confirm_dialog = lambda *args: False
            detail.reset_config()
            assert battle.config['Auto Lock'] is False
            polish._confirm_dialog = lambda *args: True
            try:
                detail.reset_config()
            finally:
                polish._confirm_dialog = old_confirm
            assert battle.config['Auto Lock'] is True
            assert panel.controls['Auto Lock'].isChecked()
            assert detail.reset_button.isHidden()

            # Invalid keyboard names are rejected through the task itself.
            dodge = make_task('AutoDodgeTask', defaults_for(TASK_SETTINGS['AutoDodgeTask']))
            dodge.validate_config = lambda key, value: 'Unsupported key' if value == 'bad' else None
            dodge_panel = create_task_settings_panel(dodge)
            key_edit = dodge_panel.controls['Dodge Key']
            key_edit.setText('bad')
            key_edit.editingFinished.emit()
            assert dodge.config['Dodge Key'] == 'shift'
            assert key_edit.text() == 'shift'
            key_edit.setText('ctrl')
            key_edit.editingFinished.emit()
            assert dodge.config['Dodge Key'] == 'ctrl'

            # Clearing the selected task must not keep a deleted old panel alive;
            # reopening and falling back to a custom task both keep working.
            detail.show_task(None, False)
            assert detail.task_settings is None and detail.form is None
            detail.show_task(battle, False)
            assert type(detail.task_settings) is CompactTaskSettings
            custom = make_task('DemoTask', {'count': 1})
            custom.config_description = {
                'count': 'Technical detail that belongs on hover, not in the form.'
            }
            detail.show_task(custom, False)
            assert detail.task_settings is None and detail.form is not None
            generic_editor = detail.form.config_widgets[0]
            assert generic_editor.description_label.isHidden()
            generic_cue = generic_editor._ok_spa_help_cue
            assert 'Technical detail that belongs on hover' in generic_cue.toolTip()
            assert generic_editor.title_label.toolTip() == ''
            assert generic_editor.control.toolTip() == ''
            assert not detail.description_label.isHidden()
            assert 'Long raw technical description' in detail.description_label.text()
            assert detail.title_label.toolTip() == ''

            # AutoTrainingTask uses the exact same training control as Daily
            # Tasks, enabled for editing here and reloadable after Reset.
            category = training_options.SUPPORTED_CATEGORIES[0]
            assert category in training_options.SUPPORTED_CATEGORIES
            dungeon = training_options.dungeons_in(category)[0]
            train_defaults = {
                training_options.TRAINING_DUNGEON_CATEGORY: category,
                category: dungeon,
                'Training Mode': 'Fixed Number of Runs',
                'Training Runs': 4,
                'Training Claim Multiplier': '2x',
                'Training Reserved Stamina': 30,
                'Training Combat Timeout (s)': 300.0,
                'Training Queue Enabled': False,
                'Training Queue': [],
            }
            training = make_task('AutoTrainingTask', train_defaults)
            detail.show_task(training, False)
            settings = detail.task_settings
            assert type(settings) is TrainingTaskSettings
            assert settings.parent() is detail.form_scroll.viewport()
            assert settings.objectName() == 'scrollContents'
            assert detail.form is None
            assert detail.description_label.text() == TRAINING_SUMMARY_ZH
            assert not detail.description_label.isHidden()
            assert settings.options.note.isHidden()
            options = settings.options
            assert detail.title_label.toolTip() == ''
            assert options.category_combo.toolTip() == ''
            assert controller._resolve(options.category_combo) is None
            training_cues = settings.findChildren(HelpCue)
            assert len(training_cues) == 9
            training_help = {cue.objectName(): cue.toolTip() for cue in training_cues}
            assert training_help == {
                'trainingDungeonCategoryHelp': '要挑战的历练副本分类。',
                'trainingDungeonHelp': '当前分类中要挑战的具体副本。选择「跟随培养目标刷取」时，这里改为选择培养目标页上的材料分类。',
                'trainingModeHelp': '历练的结束方式：刷到体力不足，或完成固定轮数。',
                'trainingRunsHelp': '固定轮数模式下要完成的历练轮数。',
                'trainingMultiplierHelp': '领取历练奖励时的倍率：自动、单倍或双倍。',
                'trainingReserveHelp': '保留不参与历练的精力（0–240）。大于 0 时每场结算后不点「再来一次」，而是退回世界界面并重新进入历练列表读取实际余额，再决定是否继续；余额等于预留值时不入场。0 表示保持原有行为。',
                'trainingTimeoutHelp': '单场战斗的超时时间（秒）。',
                'trainingQueueEnabledHelp': '按顺序执行多个历练条目。开启后，上方的副本分类、具体副本、模式和目标轮数不参与队列；领奖倍率、预留精力与战斗超时对整队生效。某项未按计划完成、扣费待人工核对、窗口失焦或手动停止时，整队停止。',
                'trainingQueueListHelp': '按顺序编辑队列条目。每条包含分类、副本与 1–8 场，最多 8 条，可以重复添加。整队共用同一份精力预算与预留；结果不明或余额不够开下一场时停止。无法直达且尚未发出任何输入时，按返回键返回世界并尝试下一条。',
            }
            assert all(cue.accessibleName() == cue.toolTip() for cue in training_cues)
            assert all(controller._resolve(cue)[0] is cue for cue in training_cues)
            base_tips = [cue.toolTip() for cue in training_cues]
            options.set_editing_enabled(False, '任务运行时计划已锁定；停止后可调整下一轮。')
            assert all(
                base in cue.toolTip() and '任务运行时计划已锁定' in cue.toolTip()
                for cue, base in zip(training_cues, base_tips)
            )
            options.set_editing_enabled(True)
            assert [cue.toolTip() for cue in training_cues] == base_tips
            assert options.runs_input.isEnabled() and options.mode_combo.isEnabled()
            assert options.category_combo.currentText() == category
            assert options.dungeon_combo.currentText() == dungeon
            assert options.mode_combo.currentData() == 'Fixed Number of Runs'
            assert options.runs_input.value() == 4
            assert options.multiplier_combo.currentData() == '2x'
            assert options.reserve_input.value() == 30
            changes = []
            record_change = lambda: changes.append(True)
            settings.value_changed.connect(record_change)
            options.runs_input.setValue(7)
            assert training.config['Training Runs'] == 7 and changes
            assert detail.reset_button.isVisible() or not detail.reset_button.isHidden()
            training.config.reset_to_default()
            settings.update_config()
            assert options.runs_input.value() == 4
            settings.value_changed.disconnect()

            # English UI gets English labels, summaries and prompts rather than
            # config keys or Chinese descriptions.
            cfg.language = Language.ENGLISH
            english = create_task_settings_panel(
                make_task('AutoCoffeeTask', defaults_for(TASK_SETTINGS['AutoCoffeeTask']))
            )
            assert english.summary == TASK_SETTINGS['AutoCoffeeTask']['summary_en']
            assert english.note_label.text() == TASK_SETTINGS['AutoCoffeeTask']['note_en']
            assert english.note_label.isHidden()
            coffee_help = next(
                field['tip_en'] for field in TASK_SETTINGS['AutoCoffeeTask']['fields']
                if field['key'] == 'Mode'
            )
            coffee_cue = english.findChild(HelpCue, 'taskSetting_modeHelp')
            assert coffee_cue is not None and coffee_cue.toolTip() == coffee_help
            assert english.controls['Mode'].toolTip() == ''
            assert english.controls['Mode'].itemText(0) == 'Daily'
            assert english.controls['Mode'].accessibleName() == 'Shop mode'
            training_panel = create_task_settings_panel(training)
            assert training_panel.summary == TRAINING_SUMMARY_EN
            assert training_panel.options.mode_combo.itemText(0) == 'Until stamina runs out'
            english_training = {
                cue.objectName(): cue.toolTip()
                for cue in training_panel.findChildren(HelpCue)
            }
            assert english_training == {
                'trainingDungeonCategoryHelp': 'Training dungeon category.',
                'trainingDungeonHelp': 'Dungeon to clear in the selected category. With 跟随培养目标刷取 selected, this row picks the material category shown on the training-goal page instead.',
                'trainingModeHelp': 'How training ends: until stamina runs out or after a fixed number of runs.',
                'trainingRunsHelp': 'Number of runs to complete in Fixed number of runs mode.',
                'trainingMultiplierHelp': 'Reward claim multiplier: Auto, 1×, or 2×.',
                'trainingReserveHelp': 'Stamina kept out of training (0–240). When above zero, each verified receipt exits through the world HUD and re-reads the actual balance from the training list instead of using Retry. A balance equal to the reserve never enters. 0 keeps the previous behaviour.',
                'trainingTimeoutHelp': 'Timeout for one battle, in seconds.',
                'trainingQueueEnabledHelp': 'Run several training entries in order. When enabled, the category, dungeon, mode and run count above do not apply to the queue; the reward multiplier, reserved stamina and combat timeout apply to the whole queue. The queue stops when an entry does not finish as requested, a claim needs manual review, focus is lost or the task is stopped.',
                'trainingQueueListHelp': 'Edit the ordered queue entries. Each entry is a category, a dungeon and 1–8 runs; up to 8 entries are allowed and duplicates are fine. Every entry shares the same stamina budget and reserve; the queue stops when a result is uncertain or the balance cannot pay for another run. A dungeon that cannot be entered directly is closed with the Back key and skipped only while no input has been sent for it.',
            }
            print('TASK_SETTINGS_OK')
            """
        )
        env = os.environ.copy()
        env['QT_QPA_PLATFORM'] = 'offscreen'
        env['PYTHONIOENCODING'] = 'utf-8'
        result = subprocess.run(
            [sys.executable, '-c', script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=90,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + '\n' + result.stderr)
        self.assertIn('TASK_SETTINGS_OK', result.stdout)


if __name__ == '__main__':
    unittest.main()
