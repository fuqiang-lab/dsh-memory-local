/**
 * Configuration resolution for the dsh-memory-local Host plugin.
 *
 * The plugin intentionally has no dependency on a DSH package.  Everything it needs
 * from the profile is discovered from the environment and from the layout of this
 * bundle, so the same directory works as a linked local bundle and as a published
 * one (where the user points `memoryRoot`/`pythonPath` at their install).
 */

import { existsSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const PLUGIN_DIR = path.dirname(fileURLToPath(import.meta.url))
export const BRIDGE_PATH = path.join(PLUGIN_DIR, 'bridge.py')

const DEFAULTS = Object.freeze({
  enabled: true,
  vaultDir: null,
  pythonPath: null,
  memoryRoot: null,
  skipSubagents: true,
  recallOnStart: true,
  recallSince: '14d',
  activeCategories: ['goal', 'task', 'next', 'todo', 'open'],
  activeNoteTypes: ['task', 'plan'],
  activeLimit: 6,
  recentLimit: 12,
  recentExcludePrefixes: ['sessions/'],
  includeCheckpoints: true,
  checkpointLimit: 3,
  contextRoots: 3,
  contextDepth: 1,
  contextRelated: 4,
  briefingLanguage: 'zh',
  briefingMaxChars: 6000,
  checkpointOnTurnEnd: true,
  checkpointOnCompaction: true,
  // A consolidation answer is a few hundred lines at most; the default provider budget can be
  // smaller than that, and a truncated section is worse than a failed call.
  archiveMaxTokens: 16000,
  archiveIdleMs: 300000,
  archiveMaxTurns: 8,
  archiveTimeoutMs: 180000,
  // `'auto'` means "journal when a sidecar model has been chosen". An unset toggle that means
  // "off" is how a user ends up with a configured model and an empty project directory, with
  // nothing on screen saying why.
  archiveEnabled: 'auto',
  captureOnRemember: true,
  checkpointDir: 'sessions',
  captureDir: 'captures',
  maxMessageChars: 2000,
  maxTranscriptChars: 8000,
  maxCaptureChars: 6000,
  reindexOnStart: true,
  recallTimeoutMs: 12000,
  writeTimeoutMs: 12000,
  commandTimeoutMs: 20000,
  reindexTimeoutMs: 30000,
})

function asBoolean(value, fallback) {
  if (value === undefined || value === null) return fallback
  if (typeof value === 'boolean') return value
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase()
    if (['1', 'true', 'yes', 'on'].includes(normalized)) return true
    if (['0', 'false', 'no', 'off'].includes(normalized)) return false
  }
  return fallback
}

function asPositiveInteger(value, fallback, { min = 1, max = Number.MAX_SAFE_INTEGER } = {}) {
  const parsed = typeof value === 'number' ? value : Number.parseInt(String(value ?? ''), 10)
  if (!Number.isFinite(parsed) || !Number.isSafeInteger(parsed)) return fallback
  return Math.min(max, Math.max(min, parsed))
}

function asString(value, fallback = '') {
  if (value === undefined || value === null) return fallback
  return String(value)
}

/**
 * The archive toggle is deliberately three-valued.
 *
 * `true` and `false` are instructions; unset means "follow the recorded sidecar model", because
 * a user who has just chosen the model has already answered the question this flag asks.
 */
function resolveArchiveToggle(value) {
  if (value === undefined || value === null) return 'auto'
  if (typeof value === 'boolean') return value
  const normalized = String(value).trim().toLowerCase()
  if (['1', 'true', 'yes', 'on'].includes(normalized)) return true
  if (['0', 'false', 'no', 'off'].includes(normalized)) return false
  return 'auto'
}

function asStringList(value, fallback) {
  if (value === undefined || value === null) return [...fallback]
  if (Array.isArray(value)) {
    const items = value.map(item => String(item).trim()).filter(Boolean)
    return items.length > 0 ? items : [...fallback]
  }
  if (typeof value === 'string') {
    const items = value.split(',').map(item => item.trim()).filter(Boolean)
    return items.length > 0 ? items : [...fallback]
  }
  return [...fallback]
}

