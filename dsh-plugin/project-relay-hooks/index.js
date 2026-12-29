import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import crypto from 'node:crypto'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

// schemastery is a peer dependency supplied by the DSH host. Resolution can
// still miss (a checkout without node_modules, a host that moved the package),
// so the plugin degrades to a tiny compatible shim instead of failing to load.
async function loadSchema() {
  for (const specifier of ['@deepseek-ai/schemastery', 'schemastery']) {
    try {
      const mod = await import(specifier)
      const Schema = mod.default ?? mod
      if (Schema && typeof Schema.object === 'function') return Schema
    } catch {}
  }
  return shimSchema()
}

// Minimal subset of the schemastery builder used by this plugin's Config. It
// validates the same constraints as the real package, so a host without
// schemastery still rejects a bad agent id or a fractional turn interval
// instead of silently falling back to the defaults.
function shimSchema() {
  const builder = (kind) => {
    const self = {
      meta: {},
      default(value) { self.meta.default = value; return self },
      min(value) { self.meta.min = value; return self },
      max(value) { self.meta.max = value; return self },
      step(value) { self.meta.step = value; return self },
      pattern(re, message) { self.meta.pattern = re; self.meta.patternMessage = message; return self },
      description(value) { self.meta.description = value; return self },
      toString() { return 'schema' },
      kind,
      check(value, path) {
        if (value === undefined) return self.meta.default
        if (kind === 'string') {
          if (typeof value !== 'string') throw new Error(path + ' expected string')
          if (self.meta.pattern && !self.meta.pattern.test(value)) {
            throw new Error(path + ' ' + (self.meta.patternMessage || 'does not match pattern'))
          }
          return value
        }
        if (typeof value !== 'number' || Number.isNaN(value)) throw new Error(path + ' expected number')
        if (self.meta.min !== undefined && value < self.meta.min) throw new Error(path + ' below minimum')
        if (self.meta.max !== undefined && value > self.meta.max) throw new Error(path + ' above maximum')
        if (self.meta.step !== undefined) {
          const step = self.meta.step
          const base = self.meta.min ?? 0
          if (Math.abs((value - base) / step - Math.round((value - base) / step)) > 1e-9) {
            throw new Error(path + ' expected number multiple of ' + step + ' but got ' + value)
          }
        }
        return value
      },
    }
    return self
  }
  const Schema = {
    object(shape) {
      const schema = builder('object')
      schema.shape = shape
      schema.__object = true
      schema.resolve = (value) => {
        const input = value ?? {}
        const out = {}
        for (const [key, field] of Object.entries(shape)) {
          out[key] = field.check(input[key], '$.' + key)
        }
        return out
      }
      return schema
    },
    string: () => builder('string'),
    number: () => builder('number'),
  }
  return Schema
}

const Schema = await loadSchema()

// Resolve this plugin's own directory. fileURLToPath is required on Windows:
// URL.pathname yields "/D:/dir%20name/", which is not a filesystem path.
const PLUGIN_DIR = fileURLToPath(new URL('.', import.meta.url))

function findRelayScript(cwd) {
  const candidates = [
    // Plugin-bundled relay.py (self-contained, priority 1)
    path.join(PLUGIN_DIR, 'scripts', 'relay.py'),
    // User-installed skill directory (backward compat)
    path.join(cwd, '.dsh', 'skills', 'project-relay', 'scripts', 'relay.py'),
    path.join(cwd, '.agents', 'skills', 'project-relay', 'scripts', 'relay.py'),
    path.join(os.homedir(), '.dsh', 'skills', 'project-relay', 'scripts', 'relay.py'),
    path.join(os.homedir(), '.agents', 'skills', 'project-relay', 'scripts', 'relay.py'),
  ]
  return candidates.find((candidate) => fs.existsSync(candidate))
}

function logWarn(ctx, message) {
  if (ctx && ctx.logger && typeof ctx.logger.warn === 'function') ctx.logger.warn(message)
  else console.warn(message)
}

function sessionCwd(ctx, session) {
  return ctx?.workingDirectory?.get?.(session) || session?.header?.cwd
}

// Relay's default session-card budget (session_card_char_cap). A card is
// bounded resume material: an over-long assistant message has to be fitted
// into it, because relay refuses a card above the cap.
const CARD_CHAR_CAP = 3000

// Long assistant messages overflow the cap mostly through markdown links
// whose targets are long, machine-specific absolute paths. Shortening such a
// target to its last path segments keeps the pointer useful (the label
// already names the file) and frees the budget for real content. URLs
// (https:, file:, mailto:, ...) and short paths are left untouched.
function shortenLinkTargets(text) {
  return text.replace(/\[([^\]\n]+)\]\((<[^>\n]*>|[^)\s\n]+)\)/g, (whole, label, target) => {
    const raw = target.startsWith('<') ? target.slice(1, -1) : target
    const isWindowsPath = /^[a-z]:[\\/]/i.test(raw)
    if (!isWindowsPath && /^[a-z][a-z0-9+.-]*:/i.test(raw)) return whole
    const parts = raw.split(/[\\/]/).filter(Boolean)
    if (parts.length <= 3) return whole
    return '[' + label + '](<…/' + parts.slice(-3).join('/') + '>)'
  })
}

