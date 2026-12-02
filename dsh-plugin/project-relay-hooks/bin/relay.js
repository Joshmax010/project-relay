#!/usr/bin/env node
// CLI entry for users who installed the plugin but not the Python package.
// Forwards to the bundled relay.py with the same arguments.
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

// bin/ sits one level below the package root, where scripts/ lives.
const relayPy = fileURLToPath(new URL('../scripts/relay.py', import.meta.url))
const python = process.env.DSH_PYTHON || (process.platform === 'win32' ? 'python' : 'python3')

const child = spawn(python, [relayPy, ...process.argv.slice(2)], { stdio: 'inherit' })
child.on('error', (error) => {
  console.error('relay: failed to start ' + python + ': ' + String(error))
  console.error('Set DSH_PYTHON to a Python 3.8+ interpreter.')
  process.exit(127)
})
child.on('exit', (code, signal) => {
  if (signal) process.kill(process.pid, signal)
  else process.exit(code ?? 0)
})
