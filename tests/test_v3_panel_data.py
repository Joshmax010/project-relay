"""relay panel-data: the single JSON snapshot the DSH view consumes."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_helpers import V3Base, relay, flow, stats


class TestPanelData(V3Base):
    def test_panel_data_core_fields(self):
        root = self.init()
        self.cli('--root', root, 'status', 'set', '--agent', 'deepseek-harness',
                 '--doing', '正在做甲事', '--next', '下一步乙', '--blocked', '等 X')
        data = flow.panel_data(root)
        self.assertEqual('project-relay-panel-data', data['kind'])
        self.assertEqual(1, data['version'])
        self.assertEqual('proj', data['project']['name'])
        self.assertTrue(data['project']['project_id'])
        self.assertEqual('正在做甲事', data['agents'][0]['doing'])
        self.assertEqual('下一步乙', data['agents'][0]['next'])
        self.assertEqual('等 X', data['agents'][0]['blocked'])
        self.assertEqual(0, data['todos']['count'])
        self.assertEqual([], data['cards'])
        self.assertIn('has_data', data['cost'])
        self.assertFalse(data['cost']['has_data'])

    def test_panel_data_multi_agent_rows(self):
        root = self.init()
        relay.ensure_agent_dir(self.store_dir(root), 'codex')
        self.cli('--root', root, 'status', 'set', '--agent', 'deepseek-harness', '--doing', 'A 在做')
        self.cli('--root', root, 'status', 'set', '--agent', 'codex', '--doing', 'B 在做')
        data = flow.panel_data(root)
        self.assertEqual(['codex', 'deepseek-harness'], [a['agent'] for a in data['agents']])
        self.assertEqual('A 在做', [a for a in data['agents'] if a['agent'] == 'deepseek-harness'][0]['doing'])
        self.assertEqual('B 在做', [a for a in data['agents'] if a['agent'] == 'codex'][0]['doing'])

    def test_panel_data_todos_cards_and_cost(self):
        root = self.init()
        backlog = self.store_dir(root) / 'backlog.md'
        backlog.write_text('# 待办\n\n## T-001\n- 事项：做 X\n- 状态：待启动\n', encoding='utf-8')
        flow.write_session_card(root, 'deepseek-harness', 'sess-test', 'session-end', '会话卡正文。')
        before = flow.panel_data(root)
        self.assertEqual(1, before['todos']['count'])
        self.assertEqual('T-001', before['todos']['items'][0]['id'])
        self.assertEqual('做 X', before['todos']['items'][0]['title'])
        self.assertEqual(1, len(before['cards']))
        self.assertIn('会话卡正文', before['cards'][0]['snippet'])
        self.assertTrue(before['cost']['has_data'])
        self.assertGreater(before['cost']['month_llm_tokens'], 0)

    def test_panel_data_cli_emits_json(self):
        root = self.init()
        code, out = self.cli('--root', root, 'panel-data')
        self.assertEqual(0, code)
        data = json.loads(out)
        self.assertEqual('project-relay-panel-data', data['kind'])

    def test_cost_has_data_with_summarize_row(self):
        root = self.init()
        stats.record_summarize(self.store_dir(root), source='test', trigger='manual',
                               llm_in_tokens=100, llm_out_tokens=50, llm_measured=False)
        data = flow.panel_data(root)
        self.assertTrue(data['cost']['has_data'])
        self.assertEqual(150, data['cost']['month_llm_tokens'])
