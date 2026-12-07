import assert from 'node:assert/strict'
import { readdir, readFile } from 'node:fs/promises'
import path from 'node:path'
import test from 'node:test'

import { apply } from '../index.js'
import {
  fakeAgent,
  makeCtx,
  makeSession,
  seedAndReindex,
  silentLogger,
  temporaryVault,
  testConfig,
  waitFor,
  writeNote,
} from './helpers.mjs'

const FIXTURES = {
  'notes/launch.md': `---
title: Launch Plan
type: task
---
# Launch Plan

- [goal] Ship the memory plugin
- [status] in progress
`,
  'notes/research.md': `---
title: Memory research
type: note
---
# Memory research

- [task] Review the turn hook
- depends_on [[Launch Plan]]
`,
}

async function findFile(directory) {
  const entries = await readdir(directory, { withFileTypes: true })
  for (const entry of entries) {
    if (entry.isFile()) return path.join(directory, entry.name)
  }
  return null
}

test('the Host plugin injects a briefing, checkpoints a turn, and captures 记住', async t => {
  const vault = await temporaryVault()
  t.after(() => vault.cleanup())
  await seedAndReindex(vault.dir, FIXTURES)

  const ctx = makeCtx()
  t.after(() => ctx.dispose())
  const config = testConfig(vault.dir, {
    reindexOnStart: false,
    recallTimeoutMs: 15000,
    writeTimeoutMs: 15000,
  })
  apply(ctx, config)

  const session = makeSession({ id: 'session-hook-test', cwd: 'D:/Coding/example' })
  const agent = fakeAgent(session)

  await ctx.emit('agent/created', { agent, source: 'startup', signal: new AbortController().signal })
  await waitFor(() => agent.injected.length > 0)
  const briefing = agent.injected[0]
  assert.equal(briefing.role, 'user')
  assert.equal(briefing.source.kind, 'memory-local')
  assert.equal(briefing.source.form, 'recall')
  const briefingText = briefing.content.map(block => block.text).join('\n')
  assert.match(briefingText, /<memory-briefing/u)
  assert.match(briefingText, /Launch Plan/u)
  assert.match(briefingText, /Memory research/u)

  // A resumed session that still has the injection on its surface gets no duplicate.
  session.add('user/message', briefing, { surfaceOp: 'append' })
  await ctx.emit('agent/created', { agent, source: 'resume', signal: new AbortController().signal })
  assert.equal(agent.injected.length, 1)

  session.add('turn/start', { turn: 1 })
  session.add('user/message', {
    id: 'm-turn',
    role: 'user',
    content: [{ type: 'text', text: '请实现 turn-stopping 检查点' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  session.add('assistant/message', {
    turn: 1,
    step: 1,
    message: {
      role: 'assistant',
      content: [{ type: 'text', text: '检查点钩子已完成。' }],
      source: { kind: 'model', provider: 'deepseek', model: 'deepseek-flash' },
    },
  }, { surfaceOp: 'append' })

  await ctx.emit('agent/turn-stopping', {
    agent,
    turn: 1,
    signal: new AbortController().signal,
  })

  const checkpointPath = path.join(vault.dir, 'sessions', 'session-hook-test.md')
  await waitFor(async () => {
    try {
      return await readFile(checkpointPath, 'utf8')
    } catch {
      return false
    }
  })
  const checkpoint = await readFile(checkpointPath, 'utf8')
  assert.match(checkpoint, /\[请求\] 请实现 turn-stopping 检查点/u)
  assert.match(checkpoint, /\[结果\] 检查点钩子已完成/u)

  const compactionEvent = session.add('compaction/start', { compactionId: 'c1', turn: 1 })
  await ctx.emit('session/event', session, compactionEvent)
  await waitFor(async () => {
    const current = await readFile(checkpointPath, 'utf8')
    return current.includes('压缩前快照')
  })

  const rememberEvent = session.add('user/message', {
    id: 'm-remember',
    role: 'user',
    content: [{ type: 'text', text: '记住：发布前必须跑完整测试' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  await ctx.emit('session/event', session, rememberEvent)

  const captureFile = await waitFor(async () => {
    try {
      return await findFile(path.join(vault.dir, 'captures'))
    } catch {
      return false
    }
  }, { timeoutMs: 20000 })
  const capture = await readFile(captureFile, 'utf8')
  assert.match(capture, /\[capture\] 发布前必须跑完整测试/u)
  assert.match(capture, /原始消息/u)
  assert.match(capture, /记住：发布前必须跑完整测试/u)
})

test('a completed turn is journalled into the project archive', async t => {
  const vault = await temporaryVault()
  t.after(() => vault.cleanup())
  const project = await temporaryVault('dsh-memory-local-archive-project-')
  t.after(() => project.cleanup())

  const ctx = makeCtx()
  t.after(() => ctx.dispose())
  const config = testConfig(vault.dir, {
    reindexOnStart: false,
    recallOnStart: false,
    archiveEnabled: true,
    writeTimeoutMs: 20000,
  })
  apply(ctx, config)

  const session = makeSession({ id: 'session-archive-test', cwd: project.dir })
  const agent = fakeAgent(session)
  session.add('turn/start', { turn: 1 })
  session.add('user/message', {
    id: 'm-archive',
    role: 'user',
    content: [{ type: 'text', text: '决定：缓存层改用 Memcached' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  session.add('assistant/message', {
    turn: 1,
    step: 1,
    message: {
      role: 'assistant',
      content: [{ type: 'text', text: '已改完适配器。' }],
      source: { kind: 'model', provider: 'deepseek', model: 'deepseek-flash' },
    },
  }, { surfaceOp: 'append' })

  await ctx.emit('agent/turn-stopping', {
    agent,
    turn: 1,
    signal: new AbortController().signal,
  })

  const journalPath = path.join(project.dir, '.agents', 'memory', '.pending.jsonl')
  const journal = await waitFor(async () => {
    try {
      const text = await readFile(journalPath, 'utf8')
      return text.includes('Memcached') ? text : false
    } catch {
      return false
    }
  }, { timeoutMs: 20000 })

  assert.match(journal, /决定：缓存层改用 Memcached/u)
  assert.match(journal, /已改完适配器/u)
  // The marker is this plugin's bookkeeping and has no business in a file a foreign agent reads.
  assert.doesNotMatch(journal, /dsh-memory-local:seq/u)
  assert.match(journal, /"session_id": "session-archive-test"/u)
})

test('the archive stays off unless it is enabled', async t => {
  const vault = await temporaryVault()
  t.after(() => vault.cleanup())
  const project = await temporaryVault('dsh-memory-local-archive-off-')
  t.after(() => project.cleanup())

  const ctx = makeCtx()
  t.after(() => ctx.dispose())
  apply(ctx, testConfig(vault.dir, { reindexOnStart: false, recallOnStart: false }))

  const session = makeSession({ id: 'session-archive-off', cwd: project.dir })
  const agent = fakeAgent(session)
  session.add('user/message', {
    id: 'm-off',
    role: 'user',
    content: [{ type: 'text', text: '随便问一句' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  await ctx.emit('agent/turn-stopping', {
    agent,
    turn: 1,
    signal: new AbortController().signal,
  })
  await waitFor(async () => {
    try {
      await readFile(path.join(vault.dir, 'sessions', 'session-archive-off.md'), 'utf8')
      return true
    } catch {
      return false
    }
  })

  await assert.rejects(() => readFile(path.join(project.dir, '.agents', 'memory', '.pending.jsonl')))
})

test('with the toggle left on auto, a chosen sidecar model turns journalling on', async t => {
  const vault = await temporaryVault()
  t.after(() => vault.cleanup())
  const project = await temporaryVault('dsh-memory-local-archive-auto-')
  t.after(() => project.cleanup())
  // The model was chosen in the settings page before this session started.
  await writeNote(vault.dir, '.memory/plugin.json', JSON.stringify({
    archive_model: { provider: 'deepseek', model: 'v4', custom: false },
  }))

  const ctx = makeCtx()
  t.after(() => ctx.dispose())
  apply(ctx, testConfig(vault.dir, { reindexOnStart: false, recallOnStart: false, writeTimeoutMs: 20000 }))

  const session = makeSession({ id: 'session-auto-archive', cwd: project.dir })
  const agent = fakeAgent(session)
  session.add('user/message', {
    id: 'm-auto',
    role: 'user',
    content: [{ type: 'text', text: '决定：缓存层改用 Memcached' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  await ctx.emit('agent/turn-stopping', { agent, turn: 1, signal: new AbortController().signal })

  const journal = await waitFor(async () => {
    const text = await readFile(path.join(project.dir, '.agents', 'memory', '.pending.jsonl'), 'utf8')
      .catch(() => false)
    return text && text.includes('Memcached') ? text : false
  }, { timeoutMs: 20000 })

  assert.match(journal, /Memcached/)
})

test('with the toggle left on auto and no model chosen, nothing is journalled', async t => {
  const vault = await temporaryVault()
  t.after(() => vault.cleanup())
  const project = await temporaryVault('dsh-memory-local-archive-nomodel-')
  t.after(() => project.cleanup())

  const ctx = makeCtx()
  t.after(() => ctx.dispose())
  apply(ctx, testConfig(vault.dir, { reindexOnStart: false, recallOnStart: false }))

  const session = makeSession({ id: 'session-no-model', cwd: project.dir })
  const agent = fakeAgent(session)
  session.add('user/message', {
    id: 'm-model',
    role: 'user',
    content: [{ type: 'text', text: '随便问一句' }],
    source: { kind: 'user' },
  }, { surfaceOp: 'append' })
  await ctx.emit('agent/turn-stopping', { agent, turn: 1, signal: new AbortController().signal })
  await waitFor(async () => {
    try {
      await readFile(path.join(vault.dir, 'sessions', 'session-no-model.md'), 'utf8')
      return true
    } catch {
      return false
    }
  })

  await assert.rejects(() => readFile(path.join(project.dir, '.agents', 'memory', '.pending.jsonl')))
})

test('a failed bridge never fails agent creation', async t => {
  const vault = await temporaryVault()
  t.after(() => vault.cleanup())
  const ctx = makeCtx()
  t.after(() => ctx.dispose())
  const logger = silentLogger()
  ctx.logger = logger

  apply(ctx, testConfig(vault.dir, {
    pythonPath: path.join(vault.dir, 'does-not-exist', 'python.exe'),
    reindexOnStart: false,
    recallTimeoutMs: 1500,
  }))

  const session = makeSession({ id: 'session-failure-test' })
  const agent = fakeAgent(session)
  await ctx.emit('agent/created', { agent, source: 'startup', signal: new AbortController().signal })
  assert.equal(agent.injected.length, 0)
  assert.ok(logger.entries.warn.some(entry => entry.includes('recall')), JSON.stringify(logger.entries.warn))
})