/** Keep generated note folders vault-relative and inside the vault. */
function safeDirectory(value, fallback) {
  const normalized = String(value ?? '')
    .replace(/\\/g, '/')
    .replace(/^\/+|\/+$/g, '')
  const segments = normalized.split('/').filter(segment => segment.length > 0)
  if (segments.length === 0 || segments.some(segment => segment === '..' || segment === '.')) {
    return fallback
  }
  return segments.join('/')
}

/** Expand `~`, `%VAR%`, `$VAR`, and `${VAR}` without invoking a shell. */
export function expandPath(value, environment = process.env) {
  if (typeof value !== 'string' || value.length === 0) return value
  let expanded = value
  if (expanded === '~' || expanded.startsWith('~/') || expanded.startsWith('~\\')) {
    expanded = path.join(os.homedir(), expanded.slice(1))
  }
  expanded = expanded.replace(/%([^%]+)%/g, (match, name) => environment[name] ?? match)
  expanded = expanded.replace(/\$\{([^}]+)\}/g, (match, name) => environment[name] ?? match)
  expanded = expanded.replace(/\$([A-Za-z_][A-Za-z0-9_]*)/g, (match, name) => environment[name] ?? match)
  return expanded
}

function resolveFrom(base, value) {
  const expanded = expandPath(value)
  return path.isAbsolute(expanded) ? path.normalize(expanded) : path.resolve(base, expanded)
}

/** Locate the repository that contains this bundle, when it is a linked checkout. */
export function findMemoryCheckout(pluginDir = PLUGIN_DIR) {
  const repository = path.dirname(pluginDir)
  const source = path.join(repository, 'src')
  if (existsSync(path.join(source, 'memory', '__init__.py'))) {
    return { repository, source }
  }
  return null
}

/** Pick the Python interpreter this checkout was developed with, when present. */
export function findBundledPython(repository) {
  if (!repository) return null
  const candidates = process.platform === 'win32'
    ? [
        path.join(repository, '.venv', 'Scripts', 'python.exe'),
        path.join(repository, 'venv', 'Scripts', 'python.exe'),
      ]
    : [
        path.join(repository, '.venv', 'bin', 'python'),
        path.join(repository, 'venv', 'bin', 'python'),
      ]
  return candidates.find(candidate => existsSync(candidate)) ?? null
}

/**
 * Resolve the raw Cordis row config into the values every hook uses.
 * Unknown keys are ignored; invalid values fall back instead of failing activation.
 */
