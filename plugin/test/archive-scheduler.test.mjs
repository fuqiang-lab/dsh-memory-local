/**
 * The archive merge scheduler, tested with real timers and a fake flush.
 *
 * The two rules it encodes are easy to get subtly wrong -- a timer that is not reset, or a
 * ceiling that fires inside the turn that closed the turn -- so they are pinned here rather
 * than discovered in a running session.
 */

import assert from 'node:assert/strict'
import test from 'node:test'

import { createArchiveScheduler } from '../archive-scheduler.mjs'

function wait(ms) {
  return new Promise(resolve => setTimeout(resolve, ms))
}

test('one quiet gap merges the session once', async () => {
  const calls = []
  const scheduler = createArchiveScheduler({
    idleMs: 20,
    flush: async details => {
      calls.push(details)
    },
  })

  scheduler.schedule('s1', '/project/a')
  assert.equal(calls.length, 0, 'nothing happens inside the turn')

  await wait(60)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].sessionId, 's1')
  assert.equal(calls[0].project, '/project/a')
  assert.equal(calls[0].reason, 'idle')
})

test('each turn pushes the idle timer back', async () => {
  const calls = []
  const scheduler = createArchiveScheduler({
    idleMs: 40,
    flush: async details => {
      calls.push(details)
    },
  })

  scheduler.schedule('s1', '/p')
  await wait(20)
  scheduler.schedule('s1', '/p')
  await wait(20)
  assert.equal(calls.length, 0, 'the second turn re-armed the timer')

  await wait(60)
  assert.equal(calls.length, 1)
})

test('the turn ceiling fires even when the session never goes quiet', async () => {
  const calls = []
  const scheduler = createArchiveScheduler({
    idleMs: 10000,
    maxTurns: 3,
    flush: async details => {
      calls.push(details)
    },
  })

  for (let turn = 0; turn < 3; turn += 1) scheduler.schedule('s1', '/p')
  await wait(20)

  assert.equal(calls.length, 1)
  assert.equal(calls[0].reason, 'turn-limit')
  assert.deepEqual(scheduler.waiting(), [])
})

test('a failing merge does not wedge the scheduler', async () => {
  const errors = []
  let attempts = 0
  const scheduler = createArchiveScheduler({
    idleMs: 10,
    flush: async () => {
      attempts += 1
      throw new Error('provider down')
    },
    onError: error => errors.push(error.message),
  })

  scheduler.schedule('s1', '/p')
  await wait(40)
  scheduler.schedule('s1', '/p')
  await wait(40)

  assert.equal(attempts, 2, 'the second turn is still schedulable')
  assert.deepEqual(errors, ['provider down', 'provider down'])
  scheduler.stop()
})

test('dispose merges what is still waiting, and stop clears the rest', async () => {
  const calls = []
  const scheduler = createArchiveScheduler({
    idleMs: 10000,
    flush: async details => {
      calls.push(details)
    },
  })

  scheduler.schedule('s1', '/p')
  scheduler.schedule('s2', '/p')
  assert.equal(scheduler.waiting().length, 2)

  await scheduler.flushAll('dispose')

  assert.deepEqual(calls.map(call => call.sessionId).sort(), ['s1', 's2'])
  assert.deepEqual(scheduler.waiting(), [])

  scheduler.schedule('s3', '/p')
  scheduler.stop()
  await wait(20)
  assert.equal(calls.length, 2, 'a stopped scheduler must not fire')
})

test('a concurrent flush is not started twice for the same session', async () => {
  let running = 0
  let peak = 0
  const scheduler = createArchiveScheduler({
    idleMs: 5,
    flush: async () => {
      running += 1
      peak = Math.max(peak, running)
      await wait(30)
      running -= 1
    },
  })

  scheduler.schedule('s1', '/p')
  await wait(12)
  scheduler.schedule('s1', '/p')
  await wait(60)

  assert.equal(peak, 1)
  scheduler.stop()
})
