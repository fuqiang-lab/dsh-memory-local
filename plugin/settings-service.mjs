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

/**
 * Install the Remote service and load the profile/instructions cache.
 * @returns `{ service, state }`, or `undefined` when the DSH protocol package cannot be loaded.
 */
export async function installSettingsService(ctx, { client, config, logger }) {
  const protocol = await loadProtocol()
  const { TypertRemoteService, RemoteError } = protocol
  const state = {
    instructions: '',
    profileExists: false,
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
  }

  markRemoteMethods(MemorySettingsService)
  const handle = ctx.plugin(MemorySettingsService, {
    client,
    pluginConfig: config,
    state,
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
