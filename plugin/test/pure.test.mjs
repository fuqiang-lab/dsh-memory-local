import assert from 'node:assert/strict'
import test from 'node:test'

import { formatBriefing } from '../briefing.mjs'
import {
  buildCompactionCheckpoint,
  buildRememberCapture,
  buildTurnCheckpoint,
  detectRemember,
  escapeInline,
  messageText,
} from '../capture.mjs'
import { renderInstructionSection } from '../settings-service.mjs'
import { resolveConfig } from '../config.mjs'
import { testConfig } from './helpers.mjs'

test('the archive toggle is three-valued, and unset means "follow the model"', () => {
  const resolve = raw => resolveConfig(raw, { DSH_HOME: '/tmp/dsh', HOME: '/tmp' }).archiveEnabled

  assert.equal(resolve({}), 'auto')
  assert.equal(resolve({ archiveEnabled: true }), true)
  assert.equal(resolve({ archiveEnabled: false }), false)
  assert.equal(resolve({ archiveEnabled: 'off' }), false)
  assert.equal(resolve({ archiveEnabled: 'yes' }), true)
  assert.equal(resolve({ archiveEnabled: 'auto' }), 'auto')
  // Anything unrecognizable falls back to the safe reading: ask the recorded choice.
  assert.equal(resolve({ archiveEnabled: 'whatever' }), 'auto')
})

const config = testConfig('C:/tmp/memory-vault-test')
const cwd = 'D:/Coding/example-project'

test('detectRemember recognizes the explicit Chinese and English triggers', () => {
  assert.deepEqual(detectRemember('记住：缓存层使用 Redis'), {
    trigger: '记住：',
    remainder: '缓存层使用 Redis',
  })
  assert.equal(detectRemember('请记住，发布前跑全部测试')?.remainder, '发布前跑全部测试')
  assert.equal(detectRemember('帮我记一下：明天评审')?.remainder, '明天评审')
  assert.equal(detectRemember('记下来：发布前跑测试')?.remainder, '发布前跑测试')
  assert.equal(detectRemember('Remember to run the tests')?.remainder, 'to run the tests')
  assert.equal(detectRemember('please remember: use WAL mode')?.remainder, 'use WAL mode')
})

test('escapeInline keeps captured prose from being read back as syntax', () => {
  // A leading `@` would be peeled as a temporal qualifier and the words after it would
  // never reach the projection, so the sign becomes data. Only the first character needs
  // it: the qualifier is read at the head of a line and nowhere else.
  assert.equal(escapeInline('@effective[2026-06-10,) 用 Redis'), '＠effective[2026-06-10,) 用 Redis')
  assert.equal(escapeInline('给 paul@example.com 发'), '给 paul@example.com 发')
  // Existing rules, restated because they are the ones that make a body safe at all.
  assert.equal(escapeInline('see [[Cache Layer]] and #infra'), 'see [ [Cache Layer] ] and ＃infra')
  assert.equal(escapeInline('two\nlines'), 'two lines')
})

test('escapeInline keeps a link only where an author wrote one', () => {
  // `allowLinks` is what lets a graph edge survive capture. A tag is still escaped: it
  // would be read as a claim about the whole note.
  assert.equal(
    escapeInline('see [[Cache Layer]] and #infra', 240, { allowLinks: true }),
    'see [[Cache Layer]] and ＃infra',
  )
  // Tool output is not an author writing, so the default stays.
  assert.equal(escapeInline('arr[[i]] in output'), 'arr[ [i] ] in output')
})

test('detectRemember does not fire on ordinary mentions or mid-sentence text', () => {  assert.equal(detectRemember('我记住了'), null)
  assert.equal(detectRemember('请分析这个 memory 实现'), null)
  assert.equal(detectRemember('The user said remember later'), null)
  assert.equal(detectRemember(''), null)
})

test('messageText reads only text blocks', () => {
  assert.equal(
    messageText({
      content: [
        { type: 'text', text: 'hello' },
        { type: 'image', attachment: {} },
        { type: 'text', text: 'world' },
      ],
    }),
    'hello\nworld',
  )
  assert.equal(messageText(null), '')
})

