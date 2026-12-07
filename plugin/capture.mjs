/**
 * Turn/compaction capture and the explicit "记住…" trigger.
 *
 * Everything here is a pure projection of in-memory session events.  The caller
 * snapshots the text synchronously (so compaction, which can replace the surface
 * immediately afterwards, cannot erase it) and only the write is asynchronous.
 */

import { randomUUID } from 'node:crypto'
import path from 'node:path'

const TRIGGER_PATTERNS = [
  /^\s*(?:请|帮我|麻烦你?|劳驾)?\s*记(?:住|下来|一下|下)\s*[：:，,、.。!！\s]*/u,
  /^\s*(?:please\s+)?remember(?:\s+that)?\s*[：:，,\s]*/iu,
]

const DONE = /(?<!未)(?:已完成|完成|关闭|取消|归档)|(?:\b(?:done|completed?|closed|cancell?ed|archived)\b)/i

/** One `[Tool] name` row per distinct tool, and only while real budget remains. */
const TOOL_ROW_LIMIT = 8
const TOOL_ROW_MAX_CHARS = 200
const TOOL_ROW_CHARS = 12

/** Text blocks of a message, joined without inventing separators. */
export function messageText(message) {
  if (!message || !Array.isArray(message.content)) return ''
  return message.content
    .filter(block => block && block.type === 'text' && typeof block.text === 'string')
    .map(block => block.text)
    .join('\n')
    .trim()
}

/** A one-line, parser-safe rendering for an observation body.
 *
 * `allowLinks` keeps `[[Target]]` intact so it is read back as a `links_to` edge. It is
 * off by default because a bracket pair is only a link when an author wrote one on
 * purpose: tool output and model prose mentioning `arr[[i]]` would otherwise mint edges
 * to notes that do not exist. Callers pass it for human-authored text only.
 *
 * `#tag` is escaped either way: a tag is a claim about the whole note, and a body that
 * gains one by accident outlives the sentence that caused it.
 */
export function escapeInline(value, limit = 240, { allowLinks = false } = {}) {
  const normalized = String(value ?? '')
    .replace(/\r?\n+/g, ' ')
    .replace(/\[\[/g, allowLinks ? '[[' : '[ [')
    .replace(/\]\]/g, allowLinks ? ']]' : '] ]')
    .replace(/#(?=[\p{L}\p{N}_\-/])/gu, '＃')
    .replace(/\s+/g, ' ')
    .trim()
  // A body that opens with `@` would be read back as a temporal qualifier and its words
  // would vanish into the projection, so the sign becomes data here -- the same trade the
  // hashtag above already gets. Only the first character needs it: the qualifier is read
  // at the head of a line and nowhere else, so prose keeps its own `@` untouched.
  const safe = normalized.startsWith('@') ? `＠${normalized.slice(1)}` : normalized
  return safe.length <= limit ? safe : `${safe.slice(0, Math.max(0, limit - 1))}…`
}

const LINKING = { allowLinks: true }

/** Escape an observation body while keeping its content searchable.
 *
 * `allowLinks` is forwarded for the two channels an author writes: the human's request
 * and the model's answer to it. The tool summary never gets it.
 */
function escapeObservation(value, limit = 1200, options = {}) {
  return escapeInline(value, limit, options)
}

/** Detect the explicit remember instruction at the start of a human message. */
export function detectRemember(text) {
  const source = String(text ?? '')
  for (const pattern of TRIGGER_PATTERNS) {
    const match = source.match(pattern)
    if (match) {
      return {
        trigger: match[0].trim(),
        remainder: source.slice(match[0].length).trim(),
      }
    }
  }
  return null
}

/** True when a note's status wording means the task is no longer active. */
export function looksDone(value) {
  return DONE.test(String(value ?? ''))
}

function ownEvents(session) {
  try {
    return session?.ownEvents?.() ?? []
  } catch {
    return []
  }
}

function eventAt(session, seq) {
  try {
    return session?.eventAt?.(seq) ?? undefined
  } catch {
    return undefined
  }
}

function lastEventSeq(session) {
  const seq = Number(session?.seq ?? 0)
  return Number.isFinite(seq) ? Math.max(0, seq - 1) : 0
}

function lastTurnNumber(events) {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index]
    if (event?.type === 'turn/start' && Number.isFinite(event.data?.turn)) return event.data.turn
  }
  return null
}

