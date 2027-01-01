import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { apply, fitCardText, resolveCardCharCap } from '../dsh-plugin/project-relay-hooks/index.js'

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
    ['scripts/relay_flow_common.py', 'scripts/relay_flow_common.py'],
    ['scripts/relay_cards.py', 'scripts/relay_cards.py'],
    ['scripts/relay_capture.py', 'scripts/relay_capture.py'],
    ['scripts/relay_doctor.py', 'scripts/relay_doctor.py'],
    ['scripts/relay_recipe.py', 'scripts/relay_recipe.py'],
    ['scripts/relay_inject.py', 'scripts/relay_inject.py'],
    ['scripts/relay_summary.py', 'scripts/relay_summary.py'],
    ['scripts/relay_fork.py', 'scripts/relay_fork.py'],
    ['scripts/relay_stats.py', 'scripts/relay_stats.py'],
    ['scripts/relay_sync.py', 'scripts/relay_sync.py'],
    ['scripts/relay_work.py', 'scripts/relay_work.py'],
    ['scripts/install.sh', 'scripts/install.sh'],
    ['SKILL.md', 'SKILL.md'],
    ['LICENSE', 'LICENSE'],
  ]
  for (const [sourceRel, bundledRel] of pairs) {
    const source = fs.readFileSync(path.join(repoRoot, sourceRel))
    const bundled = fs.readFileSync(path.join(pluginDir, bundledRel))
    assert.ok(
      source.equals(bundled),
      'bundled copy drifted from source: ' + bundledRel + ' - run `python scripts/sync_mirrors.py`',
    )
  }

  // skills/project-relay/SKILL.md must also match root SKILL.md byte for byte.
  const skillsSkillMd = fs.readFileSync(path.join(repoRoot, 'skills', 'project-relay', 'SKILL.md'))
  assert.ok(
    fs.readFileSync(path.join(repoRoot, 'SKILL.md')).equals(skillsSkillMd),
    'skills/project-relay/SKILL.md drifted from root SKILL.md - run `python scripts/sync_mirrors.py`',
  )

  const refDir = path.join(repoRoot, 'references')
  for (const name of fs.readdirSync(refDir)) {
    const source = fs.readFileSync(path.join(refDir, name))
    const bundledPath = path.join(pluginDir, 'references', name)
    assert.ok(fs.existsSync(bundledPath), 'missing bundled reference: ' + name)
    assert.ok(source.equals(fs.readFileSync(bundledPath)), 'bundled reference drifted: ' + name)
  }

  // Template skeletons are mirrored into the plugin too.
  const tplDir = path.join(repoRoot, 'assets', 'template-v2')
  for (const name of fs.readdirSync(tplDir)) {
    const source = fs.readFileSync(path.join(tplDir, name))
    const bundledPath = path.join(pluginDir, 'assets', 'template-v2', name)
    assert.ok(fs.existsSync(bundledPath), 'missing bundled template: ' + name)
    assert.ok(source.equals(fs.readFileSync(bundledPath)), 'bundled template drifted: ' + name)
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

// --- Scenario 4: a long assistant message is fitted, not hard-cut ---
// In the first real project 10 of 26 cards stopped mid-sentence at the cap,
// and 55% of those bodies were markdown link targets holding long absolute
// paths. The end of the message, where conclusions and next steps live, was
// what got dropped.
{
  const cap = 3000
  assert.equal(fitCardText('short text', cap), 'short text', 'text within the cap is returned unchanged')

  // Long path targets shrink to their last three segments; nothing is dropped.
  const links = Array.from({ length: 40 }, (_, i) =>
    '[File' + i + '.kt](<D:/work/app/shared/src/commonMain/kotlin/com/example/data/File' + i + '.kt:' + i + '>)').join('\n')
  const closing = '下一步：接上未完成的三项。'
  const linked = '改动如下：\n' + links + '\n' + closing
  assert.ok(linked.length > cap, 'fixture must overflow the cap')
  const fittedLinks = fitCardText(linked, cap)
  assert.ok(fittedLinks.length <= cap, 'fitted text must fit the cap')
  assert.ok(fittedLinks.includes('[File7.kt](<…/example/data/File7.kt:7>)'), 'long path targets shrink to their last three segments')
  assert.ok(!fittedLinks.includes('D:/work/app'), 'no machine-specific path prefix is left')
  assert.ok(fittedLinks.endsWith(closing), 'nothing is dropped when shortening links is enough')
  assert.ok(!fittedLinks.includes('中间省略'), 'no omission marker unless something was really omitted')

  // URLs are not paths: they stay as written.
  const url = '[docs](https://example.com/a/b/c)'
  assert.ok(fitCardText(url + ' ' + 'x'.repeat(4000), cap).includes(url), 'web links keep their target')

  // Still too long: keep the start and the end, cut on line boundaries, say how much went.
  const lines = Array.from({ length: 300 }, (_, i) => '第 ' + i + ' 行：' + '内容'.repeat(15))
  const plain = lines.join('\n')
  const fitted = fitCardText(plain, cap)
  assert.ok(fitted.length <= cap, 'fitted text must fit the cap')
  assert.ok(fitted.startsWith(lines[0]), 'the start is kept')
  assert.ok(fitted.endsWith(lines[lines.length - 1]), 'the end is kept')
  assert.ok(fitted.includes('中间省略'), 'the omission is stated')
  const head = fitted.split('\n\n…（原文共 ')[0]
  assert.ok(lines.includes(head.split('\n').pop()), 'the kept start ends on a whole line')
  const omitted = Number(/中间省略 (\d+) 字/.exec(fitted)[1])
  assert.ok(omitted > 0 && omitted < plain.length, 'the omitted count is sane')

  // Never split a surrogate pair (emoji) at a cut.
  const fittedEmoji = fitCardText('😀'.repeat(2000), cap)
  assert.ok(fittedEmoji.length <= cap, 'emoji text fits the cap')
  assert.equal(Buffer.from(fittedEmoji, 'utf8').toString('utf8'), fittedEmoji, 'no lone surrogate is left behind')

  // Both text sources go through the fitter; no call site hard-cuts any more.
  const pluginSource = fs.readFileSync(path.join(pluginDir, 'index.js'), 'utf8')
  assert.ok(!pluginSource.includes('.slice(0, 3000)'), 'no call site may hard-cut at the cap')

  // S4: custom caps from config must be honoured too.
  for (const smallCap of [1500, 200, 20]) {
    const smallFitted = fitCardText(plain, smallCap)
    assert.ok(smallFitted.length <= smallCap, 'custom cap ' + smallCap + ' respected, got ' + smallFitted.length)
    assert.ok(Buffer.from(smallFitted, 'utf8').toString('utf8') === smallFitted, 'no lone surrogate for cap ' + smallCap)
    const emojiSmall = fitCardText('😀'.repeat(300), smallCap)
    assert.ok(emojiSmall.length <= smallCap, 'emoji fits custom cap ' + smallCap)
  }
}

// --- Scenario 5 (S4): card char cap is read from project config.json ---
{
  const proj = fs.mkdtempSync(path.join(os.tmpdir(), 'relay-plugin-cap-'))
  try {
    assert.equal(resolveCardCharCap(proj), 3000, 'falls back to 3000 when no config exists')
    const cfgDir = path.join(proj, '.project-relay', 'state')
    fs.mkdirSync(cfgDir, { recursive: true })
    fs.writeFileSync(path.join(cfgDir, 'config.json'), JSON.stringify({ session_card_char_cap: 1200 }), 'utf8')
    const nested = path.join(proj, 'sub', 'dir')
    fs.mkdirSync(nested, { recursive: true })
    assert.equal(resolveCardCharCap(nested), 1200, 'reads session_card_char_cap walking up from nested cwd')
    assert.equal(fitCardText('长'.repeat(5000), resolveCardCharCap(nested)).length <= 1200, true)
    fs.writeFileSync(path.join(cfgDir, 'config.json'), '{bad json', 'utf8')
    assert.equal(resolveCardCharCap(nested), 3000, 'falls back to 3000 on broken json instead of throwing')
  } finally {
    fs.rmSync(proj, { recursive: true, force: true })
  }
}

console.log('dsh plugin tests OK')
