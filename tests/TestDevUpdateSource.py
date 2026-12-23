import os
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import Mock, patch

from src import dev_update_source as dev

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeConfig(dict):
    def __init__(self):
        super().__init__({dev.KEY_SOURCE: '', dev.KEY_CDK: ''})


class TestDevUpdateSource(unittest.TestCase):
    def setUp(self):
        self.fake_config = FakeConfig()
        dev._storage = self.fake_config
        dev._rid = 'yiboTvT_ok-spa'
        env = patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(dev.CDK_ENV, None)

    def tearDown(self):
        dev._installed = False
        dev._github_version_list = None
        dev._original_setup_mirrorchyan = None
        dev._rid = ''
        dev._storage = None

    def test_sources_follow_cdk_presence_and_ignore_manual_choice(self):
        info = dev.get_update_sources()
        self.assertEqual(info, {
            'sources': ['github', 'mirrorchyan'],
            'selected': 'github',
            'chosen': False,
            'has_mirrorchyan_cdk': False,
            'mirrorchyan_rid': 'yiboTvT_ok-spa',
        })

        self.assertEqual(dev.set_update_source('MirrorChyan')['selected'], 'github')
        self.assertEqual(dev.get_update_sources()['selected'], 'github')
        self.assertFalse(dev.get_update_sources()['chosen'])
        self.assertEqual(self.fake_config[dev.KEY_SOURCE], '')
        with self.assertRaises(ValueError):
            dev.set_update_source('http')
        self.assertEqual(dev.set_update_source('')['selected'], 'github')
        dev.set_mirrorchyan_cdk('saved-cdk')
        self.assertEqual(dev.get_update_sources()['selected'], 'mirrorchyan')
        dev.set_update_source('github')
        self.assertEqual(dev.get_update_sources()['selected'], 'mirrorchyan')
        dev.set_mirrorchyan_cdk('')
        self.assertEqual(dev.get_update_sources()['selected'], 'github')

    def test_cdk_environment_selects_mirror_without_logging_cdk(self):
        os.environ[dev.CDK_ENV] = 'secret-cdk'
        info = dev.get_update_sources()
        self.assertEqual(info['selected'], 'mirrorchyan')
        self.assertTrue(info['has_mirrorchyan_cdk'])
        self.assertNotIn('secret-cdk', repr(info))

        del os.environ[dev.CDK_ENV]
        info = dev.get_update_sources()
        self.assertFalse(info['has_mirrorchyan_cdk'])
        self.assertEqual(info['selected'], 'github')
        dev.set_mirrorchyan_cdk('  saved-cdk  ')
        self.assertEqual(self.fake_config[dev.KEY_CDK], 'saved-cdk')
        info = dev.get_update_sources()
        self.assertTrue(info['has_mirrorchyan_cdk'])
        self.assertEqual(info['selected'], 'mirrorchyan')
        dev.set_mirrorchyan_cdk('')
        self.assertEqual(self.fake_config[dev.KEY_CDK], '')
        self.assertEqual(dev.get_update_sources()['selected'], 'github')

    def test_cdk_check_uses_windows_source_and_handles_validation_results(self):
        import pyappify
        from pyappify import package_update
        with patch.object(package_update, '_mirrorchyan_query',
                          return_value={'version_name': 'v0.15.4', 'cdk_expired_time': 123}) as query, \
                patch.object(pyappify, 'app_version', 'v0.15.4'):
            outcome = dev.check_mirrorchyan_cdk('  test-cdk  ', timeout=10)
        self.assertEqual(outcome, {'valid': True, 'code': 0, 'message': '', 'expires_at': 123})
        query.assert_called_once_with(
            {'type': 'mirrorchyan', 'rid': 'yiboTvT_ok-spa', 'os': 'win'},
            {}, 'v0.15.4', 'test-cdk', 10,
        )

        rejection = package_update.MirrorChyanError(7002, 'invalid CDK')
        with patch.object(package_update, '_mirrorchyan_query', side_effect=rejection):
            self.assertEqual(dev.check_mirrorchyan_cdk('bad-cdk'), {
                'valid': False,
                'code': 7002,
                'message': package_update.MIRRORCHYAN_ERRORS[7002],
                'expires_at': None,
            })
        with patch.object(package_update, '_mirrorchyan_query',
                          side_effect=package_update.MirrorChyanError(8001, 'not found')):
            with self.assertRaises(package_update.MirrorChyanError):
                dev.check_mirrorchyan_cdk('test-cdk')
        with self.assertRaises(ValueError):
            dev.check_mirrorchyan_cdk('   ')

    def test_mirror_version_query_uses_packaged_coordinates_and_no_cdk(self):
        import pyappify
        from pyappify import package_update
        response = {'version_name': 'v0.15.4', 'release_note': '### Added\n- 新的更新源\n* 修复问题'}
        with patch.object(package_update, '_mirrorchyan_query', return_value=response) as query, \
                patch.object(pyappify, 'app_version', 'v0.15.4'):
            entries = dev._mirrorchyan_version_list(timeout=9)
        query.assert_called_once_with(
            {'type': 'mirrorchyan', 'rid': 'yiboTvT_ok-spa', 'os': 'win'},
            {}, 'v0.15.4', '', 9,
        )
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['version'], 'v0.15.4')
        self.assertEqual(entries[0]['relation'], 'current')
        self.assertEqual(entries[0]['update_note'], ['新的更新源', '修复问题'])

    def test_mirror_version_query_keeps_current_checkout_version_when_ahead(self):
        import pyappify
        from pyappify import package_update
        with patch.object(package_update, '_mirrorchyan_query',
                          return_value={'version_name': 'v0.15.3', 'release_note': 'hello'}), \
                patch.object(pyappify, 'app_version', 'v0.15.4'):
            entries = dev._mirrorchyan_version_list()
        self.assertEqual([entry['version'] for entry in entries], ['v0.15.4', 'v0.15.3'])
        self.assertEqual(entries[0]['relation'], 'current')
        self.assertEqual(entries[1]['relation'], 'older')

    def test_mirror_version_query_checks_beta_channel_for_test_versions(self):
        import pyappify
        from pyappify import package_update
        responses = {
            None: {'version_name': 'v1.0.0', 'release_note': 'stable'},
            'beta': {'version_name': 'v1.0.1beta1', 'release_note': 'test build'},
        }
        from src import update_versions as uv
        with patch.object(package_update, '_mirrorchyan_query',
                          side_effect=lambda source, *args: responses[source.get('channel')]) as query, \
                patch.object(package_update, 'is_greater_version', uv.is_greater_version), \
                patch.object(package_update, 'sort_version_tags', uv.sort_version_tags), \
                patch.object(pyappify, 'app_version', 'v1.0.0'):
            entries = dev._mirrorchyan_version_list(release_only=False)
        self.assertEqual([call.args[0].get('channel') for call in query.call_args_list], [None, 'beta'])
        self.assertEqual([entry['version'] for entry in entries], ['v1.0.1beta1', 'v1.0.0'])
        self.assertEqual(entries[0]['relation'], 'newer')

    def test_mirror_selection_routes_listing_and_failure_falls_back(self):
        dev.set_mirrorchyan_cdk('saved-cdk')
        dev._github_version_list = Mock(return_value=['git-entry'])
        with patch.object(dev, '_mirrorchyan_version_list', return_value=['mirror-entry']) as mirror:
            self.assertEqual(dev._dev_get_version_list(number_versions=3, release_only=False, timeout=7),
                             ['mirror-entry'])
        mirror.assert_called_once_with(3, 7, None, False)
        dev._github_version_list.assert_not_called()

        with patch.object(dev, '_mirrorchyan_version_list', side_effect=RuntimeError('offline')):
            self.assertEqual(dev._dev_get_version_list(number_versions=3, release_only=False, timeout=7),
                             ['git-entry'])
        dev._github_version_list.assert_called_once_with(
            number_versions=3, release_only=False, timeout=7, exit_event=None,
        )

        dev.set_mirrorchyan_cdk('')
        with patch.object(dev, '_mirrorchyan_version_list') as mirror:
            dev._dev_get_version_list()
        mirror.assert_not_called()

    def test_install_patches_checkout_ui_but_leaves_package_gate_alone(self):
        # Keep Qt out of this process: TestMain later needs a fresh QApplication,
        # and ok-script's theme singleton cannot be rebuilt after shutdown.
        script = textwrap.dedent("""
            import pyappify
            from PySide6.QtWidgets import QApplication
            from ok.ui.qt.about import AboutTab as about_tab_ui
            from ok.ui.qt.about import MirrorChyan as mirror_ui
            from src import dev_update_source as dev

            app = QApplication([])
            api_names = ('get_update_sources', 'set_update_source', 'set_mirrorchyan_cdk',
                         'set_mirrorchyan_rid', 'check_mirrorchyan_cdk', 'get_version_list')
            saved_api = {name: pyappify.__dict__[name] for name in api_names if name in pyappify.__dict__}
            saved_setup = mirror_ui.setup_mirrorchyan
            saved_about_setup = about_tab_ui.setup_mirrorchyan
            saved_package_check = pyappify.is_package_install
            card = None
            try:
                pyappify.is_package_install = lambda: False
                dev._storage = {dev.KEY_SOURCE: '', dev.KEY_CDK: ''}
                dev._rid = ''
                assert dev.install_dev_update_source('yiboTvT_ok-spa')
                assert callable(pyappify.get_update_sources)
                assert not pyappify.is_package_install()
                info = mirror_ui.setup_mirrorchyan({'mirrorchyan_rid': 'yiboTvT_ok-spa'}, pyappify)
                assert info['selected'] == 'github', info
                assert info['sources'] == ['github', 'mirrorchyan'], info
                assert about_tab_ui.setup_mirrorchyan is mirror_ui.setup_mirrorchyan
                card = mirror_ui.MirrorChyanCard({'mirrorchyan_rid': 'yiboTvT_ok-spa'}, pyappify, info)
                assert [card.source_combo.itemText(i) for i in range(card.source_combo.count())] == [
                    'GitHub', 'MirrorChyan']
                assert card.cdk_edit.placeholderText() == 'MirrorChyan CD-KEY'
                card.source_combo.setCurrentIndex(1)
                assert dev.get_update_sources()['selected'] == 'github'
                dev.set_mirrorchyan_cdk('saved-cdk')
                card.refresh()
                assert card.selected_source() == 'mirrorchyan'
                assert not card.source_combo.isHidden()
                dev.set_mirrorchyan_cdk('')
                card.refresh()
                assert card.selected_source() == 'github'
            finally:
                if card is not None:
                    card.deleteLater()
                    app.processEvents()
                pyappify.is_package_install = saved_package_check
                mirror_ui.setup_mirrorchyan = saved_setup
                about_tab_ui.setup_mirrorchyan = saved_about_setup
                for name in api_names:
                    if name in saved_api:
                        setattr(pyappify, name, saved_api[name])
                    elif name in pyappify.__dict__:
                        delattr(pyappify, name)
        """)
        env = os.environ.copy()
        env['QT_QPA_PLATFORM'] = 'offscreen'
        env.pop(dev.CDK_ENV, None)
        result = subprocess.run(
            [sys.executable, '-c', script], cwd=ROOT, env=env, capture_output=True,
            text=True, encoding='utf-8', errors='replace', timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_install_skips_package_install(self):
        import pyappify
        with patch.object(pyappify, 'is_package_install', return_value=True):
            self.assertFalse(dev.install_dev_update_source('yiboTvT_ok-spa'))
        self.assertFalse(dev._installed)


if __name__ == '__main__':
    unittest.main()
