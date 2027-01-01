"""Distribution and archive schema upgrade tests."""
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_helpers import V3Base, relay, flow


ROOT = Path(__file__).resolve().parents[1]


class TestSkillDistribution(V3Base):
    def test_recipe_install_includes_plugin_and_self_check(self):
        root = self.init()
        info = flow.install_deepseek_harness(root)
        self.assertTrue(info['self_check']['ok'])
        skill_dir = Path(info['skill_dir'])
        self.assertTrue((skill_dir / 'dsh-plugin' / 'project-relay-hooks' / 'index.js').is_file())
        self.assertTrue((skill_dir / 'dsh-plugin' / 'project-relay-hooks' / 'package.json').is_file())

    def test_plugin_source_uses_pip_user_data_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_scripts = root / 'site-packages' / 'scripts'
            fake_scripts.mkdir(parents=True)
            user_data = root / 'user-data'
            plugin = user_data / 'share' / 'project-relay' / 'dsh-plugin' / 'project-relay-hooks'
            plugin.mkdir(parents=True)

            def fake_get_path(key, scheme=None):
                return str(user_data) if scheme else str(root / 'prefix')

            with mock.patch.object(flow, '_HERE', fake_scripts), \
                    mock.patch.object(flow.sysconfig, 'get_path', side_effect=fake_get_path):
                self.assertEqual(plugin.resolve(), flow._plugin_hook_source().resolve())

    def test_plugin_source_resolves_from_plugin_root_layout(self):
        """Running scripts/ from inside the plugin bundle must find the plugin root.

        <plugin>/scripts/relay.py has _HERE.parent == <plugin>, so nesting
        'dsh-plugin/project-relay-hooks' again points at a path that does not
        exist and the recipe install copied no plugin at all.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = root / 'project-relay-hooks'
            scripts = plugin / 'scripts'
            scripts.mkdir(parents=True)
            (plugin / 'package.json').write_text('{}', encoding='utf-8')

            with mock.patch.object(flow, '_HERE', scripts),                     mock.patch.object(flow, '_data_roots', return_value=[]):
                self.assertEqual(plugin.resolve(), flow._plugin_hook_source().resolve())

    def test_copy_skill_payload_reads_pip_data_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_scripts = root / 'site-packages' / 'scripts'
            fake_scripts.mkdir(parents=True)
            fake_engine = fake_scripts.parent / 'project_relay_data'
            # Simulate pip layout where scripts are py-modules and refs live in data-files.
            real_scripts = Path(flow.__file__).resolve().parent
            for name in flow._SKILL_SCRIPT_FILES:
                (fake_scripts / name).write_bytes((real_scripts / name).read_bytes())
            data_root = root / 'data'
            refs = data_root / 'share' / 'project-relay' / 'references'
            refs.mkdir(parents=True)
            (refs / 'v2-flow.md').write_text('# flow ref\n', encoding='utf-8')
            plugin = data_root / 'share' / 'project-relay' / 'dsh-plugin' / 'project-relay-hooks'
            plugin.mkdir(parents=True)
            (plugin / 'package.json').write_text('{}', encoding='utf-8')
            target = root / 'skill'

            def fake_get_path(key, scheme=None):
                return str(data_root)

            with mock.patch.object(flow, '_HERE', fake_scripts), \
                    mock.patch.object(flow, 'RELAY_SKILL_TEXT', '---\nname: project-relay\n---\n'), \
                    mock.patch.object(flow.relay, 'TEMPLATES_DIR', real_scripts.parent / 'assets' / 'template-v2'), \
                    mock.patch.object(flow.sysconfig, 'get_path', side_effect=fake_get_path):
                flow._copy_skill_payload(target)
            self.assertEqual('# flow ref\n',
                             (target / 'references' / 'v2-flow.md').read_text(encoding='utf-8'))

    def test_init_repair_refreshes_manifest_after_schema_upgrade(self):
        root = self.init()
        store = self.store_dir(root)
        path = store / 'project.json'
        project = json.loads(path.read_text(encoding='utf-8'))
        project.pop('schema_version', None)
        path.write_text(json.dumps(project), encoding='utf-8')
        relay.update_checksum_manifest(store)
        relay.init(root)
        _present, mismatches = relay.verify_checksum_manifest(store)
        self.assertEqual([], mismatches)

    def test_project_upgrade_stamps_schema_version(self):
        root = self.init()
        path = self.store_dir(root) / 'project.json'
        project = json.loads(path.read_text(encoding='utf-8'))
        project.pop('schema_version', None)
        path.write_text(json.dumps(project), encoding='utf-8')
        result = relay.upgrade_project(root)
        self.assertEqual(relay.ARCHIVE_SCHEMA_VERSION, result['schema_version'])
        self.assertEqual(relay.ARCHIVE_SCHEMA_VERSION,
                         json.loads(path.read_text(encoding='utf-8'))['schema_version'])

    def test_doctor_warns_when_schema_version_missing(self):
        root = self.init()
        path = self.store_dir(root) / 'project.json'
        project = json.loads(path.read_text(encoding='utf-8'))
        project.pop('schema_version', None)
        path.write_text(json.dumps(project), encoding='utf-8')
        relay.update_checksum_manifest(self.store_dir(root))
        result = flow.doctor(root)
        self.assertIn('archive_version_missing',
                      [check['code'] for check in result['checks']])
        self.assertEqual(0, result['errors'])
