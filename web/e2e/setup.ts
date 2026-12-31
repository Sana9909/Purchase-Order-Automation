import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, openSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { PORT, URL } from '../playwright.config'

const READY = 15 // the eight orders of server.py, and the seven sample emails of `poauto dev`

/** Starts the app, waits until every sample email is processed, and stops it after the tests. */
export default async function setup() {
  if (await fetch(`${URL}/healthz`).then(() => true, () => false)) throw new Error(`Port ${PORT} is in use. Set E2E_PORT to a free one.`)
  const root = resolve(import.meta.dirname, '../..')
  const local = [join(root, '.venv/Scripts/python.exe'), join(root, '.venv/bin/python')].find(existsSync)
  const folder = mkdtempSync(join(tmpdir(), 'poauto-e2e-')), log = join(folder, 'server.log'), out = openSync(log, 'w')
  const server = spawn(process.env.E2E_PYTHON ?? local ?? 'python', [join(import.meta.dirname, 'server.py'), String(PORT), folder], { stdio: ['pipe', out, out] })
  const gone = new Promise<void>(done => { server.once('exit', () => done()); server.once('error', () => done()) })
  let running = true
  void gone.then(() => { running = false })
  const stop = async () => {
    server.stdin!.end()
    const late = setTimeout(() => server.kill('SIGKILL'), 40_000)
    await gone
    clearTimeout(late)
    try { rmSync(folder, { recursive: true, force: true, maxRetries: 5 }) } catch { /* a file is still held; the system clears its temporary folder */ }
  }
  const end = Date.now() + 90_000
  let seen = 'no answer'
  while (running && Date.now() < end) {
    try {
      const login = await fetch(`${URL}/api/dev/login`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ name: 'setup', roles: ['viewer'] }) })
      const headers = { authorization: `Bearer ${(await login.json()).token}` }
      const [mail, pos] = await Promise.all(['emails', 'pos'].map(async p => (await fetch(`${URL}/api/${p}`, { headers })).json()))
      const busy = pos.items.filter((p: { state: string }) => ['extracting', 'validating', 'simulating'].includes(p.state)).length
      const waiting = pos.items.filter((p: { state: string }) => p.state === 'awaiting_approval').length
      seen = `${mail.total} emails, ${pos.total} orders, ${busy} in progress, ${waiting} awaiting approval`
      if (mail.total >= READY && !mail.counts.waiting && !busy && pos.total >= 13) return stop
    } catch { /* not up yet */ }
    await new Promise(r => setTimeout(r, 500))
  }
  const tail = readFileSync(log, 'utf8').slice(-3000)
  await stop()
  throw new Error(`The app was not ready (${seen}).\n${tail}`)
}
