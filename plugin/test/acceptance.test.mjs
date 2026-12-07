/**
 * Acceptance matrix for a freshly installed plugin.
 *
 * The other suites check one surface each; this one walks the whole memory
 * contract the way an installed plugin uses it: the `mem` CLI on a real vault,
 * the Markdown-is-truth rebuild, the bridge the settings page and the hooks
 * share, and the four Host triggers driven through `apply()`.
 */

import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { readFile, rm, stat, writeFile } from 'node:fs/promises'
import path from 'node:path'
import test from 'node:test'
import { promisify } from 'node:util'

import { MemoryClient } from '../client.mjs'
import { formatBriefing } from '../briefing.mjs'
import { buildRememberCapture, buildTurnCheckpoint } from '../capture.mjs'
import { apply } from '../index.js'
import {
  MEMORY_ROOT,
  PYTHON,
  fakeAgent,
  makeCtx,
  makeSession,
  seedAndReindex,
  temporaryVault,
  testConfig,
  waitFor,
} from './helpers.mjs'

const execFileAsync = promisify(execFile)

const FIXTURES = {
  'notes/cache-layer.md': `---
title: Cache Layer
type: decision
tags:
- cache
---
# Cache Layer

- [decision] @effective[2026-06-10,2026-07-27) 缓存层使用 Redis
- [decision] @effective[2026-07-27,) 缓存层使用 Memcached
- [observation] 缓存层位于服务与数据库之间
- relates_to [[Cache Client]]

## Observations

- [note] 基线观察
`,
  'notes/cache-client.md': `---
title: Cache Client
type: task
---
# Cache Client

- [goal] 让 cache client 复用连接池
- links_to [[Cache Layer]]
`,
  'notes/graph-a.md': `# Graph A

- links_to [[Graph B]]
`,
  'notes/graph-b.md': `# Graph B

- links_to [[Graph C]]
`,
  'notes/graph-c.md': `# Graph C

- [observation] 图的最远端
`,
}

async function mem(vaultDir, args, { expectCode = 0 } = {}) {
  const options = {
    cwd: vaultDir,
    env: {
      ...process.env,
      PYTHONPATH: `${MEMORY_ROOT}${path.delimiter}${process.env.PYTHONPATH ?? ''}`,
      PYTHONIOENCODING: 'utf-8',
      PYTHONUTF8: '1',
    },
    windowsHide: true,
    maxBuffer: 16 * 1024 * 1024,
  }
  try {
    const { stdout, stderr } = await execFileAsync(
      PYTHON,
      ['-m', 'memory.cli', '--vault', vaultDir, ...args],
      options,
    )
    assert.equal(expectCode, 0, `expected failure but exited 0: ${stdout}`)
    return { stdout, stderr }
  } catch (error) {
    if (error instanceof assert.AssertionError) throw error
    const code = typeof error.code === 'number' ? error.code : 1
    assert.equal(code, expectCode, `unexpected exit ${code}: ${error.stderr ?? error.message}`)
    return { stdout: error.stdout ?? '', stderr: error.stderr ?? '' }
  }
}

async function memJson(vaultDir, args, options) {
  const { stdout } = await mem(vaultDir, [...args, '--json'], options)
  return JSON.parse(stdout)
}