function eventsForTurn(session, turn) {
  const events = ownEvents(session)
  if (!Number.isFinite(turn)) {
    return events.slice(-120)
  }
  let start = -1
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index]
    if (event?.type === 'turn/start' && event.data?.turn === turn) {
      start = index
      break
    }
  }
  return start >= 0 ? events.slice(start) : events.slice(-120)
}

function surfaceEvents(session, limit) {
  const nodes = Array.isArray(session?.surface?.nodes) ? session.surface.nodes : []
  const selected = limit > 0 ? nodes.slice(-limit) : nodes
  const events = []
  for (const seq of selected) {
    const event = eventAt(session, seq)
    if (event) events.push(event)
  }
  return events
}

function truncate(value, limit) {
  const text = String(value ?? '')
  return text.length <= limit ? text : `${text.slice(0, Math.max(0, limit - 1))}…`
}

/**
 * Flatten user/assistant/tool facts into an ordered transcript.
 * Plugin-injected context is not a human request and is deliberately skipped.
 *
 * Conversation text is collected before tool noise: in a long tool-heavy turn the
 * eight-kilobyte budget must preserve what the human asked and what the assistant
 * answered, not a list of every `Read` call.
 */
function collectTranscript(events, config) {
  const candidates = []
  let order = 0
  for (const event of events) {
    if (!event || typeof event !== 'object') continue
    if (event.type === 'user/message') {
      if (event.data?.source?.kind !== 'user') continue
      const text = messageText(event.data)
      if (text) candidates.push({ role: 'User', text, order: order++, primary: true })
      continue
    }
    if (event.type === 'assistant/message') {
      const text = messageText(event.data?.message)
      if (text) candidates.push({ role: 'Assistant', text, order: order++, primary: true })
      continue
    }
    if (event.type === 'tool/call') {
      const name = String(event.data?.name ?? 'tool')
      candidates.push({
        role: 'Tool',
        text: name,
        order: order++,
        primary: false,
      })
      continue
    }
    if (event.type === 'tool/result' && event.data?.error) {
      const error = event.data.error
      candidates.push({
        role: 'Tool error',
        text: `${error.name ?? 'Error'}: ${error.reason ?? error.code ?? ''}`,
        order: order++,
        primary: false,
      })
    }
  }

  let budget = config.maxTranscriptChars
  const selected = []
  for (const candidate of candidates) {
    if (!candidate.primary) continue
    if (budget <= 0) break
    const bounded = truncate(candidate.text, Math.min(config.maxMessageChars, budget))
    if (!bounded) continue
    selected.push({ ...candidate, text: bounded })
    budget -= bounded.length
  }

  // Tool rows carry a bare name, so a long tool-heavy turn would spend the whole
  // remaining budget replaying `[Tool] pwsh` until nothing else fits. Keep the
  // first distinct call per name and only when the leftover budget is substantial;
  // the per-name counts in the summary already record the rest.
  const seenTools = new Set()
  let toolCount = 0
  for (const candidate of candidates) {
    if (candidate.primary || toolCount >= TOOL_ROW_LIMIT) continue
    if (seenTools.has(candidate.text) || budget < TOOL_ROW_CHARS * 2) continue
    seenTools.add(candidate.text)
    const bounded = truncate(candidate.text, TOOL_ROW_MAX_CHARS)
    selected.push({ ...candidate, text: bounded })
    budget -= bounded.length
    toolCount += 1
  }

  selected.sort((a, b) => a.order - b.order)
  return selected.map(({ role, text }) => ({ role, text }))
}

