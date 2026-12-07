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
