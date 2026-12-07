/**
 * dsh-memory-local — Host plugin.
 *
 * Memory hooks, one rule each:
 *
 *   session start  → recall active tasks + recent work into a briefing
 *   turn stable    → append a checkpoint note for the turn
 *   compaction start → snapshot the visible conversation before it is replaced
 *   "记住…"        → capture the explicit request immediately
 *
 * The session log is the only source for what the model saw; the Markdown vault is
 * the durable memory.  Every hook is best-effort: a missing vault, an unavailable
 * Python, or a slow write must never fail agent creation or turn closure.
 */

import { randomUUID } from 'node:crypto'

import { formatBriefing } from './briefing.mjs'
import { MemoryClient } from './client.mjs'
import {
  buildCompactionCheckpoint,
  buildRememberCapture,
  buildTurnCheckpoint,
} from './capture.mjs'
import { resolveConfig } from './config.mjs'
import { installSettingsService, renderInstructionSection } from './settings-service.mjs'

export const name = 'dsh-memory-local'

/** The agent event vocabulary is the only service this plugin truly needs. */
export const inject = ['agents']

function errorMessage(error) {
  return error instanceof Error ? error.message : String(error)
}

function deepFreeze(value) {
  if (value && typeof value === 'object' && !Object.isFrozen(value)) {
    Object.freeze(value)
    for (const key of Object.keys(value)) deepFreeze(value[key])
  }
  return value
}

function createInjectedMessage(text, form) {
  return deepFreeze({
    id: randomUUID(),
    role: 'user',
    content: [{ type: 'text', text }],
    source: { kind: 'memory-local', ...(form ? { form } : {}) },
  })
}

function withTimeout(promise, timeoutMs, label) {
  let timer
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => {
      reject(new Error(`${label} timed out after ${timeoutMs}ms`))
    }, timeoutMs)
    if (typeof timer.unref === 'function') timer.unref()
  })
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer))
}

function hasVisibleBriefing(session) {
  const nodes = session?.surface?.nodes
  const events = Array.isArray(nodes) && nodes.length > 0
    ? nodes.map(seq => {
        try {
          return session.eventAt?.(seq)
        } catch {
          return undefined
        }
      }).filter(Boolean)
    : (session?.ownEvents?.() ?? [])
  return events.some(event => event?.type === 'user/message'
    && event.data?.source?.kind === 'memory-local'
    && event.data?.source?.form === 'recall')
}

function isSubagent(session) {
  return session?.header?.origin === 'subagent'
}

function sessionCwd(ctx, session) {
  try {
    const working = ctx.get?.('workingDirectory')
    const directory = working?.get?.(session)
    if (typeof directory === 'string' && directory.length > 0) return directory
  } catch {
    // The service is optional; the header still carries the creation directory.
  }
  return session?.header?.cwd || process.cwd()
}

function briefingRequest(config) {
  return {
    since: config.recallSince,
    active_categories: config.activeCategories,
    active_note_types: config.activeNoteTypes,
    active_limit: config.activeLimit,
    recent_limit: config.recentLimit,
    checkpoint_limit: config.includeCheckpoints ? config.checkpointLimit : 0,
    context_roots: config.contextRoots,
    context_depth: config.contextDepth,
    context_related: config.contextRelated,
  }
}

/**
 * Register the three hooks and the optional lifecycle catch-up.
 * @param {object} ctx - Cordis plugin context.
 * @param {object} rawConfig - the bundle row's config.
 */