// Largest end not after limit that closes a line and splits no surrogate
// pair. Falls back to the limit itself when no line break is near enough.
function cutEnd(text, limit) {
  let end = Math.max(0, Math.min(limit, text.length))
  const lineBreak = text.lastIndexOf('\n', end - 1)
  if (lineBreak > end / 2) end = lineBreak
  const code = end > 0 ? text.charCodeAt(end - 1) : 0
  if (code >= 0xd800 && code <= 0xdbff) end -= 1
  return end
}

// Smallest start not before limit that opens a line.
function cutStart(text, limit) {
  let start = Math.max(0, Math.min(limit, text.length))
  const lineBreak = text.indexOf('\n', start)
  if (lineBreak !== -1 && lineBreak - start < (text.length - start) / 2) start = lineBreak + 1
  const code = start < text.length ? text.charCodeAt(start) : 0
  if (code >= 0xdc00 && code <= 0xdfff) start += 1
  return start
}

// Fit an over-long message into the card cap. Link targets go first; if the
// message is still too long, keep its start and its end -- the end is where
// conclusions and next steps usually are -- and state how much was omitted.
export function fitCardText(text, cap = CARD_CHAR_CAP) {
  if (!Number.isInteger(cap) || cap <= 0) cap = CARD_CHAR_CAP
  if (typeof text !== 'string' || text.length <= cap) return text
  const shortened = shortenLinkTargets(text)
  if (shortened.length <= cap) return shortened
  const room = cap - 48
  if (room >= 20) {
    const headEnd = cutEnd(shortened, Math.floor(room * 0.6))
    const tailStart = cutStart(shortened, shortened.length - (room - headEnd))
    const head = shortened.slice(0, headEnd).trimEnd()
    const tail = shortened.slice(tailStart).trimStart()
    const marker = '\n\n…（原文共 ' + shortened.length + ' 字，中间省略 '
      + (tailStart - headEnd) + ' 字）…\n\n'
    const kept = head + marker + tail
    if (kept.length <= cap) return kept
    const budgetForTail = cap - head.length - marker.length
    if (budgetForTail > 0) {
      const rawTail = tail.slice(Math.max(0, tail.length - budgetForTail - 8)).trimStart()
      const combined = head + marker + rawTail
      if (combined.length <= cap) return combined
    }
    if (head.length + marker.length <= cap) return head + marker
  }
  // Fallback for tiny custom caps: cut within budget, never splitting a surrogate pair.
  let end = Math.min(cap, shortened.length)
  const code = end > 0 ? shortened.charCodeAt(end - 1) : 0
  if (code >= 0xd800 && code <= 0xdbff) end -= 1
  return shortened.slice(0, Math.max(1, end))
}

// S4: honour a project's session_card_char_cap from
// <root>/.project-relay/state/config.json instead of hard-coding 3000.
// Walks upward from cwd to find .project-relay/state/config.json; falls back
// to CARD_CHAR_CAP when absent, unreadable, or non-positive/non-integer.
export function resolveCardCharCap(cwd) {
  try {
    let dir = path.resolve(cwd || process.cwd())
    for (let depth = 0; depth < 40; depth += 1) {
      const candidate = path.join(dir, '.project-relay', 'state', 'config.json')
      if (fs.existsSync(candidate)) {
        const parsed = JSON.parse(fs.readFileSync(candidate, 'utf8'))
        const value = parsed && parsed.session_card_char_cap
        if (Number.isInteger(value) && value > 0) return value
        return CARD_CHAR_CAP
      }
      const parent = path.dirname(dir)
      if (parent === dir) break
      dir = parent
    }
  } catch {}
  return CARD_CHAR_CAP
}
function textFromBlocks(blocks, cap = CARD_CHAR_CAP) {
  if (!Array.isArray(blocks)) return ''
  const text = blocks
    .filter((block) => block?.type === 'text' && typeof block.text === 'string')
    .map((block) => block.text)
    .join('\n')
    .trim()
  return fitCardText(text, cap)
}

// Fallback only: materializes the session's whole event log, so it runs
// at most when no turn/end payload text was ever captured for a session.
function snapshotLastText(session, cap = CARD_CHAR_CAP) {
  const events = session && typeof session.snapshotEvents === 'function' ? session.snapshotEvents() : []
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const event = events[i]
    if (event?.type !== 'assistant/message') continue
    const text = textFromBlocks(event.data?.message?.content, cap)
    if (text) return text
  }
  return ''
}

// turn/end payloads carry the turn's assistant text; capturing it as
// events stream by keeps card text O(1) per turn instead of rescanning
// the full session history at every milestone.
function payloadText(data, cap = CARD_CHAR_CAP) {
  if (!data) return ''
  if (typeof data.content === 'string') return fitCardText(data.content.trim(), cap)
  return textFromBlocks(data.message?.content, cap)
}

