/**
 * Host Remote service behind the memory settings page.
 *
 * The browser talks to this service through the Typert Gateway.  Methods are
 * ordinary JSON arguments and results; all vault work still goes through the
 * Python bridge, so the settings page cannot drift from the CLI/MCP semantics.
 *
 * The service is loaded dynamically from the DSH installation because a
 * profile-installed bundle resolves DSH's own packages from the app archive,
 * not from its local node_modules.  If that import is unavailable (for example
 * in a headless composition without the Web settings surface), the hooks keep
 * working and only the settings page is absent.
 */

import { createRequire } from 'node:module'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

import { runArchiveMerge } from './merge.mjs'

const PROTOCOL_PACKAGE = '@deepseek-ai/dsh-typert-protocol'
const REMOTE_METHODS_KEY = '@deepseek-ai/dsh-typert-protocol/remote-methods'
const SERVICE_KEY = 'memoryLocalSettings'
const NAMESPACE = 'memoryLocalSettings'

/** Candidate anchors for resolving DSH's own packages from a Host plugin. */
function installAnchors() {
  const anchors = []
  if (process.env.DSH_INSTALL_DIR) anchors.push(process.env.DSH_INSTALL_DIR)
  if (process.env.DSH_NODE_EXECUTABLE) {
    const executable = process.env.DSH_NODE_EXECUTABLE
    anchors.push(path.join(path.dirname(executable), 'resources', 'app.asar', 'dsh', 'node_modules', '@deepseek-ai', 'dsh'))
  }
  if (process.resourcesPath) {
    anchors.push(path.join(process.resourcesPath, 'app.asar', 'dsh', 'node_modules', '@deepseek-ai', 'dsh'))
    anchors.push(path.join(process.resourcesPath, 'app', 'node_modules', '@deepseek-ai', 'dsh'))
  }
  if (process.execPath) {
    const executableDir = path.dirname(process.execPath)
    anchors.push(path.join(executableDir, 'resources', 'app.asar', 'dsh', 'node_modules', '@deepseek-ai', 'dsh'))
    anchors.push(path.join(executableDir, '..', 'resources', 'app.asar', 'dsh', 'node_modules', '@deepseek-ai', 'dsh'))
  }
  return [...new Set(anchors.filter(anchor => typeof anchor === 'string' && anchor.length > 0))]
}

/** Methods exported to the settings page. */
const REMOTE_METHODS = [
  'overview',
  'listMemories',
  'readMemory',
  'saveMemory',
  'deleteMemory',
  'graph',
  'profile',
  'saveProfile',
  'instructions',
  'saveInstructions',
  'archiveModel',
  'saveArchiveModel',
  'archivePending',
  'archiveRun',
  'refresh',
  'reload',
]

let protocolPromise

/** Load the protocol package from the running DSH installation. */
export function loadProtocol() {
  if (protocolPromise) return protocolPromise
  protocolPromise = (async () => {
    const errors = []
    const anchors = installAnchors()
    for (const anchor of anchors) {
      const manifest = path.join(anchor, 'package.json')
      try {
        const requireFromDsh = createRequire(manifest)
        const resolved = requireFromDsh.resolve(PROTOCOL_PACKAGE)
        return import(pathToFileURL(resolved).href)
      } catch (error) {
        errors.push(`${anchor}: ${error instanceof Error ? error.message : String(error)}`)
      }
    }
    throw new Error(`could not resolve ${PROTOCOL_PACKAGE}; anchors: ${errors.join(' | ') || 'none'}`)
  })().catch(error => {
    protocolPromise = undefined
    throw error
  })
  return protocolPromise
}

/**
 * Source-mode Remote markers.  The protocol's decorator writes the same stable
 * prototype descriptor; we write it directly because this plain-JavaScript
 * bundle is not compiled by the Typert generator.
 */