/** Count tool names from both logged calls and embedded assistant tool-call blocks. */
function toolSummaryFromEvents(events) {
  const counts = new Map()
  const seen = new Set()
  const add = (name, id) => {
    const cleaned = String(name ?? '').trim()
    if (!cleaned) return
    if (id && seen.has(id)) return
    if (id) seen.add(id)
    counts.set(cleaned, (counts.get(cleaned) ?? 0) + 1)
  }
  for (const event of events) {
    if (!event || typeof event !== 'object') continue
    if (event.type === 'tool/call') {
      add(event.data?.name, event.data?.callId)
      continue
    }
    if (event.type === 'assistant/message') {
      for (const block of event.data?.message?.content ?? []) {
        if (block?.type === 'tool-call') add(block.name, block.id)
      }
    }
  }
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([name, count]) => (count > 1 ? `${name}×${count}` : name))
    .join(', ')
}

function fenceFor(text) {
  let fence = '```'
  while (text.includes(fence)) fence += '`'
  return fence
}

function renderTranscript(items) {
  if (items.length === 0) return ''
  const lines = items.map(item => `[${item.role}] ${item.text}`).join('\n\n')
  const fence = fenceFor(lines)
  return `${fence}text\n${lines}\n${fence}`
}

function firstRoleText(items, role) {
  return items.find(item => item.role === role)?.text ?? ''
}

function lastRoleText(items, role) {
  for (let index = items.length - 1; index >= 0; index -= 1) {
    if (items[index].role === role) return items[index].text
  }
  return ''
}

function nowLabel() {
  return new Date().toLocaleString('zh-CN', { hour12: false })
}

function annotation(seq) {
  return `<!-- dsh-memory-local:seq=${seq} -->`
}

/**
 * The same text with capture markers removed.
 *
 * The marker is this plugin's own bookkeeping. It belongs in the vault checkpoint, where
 * `_last_checkpoint_seq` reads it back, and not in the project archive, which a tool that has
 * never heard of us must be able to read as plain Markdown.
 */
export function withoutAnnotation(text) {
  return String(text ?? '')
    .replace(/^[ \t]*<!--\s*dsh-memory-local:seq=\d+\s*-->[ \t]*$/gm, '')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

function safeId(sessionId) {
  return String(sessionId ?? 'session').replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '') || 'session'
}

function cwdBase(cwd) {
  if (!cwd) return 'unknown'
  return path.basename(cwd) || cwd
}

function sessionHeader(session, cwd, language) {
  const id = String(session?.id ?? 'unknown')
  const short = id.replace(/^session-/, '').slice(0, 8)
  const started = Number(session?.header?.createdAt)
  const startedText = Number.isFinite(started) ? new Date(started).toLocaleString('zh-CN', { hour12: false }) : 'unknown'
  const labels = language === 'en'
    ? { session: 'session', cwd: 'cwd', started: 'started', runtime: 'runtime' }
    : { session: '会话', cwd: '工作目录', started: '开始于', runtime: '运行时' }
  return [
    `# Session ${short} — ${cwdBase(cwd)}`,
    '',
    `- [${labels.session}] ${id}`,
    `- [${labels.cwd}] ${escapeInline(cwd || 'unknown', 500)}`,
    `- [${labels.started}] ${startedText}`,
    `- [${labels.runtime}] dsh-memory-local`,
  ].join('\n')
}

/**
 * Build the checkpoint note payload for one completed turn.
 * @returns a plain payload for the bridge, or null when the turn has nothing to keep.
 */
