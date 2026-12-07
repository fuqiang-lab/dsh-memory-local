/**
 * The sidecar model call: one prompt in, one text out, two possible routes.
 *
 * A provider id goes through DSH's own LLM service, which owns the credential, the adapter's
 * wire format and the retry policy. A base URL plus key goes straight to an
 * OpenAI-compatible endpoint with our own `fetch`. Both are the same function contract, so the
 * caller never has to know which route a chosen model takes.
 *
 * Nothing here streams to a user: the whole answer is wanted at once, and a consolidation
 * prompt is one round trip. Text deltas are accumulated, and a failed finish becomes a typed
 * error rather than a short paragraph that looks like a summary.
 */

export class ModelError extends Error {
  constructor(message, { code = 'model-failed', status } = {}) {
    super(message)
    this.name = 'ModelError'
    this.code = code
    this.status = status
  }
}

/** Endpoint routes get `/chat/completions` appended unless the user already wrote it. */
export function completionsUrl(baseUrl) {
  const trimmed = String(baseUrl ?? '').trim().replace(/\/+$/, '')
  if (!trimmed) throw new ModelError('a base URL is required', { code: 'no-base-url' })
  return trimmed.endsWith('/chat/completions') ? trimmed : `${trimmed}/chat/completions`
}

/**
 * Resolve a key that may be an environment reference.
 *
 * `$OPENAI_API_KEY` keeps the secret out of `.memory/plugin.json`; anything else is used as
 * written. A missing variable is an error, not an empty header: a request without a key fails
 * at the provider with a message that reads like a model problem.
 */
export function resolveApiKey(value, env = process.env) {
  const raw = String(value ?? '').trim()
  if (!raw) return ''
  const match = /^\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?$/.exec(raw)
  if (!match) return raw
  const name = match[1]
  const resolved = String(env?.[name] ?? '').trim()
  if (!resolved) {
    throw new ModelError(`environment variable ${name} is not set`, { code: 'missing-api-key' })
  }
  return resolved
}

/** Extract the assistant text from an OpenAI-compatible chat completion payload. */
export function readCompletion(payload) {
  const choice = Array.isArray(payload?.choices) ? payload.choices[0] : undefined
  // OpenAI-compatible endpoints say "length" when they stopped at the token budget.
  if (choice?.finish_reason === 'length') {
    throw new ModelError(
      'the endpoint stopped at its output limit, so the answer is incomplete',
      { code: 'truncated' },
    )
  }
  const content = choice?.message?.content
  if (typeof content === 'string' && content.trim()) return content
  if (Array.isArray(content)) {
    const text = content
      .map(part => (typeof part?.text === 'string' ? part.text : ''))
      .join('')
      .trim()
    if (text) return text
  }
  throw new ModelError('the endpoint returned no assistant text', { code: 'empty-completion' })
}

/**
 * One chat completion against an OpenAI-compatible endpoint.
 *
 * `fetchImpl` is injected so the request shape is testable without a network, and the timeout
 * is ours because a hung sidecar call would otherwise hold the merge open forever.
 */
export async function completeViaEndpoint({
  baseUrl,
  apiKey,
  model,
  system,
  user,
  maxTokens,
  temperature = 0.2,
  timeoutMs = 120000,
  fetchImpl = globalThis.fetch,
  env = process.env,
} = {}) {
  if (typeof fetchImpl !== 'function') {
    throw new ModelError('this runtime has no fetch', { code: 'no-fetch' })
  }
  const key = resolveApiKey(apiKey, env)
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  if (typeof timer.unref === 'function') timer.unref()

  const body = {
    model,
    messages: [
      ...(system ? [{ role: 'system', content: system }] : []),
      { role: 'user', content: user },
    ],
    temperature,
    ...(maxTokens ? { max_tokens: maxTokens } : {}),
  }

  let response
  try {
    response = await fetchImpl(completionsUrl(baseUrl), {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        ...(key ? { authorization: `Bearer ${key}` } : {}),
      },
      body: JSON.stringify(body),
      signal: controller.signal,
    })
  } catch (error) {
    const aborted = controller.signal.aborted
    throw new ModelError(
      aborted
        ? `the endpoint did not answer within ${timeoutMs}ms`
        : `could not reach ${baseUrl}: ${error instanceof Error ? error.message : String(error)}`,
      { code: aborted ? 'timeout' : 'unreachable' },
    )
  } finally {
    clearTimeout(timer)
  }

  const text = await response.text()
  if (!response.ok) {
    throw new ModelError(
      `the endpoint answered ${response.status}: ${text.slice(0, 400)}`,
      { code: 'http-status', status: response.status },
    )
  }
  let payload
  try {
    payload = JSON.parse(text)
  } catch (error) {
    throw new ModelError(
      `the endpoint did not return JSON: ${error instanceof Error ? error.message : String(error)}`,
      { code: 'invalid-json', status: response.status },
    )
  }
  return readCompletion(payload)
}