test('buildTurnCheckpoint keeps the human request, assistant outcome, and tool names', () => {
  const session = {
    id: 'session-a7ba1e4a-6515-4962-9c48-8c74c56ea88c',
    header: { createdAt: Date.UTC(2026, 11, 6, 14, 0, 0), cwd },
    seq: 6,
    ownEvents: () => [
      { seq: 0, type: 'turn/start', data: { turn: 1 } },
      {
        seq: 1,
        type: 'user/message',
        data: {
          id: 'm1',
          role: 'user',
          content: [{ type: 'text', text: '实现记忆插件' }],
          source: { kind: 'user' },
        },
      },
      {
        seq: 2,
        type: 'tool/call',
        data: { name: 'read', arguments: '{"file_path":"src/index.js"}' },
      },
      {
        seq: 3,
        type: 'tool/result',
        data: { message: { content: [] }, error: { name: 'Error', reason: 'missing' } },
      },
      {
        seq: 4,
        type: 'assistant/message',
        data: {
          message: {
            role: 'assistant',
            content: [{ type: 'text', text: '插件骨架已完成。' }],
            source: { kind: 'model', provider: 'deepseek', model: 'deepseek-flash' },
          },
        },
      },
      {
        seq: 5,
        type: 'user/message',
        data: {
          id: 'm2',
          role: 'user',
          content: [{ type: 'text', text: 'injected context' }],
          source: { kind: 'memory-local', form: 'recall' },
        },
      },
    ],
    eventAt: () => undefined,
    surface: { nodes: [] },
  }
  const snapshot = buildTurnCheckpoint({ session, turn: 1, cwd, config, reason: 'turn-end' })
  assert.ok(snapshot)
  assert.equal(snapshot.path, 'sessions/session-a7ba1e4a-6515-4962-9c48-8c74c56ea88c.md')
  assert.match(snapshot.section, /\[请求\] 实现记忆插件/u)
  assert.match(snapshot.section, /\[结果\] 插件骨架已完成/u)
  assert.match(snapshot.section, /\[工具\] read/u)
  assert.match(snapshot.section, /dsh-memory-local:seq=5/u)
  assert.match(snapshot.section, /#### 对话摘录/u)
  assert.doesNotMatch(snapshot.section, /injected context/u, 'injected context is not a human request')
  assert.equal(snapshot.title, 'Session a7ba1e4a — example-project')
})

test('buildTurnCheckpoint keeps at most one transcript row per tool in a tool-heavy turn', () => {
  const events = [
    { seq: 0, type: 'turn/start', data: { turn: 1 } },
    {
      seq: 1,
      type: 'user/message',
      data: { role: 'user', content: [{ type: 'text', text: '跑一下测试' }], source: { kind: 'user' } },
    },
  ]
  let seq = 2
  for (let index = 0; index < 30; index += 1) {
    events.push({ seq: seq++, type: 'tool/call', data: { name: 'pwsh', callId: `call-${index}` } })
  }
  events.push({ seq: seq++, type: 'tool/call', data: { name: 'read', callId: 'call-read' } })
  // One long assistant reply exhausts the shared budget before tool rows are projected.
  events.push({
    seq: seq++,
    type: 'assistant/message',
    data: { message: { role: 'assistant', content: [{ type: 'text', text: 'A'.repeat(6000) }] } },
  })
  const session = {
    id: 'session-heavyturn',
    header: { createdAt: Date.UTC(2026, 11, 6, 14, 0, 0) },
    ownEvents: () => events,
    surface: { nodes: [] },
  }

  const snapshot = buildTurnCheckpoint({ session, turn: 1, cwd, config })
  const transcript = snapshot.section.split('#### 对话摘录')[1] ?? ''
  const toolRows = transcript.match(/\[Tool\] [^\n]*/g) ?? []

  assert.ok(toolRows.length <= 2, `expected at most 2 tool rows, got ${toolRows.length}`)
  assert.equal(new Set(toolRows).size, toolRows.length, 'no tool name is replayed twice')
  assert.match(snapshot.section, /\[工具\] pwsh×30/u, 'the summary still records every call')
})

test('buildCompactionCheckpoint snapshots the visible surface before replacement', () => {
  const events = [
    {
      seq: 1,
      type: 'user/message',
      data: {
        id: 'm1',
        role: 'user',
        content: [{ type: 'text', text: '旧对话的第一句' }],
        source: { kind: 'user' },
      },
      surfaceOp: 'append',
    },
    {
      seq: 2,
      type: 'assistant/message',
      data: {
        message: {
          role: 'assistant',
          content: [{ type: 'text', text: '旧对话的回复' }],
          source: { kind: 'model', provider: 'deepseek', model: 'deepseek-flash' },
        },
      },
      surfaceOp: 'append',
    },
    { seq: 3, type: 'compaction/start', data: { compactionId: 'c1', turn: 1 } },
  ]
  const session = {
    id: 'session-compact',
    header: { createdAt: Date.UTC(2026, 11, 6), cwd },
    seq: 3,
    ownEvents: () => events,
    eventAt: seq => events.find(event => event.seq === seq),
    surface: { nodes: [1, 2] },
  }
  const snapshot = buildCompactionCheckpoint({
    session,
    event: events[2],
    cwd,
    config,
  })
  assert.ok(snapshot)
  assert.equal(snapshot.reason, 'pre-compaction')
  assert.match(snapshot.section, /压缩前快照/u)
  assert.match(snapshot.section, /旧对话的第一句/u)
  assert.match(snapshot.section, /旧对话的回复/u)
  assert.match(snapshot.section, /dsh-memory-local:seq=3/u)
})

test('buildRememberCapture captures the explicit request and keeps the raw message', () => {
  const event = {
    seq: 3,
    type: 'user/message',
    data: {
      id: 'm-remember',
      role: 'user',
      content: [{ type: 'text', text: '记住：发布前跑全部测试' }],
      source: { kind: 'user' },
    },
  }
  const session = {
    id: 'session-capture',
    header: { createdAt: Date.UTC(2026, 11, 6), cwd },
    seq: 4,
    ownEvents: () => [
      { seq: 0, type: 'turn/start', data: { turn: 1 } },
      {
        seq: 1,
        type: 'assistant/message',
        data: {
          message: {
            role: 'assistant',
            content: [{ type: 'text', text: '最后一步是运行完整测试。' }],
            source: { kind: 'model', provider: 'deepseek', model: 'deepseek-flash' },
          },
        },
      },
      { seq: 2, type: 'turn/end', data: { turn: 1, reason: { kind: 'completed' } } },
      event,
    ],
  }
  const capture = buildRememberCapture({ session, event, cwd, config })
  assert.ok(capture)
  assert.match(capture.path, /^captures\/remember-\d{8}-\d{6}-/u)
  assert.match(capture.content, /\[capture\] 发布前跑全部测试/u)
  assert.match(capture.content, /原始消息/u)
  assert.match(capture.content, /记住：发布前跑全部测试/u)
  assert.equal(capture.metadata.trigger, '记住：')
})

test('buildRememberCapture falls back to the preceding assistant reply for a bare 记住', () => {
  const event = {
    seq: 2,
    type: 'user/message',
    data: {
      id: 'm-bare',
      role: 'user',
      content: [{ type: 'text', text: '记住' }],
      source: { kind: 'user' },
    },
  }
  const session = {
    id: 'session-bare',
    header: { createdAt: Date.now(), cwd },
    seq: 3,
    ownEvents: () => [
      {
        seq: 0,
        type: 'assistant/message',
        data: {
          message: {
            role: 'assistant',
            content: [{ type: 'text', text: '最终结论：使用 RRF 融合。' }],
            source: { kind: 'model', provider: 'deepseek', model: 'deepseek-flash' },
          },
        },
      },
      event,
    ],
  }
  const capture = buildRememberCapture({ session, event, cwd, config })
  assert.ok(capture)
  assert.match(capture.content, /最终结论：使用 RRF 融合/u)
  assert.match(capture.content, /## 捕获内容/u)
})

test('buildRememberCapture gives same-titled captures distinct permalinks', () => {
  const event = {
    seq: 1,
    type: 'user/message',
    data: {
      id: 'm',
      role: 'user',
      content: [{ type: 'text', text: '记住：同一个标题' }],
      source: { kind: 'user' },
    },
  }
  const session = {
    id: 'session-duplicate-title',
    header: { createdAt: Date.now(), cwd },
    seq: 2,
    ownEvents: () => [event],
  }
  const first = buildRememberCapture({ session, event, cwd, config })
  const second = buildRememberCapture({ session, event, cwd, config })
  assert.ok(first && second)
  assert.notEqual(first.metadata.permalink, second.metadata.permalink)
  assert.match(first.metadata.permalink, /^capture-\d{8}-\d{6}-/u)
})

test('formatBriefing renders active tasks, graph relations, and recent work', () => {
  const briefing = formatBriefing({
    vault: 'C:/vault',
    active_tasks: [
      {
        file_path: 'notes/launch.md',
        permalink: 'launch',
        title: 'Launch Plan',
        updated_at: '2026-12-06T12:00:00.000000Z',
        observations: [
          { category: 'goal', content: 'Ship the plugin' },
          { category: 'status', content: 'in progress' },
        ],
      },
    ],
    graph: [
      {
        root: 'notes/launch.md',
        title: 'Launch Plan',
        related: [
          {
            file_path: 'notes/research.md',
            title: 'Memory research',
            relation_type: 'blocks',
            direction: 'in',
            depth: 1,
          },
        ],
        dangling: [{ relation_type: 'depends_on', to_name: 'Future note' }],
      },
    ],
    recent: [
      {
        operation: 'updated',
        file_path: 'notes/research.md',
        title: 'Memory research',
        at: '2026-12-05T10:00:00.000000Z',
      },
      {
        operation: 'created',
        file_path: 'sessions/session-x.md',
        title: 'Session checkpoint',
        at: '2026-12-05T11:00:00.000000Z',
      },
      {
        operation: 'created',
        file_path: 'captures/remember-20261205-120000-test.md',
        title: '记住：发布前跑测试',
        at: '2026-12-05T12:00:00.000000Z',
      },
    ],
    checkpoints: [
      {
        file_path: 'sessions/session-previous.md',
        title: 'Session a7ba1e4a — example-project',
        updated_at: '2026-12-05T11:00:00.000000Z',
        summary: '- [请求] 继续实现插件；- [结果] 钩子已完成',
      },
    ],
  }, config)

  assert.ok(briefing)
  assert.match(briefing, /<memory-briefing source="dsh-memory-local"/u)
  assert.match(briefing, /## 活跃任务/u)
  assert.match(briefing, /Launch Plan/u)
  assert.match(briefing, /\[goal\] Ship the plugin/u)
  assert.match(briefing, /关联/u)
  assert.match(briefing, /blocks/u)
  assert.match(briefing, /未解析链接/u)
  assert.match(briefing, /## 近期工作/u)
  assert.match(briefing, /notes\/research\.md/u)
  assert.match(briefing, /## 会话连续性/u)
  assert.match(briefing, /sessions\/session-previous\.md/u)
  assert.match(briefing, /继续实现插件/u)
  assert.doesNotMatch(briefing, /sessions\/session-x\.md/u, 'checkpoints are not recent work')
  assert.match(briefing, /captures\/remember-20261205-120000-test\.md/u, 'captures are user memories')
  assert.match(briefing, /<\/memory-briefing>/u)
})

test('formatBriefing returns null when the vault has nothing worth injecting', () => {
  assert.equal(formatBriefing({ active_tasks: [], graph: [], recent: [] }, config), null)
})

test('renderInstructionSection carries the profile pointer and custom instructions', () => {
  const text = renderInstructionSection(
    { profileExists: true, instructions: 'Always answer in Chinese.' },
    config,
  )
  assert.match(text, /user\.md/u)
  assert.match(text, /必须遵守/u)
  assert.match(text, /Always answer in Chinese\./u)
  assert.equal(renderInstructionSection({ profileExists: false, instructions: '' }, config), '')
})
