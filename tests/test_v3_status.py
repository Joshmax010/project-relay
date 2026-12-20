"""relay status set: the agent's own 「正在做什么」 entry."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_helpers import V3Base, relay, flow


class TestAgentStatus(V3Base):
    def test_status_set_writes_state_and_shows_on_resume(self):
        root = self.init()
        code, out = self.cli('--root', root, 'status', 'set', '--agent', 'deepseek-harness',
                             '--doing', '正在修会话卡截断', '--next', '补回归测试',
                             '--blocked', '等拍板')
        self.assertEqual(0, code)
        self.assertIn('正在修会话卡截断', out)
        rec = relay.read_status(self.store_dir(root), 'deepseek-harness')
        self.assertEqual('正在修会话卡截断', rec['doing'])
        self.assertEqual('补回归测试', rec['next'])
        self.assertEqual('等拍板', rec['blocked'])
        # the record is a relay-owned archive file -> refreshed in the manifest
        self.assertNotIn('status.json', [m['file'] for m in
                          relay.verify_checksum_manifest(self.store_dir(root))[1]])

    def test_status_appears_on_card_resume(self):
        root = self.init()
        relay.main(['--root', str(root), 'status', 'set', '--agent', 'deepseek-harness',
                    '--doing', '正在做甲事'])
        text = flow.render_resume(flow.resume(root, full=False))
        self.assertIn('正在做什么', text)
        self.assertIn('正在做甲事', text)

    def test_status_wins_over_the_summarize_placeholder(self):
        root = self.init()
        self.confirm_goal(root)
        self.capture(root, 'deepseek-harness')
        self.fill_semantic(root, 'deepseek-harness')
        self.summarize(root, 'deepseek-harness')
        self.assertIn('汇总', flow.render_resume(flow.resume(root, full=True)))
        relay.main(['--root', str(root), 'status', 'set', '--agent', 'deepseek-harness',
                    '--doing', '正在做真事'])
        self.resume(root, full=True)
        state = (self.store_dir(root) / 'state.md').read_text(encoding='utf-8')
        self.assertIn('正在做真事', state)

    def test_status_falls_back_when_never_set(self):
        root = self.init()
        self.assertIsNone(relay.read_status(self.store_dir(root), 'deepseek-harness'))
        text = flow.render_resume(flow.resume(root, full=False))
        self.assertNotIn('正在做什么', text)

    def test_status_set_requires_doing(self):
        root = self.init()
        code, out = self.cli('--root', root, 'status', 'set', '--agent', 'deepseek-harness',
                             '--doing', '   ')
        self.assertNotEqual(0, code)
