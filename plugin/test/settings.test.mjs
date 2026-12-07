/**
 * The model catalog the sidecar-model selector is built from.
 *
 * This shape decides what the settings page can offer, so it is tested without the Typert
 * protocol: a fake `llm` service is enough to pin the failure isolation down.
 */

import assert from 'node:assert/strict'
import test from 'node:test'

import { collectArchiveCatalog } from '../settings-service.mjs'

import { describeArchiveSelection, normalizeArchiveSelection } from '../settings-service.mjs'

test('a catalogue choice needs only a provider and model', () => {
  assert.deepEqual(normalizeArchiveSelection({ provider: 'deepseek', model: 'v4' }), {
    cleared: false,
    record: { provider: 'deepseek', model: 'v4', custom: false },
  })
})

test('a custom endpoint carries its base URL, with trailing slashes trimmed', () => {
  const normalized = normalizeArchiveSelection({
    provider: '',
    model: 'local-7b',
    custom: true,
    baseUrl: 'http://127.0.0.1:11434/v1/',
  })

  assert.equal(normalized.cleared, false)
  assert.equal(normalized.record.base_url, 'http://127.0.0.1:11434/v1')
  assert.equal(normalized.record.custom, true)
})

test('a model with neither a provider nor a base URL is refused', () => {
  assert.throws(
    () => normalizeArchiveSelection({ provider: '', model: 'local-7b' }),
    /provider id or a base URL/,
  )
})

test('a base URL that is not http is refused', () => {
  assert.throws(
    () => normalizeArchiveSelection({ model: 'x', baseUrl: 'file:///etc/passwd' }),
    /http/,
  )
})

test('empty names mean the choice is cleared', () => {
  assert.deepEqual(normalizeArchiveSelection({ provider: '', model: '' }), {
    cleared: true,
    record: null,
  })
})

test('the page payload never carries the key itself', () => {
  const described = describeArchiveSelection({
    provider: 'custom',
    model: 'local-7b',
    base_url: 'http://127.0.0.1:11434/v1',
    api_key: 'sk-super-secret-1234',
  })

  assert.equal(described.has_api_key, true)
  assert.equal(described.api_key_hint, '1234')
  assert.equal(JSON.stringify(described).includes('sk-super-secret'), false)
})

test('a composition without an llm service reports no catalog instead of failing', async () => {
  assert.deepEqual(await collectArchiveCatalog(undefined), {
    available: false,
    options: [],
    errors: [],
  })
})

test('the catalog flattens every provider the llm service registered', async () => {
  const llm = {
    listProviders: () => [
      { id: 'deepseek', name: 'DeepSeek' },
      { id: 'pi-ai', name: 'Pi' },
    ],
    async listModels(provider) {
      if (provider === 'deepseek') {
        return [{ provider, id: 'deepseek-v4-flash', name: 'V4 Flash', description: 'fast' }]
      }
      return [{ provider, id: 'pi-small', name: 'Pi Small' }]
    },
  }

  const catalog = await collectArchiveCatalog(llm)

  assert.equal(catalog.available, true)
  assert.deepEqual(catalog.errors, [])
  assert.deepEqual(catalog.options.map(option => `${option.provider}/${option.model}`), [
    'deepseek/deepseek-v4-flash',
    'pi-ai/pi-small',
  ])
  assert.equal(catalog.options[0].provider_name, 'DeepSeek')
  assert.equal(catalog.options[0].description, 'fast')
})

test('one unconfigured provider does not blank the rest of the catalog', async () => {
  const llm = {
    listProviders: () => [
      { id: 'dormant', name: 'Dormant' },
      { id: 'deepseek', name: 'DeepSeek' },
    ],
    async listModels(provider) {
      if (provider === 'dormant') throw new Error('MISSING_CREDENTIAL')
      return [{ provider, id: 'deepseek-v4-flash', name: 'V4 Flash' }]
    },
  }

  const catalog = await collectArchiveCatalog(llm)

  assert.equal(catalog.available, true)
  assert.deepEqual(catalog.options.map(option => option.model), ['deepseek-v4-flash'])
  assert.equal(catalog.errors.length, 1)
  assert.equal(catalog.errors[0].provider, 'dormant')
  assert.match(catalog.errors[0].message, /MISSING_CREDENTIAL/)
})

test('a provider directory that throws is reported, not thrown', async () => {
  const llm = {
    listProviders() {
      throw new Error('llm not ready')
    },
    async listModels() {
      return []
    },
  }

  const catalog = await collectArchiveCatalog(llm)

  assert.equal(catalog.available, true)
  assert.deepEqual(catalog.options, [])
  assert.equal(catalog.errors.length, 1)
  assert.match(catalog.errors[0].message, /llm not ready/)
})
