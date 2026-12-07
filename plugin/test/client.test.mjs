import assert from 'node:assert/strict'
import test from 'node:test'

test('the browser bundle registers the Settings page and nav icon', async () => {
  let loaded
  const previousWindow = globalThis.window
  globalThis.window = {
    __ModuleLoader__: {
      load(spec) {
        loaded = spec
      },
    },
  }
  try {
    await import('../client.js')
  } finally {
    if (previousWindow === undefined) delete globalThis.window
    else globalThis.window = previousWindow
  }

  assert.ok(loaded, 'client.js must call window.__ModuleLoader__.load')
  assert.equal(loaded.id, 'dsh-memory-local')

  const registrations = []
  const fakeSlots = {
    inject(name, install) {
      install()
    },
    register(options, component) {
      registrations.push({ options, component })
      return () => {}
    },
  }
  const fakeInner = {
    remote: { memoryLocalSettings: {} },
    slots: fakeSlots,
    locale: {
      bind: () => key => key,
      register: () => () => {},
      getSnapshot: () => ({ active: 'zh' }),
    },
    effect: () => () => {},
    on: () => () => {},
  }
  const ctx = {
    locale: fakeInner.locale,
    slots: fakeSlots,
    effect: () => () => {},
    on: () => () => {},
    plugin(factory) {
      void factory({ remote: { $mount: async () => () => {} } })
      return { dispose: async () => {} }
    },
    inject(_services, factory) {
      factory(fakeInner)
      return { dispose: async () => {} }
    },
  }

  const React = {
    createElement: (type, props, ...children) => ({ type, props, children }),
    useState: initial => [typeof initial === 'function' ? initial() : initial, () => {}],
    useEffect: () => {},
    useMemo: fn => fn(),
    useRef: value => ({ current: value }),
    useCallback: fn => fn,
    Fragment: Symbol('Fragment'),
  }

  const mod = loaded.factory(name => {
    assert.equal(name, 'react')
    return React
  })
  assert.ok(Array.isArray(mod.inject) && mod.inject.includes('remote'))
  mod.apply(ctx)

  const section = registrations.find(entry => entry.options.name === 'settings.section')
  const icon = registrations.find(entry => entry.options.name === 'settings.section.icon')
  assert.ok(section, 'settings.section must be registered')
  assert.equal(section.options.id, 'memory-local')
  assert.equal(section.options.order, 25)
  assert.equal(typeof section.options.label, 'function')
  assert.ok(icon, 'settings.section.icon must be registered')
  assert.equal(icon.options.id, 'memory-local')

  const api = {
    overview: async () => ({ ok: true, value: {} }),
    listMemories: async () => ({ ok: true, value: { items: [], total: 0 } }),
    graph: async () => ({ ok: true, value: { nodes: [], edges: [], total: 0 } }),
  }
  const tree = section.component({ api, t: key => key })
  assert.ok(tree, 'the settings page must render an initial tree')
})
