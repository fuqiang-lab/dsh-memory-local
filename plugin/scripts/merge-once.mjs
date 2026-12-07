#!/usr/bin/env node
/**
 * Run one archive merge by hand, outside DSH.
 *
 * This exists to answer one question before any timer is wired: is the output worth keeping?
 * It reads the sidecar-model choice from the vault's `.memory/plugin.json`, merges one session
 * of one project, and prints the JSON the bridge returned.
 *
 *   node plugin/scripts/merge-once.mjs --project <dir> --session <id> [--day yyyy-mm-dd]
 *        [--vault <dir>] [--language zh|en] [--dry-run]
 *        [--base-url <url>] [--api-key-env <NAME> | --api-key <value>]
 *
 * `--dry-run` builds the prompt and prints it without calling the model or writing anything.
 *
 * This process has no DSH `llm` service, so a model chosen by *provider id* cannot be called
 * here. `--base-url` plus `--api-key-env` fills that in: it points the same prompt at the
 * provider's OpenAI-compatible endpoint directly, using the credential the profile already
 * names in `apiKeyEnv`.
 */

import os from 'node:os'
import path from 'node:path'
import process from 'node:process'

import { MemoryClient } from '../client.mjs'
import { resolveConfig } from '../config.mjs'
import { buildMergePrompt, runArchiveMerge } from '../merge.mjs'

/**
 * Apply route overrides on top of the stored record.
 *
 * The stored record is what the settings page wrote; the flags exist because this process is
 * not DSH: a provider route can only be called by the composition that owns the adapter.
 */
function withOverrides(record, options) {
  const selection = { ...record }
  if (options['base-url']) selection.base_url = String(options['base-url'])
  if (options['api-key-env']) selection.api_key = `$${options['api-key-env']}`
  if (options['api-key']) selection.api_key = String(options['api-key'])
  return selection
}

function parseArgs(argv) {
  const options = {}
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index]
    if (!token.startsWith('--')) continue
    const name = token.slice(2)
    if (name === 'dry-run') {
      options.dryRun = true
      continue
    }
    const value = argv[index + 1]
    if (value === undefined || value.startsWith('--')) {
      throw new Error(`${name} needs a value`)
    }
    options[name] = value
    index += 1
  }
  return options
}

async function main() {
  const options = parseArgs(process.argv.slice(2))
  if (!options.project || !options.session) {
    console.error('usage: merge-once.mjs --project <dir> --session <id> [--day yyyy-mm-dd]')
    process.exitCode = 2
    return
  }
  const project = path.resolve(options.project)
  // `--vault` names the vault itself; without it, fall back to the same default the plugin uses.
  const vaultDir = options.vault
    ? path.resolve(options.vault)
    : path.join(process.env.DSH_HOME ?? path.join(os.homedir(), '.dsh'), 'memory-vault')
  const client = new MemoryClient(resolveConfig({ vaultDir, reindexOnStart: false }), console)

  const settings = await client.run('settings-read', {})
  const record = settings?.settings?.archive_model
  if (!record) {
    console.error('no sidecar model recorded in .memory/plugin.json; pick one in the settings page')
    process.exitCode = 1
    return
  }

  const selection = withOverrides(record, options)
  if (!options.dryRun && !selection.base_url) {
    console.error(
      'note: this shell has no DSH llm service, so a provider route cannot be called here.\n'
      + '      pass --base-url <url> --api-key-env <VAR> to call the same model endpoint directly.',
    )
  }

  if (options.dryRun) {
    const context = await client.archiveContext({ project, sessionId: options.session, day: options.day })
    const prompt = buildMergePrompt({
      day: context.day,
      segment: context.segment,
      pending: context.pending,
      projectBody: context.project_body,
      projectDue: context.project_due,
      language: options.language ?? 'zh',
    })
    console.log(prompt.system)
    console.log('\n--- user ---\n')
    console.log(prompt.user)
    return
  }

  const result = await runArchiveMerge({
    client,
    project,
    sessionId: options.session,
    day: options.day,
    selection,
    language: options.language ?? 'zh',
  })
  console.log(JSON.stringify(result, null, 2))
}

main().catch(error => {
  console.error(error instanceof Error ? error.message : String(error))
  process.exitCode = 1
})