async function runRelay(ctx, cwd, args, text, cardFlag = '--card-file') {
  const script = findRelayScript(cwd)
  if (!script) {
    logWarn(ctx, 'project-relay: relay.py not found for cwd ' + cwd + '; hook ' + args[1] + ' skipped')
    return
  }
  const argv = [script, '--root', cwd, ...args]
  let tmp = null
  if (text) {
    tmp = path.join(os.tmpdir(), 'project-relay-card-' + process.pid + '-' + Date.now() + '-' + crypto.randomUUID() + '.md')
    fs.writeFileSync(tmp, text, { encoding: 'utf8', mode: 0o600 })
    argv.push(cardFlag, tmp)
  }
  try {
    const { code, stderr } = await new Promise((resolve) => {
      const python = process.env.DSH_PYTHON || (process.platform === 'win32' ? 'python' : 'python3')
      const child = spawn(python, argv, {
        cwd,
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true,
      })
      let err = ''
      child.stderr?.on('data', (chunk) => { err += chunk })
      child.on('error', (error) => resolve({ code: -1, stderr: String(error) }))
      child.on('exit', (exitCode) => resolve({ code: exitCode ?? -1, stderr: err }))
    })
    if (code !== 0) {
      logWarn(ctx, 'project-relay: `relay ' + args.join(' ') + '` exited ' + code + (stderr ? ': ' + stderr.slice(-500) : ''))
    }
  } finally {
    if (tmp) {
      try { fs.unlinkSync(tmp) } catch {}
    }
  }
}

// Plugin configuration schema
// relay only accepts IDs matching [A-Za-z0-9][A-Za-z0-9_-]*; anything else makes
// every hook subprocess fail, so the schema rejects it up front.
const AGENT_ID = /^[A-Za-z0-9][A-Za-z0-9_-]*$/

export const Config = Schema.object({
  agent: Schema.string()
    .default('deepseek-harness')
    .pattern(AGENT_ID, 'agent id must match [A-Za-z0-9][A-Za-z0-9_-]*')
    .description('Agent name for session card attribution'),
  stageEveryTurns: Schema.number()
    .min(1)
    .max(100)
    .step(1)
    .default(10)
    .description('Stage a checkpoint card every N turns'),
})

export function apply(ctx, config = {}) {
  const agent = config.agent || 'deepseek-harness'
  const stageEveryTurns = Number.isInteger(config.stageEveryTurns) && config.stageEveryTurns > 0
    ? config.stageEveryTurns : 10
  const counts = new Map()
  const lastText = new Map()

  function latestText(sessionId, session, cap) {
    return lastText.get(sessionId) || snapshotLastText(session, cap)
  }

  const turn = ctx.on('session/event', async (session, event) => {
    const sessionId = String(session.id)
    if (event?.type !== 'turn/end') return
    const cwd = sessionCwd(ctx, session)
    const cap = cwd ? resolveCardCharCap(cwd) : CARD_CHAR_CAP
    const carried = payloadText(event.data, cap)
    if (carried) lastText.set(sessionId, carried)
    if (event.data?.reason?.kind !== 'completed') return
    const count = (counts.get(sessionId) || 0) + 1
    counts.set(sessionId, count)
    if (count % stageEveryTurns !== 0) return
    if (!cwd) return
    const text = latestText(sessionId, session, cap)
    if (!text) return
    await runRelay(ctx, cwd, ['hook', 'stage', '--agent', agent, '--session', sessionId], text, '--file')
  })

  // The Stop moment is the agent loop's turn-stopping interception,
  // which fires inside the open turn. `workspace/session-stop` is a
  // different event: it is dispatched only after a session archive is
  // durable, so normal stops never reach it.
  const stop = ctx.on('agent/turn-stopping', async (input, next) => {
    const result = typeof next === 'function' ? await next() : undefined
    try {
      // Official agent/turn-stopping payload carries the agent subject.
      // DSH's Agent exposes its SessionId as agent.id; the Session object
      // lives in ctx.sessions, not as agent.session.
      const agentObj = input?.agent
      const sessionId = String(agentObj?.id ?? agentObj?.session?.id ?? '')
      const session = agentObj?.session || (sessionId && ctx.sessions?.get?.(sessionId))
      const cwd = sessionCwd(ctx, session)
      if (!sessionId || !cwd) {
        logWarn(ctx, 'project-relay: turn-stopping without a session id or cwd; hook stop skipped')
        return result
      }
      // Empty card text must not skip the stop: relay hook stop still
      // runs capture/enforce and simply writes no card.
      const cap = resolveCardCharCap(cwd)
      const text = latestText(sessionId, session, cap)
      await runRelay(ctx, cwd, ['hook', 'stop', '--agent', agent, '--session', sessionId], text)
    } catch (error) {
      logWarn(ctx, 'project-relay: hook stop failed: ' + String(error))
    }
    return result
  })

  const disposed = ctx.on('session/disposed', (session) => {
    const sessionId = String(session.id)
    counts.delete(sessionId)
    lastText.delete(sessionId)
  })

  return () => { disposed(); stop(); turn() }
}

export const inject = ['sessions', 'workingDirectory']