function markRemoteMethods(ServiceClass) {
  const methods = REMOTE_METHODS.map(method => Object.freeze({
    method,
    invocation: Object.freeze({ kind: 'direct' }),
  }))
  Object.defineProperty(ServiceClass.prototype, REMOTE_METHODS_KEY, {
    configurable: true,
    value: Object.freeze({
      version: 1,
      methods: Object.freeze(methods),
    }),
  })
}

function cleanIdentifier(value, fail) {
  const text = String(value ?? '').trim().replace(/\\/g, '/').replace(/^\.\/+/, '')
  if (text.length === 0 || text.startsWith('/') || text.split('/').includes('..')) {
    fail('memory-local/invalid-path', `invalid memory path: ${JSON.stringify(value)}`)
  }
  return text
}

function clamp(value, min, max, fallback) {
  const parsed = Number.parseInt(String(value ?? ''), 10)
  if (!Number.isFinite(parsed)) return fallback
  return Math.min(max, Math.max(min, parsed))
}

function errorMessage(error) {
  return error instanceof Error ? error.message : String(error)
}

/**
 * Normalize the sidecar-model form into the record that gets stored.
 *
 * Two call routes exist, and the difference has to be explicit somewhere: a provider id means
 * DSH routes through its registered adapter and owns the credential, while a base URL means the
 * call goes straight to an OpenAI-compatible endpoint with our own key. Requiring one of them
 * is what stops a saved record that no code could ever call.
 *
 * @returns `{ cleared: true }` for "no sidecar model", else `{ cleared: false, record }`.
 */
export function normalizeArchiveSelection(input = {}) {
  const provider = String(input.provider ?? '').trim()
  const model = String(input.model ?? '').trim()
  const baseUrl = String(input.baseUrl ?? '').trim().replace(/\/+$/, '')
  const custom = input.custom === true

  if (!provider && !model) return { cleared: true, record: null }
  if (!model) throw new Error('a sidecar model needs a model id')
  if (!provider && !baseUrl) {
    throw new Error('a sidecar model needs a provider id or a base URL; otherwise there is no route to call')
  }
  if (baseUrl && !/^https?:\/\//i.test(baseUrl)) {
    throw new Error('a base URL must start with http:// or https://')
  }

  const record = { provider, model, custom }
  if (baseUrl) record.base_url = baseUrl
  return { cleared: false, record }
}

/**
 * The shape the page receives. The key itself never leaves the Host: presence plus the last
 * four characters is enough for the user to recognize which credential is stored, and is not
 * enough for anyone reading the page payload to use it.
 */
export function describeArchiveSelection(record) {
  if (!record || typeof record !== 'object') return null
  const provider = String(record.provider ?? '')
  const model = String(record.model ?? '')
  if (!provider && !model) return null
  const apiKey = typeof record.api_key === 'string' ? record.api_key : ''
  return {
    provider,
    model,
    custom: record.custom === true,
    base_url: typeof record.base_url === 'string' ? record.base_url : '',
    has_api_key: apiKey.length > 0,
    api_key_hint: apiKey.length >= 4 ? apiKey.slice(-4) : (apiKey ? '****' : ''),
  }
}

/**
 * Flatten DSH's provider/model catalog into one list a selector can render.
 *
 * Kept free of the service class so it can be tested without the Typert protocol: the useful
 * behaviour here is failure isolation -- one dormant provider must not blank a selector that
 * other providers can still fill. A missing `llm` is reported as `available: false` rather
 * than as an error, because a headless composition legitimately has no model service.
 *
 * @param {object | undefined} llm - the `llm` service, when the composition mounts one.
 */
export async function collectArchiveCatalog(llm) {
  const options = []
  const errors = []
  if (!llm) return { available: false, options, errors }

  let providers = []
  try {
    providers = llm.listProviders()
  } catch (error) {
    errors.push({ provider: '', message: errorMessage(error) })
  }
  for (const provider of Array.isArray(providers) ? providers : []) {
    const providerId = String(provider?.id ?? '')
    if (!providerId) continue
    try {
      const models = await llm.listModels(providerId)
      for (const model of Array.isArray(models) ? models : []) {
        options.push({
          provider: providerId,
          provider_name: String(provider?.name ?? providerId),
          model: String(model?.id ?? ''),
          name: String(model?.name ?? model?.id ?? ''),
          description: typeof model?.description === 'string' ? model.description : '',
        })
      }
    } catch (error) {
      // A route that is declared but not configured cannot enumerate; the others still can.
      errors.push({ provider: providerId, message: errorMessage(error) })
    }
  }
  return { available: true, options, errors }
}

