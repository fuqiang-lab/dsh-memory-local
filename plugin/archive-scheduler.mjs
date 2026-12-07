/**
 * When to consolidate a session, kept out of the plugin so it can be tested with real timers.
 *
 * Two rules, and they answer different worries. Idle means "the user has stopped talking": the
 * merge waits for a quiet gap so it summarizes a conversation that is actually over. A turn
 * ceiling means "this session will never go quiet": a long working session would otherwise keep
 * pushing its own merge into the future until the window closes.
 *
 * The timer is not a definition of "session end". A user who goes to lunch comes back to the
 * same session, and merging early is harmless because consolidation is a revision -- it costs a
 * model call, not correctness.
 */

export function createArchiveScheduler({
  idleMs = 300000,
  maxTurns = 8,
  flush,
  onError,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
} = {}) {
  if (typeof flush !== 'function') throw new TypeError('an archive scheduler needs a flush function')

  const entries = new Map()

  const clearEntry = entry => {
    if (entry.timer !== null) {
      clearTimer(entry.timer)
      entry.timer = null
    }
  }

  const run = async (sessionId, reason) => {
    const entry = entries.get(sessionId)
    if (!entry || entry.running || entry.turns === 0) return
    clearEntry(entry)
    entry.turns = 0
    entry.running = true
    try {
      await flush({ sessionId, project: entry.project, reason })
    } catch (error) {
      // A failed merge must not wedge the scheduler: the pending journal still holds the turns,
      // so the next attempt starts from the same material.
      onError?.(error, { sessionId, reason })
    } finally {
      entry.running = false
    }
  }

  return {
    /**
     * Record one journalled turn and (re)arm the idle timer.
     * @param {string} sessionId - session the turn belongs to.
     * @param {string} project - project directory the archive lives in.
     */
    schedule(sessionId, project) {
      const entry = entries.get(sessionId) ?? { turns: 0, timer: null, running: false, project }
      entry.project = project
      entry.turns += 1
      entries.set(sessionId, entry)

      if (entry.turns >= maxTurns) {
        // Fire on the next tick: `schedule` is called from a turn-stopping handler, and a merge
        // must never run inside the handler that closed the turn.
        clearEntry(entry)
        setTimer(() => void run(sessionId, 'turn-limit'), 0)
        return
      }

      clearEntry(entry)
      entry.timer = setTimer(() => void run(sessionId, 'idle'), idleMs)
      if (typeof entry.timer?.unref === 'function') entry.timer.unref()
    },

    /** Merge everything with unmerged turns, without waiting. Used when the plugin is disposed. */
    async flushAll(reason = 'dispose') {
      const pending = [...entries.entries()]
        .filter(([, entry]) => entry.turns > 0)
        .map(([sessionId]) => sessionId)
      await Promise.all(pending.map(sessionId => run(sessionId, reason)))
    },

    /** Forget every timer without merging. */
    stop() {
      for (const entry of entries.values()) clearEntry(entry)
      entries.clear()
    },

    /** Turns journalled but not merged yet, for diagnostics and tests. */
    waiting() {
      return [...entries.entries()]
        .filter(([, entry]) => entry.turns > 0)
        .map(([sessionId, entry]) => ({ sessionId, turns: entry.turns, project: entry.project }))
    },
  }
}