test('the engine reads, searches, edits, moves and deletes through the CLI', async t => {
  const vault = await temporaryVault('dsh-memory-acceptance-')
  t.after(() => vault.cleanup())
  await seedAndReindex(vault.dir, FIXTURES)

  // read by path, permalink, and title resolve to the same note
  const byPath = await mem(vault.dir, ['read', 'notes/cache-layer.md'])
  const noteData = await memJson(vault.dir, ['read', 'notes/cache-layer.md'])
  const permalink = noteData.permalink
  assert.ok(permalink, JSON.stringify(noteData))
  const byPermalink = await mem(vault.dir, ['read', permalink])
  const byTitle = await mem(vault.dir, ['read', 'Cache Layer'])
  assert.match(byPath.stdout, /Cache Layer/u)
  assert.match(byPermalink.stdout, /Cache Layer/u)
  assert.match(byTitle.stdout, /Cache Layer/u)
  assert.match(byPath.stdout, /缓存层使用 Memcached/u)

  // a missing note is a report, not a crash
  const missing = await mem(vault.dir, ['read', 'no-such-note'], { expectCode: 1 })
  assert.match(`${missing.stdout}${missing.stderr}`, /not found|no-such-note/iu)

  // keyword search defaults to notes; --items/--categories widen or narrow the row kind
  const keyword = await mem(vault.dir, ['search', '缓存层'])
  assert.match(keyword.stdout, /Cache Layer/u)
  const observationsOnly = await mem(vault.dir, ['search', '缓存层', '--items', 'observations', '--categories', 'observation'])
  assert.match(observationsOnly.stdout, /缓存层位于服务与数据库之间/u)
  assert.doesNotMatch(observationsOnly.stdout, /使用 Redis/u)
  const allObservations = await mem(vault.dir, ['search', '缓存层', '--items', 'observations'])
  assert.match(allObservations.stdout, /使用 Redis/u)
  assert.match(allObservations.stdout, /使用 Memcached/u)

  // the two contradictory decisions are separated by the half-open interval
  const before = await mem(vault.dir, ['search', '缓存层', '--valid-at', '2026-07-01', '--time-kind', 'effective'])
  assert.match(before.stdout, /使用 Redis/u)
  assert.doesNotMatch(before.stdout, /使用 Memcached/u)
  const after = await mem(vault.dir, ['search', '缓存层', '--valid-at', '2026-07-28', '--time-kind', 'effective'])
  assert.match(after.stdout, /使用 Memcached/u)
  assert.doesNotMatch(after.stdout, /使用 Redis/u)
  const boundary = await mem(vault.dir, ['search', '缓存层', '--valid-at', '2026-07-27', '--time-kind', 'effective'])
  assert.doesNotMatch(boundary.stdout, /使用 Redis/u)
  const overlaps = await mem(vault.dir, ['search', '缓存层', '--valid-overlaps', '[2026-06-01,2026-08-01)'])
  assert.match(overlaps.stdout, /使用 Redis/u)
  assert.match(overlaps.stdout, /使用 Memcached/u)

  // frontmatter-type and category filters
  const decisions = await mem(vault.dir, ['search', '--note-types', 'decision', '--since', '7d'])
  assert.match(decisions.stdout, /Cache Layer/u)
  assert.doesNotMatch(decisions.stdout, /Cache Client/u)
  const goals = await mem(vault.dir, ['search', '--items', 'observations', '--categories', 'goal'])
  assert.match(goals.stdout, /复用连接池/u)

  // malformed temporal input is refused rather than guessed
  const refusedDate = await mem(vault.dir, ['search', '缓存层', '--valid-at', '下周'], { expectCode: 2 })
  assert.match(`${refusedDate.stdout}${refusedDate.stderr}`, /date|valid-at|parse/iu)

  // write / edit / move / delete keep identity and frontmatter
  await mem(vault.dir, ['write', 'notes/plan.md', '--content', '# Plan\n\n## Observations\n\n- [goal] ship\n', '--tags', 'release'])
  const plan = await readFile(path.join(vault.dir, 'notes', 'plan.md'), 'utf8')
  assert.match(plan, /permalink:/u)
  assert.match(plan, /release/u)
  const planPermalink = plan.match(/permalink:\s*(\S+)/u)?.[1]

  await mem(vault.dir, ['edit', 'notes/plan.md', '--section', 'Observations', '--mode', 'append', '--content', '- [goal] 写文档\n'])
  const edited = await readFile(path.join(vault.dir, 'notes', 'plan.md'), 'utf8')
  assert.match(edited, /- \[goal\] ship/u)
  assert.match(edited, /- \[goal\] 写文档/u)
  assert.match(edited, /release/u)
  assert.equal(edited.match(/permalink:\s*(\S+)/u)?.[1], planPermalink)

  await mem(vault.dir, ['move', 'notes/plan.md', '--to', 'archive/plan.md'])
  const moved = await readFile(path.join(vault.dir, 'archive', 'plan.md'), 'utf8')
  assert.equal(moved.match(/permalink:\s*(\S+)/u)?.[1], planPermalink)
  await assert.rejects(stat(path.join(vault.dir, 'notes', 'plan.md')))

  await mem(vault.dir, ['delete', 'archive/plan.md'])
  await assert.rejects(stat(path.join(vault.dir, 'archive', 'plan.md')))
  const afterDelete = await mem(vault.dir, ['read', planPermalink], { expectCode: 1 })
  assert.match(`${afterDelete.stdout}${afterDelete.stderr}`, /not found|no note matches/iu)

  // doctor reconciles files and index, and --verify recomputes checksums
  await mem(vault.dir, ['doctor'])
  await mem(vault.dir, ['doctor', '--verify'])
})