export function resolveConfig(raw = {}, environment = process.env) {
  const config = raw && typeof raw === 'object' ? raw : {}
  const dshHome = expandPath(environment.DSH_HOME || path.join(os.homedir(), '.dsh'), environment)
  const checkout = findMemoryCheckout()
  const bundledPython = findBundledPython(checkout?.repository)

  const vaultSetting = config.vaultDir ?? config.vault ?? DEFAULTS.vaultDir
  const vaultDir = typeof vaultSetting === 'string' && vaultSetting.trim().length > 0
    ? resolveFrom(dshHome, vaultSetting)
    : path.join(dshHome, 'memory-vault')

  const pythonSetting = config.pythonPath ?? environment.MEMORY_PYTHON ?? DEFAULTS.pythonPath
  const pythonPath = typeof pythonSetting === 'string' && pythonSetting.trim().length > 0
    ? resolveFrom(dshHome, pythonSetting)
    : bundledPython ?? (process.platform === 'win32' ? 'python' : 'python3')

  const memorySetting = config.memoryRoot ?? DEFAULTS.memoryRoot
  const memoryRoot = typeof memorySetting === 'string' && memorySetting.trim().length > 0
    ? resolveFrom(checkout?.repository ?? dshHome, memorySetting)
    : checkout?.source ?? null

  return {
    ...DEFAULTS,
    enabled: asBoolean(config.enabled, DEFAULTS.enabled),
    vaultDir,
    pythonPath,
    memoryRoot,
    bridgePath: BRIDGE_PATH,
    skipSubagents: asBoolean(config.skipSubagents, DEFAULTS.skipSubagents),
    recallOnStart: asBoolean(config.recallOnStart, DEFAULTS.recallOnStart),
    recallSince: asString(config.recallSince, DEFAULTS.recallSince) || DEFAULTS.recallSince,
    activeCategories: asStringList(config.activeCategories, DEFAULTS.activeCategories),
    activeNoteTypes: asStringList(config.activeNoteTypes, DEFAULTS.activeNoteTypes),
    activeLimit: asPositiveInteger(config.activeLimit, DEFAULTS.activeLimit, { min: 1, max: 50 }),
    recentLimit: asPositiveInteger(config.recentLimit, DEFAULTS.recentLimit, { min: 1, max: 100 }),
    recentExcludePrefixes: asStringList(
      config.recentExcludePrefixes,
      DEFAULTS.recentExcludePrefixes,
    ),
    includeCheckpoints: asBoolean(config.includeCheckpoints, DEFAULTS.includeCheckpoints),
    checkpointLimit: asPositiveInteger(config.checkpointLimit, DEFAULTS.checkpointLimit, {
      min: 0,
      max: 20,
    }),
    contextRoots: asPositiveInteger(config.contextRoots, DEFAULTS.contextRoots, { min: 0, max: 20 }),
    contextDepth: asPositiveInteger(config.contextDepth, DEFAULTS.contextDepth, { min: 0, max: 5 }),
    contextRelated: asPositiveInteger(config.contextRelated, DEFAULTS.contextRelated, { min: 1, max: 50 }),
    briefingLanguage: asString(config.briefingLanguage, DEFAULTS.briefingLanguage) === 'en' ? 'en' : 'zh',
    briefingMaxChars: asPositiveInteger(config.briefingMaxChars, DEFAULTS.briefingMaxChars, {
      min: 500,
      max: 50000,
    }),
    checkpointOnTurnEnd: asBoolean(config.checkpointOnTurnEnd, DEFAULTS.checkpointOnTurnEnd),
    checkpointOnCompaction: asBoolean(config.checkpointOnCompaction, DEFAULTS.checkpointOnCompaction),
    // `true`/`false` are explicit; `'auto'` means "journal once a sidecar model is recorded".
    archiveEnabled: resolveArchiveToggle(config.archiveEnabled),
    archiveMaxTokens: asPositiveInteger(config.archiveMaxTokens, DEFAULTS.archiveMaxTokens, {
      min: 500,
      max: 200000,
    }),
    archiveIdleMs: asPositiveInteger(config.archiveIdleMs, DEFAULTS.archiveIdleMs, {
      min: 1000,
      max: 3600000,
    }),
    archiveMaxTurns: asPositiveInteger(config.archiveMaxTurns, DEFAULTS.archiveMaxTurns, {
      min: 1,
      max: 100,
    }),
    archiveTimeoutMs: asPositiveInteger(config.archiveTimeoutMs, DEFAULTS.archiveTimeoutMs, {
      min: 5000,
      max: 900000,
    }),
    captureOnRemember: asBoolean(config.captureOnRemember, DEFAULTS.captureOnRemember),
    checkpointDir: safeDirectory(config.checkpointDir, DEFAULTS.checkpointDir),
    captureDir: safeDirectory(config.captureDir, DEFAULTS.captureDir),
    maxMessageChars: asPositiveInteger(config.maxMessageChars, DEFAULTS.maxMessageChars, {
      min: 200,
      max: 100000,
    }),
    maxTranscriptChars: asPositiveInteger(config.maxTranscriptChars, DEFAULTS.maxTranscriptChars, {
      min: 500,
      max: 200000,
    }),
    maxCaptureChars: asPositiveInteger(config.maxCaptureChars, DEFAULTS.maxCaptureChars, {
      min: 200,
      max: 200000,
    }),
    reindexOnStart: asBoolean(config.reindexOnStart, DEFAULTS.reindexOnStart),
    recallTimeoutMs: asPositiveInteger(config.recallTimeoutMs, DEFAULTS.recallTimeoutMs, {
      min: 1000,
      max: 120000,
    }),
    writeTimeoutMs: asPositiveInteger(config.writeTimeoutMs, DEFAULTS.writeTimeoutMs, {
      min: 1000,
      max: 120000,
    }),
    commandTimeoutMs: asPositiveInteger(config.commandTimeoutMs, DEFAULTS.commandTimeoutMs, {
      min: 1000,
      max: 120000,
    }),
    reindexTimeoutMs: asPositiveInteger(config.reindexTimeoutMs, DEFAULTS.reindexTimeoutMs, {
      min: 1000,
      max: 600000,
    }),
  }
}
