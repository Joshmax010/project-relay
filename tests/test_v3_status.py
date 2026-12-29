"""relay status set: the agent's own 「正在做什么」 entry."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_helpers import V3Base, relay, flow, sync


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


class TestImportedStatus(V3Base):
    """S6: status.json ships in the zip, but import never overwrites the
    local status.json; the peer status lands in machine-local
    state/status-imported.json labelled 来自旧设备 <device> @ <time>."""

    def test_import_preserves_local_status_and_labels_peer(self):
        root_a = self.init('proj-a')
        relay.main(['--root', str(root_a), 'status', 'set',
                    '--agent', 'deepseek-harness',
                    '--doing', '甲机正在修登录', '--next', '补回归测试'])
        zip_path = Path(self.temp.name) / 'from-a.zip'
        sync.export_zip(root_a, zip_path, device_name='设备甲')

        root_b = self.init('proj-b')
        relay.main(['--root', str(root_b), 'status', 'set',
                    '--agent', 'deepseek-harness', '--doing', '乙机正在跑实验'])
        before_b = relay.read_status(self.store_dir(root_b), 'deepseek-harness')

        preview = sync.import_zip(root_b, zip_path, confirm=False)
        self.assertFalse(preview['landed'])
        self.assertIsNone(relay.read_imported_status(
            self.store_dir(root_b), 'deepseek-harness'))

        landed = sync.import_zip(root_b, zip_path, confirm=True)
        self.assertTrue(landed['landed'])
        after_b = relay.read_status(self.store_dir(root_b), 'deepseek-harness')
        self.assertEqual(before_b, after_b)

        imp = relay.read_imported_status(self.store_dir(root_b), 'deepseek-harness')
        self.assertIsNotNone(imp)
        self.assertEqual('甲机正在修登录', imp['doing'])
        self.assertEqual('补回归测试', imp['next'])
        self.assertEqual('设备甲', imp['source_device'])
        self.assertTrue(imp.get('updated_at'))

        # status-imported.json is machine-local: not in manifest mismatches,
        # not in re-export payload.
        _present, mismatches = relay.verify_checksum_manifest(self.store_dir(root_b))
        self.assertEqual([], mismatches)
        payload = sync._collect_payload(self.store_dir(root_b))
        self.assertIn('agents/deepseek-harness/state/status.json', payload)
        self.assertFalse(any(k.endswith('status-imported.json') for k in payload))

        # Both local and peer-labelled status show up on resume and status show.
        text = flow.render_resume(flow.resume(root_b))
        self.assertIn('乙机正在跑实验', text)
        self.assertIn('来自旧设备 设备甲 @ ', text)
        self.assertIn('甲机正在修登录', text)
        code, out = self.cli('--root', root_b, 'status', 'show',
                             '--agent', 'deepseek-harness')
        self.assertEqual(0, code)
        self.assertIn('乙机正在跑实验', out)
        self.assertIn('来自旧设备 设备甲 @ ', out)

        # A repeat import of the same peer status is a no-op for status-imported.json.
        imp_bytes = (self.store_dir(root_b) / 'agents' / 'deepseek-harness'
                     / 'state' / 'status-imported.json').read_bytes()
        again = sync.import_zip(root_b, zip_path, confirm=True)
        self.assertNotIn('agents/deepseek-harness/state/status-imported.json',
                         again['report']['projects'][0]['changed_files'])
        self.assertEqual(
            imp_bytes,
            (self.store_dir(root_b) / 'agents' / 'deepseek-harness'
             / 'state' / 'status-imported.json').read_bytes())

    def test_import_without_local_status_still_keeps_status_json_clean(self):
        root_a = self.init('src-a')
        relay.main(['--root', str(root_a), 'status', 'set',
                    '--agent', 'deepseek-harness', '--doing', '对端在做的事'])
        zip_path = Path(self.temp.name) / 'from-a2.zip'
        sync.export_zip(root_a, zip_path, device_name='旧电脑')

        root_c = self.init('dst-c')
        self.assertIsNone(relay.read_status(self.store_dir(root_c), 'deepseek-harness'))
        sync.import_zip(root_c, zip_path, confirm=True)
        self.assertIsNone(relay.read_status(self.store_dir(root_c), 'deepseek-harness'))
        imp = relay.read_imported_status(self.store_dir(root_c), 'deepseek-harness')
        self.assertEqual('对端在做的事', imp['doing'])
        self.assertIn('来自旧设备 旧电脑 @ ', flow.render_resume(flow.resume(root_c)))

    def test_invalid_incoming_status_is_ignored_with_note(self):
        root = self.init('dst-bad')
        sd = self.store_dir(root)
        incoming = {'agents/deepseek-harness/state/status.json': b'{bad json'}
        merged = sync.merge_project(sd, incoming, {'device': '坏包', 'device_id': 'x'})
        self.assertEqual({}, {k: v for k, v in merged['merged_files'].items()
                             if 'status' in k})
        self.assertTrue(any('status.json' in n for n in merged['notes']))
