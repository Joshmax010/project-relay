import fs from 'node:fs'
import path from 'node:path'
import crypto from 'node:crypto'
import os from 'node:os'

export const inject = ['connection', 'sessions', 'workingDirectory']

function json(status, body) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8' },
  })
}

function readJson(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')) } catch { return null }
}

function sha256(file) {
  try { return crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex') } catch { return null }
}

function findProjectRoot(cwd) {
  if (!cwd) return null
  let cur = path.resolve(cwd)
  for (;;) {
    if (fs.existsSync(path.join(cur, '.project-relay'))) return cur
    const up = path.dirname(cur)
    if (up === cur) return null
    cur = up
  }
}

function listAgents(store) {
  try {
    return fs.readdirSync(path.join(store, 'agents'), { withFileTypes: true })
      .filter((d) => d.isDirectory()).map((d) => d.name).sort()
  } catch { return [] }
}

function readStatuses(store, agents) {
  const out = []
  for (const agent of agents) {
    const rec = readJson(path.join(store, 'agents', agent, 'state', 'status.json'))
    if (rec && typeof rec === 'object') {
      out.push({ agent, doing: rec.doing || '', next: rec.next || null, blocked: rec.blocked || null, updated_at: rec.updated_at || null, session: rec.session || null })
    }
  }
  return out
}

function readTodos(store, agents) {
  const files = [path.join(store, 'backlog.md')].concat(agents.map((a) => path.join(store, 'agents', a, 'backlog.md')))
  const items = []
  for (const f of files) {
    let text = ''
    try { text = fs.readFileSync(f, 'utf8') } catch { continue }
    const lines = text.split(/\r?\n/)
    for (let i = 0; i < lines.length; i++) {
      const m = /^## (T-\d+)\s*$/.exec(lines[i])
      if (!m) continue
      let title = ''
      for (let j = i + 1; j < Math.min(i + 8, lines.length); j++) {
        const mm = /^- 事项：(.+)$/.exec(lines[j].trim())
        if (mm) { title = mm[1].trim(); break }
        if (/^## /.test(lines[j])) break
      }
      items.push({ id: m[1], title })
    }
  }
  return { count: items.length, items: items.slice(0, 8) }
}

function snippetOf(text, n) {
  const t = String(text || '').replace(/\s+/g, ' ').trim()
  return t.length > n ? t.slice(0, n) + '…' : t
}

function readCards(store, agents) {
  const cards = []
  for (const agent of agents) {
    const dir = path.join(store, 'agents', agent, 'sessions')
    let names = []
    try { names = fs.readdirSync(dir) } catch { continue }
    for (const name of names) {
      const m = /^card-(\d+)\.md$/.exec(name)
      if (!m) continue
      let raw = ''
      try { raw = fs.readFileSync(path.join(dir, name), 'utf8') } catch { continue }
      const cut = raw.indexOf('---relay-body---')
      const head = cut >= 0 ? raw.slice(0, cut) : raw
      let h = null
      try { h = JSON.parse(head) } catch {}
      let body = cut >= 0 ? raw.slice(cut + '---relay-body---'.length) : ''
      body = body.replace(/^\s+/, '')
      const ls = body.split(/\r?\n/)
      let title = ''
      if (ls.length && /^#\s/.test(ls[0])) { title = ls[0].replace(/^#\s*/, '').trim(); body = ls.slice(1).join('\n').trim() }
      cards.push({
        seq: h ? h.seq : Number(m[1]), stage: h ? h.stage : null, captured_at: h ? h.captured_at : null,
        agent, session: h ? h.session : null, semantic_chars: h ? h.semantic_chars : null,
        title, snippet: snippetOf(body, 220), file: name,
      })
    }
  }
  cards.sort((a, b) => (b.seq || 0) - (a.seq || 0))
  return cards
}

function checkIntegrity(store) {
  const manifest = readJson(path.join(store, 'checksum-manifest.json'))
  const files = manifest && manifest.files && typeof manifest.files === 'object' ? manifest.files : null
  if (!files) return { ok: null, checked: 0, mismatches: [], missing: [] }
  let checked = 0
  const mismatches = []
  const missing = []
  for (const [rel, want] of Object.entries(files)) {
    checked++
    const got = sha256(path.join(store, rel))
    if (got === null) missing.push(rel)
    else if (got !== want) mismatches.push(rel)
  }
  return { ok: mismatches.length === 0 && missing.length === 0, checked, mismatches, missing }
}

function readCost(store) {
  let month = new Date().toISOString().slice(0, 7)
  let tokens = 0
  try {
    const lines = fs.readFileSync(path.join(store, 'stats', 'session-card.jsonl'), 'utf8').split(/\r?\n/)
    for (const line of lines) {
      if (!line.trim()) continue
      try { const j = JSON.parse(line); if (String(j.at || '').slice(0, 7) === month) tokens += Number(j.llm_tokens) || 0 } catch {}
    }
  } catch {}
  const cfg = readJson(path.join(store, 'state', 'config.json')) || {}
  return { month_tokens: tokens, monthly_cap: cfg.monthly_llm_token_cap ?? null }
}

function readKnownProjects() {
  const data = readJson(path.join(os.homedir(), '.project-relay', 'registry.json'))
  const rows = data && data.projects && typeof data.projects === 'object' ? Object.values(data.projects) : []
  return rows
    .filter((v) => v && v.path && fs.existsSync(path.join(v.path, '.project-relay')))
    .filter((v) => !/[\\/](?:temp|tmp)[\\/]/i.test(String(v.path)))
    .sort((a, b) => String(b.last_seen || '').localeCompare(String(a.last_seen || '')))
    .slice(0, 10)
    .map((v) => ({ name: v.name || '', path: v.path, project_id: v.project_id || null, last_seen: v.last_seen || null }))
}

export function buildProjectView(root) {
  const store = path.join(root, '.project-relay')
  const agents = listAgents(store)
  const project = readJson(path.join(store, 'project.json')) || {}
  const goal = (() => { try { return fs.readFileSync(path.join(store, 'goal.md'), 'utf8').split(/\r?\n/).map((s) => s.trim()).find((s) => s && !s.startsWith('#')) || '' } catch { return '' } })()
  return {
    ok: true, found: true, root, archive: store,
    project: { name: project.name || path.basename(root), project_id: project.project_id || null, schema_version: project.schema_version ?? null },
    goal: goal.slice(0, 120),
    statuses: readStatuses(store, agents),
    todos: readTodos(store, agents),
    cards: readCards(store, agents).slice(0, 6),
    integrity: checkIntegrity(store),
    cost: readCost(store),
  }
}

export function apply(ctx) {
  ctx.effect(() => ctx.connection.fetch.register({
    path: '/api/project-relay/view',
    methods: ['GET'],
    requestBody: 'buffered',
    fetch: async (request) => {
      try {
        const url = new URL(request.url)
        const sessionId = url.searchParams.get('sessionId') || ''
        let session = null
        try { session = sessionId ? ctx.sessions.get(sessionId) : null } catch {}
        if (!session) return json(400, { ok: false, error: 'no_session' })
        const cwd = ctx.workingDirectory?.get?.(session) || session?.header?.cwd || null
        const root = findProjectRoot(cwd)
        if (!root) {
          const known = readKnownProjects()
          const picked = url.searchParams.get('project') || ''
          if (picked) {
            const hit = known.find((k) => k.path === picked)
            if (hit) return json(200, Object.assign({}, buildProjectView(hit.path), { fallback: true, cwd: cwd || null }))
          }
          return json(200, { ok: true, found: false, cwd: cwd || null, knownProjects: known })
        }
        return json(200, buildProjectView(root))
      } catch (error) {
        return json(500, { ok: false, error: String(error && error.message || error) })
      }
    },
  }))
}
