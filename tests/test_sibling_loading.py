"""S8: sibling modules must share one sys.modules instance per name.

Regression target: relay.main() used to call spec_from_file_location +
exec_module directly for relay_sync / relay_work / relay_flow WITHOUT
registering them in sys.modules, creating a fresh module object on every
CLI call (and one per calling module otherwise).
"""
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_helpers import V3Base, relay, flow, sync, load, SKILL  # noqa: E402


class TestSiblingLoading(V3Base):
    def test_load_sibling_reuses_sys_modules_instance(self):
        for name in ('relay_flow', 'relay_sync', 'relay_work',
                     'relay_fork', 'relay_stats'):
            mod_a = relay.load_sibling(name)
            mod_b = relay.load_sibling(name)
            self.assertIs(mod_a, mod_b, name)
            self.assertIs(sys.modules[name], mod_a, name)

    def test_cli_repeated_calls_keep_same_module_objects(self):
        root = self.init()
        names = ('relay_flow', 'relay_sync', 'relay_work')
        relay.load_sibling('relay_flow')
        relay.load_sibling('relay_sync')
        relay.load_sibling('relay_work')
        before = {n: sys.modules[n] for n in names}
        for round_no in range(2):
            code, _out = self.cli('--root', root, 'work', 'status')
            self.assertEqual(0, code)
            code, _out = self.cli('--root', root, 'card', '--agent', 'deepseek-harness',
                                  '--session', 's1', '--stage', 'milestone',
                                  '--file', self._write_card())
            self.assertEqual(0, code)
            code, _out = self.cli('--root', root, 'export-zip',
                                  '--zip', self.temp.name + f'/t{round_no}.zip')
            self.assertEqual(0, code)
        for n in names:
            self.assertIs(before[n], sys.modules[n],
                          f'{n} was re-exec\'d into a new object by relay.main()')

    def test_internal_lazy_loaders_match_sys_modules(self):
        flow_mod = relay.load_sibling('relay_flow')
        sync_mod = relay.load_sibling('relay_sync')
        self.assertIs(sync_mod._flow(), flow_mod)
        self.assertIs(sys.modules['relay_flow'], flow_mod)
        fork_mod = flow_mod._fork_module()
        stats_mod = flow_mod._stats_module()
        self.assertIs(sys.modules['relay_fork'], fork_mod)
        self.assertIs(sys.modules['relay_stats'], stats_mod)
        # Repeated calls stay identical.
        self.assertIs(flow_mod._fork_module(), fork_mod)
        self.assertIs(flow_mod._stats_module(), stats_mod)

    def test_patching_module_in_sys_modules_is_honored_by_cli(self):
        """Callers that patch flow or sys.modules must affect relay.main()."""
        root = self.init()
        with mock.patch.object(flow, 'resume_cards',
                               return_value={'patched': True,
                                             'sections': [], 'cross_check': {'conflicts': []}}) as m:
            relay.main(['--root', str(root), 'resume'])
        self.assertTrue(m.called, 'relay.main() bypassed the patched relay_flow instance')

    def test_failed_load_cleans_sys_modules(self):
        sentinel = 'relay_does_not_exist_test_module'
        self.assertNotIn(sentinel, sys.modules)
        with self.assertRaises(relay.RelayError):
            relay.load_sibling('../escape')
        self.assertNotIn('../escape', sys.modules)

    def test_exec_failure_removes_partial_module(self):
        # Point load_sibling's path resolution at a temp dir with a broken module.
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            bad_py = Path(tmp) / 'relay_broken_tmp.py'
            bad_py.write_text('VALUE = 1\nraise RuntimeError("boom on import")\n',
                              encoding='utf-8')
            with mock.patch.object(relay, '_HERE', Path(tmp)):
                with self.assertRaises(RuntimeError):
                    relay.load_sibling('relay_broken_tmp')
            self.assertNotIn('relay_broken_tmp', sys.modules)

    def test_s7_split_submodules_share_single_instances(self):
        pairs = [
            ('relay_flow_common', 'load_config'),
            ('relay_cards', 'write_session_card'),
            ('relay_capture', 'capture'),
            ('relay_doctor', 'doctor'),
            ('relay_recipe', 'install_deepseek_harness'),
            ('relay_summary', 'summarize'),
            ('relay_inject', 'inject'),
        ]
        for mod_name, attr in pairs:
            sub = relay.load_sibling(mod_name)
            self.assertIs(sub.relay, relay, mod_name)
            self.assertIs(getattr(flow, attr), getattr(sub, attr), attr)
        for filename in flow._SKILL_SCRIPT_FILES:
            self.assertTrue((Path(flow.__file__).resolve().parent / filename).is_file(),
                            filename)

    def _write_card(self):
        p = Path(self.temp.name) / 'card.md'
        p.write_text('阶段结论：测试模块加载唯一性。', encoding='utf-8')
        return p


if __name__ == '__main__':
    unittest.main()
