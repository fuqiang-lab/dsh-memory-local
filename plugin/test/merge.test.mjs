/**
 * The sidecar model call and the merge prompt around it.
 *
 * Both routes are exercised with fakes: the point of these tests is the contract (what is sent,
 * what counts as an answer, what counts as a failure), not a provider's behaviour.
 */

import assert from 'node:assert/strict'
import test from 'node:test'

import { buildMergePrompt, buildProjectPrompt, cleanModelOutput, runArchiveMerge } from '../merge.mjs'
import {
  completionsUrl,
  complete,
  completeViaEndpoint,
  completeViaProvider,
  readCompletion,
  resolveApiKey,
} from '../model.mjs'

function fakeFetch({ status = 200, payload = {}, body = null } = {}) {
  const calls = []
  const impl = async (url, init) => {
    calls.push({ url, init })
    const text = body ?? JSON.stringify(payload)
    return { ok: status >= 200 && status < 300, status, text: async () => text }
  }
  impl.calls = calls
  return impl
}

test('an environment reference is resolved, a literal is used as written', () => {
  assert.equal(resolveApiKey('$MY_KEY', { MY_KEY: 'sk-1' }), 'sk-1')
  assert.equal(resolveApiKey('${MY_KEY}', { MY_KEY: 'sk-2' }), 'sk-2')
  assert.equal(resolveApiKey('sk-literal'), 'sk-literal')
  assert.equal(resolveApiKey(''), '')
  assert.throws(() => resolveApiKey('$MISSING', {}), /MISSING is not set/)
})

test('the completions URL is built once', () => {
  assert.equal(completionsUrl('http://127.0.0.1:11434/v1/'), 'http://127.0.0.1:11434/v1/chat/completions')
  assert.equal(completionsUrl('https://x/v1/chat/completions'), 'https://x/v1/chat/completions')
  assert.throws(() => completionsUrl(''), /base URL is required/)
})

test('an endpoint answer is read from the first choice', () => {
  assert.equal(readCompletion({ choices: [{ message: { content: 'hello' } }] }), 'hello')
  assert.equal(readCompletion({ choices: [{ message: { content: [{ text: 'a' }, { text: 'b' }] } }] }), 'ab')
  assert.throws(() => readCompletion({ choices: [] }), /no assistant text/)
})

test('the endpoint route sends the key and returns the text', async () => {
  const fetchImpl = fakeFetch({ payload: { choices: [{ message: { content: '## 决策\n\n- 用 Memcached' } }] } })

  const text = await completeViaEndpoint({
    baseUrl: 'http://127.0.0.1:11434/v1',
    apiKey: '$KEY',
    model: 'local-7b',
    system: 'be terse',
    user: 'merge this',
    fetchImpl,
    env: { KEY: 'sk-test' },
  })

  assert.match(text, /Memcached/)
  const [{ url, init }] = fetchImpl.calls
  assert.equal(url, 'http://127.0.0.1:11434/v1/chat/completions')
  assert.equal(init.method, 'POST')
  assert.equal(init.headers.authorization, 'Bearer sk-test')
  const body = JSON.parse(init.body)
  assert.equal(body.model, 'local-7b')
  assert.equal(body.messages[0].role, 'system')
  assert.equal(body.messages[1].content, 'merge this')
})

test('a non-2xx endpoint answer is a typed failure, not a summary', async () => {
  const fetchImpl = fakeFetch({ status: 401, body: 'unauthorized' })

  await assert.rejects(
    () => completeViaEndpoint({ baseUrl: 'http://x/v1', model: 'm', user: 'u', fetchImpl }),
    error => error.name === 'ModelError' && error.status === 401 && /401/.test(error.message),
  )
})

test('a non-JSON answer is reported as such', async () => {
  const fetchImpl = fakeFetch({ body: '<html>nope</html>' })

  await assert.rejects(
    () => completeViaEndpoint({ baseUrl: 'http://x/v1', model: 'm', user: 'u', fetchImpl }),
    /did not return JSON/,
  )
})

