import importlib.util
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path

from src import update_versions as uv


ROOT = Path(__file__).resolve().parents[1]


def load_next_tag():
    path = ROOT / '.agents' / 'skills' / 'deploy' / 'scripts' / 'next_tag.py'
    spec = importlib.util.spec_from_file_location('next_tag_for_tests', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@contextmanager
def patched_updater():
    """Install the updater patches for one test and restore every member."""
    import pyappify
    from pyappify import package_update, versions

    members = (
        (pyappify, 'is_greater_version'),
        (versions, 'is_greater_version'),
        (versions, 'sort_version_tags'),
        (package_update, 'is_greater_version'),
        (package_update, 'sort_version_tags'),
        (package_update, 'get_version_list'),
        (package_update, '_mirrorchyan_versions'),
        (package_update, '_mirrorchyan_query'),
        (package_update, '_package_plan'),
    )
    originals = [(obj, name, getattr(obj, name)) for obj, name in members]
    saved_originals = {
        name: getattr(uv, name)
        for name in (
            '_original_package_version_list',
            '_original_mirrorchyan_versions',
            '_original_mirrorchyan_query',
            '_original_package_plan',
        )
    }
    was_installed = uv._installed
    try:
        uv._installed = False
        if not uv.install_update_versions():
            raise AssertionError('install_update_versions returned False')
        yield package_update
    finally:
        for obj, name, original in originals:
            setattr(obj, name, original)
        for name, value in saved_originals.items():
            setattr(uv, name, value)
        uv._installed = was_installed


class TestAppendedBetaOrder(unittest.TestCase):
    def test_beta_builds_precede_their_stable_base(self):
        chain = ['v0.14', 'v0.15beta1', 'v0.15beta2', 'v0.15beta10', 'v0.15', 'v0.16beta1', 'v0.16']
        for older, newer in zip(chain, chain[1:]):
            self.assertTrue(uv.is_greater_version(newer, older), f'{newer} should be newer than {older}')
            self.assertFalse(uv.is_greater_version(older, newer), f'{older} should be older than {newer}')
        self.assertFalse(uv.is_greater_version('v1.0.1beta1', 'v1.0.1'))
        self.assertTrue(uv.is_greater_version('v1.0.1', 'v1.0.1beta1'))
        self.assertTrue(uv.is_greater_version('v1.0.2beta1', 'v1.0.1'))

    def test_legacy_prereleases_still_sort_before_their_base(self):
        self.assertTrue(uv.is_greater_version('v0.1.4-beta.1', 'v0.1.3'))
        self.assertTrue(uv.is_greater_version('v0.1.4-beta.2', 'v0.1.4-beta.1'))
        self.assertTrue(uv.is_greater_version('v0.1.4', 'v0.1.4-beta.1'))
        self.assertTrue(uv.is_greater_version('v0.15', 'v0.1.4-beta.1'))

    def test_equal_versions_are_not_greater_and_garbage_is_rejected(self):
        self.assertFalse(uv.is_greater_version('v0.15', '0.15'))
        self.assertFalse(uv.is_greater_version('v0.15beta1', '0.15beta01'))
        for invalid in ('', None, 'latest', 'not-a-version', 15):
            self.assertFalse(uv.is_greater_version(invalid, 'v0.15'))
            self.assertFalse(uv.is_greater_version('v0.15beta1', invalid))

    def test_sort_puts_each_release_after_its_test_builds(self):
        tags = ['v0.15', 'v0.15beta2', 'v0.15beta10', 'v0.15beta1', 'v0.16beta1', 'v0.16', 'notes']
        self.assertEqual(
            uv.sort_version_tags(tags),
            ['v0.16', 'v0.16beta1', 'v0.15', 'v0.15beta10', 'v0.15beta2', 'v0.15beta1'],
        )

    def test_install_patches_pyappify_relation_and_entry_order(self):
        import pyappify
        from pyappify import package_update, versions

        names = (
            (pyappify, 'is_greater_version'),
            (versions, 'is_greater_version'),
            (versions, 'sort_version_tags'),
            (package_update, 'is_greater_version'),
            (package_update, 'sort_version_tags'),
            (package_update, 'get_version_list'),
            (package_update, '_mirrorchyan_versions'),
            (package_update, '_mirrorchyan_query'),
            (package_update, '_package_plan'),
        )
        originals = [(obj, name, getattr(obj, name)) for obj, name in names]
        was_installed = uv._installed
        try:
            uv._installed = False
            uv.install_update_versions()
            self.assertEqual(package_update._relation('v0.15beta1', 'v0.15'), 'older')
            self.assertEqual(package_update._relation('v0.15', 'v0.15beta1'), 'newer')
            self.assertEqual(package_update._relation('v0.15beta2', 'v0.15beta1'), 'newer')
            self.assertEqual(package_update._relation('v0.15beta1', 'v0.15beta1'), 'current')
            notes = {
                'v0.15': ['stable'],
                'v0.15beta1': ['first test'],
                'v0.15beta2': ['second test'],
                'v0.15beta10': ['tenth test'],
                'v0.16beta1': ['next line test'],
            }
            entries = package_update._entries(notes, 'v0.15', 10)
            self.assertEqual(
                [entry['version'] for entry in entries],
                ['v0.16beta1', 'v0.15', 'v0.15beta10', 'v0.15beta2', 'v0.15beta1'],
            )
            by_version = {entry['version']: entry['relation'] for entry in entries}
            self.assertEqual(by_version['v0.15'], 'current')
            self.assertEqual(by_version['v0.15beta1'], 'older')
            self.assertEqual(by_version['v0.15beta10'], 'older')
            self.assertEqual(by_version['v0.16beta1'], 'newer')
            beta_entries = package_update._entries(notes, 'v0.15beta1', 10)
            beta_by_version = {entry['version']: entry['relation'] for entry in beta_entries}
            self.assertEqual(beta_by_version['v0.15'], 'newer')
            self.assertEqual(beta_by_version['v0.15beta2'], 'newer')
            self.assertEqual(beta_by_version['v0.15beta10'], 'newer')
            self.assertEqual(beta_by_version['v0.16beta1'], 'newer')
            available = [
                entry['version'] for entry in beta_entries
                if entry.get('kind') == 'tag' and beta_by_version[entry['version']] in ('newer', 'current')
            ]
            self.assertEqual(available, ['v0.16beta1', 'v0.15', 'v0.15beta10', 'v0.15beta2', 'v0.15beta1'])
            self.assertEqual(versions.version_tag_key('v0.15beta1')[4], 2)
            self.assertFalse(versions.is_release_version('v0.15beta1'))
            self.assertTrue(versions.is_release_version('v0.15'))
        finally:
            for obj, name, original in originals:
                setattr(obj, name, original)
            uv._installed = was_installed

    def test_packaged_mirrorchyan_listing_merges_beta_only_when_requested(self):
        calls = []

        def fake_query(source, package, current_version, cdk, timeout):
            channel = source.get('channel') or 'stable'
            calls.append(channel)
            if channel == 'beta':
                return {'version_name': 'v1.0.1beta1', 'release_note': 'test build'}
            return {'version_name': 'v1.0.0', 'release_note': 'stable'}

        with patched_updater() as package_update:
            saved_query = uv._original_mirrorchyan_query
            uv._original_mirrorchyan_query = fake_query
            try:
                source = {'type': 'mirrorchyan', 'rid': 'yiboTvT_ok-spa', 'os': 'win'}
                token = uv._beta_listing.set(False)
                try:
                    notes = package_update._mirrorchyan_versions(source, {}, 'v1.0.0', 'app', 5)
                finally:
                    uv._beta_listing.reset(token)
                self.assertEqual(calls, ['stable'])
                self.assertEqual(set(notes), {'v1.0.0'})

                calls.clear()
                token = uv._beta_listing.set(True)
                try:
                    notes = package_update._mirrorchyan_versions(source, {}, 'v1.0.0', 'app', 5)
                finally:
                    uv._beta_listing.reset(token)
                self.assertEqual(calls, ['stable', 'beta'])
                self.assertEqual(set(notes), {'v1.0.0', 'v1.0.1beta1'})
            finally:
                uv._original_mirrorchyan_query = saved_query

    def test_packaged_listing_wrapper_forwards_beta_choice(self):
        seen = []

        def fake_list(number_versions=10, release_only=True, timeout=120, exit_event=None):
            seen.append((number_versions, release_only, timeout, exit_event, uv._beta_listing.get()))
            return ['entries']

        with patched_updater() as package_update:
            saved_list = uv._original_package_version_list
            uv._original_package_version_list = fake_list
            try:
                self.assertEqual(package_update.get_version_list(3, False, timeout=7), ['entries'])
                self.assertEqual(package_update.get_version_list(4, True, timeout=8), ['entries'])
            finally:
                uv._original_package_version_list = saved_list
        self.assertEqual(seen, [(3, False, 7, None, True), (4, True, 8, None, False)])

    def test_packaged_download_uses_beta_channel_for_test_target(self):
        calls = []

        def fake_query(source, package, current_version, cdk, timeout):
            channel = source.get('channel') or 'stable'
            calls.append(channel)
            version = 'v1.0.1beta1' if channel == 'beta' else 'v1.0.0'
            return {'version_name': version, 'release_note': channel}

        def fake_plan(app_dir, package, version, timeout):
            source = {'type': 'mirrorchyan', 'rid': 'yiboTvT_ok-spa', 'os': 'win'}
            data = package_update._mirrorchyan_query(source, package, 'v1.0.0', 'cdk', timeout)
            return [(data['version_name'], calls[-1])], []

        with patched_updater() as package_update:
            saved_query = uv._original_mirrorchyan_query
            saved_plan = uv._original_package_plan
            uv._original_mirrorchyan_query = fake_query
            uv._original_package_plan = fake_plan
            try:
                plan, _notes = package_update._package_plan('app', {}, 'v1.0.1beta1', 5)
                self.assertEqual(plan, [('v1.0.1beta1', 'beta')])
                plan, _notes = package_update._package_plan('app', {}, 'v1.0.0', 5)
                self.assertEqual(plan, [('v1.0.0', 'stable')])
            finally:
                uv._original_mirrorchyan_query = saved_query
                uv._original_package_plan = saved_plan
        self.assertEqual(calls, ['beta', 'stable'])


class TestNextTag(unittest.TestCase):
    def setUp(self):
        self.next_tag = load_next_tag()

    def test_beta_keeps_latest_stable_number_and_increments(self):
        tags = ['v0.1.0', 'v0.1.2', 'v0.1.3', 'v0.1.4-beta.1', 'v0.15']
        self.assertEqual(self.next_tag.next_tag('beta', tags), 'v0.15beta1')
        self.assertEqual(self.next_tag.next_tag('beta', tags + ['v0.15beta1']), 'v0.15beta2')
        self.assertEqual(
            self.next_tag.next_tag('beta', tags + ['v0.15beta1', 'v0.15beta2', 'v0.15beta9']),
            'v0.15beta10',
        )

    def test_age_of_beta_does_not_bump_the_base_version(self):
        tags = ['v0.15', 'v0.15beta1', 'v0.15beta2', 'v0.17beta5']
        self.assertEqual(self.next_tag.next_tag('beta', tags), 'v0.15beta3')

    def test_three_part_stable_tags_are_supported_too(self):
        self.assertEqual(self.next_tag.next_tag('beta', ['v0.1.5']), 'v0.1.5beta1')
        self.assertEqual(self.next_tag.next_tag('beta', ['v0.1.5', 'v0.1.5beta1']), 'v0.1.5beta2')
        self.assertEqual(self.next_tag.next_tag('release', ['v0.1.5beta2', 'v0.1.5']), 'v0.1.6')

    def test_next_release_uses_the_stable_format(self):
        self.assertEqual(self.next_tag.next_tag('release', ['v0.15', 'v0.15beta3']), 'v0.16')
        self.assertEqual(self.next_tag.next_tag('release', ['v0.15beta3', 'v0.16']), 'v0.17')

    def test_stable_tag_is_required(self):
        with self.assertRaises(ValueError):
            self.next_tag.next_tag('beta', ['v0.15beta1', 'v0.1.4-beta.1'])


if __name__ == '__main__':
    unittest.main()
