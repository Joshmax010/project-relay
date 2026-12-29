"""v3 hooks + DSH-only recipe tests.

Hooks gate on the cwd: they should only act inside a project whose git
toplevel contains .project-relay/. Recipes only install the DeepSeek
Harness skill; legacy Codex / Claude Code / WorkBuddy install and
packaging functions were removed (S5 route A).
"""
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_helpers import V3Base, relay, flow


class TestHookGateConstant(V3Base):
    """B1 fixed: the gate reads STORE_DIRNAME, the constant relay.py
    actually defines (ARCHIVE_DIR_NAME never existed)."""

    def test_gate_constant_is_store_dirname(self):
        self.assertFalse(hasattr(relay, 'ARCHIVE_DIR_NAME'))
        self.assertEqual('.project-relay', relay.STORE_DIRNAME)

    def test_hook_active_toplevel_returns_project_root(self):
        root = self.init()
        self.assertEqual(str(root), str(flow._hook_active_toplevel(root)))
        plain = self.make_repo('plain')
        self.assertIsNone(flow._hook_active_toplevel(plain))
        self.assertIsNone(flow._hook_active_toplevel(self.temp.name))


class TestHookCwdAllowed(V3Base):
    def test_inside_project_allowed(self):
        root = self.init()
        self.assertTrue(flow.hook_cwd_allowed(root))
        sub = root / 'pkg'
        sub.mkdir()
        self.assertTrue(flow.hook_cwd_allowed(sub))

    def test_uninited_repo_and_outside_repo_denied(self):
        plain = self.make_repo('plain')
        self.assertFalse(flow.hook_cwd_allowed(plain))
        self.assertFalse(flow.hook_cwd_allowed(self.temp.name))
        self.assertFalse(flow.hook_cwd_allowed(self.home))


class TestHookCapture(V3Base):
    def test_capture_in_project_writes_entry(self):
        root = self.init()
        result = flow.hook_capture(root, agent='claude-code', session='s1')
        self.assertEqual(1, result['seq'])
        self.assertFalse(result['deduped'])
        self.assertEqual(1, len(self.entries(root, 'claude-code')))

    def test_other_project_cwd_skips_and_non_repo_skips(self):
        root = self.init()
        plain = self.make_repo('plain')
        skipped = flow.hook_capture(plain, agent='claude-code')
        self.assertEqual('skipped', skipped['action'])
        self.assertTrue(skipped['skipped'])
        self.assertFalse((plain / '.project-relay').exists())
        self.assertEqual([], self.entries(root, 'claude-code'))
        # Outside any repo rev-parse fails first, so the skip path runs.
        outside = flow.hook_capture(self.temp.name, agent='claude-code')
        self.assertEqual('skipped', outside['action'])
        self.assertTrue(outside['skipped'])

    def test_direct_capture_still_works(self):
        # The capture itself is fine; only the hook gate is broken.
        root = self.init()
        first = flow.capture(root, 'claude-code', session='s1')
        self.assertEqual(1, first['seq'])
        self.assertFalse(first['deduped'])
        second = flow.capture(root, 'claude-code', session='s2')
        self.assertEqual(2, second['seq'])
        self.assertEqual(2, len(self.entries(root, 'claude-code')))


class TestHookEnforce(V3Base):
    def test_enforce_in_project_blocks_then_passes(self):
        # Block while the latest entry is still a placeholder.
        root = self.init()
        flow.capture(root, 'claude-code', session='s1')
        blocked = flow.hook_enforce(root, agent='claude-code', session='s1')
        self.assertEqual('block', blocked['action'])
        self.assertEqual(1, blocked['entry_seq'])
        self.assertIn('cap-0001', blocked['instruction'])
        self.fill_semantic(root, 'claude-code')
        self.assertEqual('pass',
                         flow.hook_enforce(root, agent='claude-code')['action'])

    def test_direct_enforce_blocks_then_passes(self):
        # The enforcement itself is fine; only the hook gate is broken.
        root = self.init()
        flow.capture(root, 'claude-code', session='s1')
        blocked = flow.enforce(root, 'claude-code', session='s1')
        self.assertEqual('block', blocked['action'])
        self.assertEqual(1, blocked['entry_seq'])
        self.assertIn('cap-0001', blocked['instruction'])
        self.fill_semantic(root, 'claude-code')
        self.assertEqual('pass', flow.enforce(root, 'claude-code')['action'])

    def test_direct_enforce_no_entries_passes(self):
        root = self.init()
        self.assertEqual('pass', flow.enforce(root, 'claude-code')['action'])

    def test_hook_enforce_outside_repo_passes_skipped(self):
        result = flow.hook_enforce(self.temp.name, agent='claude-code')
        self.assertEqual('pass', result['action'])
        self.assertTrue(result['skipped'])

    def test_hook_enforce_in_plain_repo_skips(self):
        plain = self.make_repo('plain')
        result = flow.hook_enforce(plain, agent='claude-code')
        self.assertEqual('pass', result['action'])
        self.assertTrue(result['skipped'])