/**
 * Install the Remote service and load the profile/instructions cache.
 * @returns `{ service, state }`, or `undefined` when the DSH protocol package cannot be loaded.
 */
export async function installSettingsService(ctx, { client, config, logger }, hooks = {}) {
  const protocol = await loadProtocol()
  const { TypertRemoteService, RemoteError } = protocol
  const state = {
    instructions: '',
    profileExists: false,
  }
  const notifyArchiveModel = chosen => {
    try {
      hooks.onArchiveModelChosen?.(chosen)
    } catch {
      // The hooks are advisory; a broken callback must not fail a settings write.
    }
  }

  const fail = (code, message) => {
    throw new RemoteError(code, message, {})
  }

  class MemorySettingsService extends TypertRemoteService {
    constructor(innerCtx, options = {}) {
      super(innerCtx, SERVICE_KEY, { namespace: NAMESPACE })
      this.client = options.client
      this.pluginConfig = options.pluginConfig
      this.state = options.state
      this.llm = options.llm
      this.notifyArchiveModel = options.notifyArchiveModel
    }

    async bridge(command, payload, timeoutMs) {
      try {
        return await this.client.run(command, payload, timeoutMs ? { timeoutMs } : {})
      } catch (error) {
        throw new RemoteError(
          'memory-local/failed',
          error instanceof Error ? error.message : String(error),
          {},
        )
      }
    }

    async readText(identifier) {
      const note = await this.bridge('read-note', { identifier })
      if (note?.exists) {
        return {
          content: String(note.body ?? ''),
          checksum: note.checksum ?? null,
          exists: true,
          file_path: note.file_path,
        }
      }
      const raw = await this.bridge('read-file', { path: identifier, strip_frontmatter: true })
      return {
        content: String(raw?.content ?? ''),
        checksum: null,
        exists: raw?.exists === true,
        file_path: identifier,
      }
    }

    async overview() {
      const base = await this.bridge('overview', {})
      return {
        ...base,
        instructions_length: this.state.instructions.length,
        profile_exists: this.state.profileExists || base.profile_exists === true,
      }
    }

    async listMemories(query, limit, offset) {
      return this.bridge('list-notes', {
        query: String(query ?? ''),
        limit: clamp(limit, 1, 200, 50),
        offset: clamp(offset, 0, 100000, 0),
        exclude_paths: ['user.md', 'instructions.md'],
      })
    }

    async readMemory(identifier) {
      const clean = cleanIdentifier(identifier, fail)
      const note = await this.bridge('read-note', { identifier: clean })
      if (!note?.exists) fail('memory-local/not-found', `no note matches ${JSON.stringify(clean)}`)
      return { ...note, body: String(note.body ?? '') }
    }

    async saveMemory(identifier, content, expectedChecksum) {
      const clean = cleanIdentifier(identifier, fail)
      if (clean.endsWith('/')) fail('memory-local/invalid-path', 'a memory path must name a file')
      const target = clean.endsWith('.md') ? clean : `${clean}.md`
      if (target === 'user.md' || target === 'instructions.md') {
        fail('memory-local/protected', `${target} is managed by its own settings tab`)
      }
      const creating = !expectedChecksum
      return this.bridge('write', {
        identifier: target,
        content: String(content ?? ''),
        overwrite: !creating,
        expected_checksum: creating ? null : expectedChecksum,
        metadata: { source: 'dsh-memory-local-settings' },
      })
    }

    async deleteMemory(identifier) {
      const clean = cleanIdentifier(identifier, fail)
      if (clean === 'user.md' || clean === 'instructions.md') {
        fail('memory-local/protected', `${clean} is managed by its own settings tab`)
      }
      return this.bridge('delete', { identifier: clean })
    }

    async graph(limit) {
      return this.bridge('graph', { limit: clamp(limit, 10, 400, 180) })
    }

    async profile() {
      return this.readText('user.md')
    }

    async saveProfile(content, expectedChecksum) {
      const result = await this.bridge('write', {
        identifier: 'user.md',
        content: String(content ?? ''),
        title: 'User profile',
        note_type: 'profile',
        tags: ['profile', 'dsh-memory-local'],
        metadata: { source: 'dsh-memory-local-settings' },
        overwrite: true,
        expected_checksum: expectedChecksum || null,
      })
      this.state.profileExists = true
      return {
        checksum: result.checksum,
        file_path: result.file_path,
        permalink: result.permalink,
      }
    }

    async instructions() {
      return this.readText('instructions.md')
    }

    async saveInstructions(content, expectedChecksum) {
      const text = String(content ?? '')
      const result = await this.bridge('write', {
        identifier: 'instructions.md',
        content: text,
        title: 'User instructions',
        note_type: 'instructions',
        tags: ['instructions', 'dsh-memory-local'],
        metadata: { source: 'dsh-memory-local-settings' },
        overwrite: true,
        expected_checksum: expectedChecksum || null,
      })
      this.state.instructions = text.trim()
      return {
        checksum: result.checksum,
        file_path: result.file_path,
        permalink: result.permalink,
        length: this.state.instructions.length,
      }
    }

    async reload() {
      const profile = await this.profile()
      const instructions = await this.instructions()
      this.state.profileExists = profile.exists === true
      this.state.instructions = instructions.content.trim()
      return {
        profile,
        instructions,
        overview: await this.overview(),
      }
    }

    async refresh(limit) {
      await this.bridge('reindex', { prune: true }, this.pluginConfig.reindexTimeoutMs)
      return {
        overview: await this.overview(),
        graph: await this.graph(limit),
      }
    }

    /** The plugin's recorded choices, kept in `.memory/plugin.json`. */
    async settings() {
      const response = await this.bridge('settings-read', {})
      const value = response?.settings
      return value && typeof value === 'object' ? value : {}
    }

    /**
     * The sidecar-model choice, next to the catalog DSH can actually route to.
     *
     * `available: false` is a real answer rather than an error: a headless composition mounts
     * no `llm` service, and the page must say so instead of offering a list that cannot be
     * called. A provider whose adapter cannot enumerate its models is reported per provider,
     * because one dormant route must not blank the whole selector.
     */
    async archiveModel() {
      const settings = await this.settings()
      const selection = describeArchiveSelection(settings.archive_model)
      const llm = typeof this.llm === 'function' ? this.llm() : undefined
      const catalog = await collectArchiveCatalog(llm)
      const configured = this.pluginConfig?.archiveEnabled ?? 'auto'
      // `mode` is what the page renders: three-valued config plus "is a model chosen" is four
      // states, and the page should not have to re-derive them.
      const mode = configured === true
        ? 'on'
        : configured === false
          ? 'off'
          : (selection ? 'auto-on' : 'auto-off')
      return { ...catalog, selection, archive_enabled: { configured, mode } }
    }

    /**
     * Record the sidecar model, or clear it when every name is empty.
     *
     * Membership in the catalog is not required. The LLM service accepts unlisted ids through
     * a registered provider, and a catalog that has not been reloaded since a model was added
     * must not make a working choice unsavable.
     *
     * An empty `apiKey` means "keep the stored one": the page never receives the key, so it
     * cannot echo it back, and treating empty as "delete" would silently drop a credential
     * every time someone changed only the model id.
     */
    async saveArchiveModel(provider, model, custom, baseUrl, apiKey) {
      let normalized
      try {
        normalized = normalizeArchiveSelection({ provider, model, custom, baseUrl })
      } catch (error) {
        fail('memory-local/invalid-model', errorMessage(error))
      }

      if (normalized.cleared) {
        const cleared = await this.bridge('settings-write', { settings: { archive_model: null } })
        this.notifyArchiveModel?.(false)
        return { selection: null, settings: cleared.settings ?? {} }
      }

      const existing = (await this.settings()).archive_model
      const record = { ...normalized.record }
      const key = String(apiKey ?? '').trim()
      if (key) record.api_key = key
      else if (existing && typeof existing.api_key === 'string') record.api_key = existing.api_key

      const written = await this.bridge('settings-write', { settings: { archive_model: record } })
      const settings = written.settings ?? {}
      const selection = describeArchiveSelection(settings.archive_model)
      this.notifyArchiveModel?.(Boolean(selection))
      return {
        selection,
        settings,
      }
    }

    /** Sessions with journalled turns but no merged section yet. */
    async archivePending(project) {
      const directory = String(project ?? '').trim()
      if (!directory) fail('memory-local/invalid-project', 'a project directory is required')
      const result = await this.bridge('archive-pending', { project: directory })
      return {
        project: result.project,
        sessions: Array.isArray(result.sessions) ? result.sessions : [],
      }
    }

    /**
     * Run one merge now, inside DSH.
     *
     * This is the only place a provider-route model can be called: `ctx.llm` owns the adapter and
     * the credential, so no key ever passes through this plugin. The failure path returns the
     * message instead of throwing a transport error -- a model that is unreachable is a state of
     * the world, not a broken settings page.
     */
    async archiveRun(project, sessionId, day, force) {
      const directory = String(project ?? '').trim()
      const session = String(sessionId ?? '').trim()
      if (!directory || !session) {
        fail('memory-local/invalid-project', 'a project directory and a session id are required')
      }
      const settings = await this.settings()
      const selection = describeArchiveSelection(settings.archive_model)
      if (!selection) fail('memory-local/no-model', 'choose a sidecar model first')

      const record = settings.archive_model
      try {
        return await runArchiveMerge({
          client: this.client,
          project: directory,
          sessionId: session,
          day: day || undefined,
          selection: record,
          llm: typeof this.llm === 'function' ? this.llm() : undefined,
          maxTokens: this.pluginConfig?.archiveMaxTokens,
          force: force === true,
          language: this.pluginConfig?.briefingLanguage === 'en' ? 'en' : 'zh',
        })
      } catch (error) {
        return { status: 'failed', message: errorMessage(error) }
      }
    }
  }

  markRemoteMethods(MemorySettingsService)
  const handle = ctx.plugin(MemorySettingsService, {
    client,
    pluginConfig: config,
    state,
    notifyArchiveModel,
    // A thunk, not the service: `llm` may mount after this plugin, and a headless composition
    // never mounts it at all.
    llm: () => {
      try {
        return ctx.get?.('llm')
      } catch {
        return undefined
      }
    },
  })
  await handle

  const service = ctx.get(SERVICE_KEY)
  if (!service) throw new Error('memoryLocalSettings did not register')
  try {
    await service.reload()
  } catch (error) {
    logger?.warn?.(`memory-local: settings state load failed: ${error instanceof Error ? error.message : String(error)}`)
  }
  return { service, state }
}

/** Prompt text shared by the system-prompt section and tests. */
export function renderInstructionSection(state, config) {
  const language = config.briefingLanguage === 'en' ? 'en' : 'zh'
  const lines = []
  if (state.profileExists) {
    const profilePath = path.join(config.vaultDir, 'user.md')
    lines.push(language === 'en'
      ? `User profile: \`${profilePath}\`. Read it when you need to understand the user.`
      : `用户画像文件：\`${profilePath}\`。需要了解用户信息时读取它。`)
  }
  if (state.instructions.trim().length > 0) {
    const heading = language === 'en'
      ? '## User-defined instructions (must follow)'
      : '## 用户自定义指令（必须遵守）'
    lines.push(`${heading}\n\n${state.instructions.trim()}`)
  }
  return lines.join('\n\n')
}