export function buildTurnCheckpoint({ session, turn, cwd, config, reason = 'turn-end' }) {
  if (!session) return null
  const events = eventsForTurn(session, turn)
  const items = collectTranscript(events, config)
  const request = firstRoleText(items, 'User')
  if (!request && items.length === 0) return null

  const seq = lastEventSeq(session)
  const outcome = lastRoleText(items, 'Assistant')
  const tools = toolSummaryFromEvents(events)
  const language = config.briefingLanguage
  const labels = language === 'en'
    ? { turn: 'turn', request: 'request', outcome: 'outcome', tools: 'tools', transcript: 'Transcript', snap: 'Turn' }
    : { turn: '轮次', request: '请求', outcome: '结果', tools: '工具', transcript: '对话摘录', snap: '轮次' }
  const title = language === 'en' ? `Turn ${turn}` : `第 ${turn} 轮`
  const head = `### ${labels.snap} ${turn} · ${nowLabel()}`
  const observations = [
    `- [${labels.turn}] ${turn} · ${reason}`,
    // The request and the outcome are what an author wrote, so a wiki-link in them is
    // deliberate and becomes an edge. The tool summary is not: `arr[[i]]` or a path in
    // output would mint edges to notes that were never named.
    request ? `- [${labels.request}] ${escapeObservation(request, 1200, LINKING)}` : '',
    outcome ? `- [${labels.outcome}] ${escapeObservation(outcome, 1200, LINKING)}` : '',
    tools ? `- [${labels.tools}] ${escapeObservation(tools)}` : '',
  ].filter(Boolean)
  const transcript = renderTranscript(items)
  const section = [
    head,
    '',
    ...observations,
    transcript ? `\n#### ${labels.transcript}\n\n${transcript}` : '',
    '',
    annotation(seq),
  ].filter(part => part !== '').join('\n')

  const id = String(session.id ?? 'unknown')
  return {
    sessionId: id,
    path: `${config.checkpointDir}/${safeId(id)}.md`,
    title: `Session ${id.replace(/^session-/, '').slice(0, 8)} — ${cwdBase(cwd)}`,
    note_type: 'session',
    tags: ['dsh-memory-local', 'session'],
    metadata: {
      session_id: id,
      cwd: cwd || '',
      source: 'dsh-memory-local',
      session_started: Number.isFinite(Number(session?.header?.createdAt))
        ? new Date(Number(session.header.createdAt)).toISOString()
        : '',
      permalink: `checkpoint-${safeId(id)}`,
    },
    seq,
    turn,
    reason,
    header: sessionHeader(session, cwd, language),
    section,
  }
}

/**
 * Build a pre-compaction snapshot from the current visible surface.
 * The old surface is still readable when `compaction/start` is published; the text
 * is copied now even though the actual write happens asynchronously.
 */
export function buildCompactionCheckpoint({ session, event, cwd, config }) {
  if (!session) return null
  const events = surfaceEvents(session, config.contextRelated * 4 + 8)
  const items = collectTranscript(events, config)
  if (items.length === 0) return null

  const seq = Number(event?.seq ?? lastEventSeq(session))
  const turn = lastTurnNumber(ownEvents(session))
  const request = firstRoleText(items, 'User')
  const outcome = lastRoleText(items, 'Assistant')
  const tools = toolSummaryFromEvents(events)
  const language = config.briefingLanguage
  const labels = language === 'en'
    ? { snap: 'Pre-compaction snapshot', request: 'request', outcome: 'outcome', tools: 'tools', transcript: 'Recent surface' }
    : { snap: '压缩前快照', request: '请求', outcome: '结果', tools: '工具', transcript: '压缩前对话' }
  const observations = [
    request ? `- [${labels.request}] ${escapeObservation(request, 1200, LINKING)}` : '',
    outcome ? `- [${labels.outcome}] ${escapeObservation(outcome, 1200, LINKING)}` : '',
    tools ? `- [${labels.tools}] ${escapeObservation(tools)}` : '',
  ].filter(Boolean)
  const transcript = renderTranscript(items)
  const section = [
    `### ${labels.snap} · ${nowLabel()}`,
    '',
    ...observations,
    transcript ? `\n#### ${labels.transcript}\n\n${transcript}` : '',
    '',
    annotation(seq),
  ].filter(part => part !== '').join('\n')

  const id = String(session.id ?? 'unknown')
  return {
    sessionId: id,
    path: `${config.checkpointDir}/${safeId(id)}.md`,
    title: `Session ${id.replace(/^session-/, '').slice(0, 8)} — ${cwdBase(cwd)}`,
    note_type: 'session',
    tags: ['dsh-memory-local', 'session'],
    metadata: {
      session_id: id,
      cwd: cwd || '',
      source: 'dsh-memory-local',
      session_started: Number.isFinite(Number(session?.header?.createdAt))
        ? new Date(Number(session.header.createdAt)).toISOString()
        : '',
      permalink: `checkpoint-${safeId(id)}`,
    },
    seq,
    turn,
    reason: 'pre-compaction',
    header: sessionHeader(session, cwd, language),
    section,
  }
}

function slugify(value) {
  return String(value ?? '')
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 48) || 'memory'
}

