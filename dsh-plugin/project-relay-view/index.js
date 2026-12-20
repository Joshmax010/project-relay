import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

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

function findRelayScript() {
  const here = path.dirname(fileURLToPath(import.meta.url))
  const candidates = [
    process.env.PROJECT_RELAY_SCRIPT || '',
    path.resolve(here, '..', '..', 'scripts', 'relay.py'),
    path.join(os.homedir(), '.agents', 'skills', 'project-relay', 'scripts', 'relay.py'),
    path.join(os.homedir(), '.dsh', 'skills', 'project-relay', 'scripts', 'relay.py'),
    path.join(os.homedir(), '.claude', 'skills', 'project-relay', 'scripts', 'relay.py'),
    path.join(os.homedir(), '.codex', 'skills', 'project-relay', 'scripts', 'relay.py'),
  ]
  for (const c of candidates) { if (c && fs.existsSync(c)) return c }
  return null
}

function runPanelData(root) {
  const script = findRelayScript()
  if (!script) return { ok: false, error: 'panel_data_unavailable' }
  const py = process.env.PROJECT_RELAY_PYTHON || (process.platform === 'win32' ? 'python' : 'python3')
  try {
    const out = execFileSync(py, ['-X', 'utf8', script, '--root', root, 'panel-data'], {
      encoding: 'utf8', timeout: 30000, windowsHide: true, maxBuffer: 8 * 1024 * 1024,
      env: Object.assign({}, process.env, { PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' }),
    })
    const data = JSON.parse(out)
    return Object.assign({}, data, { ok: true, found: true })
  } catch (e) {
    const detail = String((e && (e.stderr || e.message)) || e).slice(0, 500)
    return { ok: false, error: 'panel_data_failed', detail }
  }
}

function findFollowedProject(sessionId) {
  for (const k of readKnownProjects()) {
    const data = runPanelData(k.path)
    if (data.ok && ((data.agents || []).some((a) => a.session === sessionId) || (data.cards || []).some((c) => c.session === sessionId))) return k
  }
  return null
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
        const picked = url.searchParams.get('project') || ''
        let session = null
        if (sessionId) {
          try { session = ctx.sessions.get(sessionId) } catch {}
          if (!session) return json(400, { ok: false, error: 'no_session' })
        }
        const cwd = session ? (ctx.workingDirectory?.get?.(session) || session?.header?.cwd || null) : null
        let root = findProjectRoot(cwd)
        if (root) return json(200, Object.assign(runPanelData(root), { cwd: cwd || null }))
        if (sessionId && session) {
          const followed = findFollowedProject(sessionId)
          if (followed) return json(200, Object.assign(runPanelData(followed.path), { cwd: cwd || null, followed: true }))
        }
        if (picked) {
          const hit = readKnownProjects().find((k) => k.path === picked)
          if (hit) return json(200, Object.assign(runPanelData(hit.path), { cwd: cwd || null, fallback: true }))
          return json(400, { ok: false, error: 'unknown_project' })
        }
        return json(200, { ok: true, found: false, cwd: cwd || null, knownProjects: readKnownProjects() })
      } catch (error) {
        return json(500, { ok: false, error: String(error && error.message || error) })
      }
    },
  }))
}
