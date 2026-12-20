import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import crypto from 'node:crypto'
import { buildProjectView } from '../dsh-plugin/project-relay-view/index.js'

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'relay-view-test-'))
try {
  const store = path.join(tmp, '.project-relay')
  fs.mkdirSync(path.join(store, 'agents', 'deepseek-harness', 'state'), { recursive: true })
  fs.mkdirSync(path.join(store, 'agents', 'deepseek-harness', 'sessions'), { recursive: true })
  fs.mkdirSync(path.join(store, 'state'), { recursive: true })
  fs.mkdirSync(path.join(store, 'stats'), { recursive: true })
  fs.writeFileSync(path.join(store, 'project.json'), JSON.stringify({ name: 'demo', project_id: 'a'.repeat(32), schema_version: 1 }))
  fs.writeFileSync(path.join(store, 'goal.md'), '# 目标\n\n一句话目标\n')
  fs.writeFileSync(path.join(store, 'state', 'config.json'), JSON.stringify({ monthly_llm_token_cap: 200000 }))
  fs.writeFileSync(path.join(store, 'agents', 'deepseek-harness', 'state', 'status.json'), JSON.stringify({ doing: '正在做甲', next: '下一步乙', updated_at: '2026-12-20T00:00:00Z' }))
  fs.writeFileSync(path.join(store, 'backlog.md'), '# 待办\n\n## T-001\n- 事项：做 X\n\n## T-002\n- 事项：做 Y\n')
  fs.writeFileSync(path.join(store, 'agents', 'deepseek-harness', 'sessions', 'card-0001.md'), JSON.stringify({ seq: 1, stage: 'session-end', captured_at: '2026-12-20T01:00:00Z', semantic_chars: 120 }) + '\n---relay-body---\n# 会话卡 card-0001\n\n卡正文段。\n')
  fs.writeFileSync(path.join(store, 'stats', 'session-card.jsonl'), JSON.stringify({ at: new Date().toISOString(), llm_tokens: 123 }) + '\n')
  const view = buildProjectView(tmp)
  assert.equal(view.ok, true)
  assert.equal(view.project.name, 'demo')
  assert.equal(view.statuses[0].doing, '正在做甲')
  assert.equal(view.statuses[0].next, '下一步乙')
  assert.equal(view.todos.count, 2)
  assert.equal(view.todos.items[0].id, 'T-001')
  assert.equal(view.todos.items[0].title, '做 X')
  assert.equal(view.cards.length, 1)
  assert.equal(view.cards[0].seq, 1)
  assert.match(view.cards[0].snippet, /卡正文段/)
  assert.equal(view.cost.month_tokens, 123)
  assert.equal(view.cost.monthly_cap, 200000)
  assert.equal(view.integrity.ok, null)
  console.log('project-relay-view tests OK')
} finally {
  fs.rmSync(tmp, { recursive: true, force: true })
}