function timestampForPath(date = new Date()) {
  const pad = value => String(value).padStart(2, '0')
  return [
    date.getFullYear(),
    pad(date.getMonth() + 1),
    pad(date.getDate()),
    '-',
    pad(date.getHours()),
    pad(date.getMinutes()),
    pad(date.getSeconds()),
  ].join('')
}

/** The most recent assistant reply before a user message, falling back to the user text. */
export function previousConversationText(session, beforeSeq) {
  const events = ownEvents(session)
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index]
    if (Number(event?.seq ?? 0) >= Number(beforeSeq ?? 0)) continue
    if (event?.type === 'assistant/message') {
      const text = messageText(event.data?.message)
      if (text) return text
    }
  }
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index]
    if (Number(event?.seq ?? 0) >= Number(beforeSeq ?? 0)) continue
    if (event?.type === 'user/message' && event.data?.source?.kind === 'user') {
      const text = messageText(event.data)
      if (text) return text
    }
  }
  return ''
}

/**
 * Build the capture note payload for one human "记住…" message.
 * The trigger itself is removed from the observation text; the untouched message is
 * kept in a fenced raw block so no author text is silently rewritten.
 */
export function buildRememberCapture({ session, event, cwd, config }) {
  if (!session || !event || event.type !== 'user/message') return null
  if (event.data?.source?.kind !== 'user') return null
  const text = messageText(event.data)
  const detected = detectRemember(text)
  if (!detected) return null

  const fallback = detected.remainder || previousConversationText(session, event.seq) || text
  const captured = truncate(fallback, config.maxCaptureChars).trim()
  if (!captured) return null

  const language = config.briefingLanguage
  const firstLine = captured.split(/\r?\n/, 1)[0] ?? captured
  const title = language === 'en'
    ? `Remembered: ${truncate(firstLine, 72)}`
    : `记住：${truncate(firstLine, 72)}`
  const lines = captured
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
    .slice(0, 16)
  const observations = lines.map(line => `- [capture] ${escapeObservation(line, 1200, LINKING)}`)
  if (observations.length === 0) observations.push(`- [capture] ${escapeObservation(captured, 1200, LINKING)}`)

  const now = new Date()
  const labels = language === 'en'
    ? { source: 'source', session: 'session', cwd: 'cwd', captured: 'captured', raw: 'Raw message', text: 'Captured text' }
    : { source: '来源', session: '会话', cwd: '工作目录', captured: '捕获于', raw: '原始消息', text: '捕获内容' }
  const rawText = truncate(text, config.maxCaptureChars)
  const rawFence = fenceFor(rawText)
  const capturedFence = fenceFor(captured)
  const content = [
    `# ${title}`,
    '',
    ...observations,
    `- [${labels.source}] 用户显式说出“记住…”`,
    `- [${labels.session}] ${session.id}`,
    `- [${labels.cwd}] ${escapeInline(cwd || 'unknown', 500)}`,
    `- [${labels.captured}] ${now.toLocaleString('zh-CN', { hour12: false })}`,
    ...(captured === text ? [] : [
      '',
      `## ${labels.text}`,
      '',
      `${capturedFence}text`,
      captured,
      capturedFence,
    ]),
    '',
    `## ${labels.raw}`,
    '',
    `${rawFence}text`,
    rawText,
    rawFence,
  ].join('\n')

  const id = String(session.id ?? 'unknown')
  const stamp = timestampForPath(now)
  const slug = slugify(firstLine)
  return {
    sessionId: id,
    path: `${config.captureDir}/remember-${stamp}-${slug}.md`,
    title,
    note_type: 'capture',
    tags: ['capture', 'dsh-memory-local'],
    metadata: {
      session_id: id,
      cwd: cwd || '',
      source: 'remember-trigger',
      captured_at: now.toISOString(),
      trigger: detected.trigger,
      // Two captures can share a title; a derived permalink would then collide
      // on entity.permalink UNIQUE. Make the address as unique as the file.
      permalink: `capture-${stamp}-${slug}-${randomUUID().slice(0, 8)}`,
    },
    content,
    text: captured,
  }
}

export { DONE }
