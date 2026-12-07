/**
 * Thin JSON-RPC-ish client for `bridge.py`.
 *
 * The bridge is spawned per call rather than kept as a daemon: a memory write happens
 * at most a few times per turn, the Python process starts in a few hundred
 * milliseconds, and a process that cannot outlive its call cannot hold the vault's
 * SQLite connection open while another process writes.
 */

import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { mkdir } from 'node:fs/promises'
import path from 'node:path'

export class BridgeError extends Error {
  constructor(message, { command, exitCode, stderr, cause } = {}) {
    super(message, cause ? { cause } : undefined)
    this.name = 'BridgeError'
    this.command = command
    this.exitCode = exitCode
    this.stderr = stderr
  }
}

function appendLimited(chunks, chunk, limit) {
  const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk))
  const total = chunks.reduce((sum, item) => sum + item.length, 0)
  if (total + buffer.length <= limit) {
    chunks.push(buffer)
    return
  }
  const remaining = Math.max(0, limit - total)
  if (remaining > 0) chunks.push(buffer.subarray(0, remaining))
}

function tail(text, limit = 4000) {
  const value = String(text ?? '').trim()
  return value.length <= limit ? value : value.slice(-limit)
}

export class MemoryClient {
  constructor(config, logger = console) {
    this.config = config
    this.logger = logger
    this.ready = null
    this.vaultReady = false
  }

  get vaultDir() {
    return this.config.vaultDir
  }

  /** Create the vault and, when the index is absent, project the existing Markdown. */
  async ensureReady() {
    if (this.ready) return this.ready
    this.ready = (async () => {
      await mkdir(this.vaultDir, { recursive: true })
      this.vaultReady = true
      const indexPath = path.join(this.vaultDir, '.memory', 'index.db')
      if (!existsSync(indexPath)) {
        await this.run('reindex', {}, { timeoutMs: this.config.reindexTimeoutMs })
      }
      return this
    })().catch(error => {
      this.ready = null
      throw error
    })
    return this.ready
  }

  async run(command, payload = {}, options = {}) {
    if (!this.vaultReady) {
      await mkdir(this.vaultDir, { recursive: true })
      this.vaultReady = true
    }

    const timeoutMs = options.timeoutMs ?? this.config.commandTimeoutMs
    const signal = options.signal
    if (signal?.aborted) throw signal.reason ?? new Error('aborted before bridge call')

    const env = { ...process.env }
    env.PYTHONIOENCODING = 'utf-8'
    env.PYTHONUTF8 = '1'
    if (this.config.memoryRoot) {
      const existing = env.PYTHONPATH
      env.PYTHONPATH = existing
        ? `${this.config.memoryRoot}${path.delimiter}${existing}`
        : this.config.memoryRoot
    }

    const argv = [this.config.bridgePath, command, '--vault', this.vaultDir]
    let child
    try {
      child = spawn(this.config.pythonPath, argv, {
        cwd: this.vaultDir,
        env,
        windowsHide: true,
        stdio: ['pipe', 'pipe', 'pipe'],
      })
    } catch (error) {
      throw new BridgeError(`could not start the memory bridge: ${error.message}`, {
        command,
        cause: error,
      })
    }

    const stdout = []
    const stderr = []
    const maxBytes = options.maxBytes ?? 16 * 1024 * 1024
    child.stdout.on('data', chunk => appendLimited(stdout, chunk, maxBytes))
    child.stderr.on('data', chunk => appendLimited(stderr, chunk, maxBytes))
    // A bridge that exits before reading stdin can make the write fail with EPIPE;
    // the exit path below already reports the real command outcome.
    child.stdin.on('error', () => {})

    const outcome = new Promise((resolve, reject) => {
      let settled = false
      const finish = (fn, value) => {
        if (settled) return
        settled = true
        cleanup()
        fn(value)
      }
      const timer = setTimeout(() => {
        child.kill()
        finish(
          reject,
          new BridgeError(
            `memory bridge '${command}' timed out after ${timeoutMs}ms`,
            { command, stderr: tail(Buffer.concat(stderr).toString('utf8')) },
          ),
        )
      }, timeoutMs)
      if (typeof timer.unref === 'function') timer.unref()

      const onAbort = () => {
        child.kill()
        finish(reject, signal.reason ?? new Error('memory bridge aborted'))
      }
      const cleanup = () => {
        clearTimeout(timer)
        signal?.removeEventListener?.('abort', onAbort)
      }
      signal?.addEventListener?.('abort', onAbort, { once: true })
      child.once('error', error => {
        finish(
          reject,
          new BridgeError(`could not start the memory bridge: ${error.message}`, {
            command,
            cause: error,
          }),
        )
      })
      child.once('close', (code, signalName) => {
        const out = Buffer.concat(stdout).toString('utf8')
        const err = Buffer.concat(stderr).toString('utf8')
        if (code !== 0) {
          finish(
            reject,
            new BridgeError(
              `memory bridge '${command}' exited with ${code ?? signalName ?? 'unknown'}: ${tail(err) || 'no stderr'}`,
              { command, exitCode: code, stderr: err },
            ),
          )
          return
        }
        let parsed
        try {
          parsed = out.trim() ? JSON.parse(out) : {}
        } catch (error) {
          finish(
            reject,
            new BridgeError(`memory bridge '${command}' returned invalid JSON`, {
              command,
              exitCode: code,
              stderr: err,
              cause: error,
            }),
          )
          return
        }
        finish(resolve, parsed)
      })
    })

    try {
      child.stdin.end(JSON.stringify(payload ?? {}))
    } catch (error) {
      child.kill()
      throw new BridgeError(`could not send input to the memory bridge: ${error.message}`, {
        command,
        cause: error,
      })
    }
    return outcome
  }

  async reindex(options = {}) {
    await this.ensureReady()
    return this.run('reindex', {}, options)
  }

  async recall(input = {}, options = {}) {
    await this.ensureReady()
    return this.run('recall', input, options)
  }

  async appendCheckpoint(input, options = {}) {
    await this.ensureReady()
    return this.run('append-checkpoint', input, options)
  }

  async capture(input, options = {}) {
    await this.ensureReady()
    return this.run('capture', input, options)
  }

  async read(identifier, options = {}) {
    await this.ensureReady()
    return this.run('read', { identifier }, options)
  }

  async search(input = {}, options = {}) {
    await this.ensureReady()
    return this.run('search', input, options)
  }

  async doctor(input = {}, options = {}) {
    await this.ensureReady()
    return this.run('doctor', input, options)
  }
}