export function apply(ctx, rawConfig) {
  const config = resolveConfig(rawConfig)
  const logger = ctx.logger ?? console
  if (!config.enabled) {
    logger.info?.('memory-local: disabled by config')
    return
  }

  const client = new MemoryClient(config, logger)
  const state = {
    disposed: false,
    queues: new Map(),
    capturedMessages: new Set(),
    warned: new Set(),
  }

  const warnOnce = (key, message, error) => {
    if (state.warned.has(key)) return
    state.warned.add(key)
    logger.warn?.(`memory-local: ${message}${error ? `: ${errorMessage(error)}` : ''}`)
  }

  const enqueue = (key, task) => {
    const previous = state.queues.get(key) ?? Promise.resolve()
    const tail = previous.then(task, task)
    const settled = tail.then(() => undefined, () => undefined)
    state.queues.set(key, settled)
    settled.finally(() => {
      if (state.queues.get(key) === settled) state.queues.delete(key)
    })
    return tail
  }

  const writeCheckpoint = async (snapshot, label) => {
    try {
      const result = await client.appendCheckpoint(snapshot, { timeoutMs: config.writeTimeoutMs })
      if (result?.status === 'created' || result?.status === 'appended' || result?.status === 'rewritten') {
        logger.info?.(`memory-local: ${label} checkpoint ${result.status} ${result.file_path}`)
      }
      return result
    } catch (error) {
      warnOnce(`checkpoint:${snapshot.reason}`, `${label} checkpoint failed`, error)
      return undefined
    }
  }

  const recallForAgent = async ({ agent, signal }) => {
    if (state.disposed || !config.recallOnStart) return
    if (signal?.aborted) return
    const session = agent?.session
    if (!session || (config.skipSubagents && isSubagent(session))) return
    if (hasVisibleBriefing(session)) return

    const cwd = sessionCwd(ctx, session)
    try {
      const recall = await withTimeout(
        client.recall(briefingRequest(config), { signal, timeoutMs: config.recallTimeoutMs }),
        config.recallTimeoutMs + 500,
        'memory recall',
      )
      if (state.disposed || signal?.aborted) return
      const briefing = formatBriefing(recall, config)
      if (!briefing) return
      agent.inject(createInjectedMessage(briefing, 'recall'))
      const counts = recall?.stats ?? {}
      logger.info?.(
        `memory-local: briefing injected (${counts.active_tasks ?? 0} active task(s), `
        + `${counts.recent ?? 0} recent change(s))`,
      )
    } catch (error) {
      warnOnce('recall', 'session-start recall failed', error)
    }
  }

  ctx.effect?.(() => {
    void client.ensureReady()
      .then(() => {
        if (state.disposed || !config.reindexOnStart) return
        return client.reindex({ timeoutMs: config.reindexTimeoutMs })
      })
      .catch(error => warnOnce('reindex', 'vault bootstrap/reindex failed', error))
    return () => {
      state.disposed = true
    }
  }, 'dsh-memory-local: vault bootstrap')

  // The settings page is optional: a headless composition may not have the
  // Typert/Web surface.  Hooks stay active either way.
  void installSettingsService(ctx, { client, config, logger })
    .then(({ state: settingsState }) => {
      const systemPrompt = ctx.get('systemPrompt')
      if (!systemPrompt) return
      ctx.effect(() => systemPrompt.section({
        name: 'memory-local:instructions',
        order: 700,
        interpolate: false,
        text: () => renderInstructionSection(settingsState, config),
      }), 'dsh-memory-local: user instructions section')
    })
    .catch(error => warnOnce('settings', 'settings service unavailable', error))

  ctx.on('agent/created', payload => recallForAgent(payload))

  ctx.on('agent/turn-stopping', async ({ agent, turn, signal }) => {
    if (state.disposed || !config.checkpointOnTurnEnd) return
    if (signal?.aborted) return
    const session = agent?.session
    if (!session || (config.skipSubagents && isSubagent(session))) return
    const cwd = sessionCwd(ctx, session)
    try {
      const snapshot = buildTurnCheckpoint({
        session,
        turn,
        cwd,
        config,
        reason: 'turn-end',
      })
      if (!snapshot) return
      await enqueue(session.id, () => writeCheckpoint(snapshot, 'turn-end'))
    } catch (error) {
      warnOnce('turn-checkpoint', 'turn checkpoint failed', error)
    }
  })

  ctx.on('session/event', (session, event) => {
    if (state.disposed || !session || !event) return
    if (config.skipSubagents && isSubagent(session)) return

    if (event.type === 'compaction/start') {
      if (!config.checkpointOnCompaction) return
      try {
        const cwd = sessionCwd(ctx, session)
        const snapshot = buildCompactionCheckpoint({ session, event, cwd, config })
        if (!snapshot) return
        // session/event is a synchronous publish; the text was copied above, so the
        // write may overlap the summarization that is about to replace the surface.
        void enqueue(session.id, () => writeCheckpoint(snapshot, 'pre-compaction'))
      } catch (error) {
        warnOnce('compaction-checkpoint', 'pre-compaction checkpoint failed', error)
      }
      return
    }

    if (event.type !== 'user/message') return
    if (!config.captureOnRemember) return
    try {
      const cwd = sessionCwd(ctx, session)
      const snapshot = buildRememberCapture({ session, event, cwd, config })
      if (!snapshot) return
      const messageId = event.data?.id ?? `${event.seq}`
      if (state.capturedMessages.has(messageId)) return
      if (state.capturedMessages.size > 2000) state.capturedMessages.clear()
      state.capturedMessages.add(messageId)
      void enqueue(session.id, async () => {
        try {
          const result = await client.capture(snapshot, { timeoutMs: config.writeTimeoutMs })
          logger.info?.(`memory-local: remembered ${result.file_path}`)
        } catch (error) {
          warnOnce('remember', 'remember capture failed', error)
        }
      })
    } catch (error) {
      warnOnce('remember-detect', 'remember detection failed', error)
    }
  })
}