/**
 * One completion through DSH's LLM service, which owns the credential and the adapter.
 *
 * The stream is consumed to the end because a partial answer is not a summary. An `error` or
 * `aborted` finish carries the provider's own failure object, so it is re-raised with that
 * code instead of being mistaken for "the model said nothing".
 */
export async function completeViaProvider({
  llm,
  provider,
  model,
  system,
  user,
  maxTokens,
  temperature = 0.2,
  signal,
} = {}) {
  if (!llm || typeof llm.stream !== 'function') {
    throw new ModelError(
      'this composition mounts no llm service, so a provider route cannot be called here; '
      + 'call it inside DSH, or give the model a base URL and key',
      { code: 'no-llm' },
    )
  }
  const stream = llm.stream({
    provider,
    model,
    ...(system ? { system } : {}),
    messages: [{ role: 'user', content: [{ type: 'text', text: user }] }],
    temperature,
    ...(maxTokens ? { maxTokens } : {}),
    ...(signal ? { signal } : {}),
  })

  let text = ''
  let failure
  let truncated = false
  for await (const chunk of stream) {
    if (chunk?.type === 'text-delta' && typeof chunk.text === 'string') text += chunk.text
    if (chunk?.type === 'finish') {
      const reason = chunk.reason ?? {}
      if (reason.kind === 'max-tokens') truncated = true
      if (reason.kind === 'error' || reason.kind === 'aborted') {
        failure = {
          kind: reason.kind,
          code: reason.failure?.code ?? reason.kind,
          message: reason.failure?.message ?? 'the model call did not finish',
        }
      }
    }
  }
  if (failure) {
    throw new ModelError(`${failure.code}: ${failure.message}`, { code: failure.code })
  }
  // A truncated answer is not a short answer. Writing half a memory section leaves a sentence
  // that reads as a decision and stops mid-word, and nothing later can tell it apart from a
  // finished one.
  if (truncated) {
    throw new ModelError(
      'the model hit its output limit, so the answer is incomplete; raise the token budget '
      + 'or merge less material at a time',
      { code: 'truncated' },
    )
  }
  if (!text.trim()) {
    throw new ModelError('the model returned no text', { code: 'empty-completion' })
  }
  return text
}

/**
 * Call whichever route the stored selection describes.
 *
 * The base URL wins when present: it is the more specific instruction, and a record carrying
 * both means the user asked for a direct endpoint and kept a provider name for context.
 */
export async function complete({ selection, llm, env, fetchImpl, timeoutMs, maxTokens } = {}) {
  if (!selection || (!selection.provider && !selection.base_url)) {
    throw new ModelError('no sidecar model is configured', { code: 'not-configured' })
  }
  const model = String(selection.model ?? '').trim()
  if (!model) throw new ModelError('the sidecar model has no model id', { code: 'no-model' })

  if (selection.base_url) {
    return completeViaEndpoint({
      baseUrl: selection.base_url,
      apiKey: selection.api_key,
      model,
      system: selection.system,
      user: selection.user,
      maxTokens,
      timeoutMs,
      fetchImpl,
      env,
    })
  }
  return completeViaProvider({
    llm,
    provider: selection.provider,
    model,
    system: selection.system,
    user: selection.user,
    maxTokens,
  })
}
