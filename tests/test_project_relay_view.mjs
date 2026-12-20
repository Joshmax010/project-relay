import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { apply } from '../dsh-plugin/project-relay-view/index.js'

const here = path.dirname(fileURLToPath(import.meta.url))
const client = fs.readFileSync(path.join(here, '..', 'dsh-plugin', 'project-relay-view', 'client.js'), 'utf8')
for (const slot of ['conversation.view', 'conversation.session.panel.section', 'sidebar.panellist', 'main']) {
  assert.ok(client.includes(slot), 'client must register ' + slot)
}
assert.ok(client.includes('sidebar.panellist'), 'sidebar entry must exist')
assert.ok(!client.includes('buildProjectView'), 'client no longer owns archive parsing')

let route = null
const ctx = {
  effect(fn) { return fn() },
  connection: { fetch: { register(r) { route = r; return () => {} } } },
  sessions: { get() { return null } },
  workingDirectory: { get() { return null } },
}
apply(ctx)
assert.equal(route.path, '/api/project-relay/view')
assert.deepEqual(route.methods, ['GET'])

let res = await route.fetch(new Request('http://x/api/project-relay/view?sessionId=sess-x'))
assert.equal(res.status, 400)
assert.equal((await res.json()).error, 'no_session')

res = await route.fetch(new Request('http://x/api/project-relay/view'))
const page = await res.json()
assert.equal(page.ok, true)
assert.equal(page.found, false)
assert.ok(Array.isArray(page.knownProjects))

console.log('project-relay-view tests OK')
