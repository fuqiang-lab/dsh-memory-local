/**
 * The archive half of the client: project-scoped writes through the same bridge.
 *
 * These run against a temporary project directory, not a vault, because that is the whole
 * point of the archive -- a session in a project that never had a vault must still be able
 * to leave a record behind.
 */

import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import path from 'node:path'
import test from 'node:test'

import { MemoryClient } from '../client.mjs'
import { silentLogger, temporaryVault, testConfig } from './helpers.mjs'

const DAY = '2026-12-07'

const SEGMENT = `## Decisions

- the cache layer speaks Memcached, because Redis is not reachable from the build host

## Current state

- the CLI and the cache adapter are wired
`

async function projectClient(t) {
  const project = await temporaryVault('dsh-memory-local-archive-')
  t.after(() => project.cleanup())
  const client = new MemoryClient(testConfig(path.join(project.dir, 'vault')), silentLogger())
  return { project: project.dir, client }
}

test('a turn is journalled in the project without creating a vault', async t => {
  const { project, client } = await projectClient(t)

  const result = await client.archiveAppend({
    project,
    sessionId: 'sess-a',
    text: 'asked about the cache',
    day: DAY,
  })

  assert.equal(result.status, 'recorded')
  assert.equal(result.pending, 1)
  const journal = await readFile(
    path.join(project, '.agents', 'memory', '.pending.jsonl'),
    'utf8',
  )
  assert.match(journal, /asked about the cache/)
  // ensureReady was never called, so no vault was made and nothing was projected.
  await assert.rejects(() => readFile(path.join(project, 'vault', '.memory', 'index.db')))
})

test('context and merge round-trip one segment through the real bridge', async t => {
  const { project, client } = await projectClient(t)
  await client.archiveAppend({ project, sessionId: 'sess-a', text: 'first', day: DAY })

  const context = await client.archiveContext({ project, sessionId: 'sess-a', day: DAY })
  assert.equal(context.segment, '')
  assert.deepEqual(context.pending, ['first'])
  assert.ok(context.watermark)

  const merged = await client.archiveMerge({
    project,
    sessionId: 'sess-a',
    day: DAY,
    body: SEGMENT,
    expectedChecksum: context.checksum,
    watermark: context.watermark,
    projectBody: SEGMENT,
    projectChecksum: context.project_checksum,
  })

  assert.equal(merged.status, 'merged')
  assert.equal(merged.cleared, 1)
  assert.equal(merged.project.status, 'folded')

  const day = await readFile(path.join(project, '.agents', 'memory', `${DAY}.md`), 'utf8')
  assert.match(day, /# sess-a/)
  assert.match(day, /speaks Memcached/)

  const digest = await readFile(path.join(project, '.agents', 'memory', 'project.md'), 'utf8')
  assert.match(digest, /# Project/)
  assert.match(digest, /speaks Memcached/)

  const pointer = await readFile(path.join(project, '.agents', 'README.md'), 'utf8')
  assert.match(pointer, /memory\/project\.md/)

  const after = await client.archiveContext({ project, sessionId: 'sess-a', day: DAY })
  assert.deepEqual(after.pending, [])
  assert.equal(after.project_due, false)
})

test('a hand-edited archive comes back as a conflict, not an exception', async t => {
  const { project, client } = await projectClient(t)
  const first = await client.archiveMerge({
    project,
    sessionId: 'sess-a',
    day: DAY,
    body: SEGMENT,
  })
  assert.equal(first.status, 'merged')

  const stale = await client.archiveMerge({
    project,
    sessionId: 'sess-a',
    day: DAY,
    body: '## Decisions\n\n- rewritten\n',
    expectedChecksum: '0'.repeat(64),
  })

  assert.equal(stale.status, 'conflict')
  const day = await readFile(path.join(project, '.agents', 'memory', `${DAY}.md`), 'utf8')
  assert.match(day, /speaks Memcached/)
})

test('a missing session id is refused before a process is spawned', async t => {
  const { project, client } = await projectClient(t)

  await assert.rejects(
    () => client.archiveAppend({ project, text: 'no session' }),
    error => error instanceof TypeError && /sessionId/.test(error.message),
  )
})
