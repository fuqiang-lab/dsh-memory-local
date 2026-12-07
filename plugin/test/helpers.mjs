import { execFile } from 'node:child_process'
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { promisify } from 'node:util'

import { resolveConfig } from '../config.mjs'

const execFileAsync = promisify(execFile)

export const PLUGIN_DIR = path.resolve(import.meta.dirname, '..')
export const REPO_ROOT = path.resolve(PLUGIN_DIR, '..')
export const PYTHON = process.platform === 'win32'
  ? path.join(REPO_ROOT, '.venv', 'Scripts', 'python.exe')
  : path.join(REPO_ROOT, '.venv', 'bin', 'python')
export const MEMORY_ROOT = path.join(REPO_ROOT, 'src')

export async function temporaryVault(prefix = 'dsh-memory-local-test-') {
  const dir = await mkdtemp(path.join(os.tmpdir(), prefix))
  return {
    dir,
    async cleanup() {
      // Windows keeps a SQLite file busy for a short time after the bridge exits.
      for (let attempt = 0; attempt < 12; attempt += 1) {
        try {
          await rm(dir, { recursive: true, force: true, maxRetries: 2, retryDelay: 100 })
          return
        } catch (error) {
          if (attempt === 11) {
            // A leftover temp directory is preferable to failing a passing test.
            return
          }
          await new Promise(resolve => setTimeout(resolve, 250))
        }
      }
    },
  }
}

export function testConfig(vaultDir, overrides = {}) {
  return resolveConfig({
    vaultDir,
    pythonPath: PYTHON,
    memoryRoot: MEMORY_ROOT,
    reindexOnStart: false,
    ...overrides,
  })
}

export function silentLogger() {
  const entries = { info: [], warn: [], error: [] }
  return {
    entries,
    info(message) { entries.info.push(String(message)) },
    warn(message) { entries.warn.push(String(message)) },
    error(message) { entries.error.push(String(message)) },
    dispose() {},
  }
}

export async function writeNote(vaultDir, relativePath, content) {
  const absolute = path.join(vaultDir, relativePath)
  await mkdir(path.dirname(absolute), { recursive: true })
  await writeFile(absolute, content, 'utf8')
  return absolute
}

/** Write the fixture files, then project them through the real CLI once. */
export async function seedAndReindex(vaultDir, files) {
  for (const [relativePath, content] of Object.entries(files)) {
    await writeNote(vaultDir, relativePath, content)
  }
  await execFileAsync(PYTHON, ['-m', 'memory.cli', '--vault', vaultDir, 'reindex'], {
    cwd: vaultDir,
    env: {
      ...process.env,
      PYTHONPATH: `${MEMORY_ROOT}${path.delimiter}${process.env.PYTHONPATH ?? ''}`,
      PYTHONIOENCODING: 'utf-8',
      PYTHONUTF8: '1',
    },
    windowsHide: true,
  })
}

export function makeSession({ id = 'session-test-0001', cwd = process.cwd(), events = [] } = {}) {
  const log = []
  const session = {
    id,
    header: { createdAt: Date.now(), cwd },
    add(type, data, extra = {}) {
      const event = { type, data, seq: log.length, time: Date.now(), ...extra }
      log.push(event)
      return event
    },
    addRaw(event) {
      log.push({ ...event, seq: event.seq ?? log.length })
      return log[log.length - 1]
    },
    ownEvents() {
      return log
    },
    eventAt(seq) {
      return log.find(event => event.seq === seq)
    },
    get seq() {
      return log.length
    },
    get surface() {
      const nodes = log
        .filter(event => ['user/message', 'assistant/message', 'tool/result'].includes(event.type))
        .filter(event => event.surfaceOp === 'append' || event.surfaceOp?.op === 'replace')
        .map(event => event.seq)
      return { nodes }
    },
  }
  for (const event of events) session.addRaw(event)
  return session
}

export function fakeAgent(session) {
  return {
    id: session.id,
    session,
    injected: [],
    inject(message) {
      this.injected.push(message)
    },
  }
}

export function makeCtx() {
  const listeners = new Map()
  const effects = []
  const ctx = {
    logger: silentLogger(),
    on(name, listener) {
      const list = listeners.get(name) ?? []
      list.push(listener)
      listeners.set(name, list)
      return () => {
        const current = listeners.get(name) ?? []
        listeners.set(name, current.filter(item => item !== listener))
      }
    },
    get() {
      return undefined
    },
    effect(factory) {
      const cleanup = factory()
      effects.push(cleanup)
      return cleanup
    },
    async emit(name, ...args) {
      for (const listener of [...(listeners.get(name) ?? [])]) {
        await listener(...args)
      }
    },
    dispose() {
      while (effects.length > 0) {
        const cleanup = effects.pop()
        try {
          cleanup?.()
        } catch {
          // Tests only need the hook cleanup to run.
        }
      }
      listeners.clear()
    },
  }
  return ctx
}

export async function waitFor(predicate, { timeoutMs = 20000, intervalMs = 50 } = {}) {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    const value = await predicate()
    if (value) return value
    await new Promise(resolve => setTimeout(resolve, intervalMs))
  }
  throw new Error(`condition not met within ${timeoutMs}ms`)
}