test('the provider route accumulates text deltas and honours the finish reason', async () => {
  const llm = {
    stream() {
      return (async function* generate() {
        yield { type: 'text-delta', index: 0, text: '## 决策\n\n' }
        yield { type: 'text-delta', index: 0, text: '- 用 Redis' }
        yield { type: 'finish', reason: { kind: 'stop' } }
      })()
    },
  }

  const text = await completeViaProvider({ llm, provider: 'deepseek', model: 'v4', user: 'u' })
  assert.equal(text, '## 决策\n\n- 用 Redis')
})

test('a provider failure finish is raised with the provider code', async () => {
  const llm = {
    stream() {
      return (async function* generate() {
        yield { type: 'finish', reason: { kind: 'error', failure: { code: 'AUTH', message: 'bad key' } } }
      })()
    },
  }

  await assert.rejects(
    () => completeViaProvider({ llm, provider: 'deepseek', model: 'v4', user: 'u' }),
    /AUTH: bad key/,
  )
})

test('an empty provider answer is an error rather than an empty archive section', async () => {
  const llm = {
    stream() {
      return (async function* generate() {
        yield { type: 'finish', reason: { kind: 'stop' } }
      })()
    },
  }

  await assert.rejects(
    () => completeViaProvider({ llm, provider: 'deepseek', model: 'v4', user: 'u' }),
    /returned no text/,
  )
})

test('a truncated answer is a failure, not a short summary', async () => {
  const llm = {
    stream() {
      return (async function* generate() {
        yield { type: 'text-delta', index: 0, text: '## 决策\n\n- 用 Memc' }
        yield { type: 'finish', reason: { kind: 'max-tokens' } }
      })()
    },
  }

  await assert.rejects(
    () => completeViaProvider({ llm, provider: 'deepseek', model: 'v4', user: 'u' }),
    error => error.code === 'truncated',
  )
})

test('an endpoint that stopped at `length` is a failure too', () => {
  assert.throws(
    () => readCompletion({ choices: [{ finish_reason: 'length', message: { content: '## 决' } }] }),
    error => error.code === 'truncated',
  )
})

test('the base URL wins when a record carries both routes', async () => {
  const fetchImpl = fakeFetch({ payload: { choices: [{ message: { content: 'ok' } }] } })

  const text = await complete({
    selection: { provider: 'deepseek', model: 'v4', base_url: 'http://x/v1' },
    fetchImpl,
    env: {},
  })

  assert.equal(text, 'ok')
  assert.equal(fetchImpl.calls.length, 1)
})

test('no selection is refused before any call', async () => {
  await assert.rejects(() => complete({ selection: null }), /no sidecar model/)
})

test('a fenced answer is unwrapped and a stray heading is left for the writer to refuse', () => {
  assert.equal(cleanModelOutput('```markdown\n## 决策\n\n- x\n```'), '## 决策\n\n- x')
  assert.equal(cleanModelOutput('# 标题\n\n## 决策\n'), '# 标题\n\n## 决策')
})

test('the merge prompt asks for revision, not for another log', () => {
  const prompt = buildMergePrompt({
    day: '2026-12-07',
    segment: '## 决策\n\n- 缓存层用 Redis\n',
    pending: ['决定：改用 Memcached'],
    projectBody: '',
    projectDue: false,
  })

  assert.match(prompt.system, /修订，不是追加/)
  assert.match(prompt.user, /缓存层用 Redis/)
  assert.match(prompt.user, /改用 Memcached/)
  assert.match(prompt.user, /决策 \/ 理由/)
})

test('the digest prompt folds the section into the previous digest', () => {
  const prompt = buildProjectPrompt({
    day: '2026-12-07',
    projectBody: '## 项目\n\n缓存层未定',
    section: '## 决策\n\n- 用 Memcached',
  })

  assert.match(prompt.system, /就地取代/)
  assert.match(prompt.system, /不写过程度量/)
  assert.match(prompt.user, /缓存层未定/)
  assert.match(prompt.user, /用 Memcached/)
})