class TestHookStop(V3Base):
    def test_stop_in_project_captures_then_blocks(self):
        # Capture-then-enforce in one call, blocking on the placeholder.
        root = self.init()
        result = flow.hook_stop(root, agent='claude-code', session='s1')
        self.assertEqual('block', result['action'])
        self.assertEqual(1, result['capture']['seq'])
        self.assertEqual('block', result['enforce']['action'])
        self.assertIn('cap-0001', result['instruction'])
        self.assertEqual(1, len(self.entries(root, 'claude-code')))

    def test_direct_capture_then_enforce_sequence_blocks(self):
        # What hook_stop is supposed to do once the gate is fixed.
        root = self.init()
        cap = flow.capture(root, 'claude-code', session='s1')
        enf = flow.enforce(root, 'claude-code', session='s1')
        self.assertEqual(1, cap['seq'])
        self.assertEqual('block', enf['action'])

    def test_stop_outside_repo_skipped(self):
        result = flow.hook_stop(self.temp.name, agent='claude-code')
        for key in ('action', 'note', 'instruction', 'capture', 'enforce'):
            self.assertIn(key, result)
        self.assertEqual('pass', result['action'])
        self.assertTrue(result['capture']['skipped'])
        self.assertEqual('pass', result['enforce']['action'])

    def test_stop_in_plain_repo_skips(self):
        plain = self.make_repo('plain')
        result = flow.hook_stop(plain, agent='claude-code')
        self.assertEqual('pass', result['action'])
        self.assertTrue(result['capture']['skipped'])


class TestHookResume(V3Base):
    def test_resume_in_project_returns_cards(self):
        root = self.init()
        self.confirm_goal(root)
        result = flow.hook_resume(root)
        self.assertFalse(result.get('no_archive'))
        self.assertEqual('cards', result.get('mode'))
        self.assertIn('cards_section', result)

    def test_direct_resume_still_works(self):
        # Resume itself is fine; only the hook gate is broken.
        root = self.init()
        self.confirm_goal(root)
        result = flow.resume(root, full=True)
        self.assertFalse(result.get('no_archive'))
        self.assertEqual(5, len(result['sections']))

    def test_resume_outside_repo_skipped(self):
        result = flow.hook_resume(self.temp.name)
        self.assertTrue(result['skipped'])
        self.assertEqual([], result['sections'])

    def test_resume_in_plain_repo_skips(self):
        plain = self.make_repo('plain')
        result = flow.hook_resume(plain)
        self.assertTrue(result['skipped'])
        self.assertEqual([], result['sections'])


class TestLegacyRecipesRemoved(V3Base):
    def test_legacy_install_and_packaging_functions_absent(self):
        for name in ('install_codex', 'uninstall_codex',
                     'install_claude', 'uninstall_claude',
                     'install_workbuddy', 'uninstall_workbuddy',
                     'package_workbuddy', 'install_recipe', 'managed_insert'):
            self.assertFalse(hasattr(flow, name), name)
        self.assertEqual(('deepseek-harness',), relay.ACTIVE_AGENTS)


class TestSkillTextFallback(V3Base):
    def test_packaged_skill_text_is_used_without_repo_skill_md(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_root = root / 'data'
            packaged = data_root / 'share' / 'project-relay' / 'SKILL.md'
            packaged.parent.mkdir(parents=True)
            packaged.write_text('# Packaged Skill\n', encoding='utf-8')
            fake_flow = root / 'site-packages' / 'scripts' / 'relay_flow.py'
            fake_flow.parent.mkdir(parents=True)
            with mock.patch.object(flow, '__file__', str(fake_flow)), \
                    mock.patch.object(flow.sysconfig, 'get_path', return_value=str(data_root)):
                self.assertEqual('# Packaged Skill\n', flow._load_skill_text())


if __name__ == '__main__':
    import unittest
    unittest.main()
