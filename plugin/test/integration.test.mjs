import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import test from 'node:test'

import { MemoryClient } from '../client.mjs'
import { buildTurnCheckpoint } from '../capture.mjs'
import { seedAndReindex, silentLogger, temporaryVault, testConfig } from './helpers.mjs'

const FIXTURES = {
  'notes/launch.md': `---
title: Launch Plan
type: task
tags: [release]
---
# Launch Plan

## Tasks
- [goal] Ship the plugin
- [status] in progress
`,
  'notes/research.md': `---
title: Memory research
type: note
---
# Memory research

- [task] Review the memory hooks
- depends_on [[Launch Plan]]
`,
  'notes/done.md': `---
title: Old task
type: task
---
# Old task

- [goal] An old goal
- [status] done
`,
  'notes/idea.md': `---
title: Fusion idea
type: decision
---
# Fusion idea

- [decision] Use RRF fusion
`,
  'notes/roadmap.md': `---
title: Q1 roadmap
type: plan
---
# Q1 roadmap

- [decision] Ship memory before search
`,
}

test('the bridge projects, recalls, captures, checkpoints, and searches a real vault', async t => {
  const vault = await temporaryVault()
  t.after(() => vault.cleanup())
  await seedAndReindex(vault.dir, FIXTURES)

  const client = new MemoryClient(testConfig(vault.dir), silentLogger())
  await client.ensureReady()

  const recall = await client.recall({
    since: '14d',
    active_categories: ['goal', 'task', 'open'],
    active_limit: 6,
    recent_limit: 12,
    context_roots: 3,
    context_depth: 1,
    context_related: 5,
  })
  assert.equal(recall.vault, vault.dir)
  const titles = recall.active_tasks.map(task => task.title)
  assert.ok(titles.includes('Launch Plan'), `expected Launch Plan in ${JSON.stringify(titles)}`)
  assert.ok(titles.includes('Memory research'), `expected Memory research in ${JSON.stringify(titles)}`)
  assert.ok(titles.includes('Q1 roadmap'), `a type=plan note must be active even without a task observation: ${JSON.stringify(titles)}`)
  assert.ok(!titles.includes('Old task'), 'a task with [status] done must not be active')

  const launchGraph = recall.graph.find(item => item.root === 'notes/launch.md')
  assert.ok(launchGraph, 'the active task should have graph context')
  assert.ok(
    launchGraph.related.some(item => item.title === 'Memory research' && item.direction === 'in'),
    JSON.stringify(launchGraph),
  )

  assert.ok(recall.recent.some(item => item.file_path === 'notes/idea.md'))

  const captured = await client.capture({
    path: 'captures/test-remember.md',
    title: 'Remembered: WAL',
    content: '# Remembered: WAL\n\n- [capture] Use WAL mode\n',
    note_type: 'capture',
    tags: ['capture', 'test'],
    metadata: { session_id: 'session-test', permalink: 'capture-test-wal' },
  })
  assert.equal(captured.status, 'created')
  assert.equal(captured.permalink, 'capture-test-wal')
  const capturedNote = await client.read('captures/test-remember.md')
  assert.match(capturedNote.body, /Use WAL mode/u)
  assert.equal(capturedNote.note_type, 'capture')

  const first = {
    path: 'sessions/session-test.md',
    header: '# Session test\n\n- [会话] session-test\n',
    section: '### Turn 1\n\n- [请求] hello\n\n<!-- dsh-memory-local:seq=1 -->',
    seq: 1,
    title: 'Session test',
    note_type: 'session',
    tags: ['session', 'test'],
    metadata: { session_id: 'session-test' },
  }
  const created = await client.appendCheckpoint(first)
  assert.equal(created.status, 'created')
  const second = {
    ...first,
    section: '### Turn 2\n\n- [请求] again\n\n<!-- dsh-memory-local:seq=2 -->',
    seq: 2,
  }
  assert.equal((await client.appendCheckpoint(second)).status, 'appended')
  const duplicate = {
    ...first,
    section: '### Turn 1 duplicate\n\n<!-- dsh-memory-local:seq=1 -->',
    seq: 1,
  }
  assert.equal((await client.appendCheckpoint(duplicate)).status, 'skipped')

  const checkpoint = await client.read('sessions/session-test.md')
  assert.match(checkpoint.body, /Turn 1/u)
  assert.match(checkpoint.body, /Turn 2/u)
  assert.doesNotMatch(checkpoint.body, /duplicate/u)

  // A human removing the section must not lose the note: the rewrite restores it.
  const checkpointPath = path.join(vault.dir, 'sessions', 'session-test.md')
  const stripped = (await readFile(checkpointPath, 'utf8')).replace(/\n## Checkpoints[\s\S]*$/u, '\n')
  await writeFile(checkpointPath, stripped, 'utf8')
  // Deliberately do not reindex: the bridge must notice the stale checksum,
  // reindex, and still recover the missing section.
  const rewritten = await client.appendCheckpoint({
    ...first,
    section: '### Turn 3\n\n- [请求] restored\n\n<!-- dsh-memory-local:seq=3 -->',
    seq: 3,
  })
  assert.equal(rewritten.status, 'rewritten')
  const restored = await client.read('sessions/session-test.md')
  assert.match(restored.body, /## Checkpoints/u)
  assert.match(restored.body, /Turn 3/u)

  // A file on disk that the index has not seen is indexed, then appended to.
  const unindexedPath = path.join(vault.dir, 'sessions', 'session-unindexed.md')
  await mkdir(path.dirname(unindexedPath), { recursive: true })
  await writeFile(unindexedPath, '# Manual session\n\n## Checkpoints\n\n### Existing\n', 'utf8')
  const adopted = await client.appendCheckpoint({
    ...first,
    path: 'sessions/session-unindexed.md',
    section: '### Turn 1\n\n<!-- dsh-memory-local:seq=1 -->',
    seq: 1,
  })
  assert.equal(adopted.status, 'appended')
  const adoptedNote = await client.read('sessions/session-unindexed.md')
  assert.match(adoptedNote.body, /Existing/u)
  assert.match(adoptedNote.body, /Turn 1/u)

  // A marker-looking line inside a fenced transcript must not advance the watermark.
  const spoofedPath = path.join(vault.dir, 'sessions', 'session-spoof.md')
  await writeFile(spoofedPath, [
    '# Spoofed session',
    '',
    '## Checkpoints',
    '',
    '````text',
    '<!-- dsh-memory-local:seq=999 -->',
    '````',
    '',
    '<!-- dsh-memory-local:seq=1 -->',
    '',
  ].join('\n'), 'utf8')
  await client.reindex()
  const spoofed = await client.appendCheckpoint({
    ...first,
    path: 'sessions/session-spoof.md',
    section: '### Turn 2\n\n<!-- dsh-memory-local:seq=2 -->',
    seq: 2,
  })
  assert.equal(spoofed.status, 'appended')

  const search = await client.search({ query: 'RRF', items: ['observations'], limit: 5 })
  assert.ok(search.results.some(hit => String(hit.snippet).includes('RRF')), JSON.stringify(search.results))

  const overview = await client.run('overview')
  assert.ok(overview.counts.notes >= 5, JSON.stringify(overview))
  const listed = await client.run('list-notes', { query: 'Fusion', limit: 10, offset: 0 })
  assert.equal(listed.total, 1)
  assert.equal(listed.items[0].file_path, 'notes/idea.md')
  const byBody = await client.run('list-notes', { query: 'RRF', limit: 10, offset: 0 })
  assert.ok(byBody.items.some(item => item.file_path === 'notes/idea.md'), JSON.stringify(byBody.items))
  const missing = await client.run('read-note', { identifier: 'notes/does-not-exist.md' })
  assert.equal(missing.exists, false)
  const raw = await client.run('read-file', { path: 'notes/idea.md' })
  assert.match(raw.content, /Fusion idea/u)
  const graph = await client.run('graph', { limit: 50 })
  assert.ok(graph.nodes.some(node => node.file_path === 'notes/launch.md'))
  assert.ok(graph.edges.some(edge => edge.type === 'depends_on'))

  const written = await client.run('write', {
    identifier: 'notes/ui-note.md',
    content: '# UI note\n\n- [note] created by the settings bridge\n',
    note_type: 'note',
    overwrite: false,
  })
  assert.equal(written.operation, 'created')
  const createdNote = await client.run('read-note', { identifier: 'notes/ui-note.md' })
  assert.equal(createdNote.exists, true)
  assert.match(createdNote.body, /created by the settings bridge/u)
  assert.doesNotMatch(createdNote.body, /permalink:/u, 'the editor sees body text, not frontmatter')
  const deleted = await client.run('delete', { identifier: 'notes/ui-note.md' })
  assert.equal(deleted.removed, 'notes/ui-note.md')
  const continuity = await client.recall({ since: '14d', checkpoint_limit: 3 })
  const continued = continuity.checkpoints.find(item => item.file_path === 'sessions/session-test.md')
  assert.ok(continued, JSON.stringify(continuity.checkpoints))
  assert.match(String(continued.summary), /\[请求\] restored/u)
  const noContinuity = await client.recall({ since: '14d', checkpoint_limit: 0 })
  assert.equal(noContinuity.checkpoints.length, 0)
})

test('a captured reply cannot mint observations or temporal assertions', async t => {
  const vault = await temporaryVault()
  t.after(() => vault.cleanup())
  const client = new MemoryClient(testConfig(vault.dir), silentLogger())
  await client.ensureReady()

  // Realistic for this project: the reply opens with a qualifier, carries its own code
  // fence, and inside that fence are lines that look exactly like observations. Only the
  // reply's own words may be kept; none of these may become facts about the vault.
  const reply = [
    '@effective[2026-06-10,2026-07-27) 这条回复以 at 号开头',
    '',
    '```',
    '- [decision] @effective[2026-06-10,2026-07-27) fenced example',
    '- [decision] @asserted:2026-06-10 fenced example',
    '```',
  ].join('\n')

  const payload = buildTurnCheckpoint({
    session: {
      id: 'session-capture-0002',
      header: { createdAt: Date.UTC(2026, 11, 7, 12, 0, 0) },
      seq: 2,
      ownEvents: () => [
        { seq: 0, type: 'turn/start', data: { turn: 1 } },
        {
          seq: 1,
          type: 'user/message',
          data: {
            id: 'm1',
            role: 'user',
            content: [{ type: 'text', text: '解释一下这段' }],
            source: { kind: 'user' },
          },
        },
        {
          seq: 2,
          type: 'assistant/message',
          data: { message: { content: [{ type: 'text', text: reply }] } },
        },
      ],
    },
    turn: 1,
    cwd: 'D:/Coding/dsh-memory-local',
    config: testConfig(vault.dir),
  })
  await client.appendCheckpoint(payload)

  const hits = await client.search({ query: 'effective', items: ['observations'], limit: 20 })
  const asserted = hits.results.filter(result => result.valid_time)
  assert.equal(
    asserted.length,
    0,
    `captured prose must not become an assertion: ${JSON.stringify(asserted)}`,
  )

  const note = await client.read(payload.path)
  assert.match(note.body, /＠effective\[2026-06-10,2026-07-27\) 这条回复以 at 号开头/u)
  assert.match(note.body, /fenced example/u, 'the fenced reply text is still kept verbatim')
})
