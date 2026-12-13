"""relay doctor diagnostics."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_helpers import V3Base, relay, flow


CARD = """## 已验证
- 体检测试卡。
## 决定
- 无。
## 待办
- 无。
## 事实
- 接口：v2
"""


class TestDoctor(V3Base):
    def test_healthy_project(self):
        root = self.init()
        self.confirm_goal(root)
        result = flow.doctor(root)
        self.assertTrue(result['ok'])
        self.assertEqual(0, result['errors'])
        codes = [check['code'] for check in result['checks']]
        self.assertIn('project', codes)
        self.assertIn('manifest', codes)

    def test_manifest_mismatch_names_the_way_out(self):
        root = self.init()
        self.confirm_goal(root)
        victim = self.store_dir(root) / 'goal.md'
        victim.write_text(victim.read_text(encoding='utf-8') + '\n手改的一行\n', encoding='utf-8')
        result = flow.doctor(root)
        self.assertFalse(result['ok'])
        message = ' '.join(check['message'] for check in result['checks']
                          if check['code'] == 'manifest_mismatch')
        self.assertIn('goal.md', message)
        self.assertIn('relay project upgrade', message)

    def test_project_upgrade_accepts_a_hand_edit_and_resume_recovers(self):
        root = self.init()
        self.confirm_goal(root)
        victim = self.store_dir(root) / 'goal.md'
        edited = victim.read_text(encoding='utf-8') + '\n手改的一行\n'
        victim.write_text(edited, encoding='utf-8')
        self.assertTrue(self.resume(root)['sick'])
        relay.upgrade_project(root)
        self.assertTrue(flow.doctor(root)['ok'])
        self.assertEqual(edited, victim.read_text(encoding='utf-8'),
                         're-registering must accept the hand edit, not undo it')
        self.assertFalse(self.resume(root)['sick'])

    def test_missing_archive_is_error(self):
        root = self.make_repo('plain')
        result = flow.doctor(root)
        self.assertFalse(result['ok'])
        self.assertEqual(1, result['errors'])
        self.assertIn('no_archive', [check['code'] for check in result['checks']])

    def test_bad_card_is_reported_without_error(self):
        root = self.init()
        flow.write_session_card(root, 'codex', 's1', 'session-end', CARD)
        bad = self.adir(root, 'codex') / 'sessions' / 'card-9999.md'
        bad.write_text('truncated', encoding='utf-8')
        result = flow.doctor(root)
        self.assertEqual(0, result['errors'])
        self.assertIn('bad_card', [check['code'] for check in result['checks']])
        self.assertIn('card-9999.md', flow.render_doctor(result))

    def test_zero_monthly_cap_is_valid(self):
        root = self.init()
        (self.store_dir(root) / 'state' / 'config.json').write_text(
            json.dumps({'monthly_llm_token_cap': 0}), encoding='utf-8')
        result = flow.doctor(root)
        codes = [check['code'] for check in result['checks']]
        self.assertNotIn('cap_invalid', codes)
        self.assertEqual(0, result['errors'])

    def test_bad_project_id_format_is_reported(self):
        root = self.init()
        path = self.store_dir(root) / 'project.json'
        project = json.loads(path.read_text(encoding='utf-8'))
        project['project_id'] = 'not-a-32-char-hex-id'
        path.write_text(json.dumps(project), encoding='utf-8')
        relay.update_checksum_manifest(self.store_dir(root))
        result = flow.doctor(root)
        self.assertIn('project_invalid', [check['code'] for check in result['checks']])
        self.assertEqual(1, result['errors'])

    def test_linked_worktree_does_not_report_stale_registry(self):
        root = self.init()
        linked = Path(self.temp.name) / 'linked-doctor'
        self.git(root, 'worktree', 'add', '-b', 'agent/test', str(linked), 'HEAD')
        result = flow.doctor(linked)
        codes = [check['code'] for check in result['checks']]
        self.assertNotIn('registry_stale', codes)

    def test_gitignore_comment_and_negation_do_not_fool_doctor(self):
        root = self.init()
        (root / '.gitignore').write_text(
            '# .project-relay/\n!.project-relay/\n', encoding='utf-8')
        result = flow.doctor(root)
        codes = [check['code'] for check in result['checks']]
        self.assertIn('gitignore_store', codes)

    def test_cli_json(self):
        root = self.init()
        self.confirm_goal(root)
        code, text = self.cli('--root', root, 'doctor', '--json')
        self.assertEqual(0, code, text)
        data = json.loads(text)
        self.assertTrue(data['ok'])
        self.assertIn('checks', data)