test('the index is only a projection of the Markdown', async t => {
  const vault = await temporaryVault('dsh-memory-acceptance-')
  t.after(() => vault.cleanup())
  await seedAndReindex(vault.dir, FIXTURES)

  await rm(path.join(vault.dir, '.memory'), { recursive: true, force: true })
  await mem(vault.dir, ['doctor'], { expectCode: 1 })
  await mem(vault.dir, ['reindex'])
  await mem(vault.dir, ['doctor', '--verify'])

  const search = await mem(vault.dir, ['search', '缓存层'])
  assert.match(search.stdout, /Cache Layer/u)

  const context = await memJson(vault.dir, ['context', 'notes/graph-a.md', '--depth', '2'])
  const paths = JSON.stringify(context)
  assert.match(paths, /graph-b\.md/u)
  assert.match(paths, /graph-c\.md/u)

  const recent = await memJson(vault.dir, ['recent', '--since', '7d'])
  assert.match(JSON.stringify(recent), /cache-layer\.md|graph-/u)

  // a manual edit is what `watch --once` reconciles; the file is the truth
  await writeFile(
    path.join(vault.dir, 'notes', 'cache-layer.md'),
    `${FIXTURES['notes/cache-layer.md']}- [observation] 手工追加的观察\n`,
    'utf8',
  )
  await mem(vault.dir, ['doctor', '--verify'], { expectCode: 1 })
  await mem(vault.dir, ['watch', '--once'])
  await mem(vault.dir, ['doctor', '--verify'])
  const manual = await mem(vault.dir, ['search', '手工追加的观察'])
  assert.match(manual.stdout, /cache-layer\.md/u)
})

test('the bridge serves the settings page surface', async t => {
  const vault = await temporaryVault('dsh-memory-acceptance-')
  t.after(() => vault.cleanup())
  await seedAndReindex(vault.dir, FIXTURES)
  const client = new MemoryClient(testConfig(vault.dir, { reindexOnStart: false }), null)

  const overview = await client.run('overview', {})
  assert.ok(overview.counts.notes >= 5, JSON.stringify(overview.counts))
  assert.equal(overview.counts.unresolved, 0)
  assert.equal(overview.profile_exists, false)

  const listed = await client.run('list-notes', { query: 'cache' })
  assert.ok(listed.items.some(item => item.file_path === 'notes/cache-layer.md'), JSON.stringify(listed.items))

  const graph = await client.run('graph', {})
  assert.ok(graph.nodes.length >= 5)
  assert.ok(graph.edges.some(edge => edge.type === 'links_to' || edge.type === 'relates_to'), JSON.stringify(graph.edges))

  const note = await client.run('read-note', { identifier: 'notes/cache-layer.md' })
  assert.equal(note.exists, true)
  assert.doesNotMatch(note.body, /^---/u)

  const created = await client.run('write', {
    identifier: 'notes/fresh.md',
    content: '# Fresh\n\n- [goal] 新建记忆\n',
    note_type: 'task',
    tags: ['settings'],
  })
  assert.ok(created.checksum, JSON.stringify(created))
  const readBack = await client.run('read-file', { path: 'notes/fresh.md', strip_frontmatter: true })
  assert.match(readBack.content, /新建记忆/u)

  // the checksum is an optimistic guard: a stale one is refused, not applied
  const conflict = await client
    .run('write', {
      identifier: 'notes/fresh.md',
      content: '# Fresh\n\n- [goal] 覆盖\n',
      overwrite: true,
      expected_checksum: '0000000000000000',
    })
    .then(() => null, error => error)
  assert.ok(conflict, 'a stale checksum must not overwrite a note')
  assert.match(String(conflict.message), /checksum|conflict/iu)

  const removed = await client.run('delete', { identifier: 'notes/fresh.md' })
  assert.ok(removed)
  const gone = await client.run('read-note', { identifier: 'notes/fresh.md' })
  assert.equal(gone.exists, false)

  const doctor = await client.doctor({})
  assert.equal(doctor.ok ?? true, true, JSON.stringify(doctor))
})

