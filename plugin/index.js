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

import { createArchiveScheduler } from './archive-scheduler.mjs'
import { formatBriefing } from './briefing.mjs'
import { MemoryClient } from './client.mjs'
import {
  buildCompactionCheckpoint,
  buildRememberCapture,
  buildTurnCheckpoint,
  withoutAnnotation,
} from './capture.mjs'
import { resolveConfig } from './config.mjs'
import { runArchiveMerge } from './merge.mjs'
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
    // undefined = not looked up yet; null = looked up and nothing is recorded.
    archiveRecord: undefined,
    catchUpDone: false,
  }

  /** The `llm` service, when this composition mounts one. Read lazily: it may mount later. */
  const llmService = () => {
    try {
      return ctx.get?.('llm')
    } catch {
      return undefined
    }
  }

  /**
   * The sidecar-model record, read once from the vault settings.
   *
   * With `archiveEnabled: 'auto'` this is also the answer to "should turns be journalled at all":
   * a user who has chosen the model has already said yes, and a flag that defaults to off is how
   * someone ends up with a configured model and an empty project directory.
   */
  const archiveSelection = async () => {
    if (state.archiveRecord !== undefined) return state.archiveRecord
    try {
      const result = await client.run('settings-read', {})
      state.archiveRecord = result?.settings?.archive_model ?? null
    } catch {
      // A vault that cannot be read is not a reason to cache "no model".
      return null
    }
    return state.archiveRecord
  }

  const archiveChosen = async () => {
    if (config.archiveEnabled !== 'auto') return config.archiveEnabled
    return Boolean(await archiveSelection())
  }

  /**
   * Run one merge for one session. Best-effort like every other hook: a missing model, an
   * unreachable provider, or a slow call must never fail a turn or block shutdown.
   */
  const flushArchive = async ({ sessionId, project, reason }) => {
    const selection = await archiveSelection()
    if (!selection) return
    try {
      const result = await withTimeout(
        runArchiveMerge({
          client,
          project,
          sessionId,
          selection,
          llm: llmService(),
          maxTokens: config.archiveMaxTokens,
          timeoutMs: config.archiveTimeoutMs,
          language: config.briefingLanguage === 'en' ? 'en' : 'zh',
        }),
        config.archiveTimeoutMs + 5000,
        'archive merge',
      )
      if (result?.status === 'merged') {
        logger.info?.(`memory-local: archive merged ${sessionId} (${result.cleared ?? 0} turn(s), ${reason})`)
      }
    } catch (error) {
      warnOnce('archive-merge', 'archive merge failed; turns stay journalled', error)
    }
  }

  const archiveScheduler = createArchiveScheduler({
    idleMs: config.archiveIdleMs,
    maxTurns: config.archiveMaxTurns,
    flush: flushArchive,
    onError: error => warnOnce('archive-merge', 'archive merge failed; turns stay journalled', error),
  })

  /**
   * Merge turns left behind by a session that never came back.
   *
   * Deliberately narrow: only sessions from an earlier day, at most two, and never the one that
   * is starting. Session start must stay cheap; this is recovery, not routine work.
   */
  const catchUpArchive = async (project, currentSessionId) => {
    if (state.catchUpDone) return
    state.catchUpDone = true
    if (!(await archiveChosen())) return
    const today = new Date().toLocaleDateString('sv-SE')
    try {
      const listing = await client.archivePending({ project })
      const leftovers = (listing?.sessions ?? [])
        .filter(row => Number(row.pending) > 0)
        .filter(row => row.session_id !== currentSessionId && row.day && row.day < today)
        .slice(0, 2)
      for (const row of leftovers) {
        await flushArchive({ sessionId: row.session_id, project, reason: 'catch-up' })
      }
    } catch (error) {
      warnOnce('archive-catchup', 'archive catch-up failed', error)
    }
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

  /**
   * Journal one turn into the project archive.
   *
   * Model-free and cheap on purpose: this is the copy that outlives a closed window before any
   * consolidation runs, and the archive's whole crash story rests on it. Like every other
   * hook, a failure here is a warning, never a failed turn.
   */
  const journalTurn = async (snapshot, cwd) => {
    if (!(await archiveChosen())) return false
    try {
      await client.archiveAppend(
        {
          project: cwd,
          sessionId: snapshot.sessionId,
          text: withoutAnnotation(snapshot.section),
        },
        { timeoutMs: config.writeTimeoutMs },
      )
      return true
    } catch (error) {
      warnOnce('archive-append', 'archive journal failed', error)
      return false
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
      // Best effort: a merge that is still running when the window closes finishes or does not,
      // and either way the journal keeps the turns for the next attempt.
      void archiveScheduler.flushAll('dispose')
      archiveScheduler.stop()
    }
  }, 'dsh-memory-local: vault bootstrap')

  // The settings page is optional: a headless composition may not have the
  // Typert/Web surface.  Hooks stay active either way.
  void installSettingsService(ctx, { client, config, logger }, {
    // The page knows when a model is saved; the hooks should not have to ask again.
    // The page knows when a model is saved or cleared; drop the cache so the next turn re-reads.
    onArchiveModelChosen: () => {
      state.archiveRecord = undefined
    },
  })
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

  ctx.on('agent/created', ({ agent }) => {
    if (state.disposed || config.archiveEnabled === false) return
    const session = agent?.session
    if (!session || (config.skipSubagents && isSubagent(session))) return
    void catchUpArchive(sessionCwd(ctx, session), session.id)
  })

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
      // A separate queue key: the archive write may land while the checkpoint is still
      // opening SQLite, and neither should wait for the other.
      void enqueue(`${session.id}:archive`, async () => {
        const journalled = await journalTurn(snapshot, cwd)
        // Only a landed turn arms the timer: a merge with nothing to read would spend a model
        // call on material the journal does not have.
        if (journalled) archiveScheduler.schedule(session.id, cwd)
      })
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
