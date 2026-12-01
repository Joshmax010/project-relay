import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { apply } from '../dsh-plugin/project-relay-hooks/index.js'

// import.meta.dirname needs Node 20.11+, but the package supports Node 18.
const repoRoot = fileURLToPath(new URL('..', import.meta.url))
const pluginDir = path.join(repoRoot, 'dsh-plugin', 'project-relay-hooks')

function makeCtx(cwd, warnings) {
  const listeners = new Map()
  const ctx = {
    logger: { warn: (message) => warnings.push(message) },
    on: (name, fn) => { listeners.set(name, fn); return () => {} },
    sessions: { get: (id) => ({ id, header: {} }) },
    workingDirectory: { get: () => cwd },
  }
  return { ctx, listeners }
}

// --- Scenario 1: self-contained lookup works on Windows ---
// A bare temp dir holds no skill tree, so only the plugin's own scripts/relay.py
// can be found. URL.pathname yields '/D:/dir%20name/' on Windows and the bundled
// candidate silently misses; the plugin then logged 'relay.py not found'.
{
  const bare = fs.mkdtempSync(path.join(os.tmpdir(), 'relay-plugin-bare-'))
  const warnings = []
  const { ctx, listeners } = makeCtx(bare, warnings)
  try {
    const cleanup = apply(ctx, { stageEveryTurns: 10 })
    const stop = listeners.get('agent/turn-stopping')
    assert.equal(typeof stop, 'function')
    // Real DSH 0.2.2 shape: Agent carries only its SessionId; Session comes from ctx.sessions.
    const result = await stop({ agent: { id: 'sess-1' }, turn: 1, signal: {} }, async () => 'next-result')
    assert.equal(result, 'next-result')
    assert.ok(
      !warnings.some((message) => message.includes('relay.py not found')),
      'bundled relay.py was not found; warnings: ' + JSON.stringify(warnings),
    )
    cleanup()
  } finally {
    fs.rmSync(bare, { recursive: true, force: true })
  }
}

// --- Scenario 2: an agent payload without a session warns instead of throwing ---
{
  const bare = fs.mkdtempSync(path.join(os.tmpdir(), 'relay-plugin-nosess-'))
  const warnings = []
  const { ctx, listeners } = makeCtx(bare, warnings)
  try {
    const cleanup = apply(ctx, { stageEveryTurns: 10 })
    const stop = listeners.get('agent/turn-stopping')
    const result = await stop({ agent: {} }, async () => 'empty')
    assert.equal(result, 'empty')
    assert.ok(warnings.some((message) => message.includes('without a session')))
    assert.equal(typeof listeners.get('session/disposed'), 'function')
    listeners.get('session/disposed')({ id: 'sess-1' })
    cleanup()
  } finally {
    fs.rmSync(bare, { recursive: true, force: true })
  }
}

// --- Scenario 3: bundled copies must not drift from their sources ---
// Static copies rot silently; assert byte equality for every mirrored file.
{
  const pairs = [
    ['scripts/relay.py', 'scripts/relay.py'],
    ['scripts/relay_flow.py', 'scripts/relay_flow.py'],
    ['scripts/relay_fork.py', 'scripts/relay_fork.py'],
    ['scripts/relay_stats.py', 'scripts/relay_stats.py'],
    ['scripts/relay_sync.py', 'scripts/relay_sync.py'],
    ['scripts/relay_work.py', 'scripts/relay_work.py'],
    ['SKILL.md', 'SKILL.md'],
    ['LICENSE', 'LICENSE'],
  ]
  for (const [sourceRel, bundledRel] of pairs) {
    const source = fs.readFileSync(path.join(repoRoot, sourceRel))
    const bundled = fs.readFileSync(path.join(pluginDir, bundledRel))
    assert.ok(
      source.equals(bundled),
      'bundled copy drifted from source: ' + bundledRel + ' - re-copy it from ' + sourceRel,
    )
  }

  const refDir = path.join(repoRoot, 'references')
  for (const name of fs.readdirSync(refDir)) {
    const source = fs.readFileSync(path.join(refDir, name))
    const bundledPath = path.join(pluginDir, 'references', name)
    assert.ok(fs.existsSync(bundledPath), 'missing bundled reference: ' + name)
    assert.ok(source.equals(fs.readFileSync(bundledPath)), 'bundled reference drifted: ' + name)
  }
}


// --- Scenario 4: Config rejects values relay cannot honour ---
// A fractional interval silently became 10, and an agent id with a space made
// every hook subprocess fail. Both must be rejected at config time.
{
  const mod = await import('../dsh-plugin/project-relay-hooks/index.js')
  const Config = mod.Config
  const resolve = (value) => {
    try {
      const out = typeof Config.resolve === 'function' ? Config.resolve(value) : Config(value)
      return { ok: true, value: out }
    } catch (error) {
      return { ok: false, error: String(error.message || error) }
    }
  }

  const defaults = resolve({})
  assert.ok(defaults.ok, 'defaults must resolve')
  assert.equal(defaults.value.agent, 'deepseek-harness')
  assert.equal(defaults.value.stageEveryTurns, 10)

  assert.equal(resolve({ stageEveryTurns: 2.5 }).ok, false, 'fractional interval must be rejected')
  assert.equal(resolve({ stageEveryTurns: 0 }).ok, false, 'zero interval must be rejected')
  assert.equal(resolve({ stageEveryTurns: 101 }).ok, false, 'interval above 100 must be rejected')
  assert.equal(resolve({ stageEveryTurns: 5 }).ok, true, 'valid interval must be accepted')

  assert.equal(resolve({ agent: 'bad name' }).ok, false, 'agent id with a space must be rejected')
  assert.equal(resolve({ agent: '-leading' }).ok, false, 'agent id starting with a dash must be rejected')
  assert.equal(resolve({ agent: 'good-name_1' }).ok, true, 'valid agent id must be accepted')
}

console.log('dsh plugin tests OK')