test('a merge with nothing pending and no section does not call the model', async () => {
  const client = {
    async archiveContext() {
      return { day: '2026-12-07', segment: '', pending: [], checksum: null, project_due: false }
    },
  }
  let called = false

  const result = await runArchiveMerge({
    client,
    project: 'p',
    sessionId: 's',
    selection: { provider: 'deepseek', model: 'v4' },
    llm: { stream: () => { called = true; return (async function* empty() {})() } },
  })

  assert.equal(result.status, 'nothing-to-merge')
  assert.equal(result.reason, 'empty-session')
  assert.equal(called, false)
})

test('a section with no new turns is not re-merged for free', async () => {
  const client = {
    async archiveContext() {
      return {
        day: '2026-12-07',
        segment: '## 决策\n\n- 用 Redis\n',
        pending: [],
        checksum: 'abc',
        project_due: false,
      }
    },
    async archiveMerge() {
      throw new Error('must not write without new material')
    },
  }
  let called = false

  const result = await runArchiveMerge({
    client,
    project: 'p',
    sessionId: 's',
    selection: { provider: 'deepseek', model: 'v4' },
    llm: { stream: () => { called = true; return (async function* empty() {})() } },
  })

  assert.equal(result.status, 'nothing-to-merge')
  assert.equal(result.reason, 'no-pending-turns')
  assert.equal(called, false)
})

test('a forced repair folds the digest too, so it cannot contradict the section it summarizes', async () => {
  const calls = []
  const client = {
    async archiveContext() {
      return {
        day: '2026-12-07',
        segment: '## 决策\n\n- 用 Redis\n',
        pending: [],
        checksum: 'abc',
        project_body: '## 项目\n\n缓存层未定',
        project_checksum: 'p1',
        project_due: false,
      }
    },
    async archiveMerge(input) {
      calls.push(input)
      return { status: 'merged', project: { status: 'folded' } }
    },
  }
  let calls_to_model = 0
  const llm = {
    stream() {
      calls_to_model += 1
      const text = calls_to_model === 1
        ? '## 决策\n\n- 用 Memcached\n'
        : '## 项目\n\n缓存层用 Memcached'
      return (async function* generate() {
        yield { type: 'text-delta', index: 0, text }
        yield { type: 'finish', reason: { kind: 'stop' } }
      })()
    },
  }

  const result = await runArchiveMerge({
    client,
    project: 'p',
    sessionId: 's',
    selection: { provider: 'deepseek', model: 'v4' },
    llm,
    force: true,
  })

  assert.equal(calls_to_model, 2)
  assert.equal(calls[0].body, '## 决策\n\n- 用 Memcached')
  assert.match(calls[0].projectBody, /缓存层用 Memcached/)
  assert.equal(calls[0].projectChecksum, 'p1')
  assert.equal(result.status, 'merged')
})

test('a merge writes the cleaned answer back with the checksum it read', async () => {
  const writes = []
  const client = {
    async archiveContext() {
      return {
        day: '2026-12-07',
        segment: '## 决策\n\n- 用 Redis\n',
        pending: ['决定：改用 Memcached'],
        checksum: 'abc',
        watermark: 'w1',
        project_due: false,
      }
    },
    async archiveMerge(input) {
      writes.push(input)
      return { status: 'merged', cleared: 1, project: null }
    },
  }
  const llm = {
    stream() {
      return (async function* generate() {
        yield { type: 'text-delta', index: 0, text: '```markdown\n## 决策\n\n- 用 Memcached\n```' }
        yield { type: 'finish', reason: { kind: 'stop' } }
      })()
    },
  }

  const result = await runArchiveMerge({
    client,
    project: 'p',
    sessionId: 's',
    selection: { provider: 'deepseek', model: 'v4' },
    llm,
  })

  assert.equal(result.status, 'merged')
  assert.equal(writes.length, 1)
  assert.equal(writes[0].body, '## 决策\n\n- 用 Memcached')
  assert.equal(writes[0].expectedChecksum, 'abc')
  assert.equal(writes[0].watermark, 'w1')
  assert.equal(writes[0].projectBody, undefined)
})