test('recall, capture, and checkpoints behave through the bridge', async t => {
  const vault = await temporaryVault('dsh-memory-acceptance-')
  t.after(() => vault.cleanup())
  await seedAndReindex(vault.dir, FIXTURES)
  const config = testConfig(vault.dir, { reindexOnStart: false, briefingLanguage: 'zh' })
  const client = new MemoryClient(config, null)

  const recall = await client.recall({
    since: '14d',
    active_categories: ['goal', 'task', 'next', 'todo', 'open'],
    active_note_types: ['task', 'plan'],
    context_depth: 1,
    context_roots: 2,
    context_related: 3,
    checkpoint_limit: 2,
  })
  const briefing = formatBriefing(recall, config)
  assert.ok(briefing, 'an active task must produce a briefing')
  assert.match(briefing, /<memory-briefing/u)
  assert.match(briefing, /Cache Client/u)

  // 记住 keeps the message verbatim in a fence and escapes syntax in the observation
  const session = makeSession({ id: 'session-acceptance', cwd: 'D:/Coding/example' })
  const rememberEvent = session.add('user/message', {
    id: 'm-remember',
    role: 'user',
    content: [{ type: 'text', text: '记住：`- [decision] @effective[2026-01-01,)` 不是断言，[[链接]] 也不是' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  const capturePayload = buildRememberCapture({
    session,
    event: rememberEvent,
    cwd: 'D:/Coding/example',
    config,
  })
  assert.ok(capturePayload, 'a 记住 message must produce a capture payload')
  const capture = await client.capture(capturePayload)
  assert.ok(capture.file_path, JSON.stringify(capture))
  const captureBody = await readFile(path.join(vault.dir, capture.file_path), 'utf8')
  assert.match(captureBody, /\[capture\]/u)
  assert.match(captureBody, /```text/u)
  const decisionSearch = await client.search({ query: '不是断言', items: 'observations' })
  const hits = JSON.stringify(decisionSearch)
  assert.match(hits, /captures\/remember-/u)
  assert.match(hits, /\[\[链接\]\]/u, 'a bracket pair an author wrote survives, so it can mint a relation')
  const decisionNotes = await client.search({ query: '不是断言', note_types: ['decision'] })
  assert.doesNotMatch(JSON.stringify(decisionNotes), /captures\/remember-/u)

  // A link an author wrote in a 记住 message reaches the graph as an edge, not as a
  // dead-end node: an isolated graph is what escaping every bracket pair produced.
  const linkEvent = session.add('user/message', {
    id: 'm-link',
    role: 'user',
    content: [{ type: 'text', text: '记住：缓存层的细节见 [[Cache Layer]]' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  const linkPayload = buildRememberCapture({
    session,
    event: linkEvent,
    cwd: 'D:/Coding/example',
    config,
  })
  assert.ok(linkPayload, 'a 记住 message naming a note must produce a capture payload')
  const linkCapture = await client.capture(linkPayload)
  const related = await client.search({ query: 'Cache Layer', items: 'relations' })
  assert.match(
    JSON.stringify(related),
    /captures\/remember-/u,
    'the captured link must be indexed as a relation from the capture note',
  )

  // checkpoint appends are ordered and idempotent per log position
  session.add('turn/start', { turn: 1 })
  session.add('user/message', {
    id: 'm-turn',
    role: 'user',
    content: [{ type: 'text', text: '验证检查点' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  session.add('assistant/message', {
    turn: 1,
    step: 1,
    message: {
      role: 'assistant',
      content: [{ type: 'text', text: '检查点已写入' }],
      source: { kind: 'model', provider: 'deepseek', model: 'deepseek-flash' },
    },
  }, { surfaceOp: 'append' })
  const checkpoint = buildTurnCheckpoint({ session, turn: 1, cwd: 'D:/Coding/example', config })
  assert.ok(checkpoint, 'a stable turn must produce a checkpoint payload')

  const first = await client.appendCheckpoint(checkpoint)
  assert.equal(first.status, 'created')
  const second = await client.appendCheckpoint(checkpoint)
  assert.equal(second.status, 'skipped', 'the same log position is not appended twice')
  const logPath = path.join(vault.dir, first.file_path)
  const log = await readFile(logPath, 'utf8')
  assert.equal(log.match(/### 轮次/gu)?.length ?? 0, 1, log)
  assert.match(log, /验证检查点/u)

  session.add('turn/start', { turn: 2 })
  session.add('user/message', {
    id: 'm-turn-2',
    role: 'user',
    content: [{ type: 'text', text: '第二轮请求' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  session.add('assistant/message', {
    turn: 2,
    step: 1,
    message: {
      role: 'assistant',
      content: [{ type: 'text', text: '第二轮完成' }],
      source: { kind: 'model', provider: 'deepseek', model: 'deepseek-flash' },
    },
  }, { surfaceOp: 'append' })
  const again = await client.appendCheckpoint(
    buildTurnCheckpoint({ session, turn: 2, cwd: 'D:/Coding/example', config }),
  )
  assert.equal(again.status, 'appended', again.status)
  const log2 = await readFile(logPath, 'utf8')
  assert.equal(log2.match(/### 轮次/gu)?.length ?? 0, 2, log2)
})

test('the installed Host plugin drives all four triggers', async t => {
  const vault = await temporaryVault('dsh-memory-acceptance-')
  t.after(() => vault.cleanup())
  await seedAndReindex(vault.dir, FIXTURES)

  const ctx = makeCtx()
  t.after(() => ctx.dispose())
  apply(ctx, testConfig(vault.dir, {
    reindexOnStart: false,
    recallTimeoutMs: 20000,
    writeTimeoutMs: 20000,
  }))

  const session = makeSession({ id: 'session-acceptance-hooks', cwd: 'D:/Coding/example' })
  const agent = fakeAgent(session)

  await ctx.emit('agent/created', { agent, source: 'startup', signal: new AbortController().signal })
  await waitFor(() => agent.injected.length > 0)
  const briefingText = agent.injected[0].content.map(block => block.text).join('\n')
  assert.match(briefingText, /<memory-briefing/u)
  assert.match(briefingText, /Cache Client/u)

  session.add('user/message', agent.injected[0], { surfaceOp: 'append' })
  await ctx.emit('agent/created', { agent, source: 'resume', signal: new AbortController().signal })
  assert.equal(agent.injected.length, 1, 'a visible briefing is never injected twice')

  session.add('turn/start', { turn: 1 })
  session.add('user/message', {
    id: 'm1',
    role: 'user',
    content: [{ type: 'text', text: '记得把检查点写进 vault' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  session.add('assistant/message', {
    turn: 1,
    step: 1,
    message: {
      role: 'assistant',
      content: [{ type: 'text', text: '检查点已写入 sessions/。' }],
      source: { kind: 'model', provider: 'deepseek', model: 'deepseek-flash' },
    },
  }, { surfaceOp: 'append' })
  await ctx.emit('agent/turn-stopping', { agent, turn: 1, signal: new AbortController().signal })

  const logPath = path.join(vault.dir, 'sessions', 'session-acceptance-hooks.md')
  const log = await waitFor(async () => {
    try {
      return await readFile(logPath, 'utf8')
    } catch {
      return false
    }
  })
  assert.match(log, /\[请求\] 记得把检查点写进 vault/u)
  assert.match(log, /\[结果\] 检查点已写入/u)

  const compaction = session.add('compaction/start', { compactionId: 'c1', turn: 1 })
  await ctx.emit('session/event', session, compaction)
  await waitFor(async () => (await readFile(logPath, 'utf8')).includes('压缩'))

  const remember = session.add('user/message', {
    id: 'm2',
    role: 'user',
    content: [{ type: 'text', text: '记住：发布前必须跑完整测试' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  await ctx.emit('session/event', session, remember)
  const captureFile = await waitFor(async () => {
    const { readdir } = await import('node:fs/promises')
    try {
      const entries = await readdir(path.join(vault.dir, 'captures'))
      return entries.length > 0 ? path.join(vault.dir, 'captures', entries[0]) : false
    } catch {
      return false
    }
  }, { timeoutMs: 20000 })
  assert.match(await readFile(captureFile, 'utf8'), /发布前必须跑完整测试/u)

  // a subagent session is bookkeeping noise, not a memory
  session.header.origin = 'subagent'
  const subSession = makeSession({ id: 'session-subagent', cwd: 'D:/Coding/example' })
  subSession.header.origin = 'subagent'
  const subAgent = fakeAgent(subSession)
  await ctx.emit('agent/created', { agent: subAgent, source: 'startup', signal: new AbortController().signal })
  assert.equal(subAgent.injected.length, 0)
})
