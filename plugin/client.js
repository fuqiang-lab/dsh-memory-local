/**
 * dsh-memory-local — browser half.
 *
 * Registers a Settings page under `settings.section` and a compact nav glyph.
 * All vault work is delegated to the Host `memoryLocalSettings` Remote service;
 * this module owns presentation, local drafts, and the graph layout only.
 */

window.__ModuleLoader__.load({
  id: 'dsh-memory-local',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const { useCallback, useEffect, useMemo, useRef, useState } = React

    const NS = 'memoryLocal'
    const SERVICE = 'memoryLocalSettings'

    const zh = {
      nav: '记忆',
      title: '本地记忆',
      intro: '管理本地 Markdown 记忆库、记忆图谱、用户画像与注入系统提示词的自定义指令。',
      tabMemories: '记忆',
      tabGraph: '图谱',
      tabProfile: '用户画像',
      tabInstructions: '自定义指令',
      vault: '记忆库',
      notes: '笔记',
      observations: '观察',
      relations: '关系',
      unresolved: '未解析链接',
      loading: '加载中…',
      refresh: '刷新',
      indexRefresh: '刷新索引',
      indexRefreshed: '索引已刷新。',
      search: '搜索',
      searchPlaceholder: '按标题、路径或正文筛选记忆…',
      newMemory: '新建记忆',
      emptyMemories: '没有找到记忆。',
      path: '路径',
      pathPlaceholder: 'notes/example.md',
      body: '正文',
      save: '保存',
      saving: '保存中…',
      saved: '已保存。',
      delete: '删除',
      confirmDelete: '确认删除',
      cancel: '取消',
      close: '关闭',
      selectMemory: '选择一条记忆',
      selectMemoryHint: '从左侧选择，或新建一条记忆。',
      noteType: '类型',
      updated: '更新于',
      checksum: '校验和',
      observationsCount: '结构化观察',
      relationsCount: '关系',
      graphTitle: '记忆图谱',
      graphHint: '节点是笔记，连线是显式关系。点击节点查看详情；刷新会先重索引再重绘。',
      graphEmpty: '记忆库里还没有可以绘制的笔记。',
      graphRefresh: '刷新图谱',
      graphRefreshed: '图谱已刷新。',
      graphTruncated: '节点过多，图谱只显示最近更新的部分。',
      graphNodes: '节点',
      graphEdges: '连线',
      editThisMemory: '编辑此记忆',
      profileTitle: '用户画像',
      profileHint: '保存在 vault 根目录的 user.md。Agent 需要了解你时会读取这个文件；也可以手动编辑。',
      profileSaved: '用户画像已保存。',
      instructionsTitle: '自定义指令',
      instructionsHint: '这段文字会作为系统提示词的一节注入每一次模型请求，适用于所有会话。只写你希望 Agent 始终遵守的规则、动作或约束。',
      instructionsLength: '字符',
      reload: '重新加载',
      reloaded: '已重新加载。',
      instructionsSaved: '自定义指令已保存，并已注入系统提示词。',
      error: '操作失败',
      pathRequired: '请填写记忆路径。',
      protectedFile: 'user.md 与 instructions.md 由各自的标签页管理。',
      characters: '字符',
      profileExists: '已存在',
      profileMissing: '尚未创建',
      noSelection: '未选择记忆',
      created: '已创建。',
      edited: '已更新。',
      deleted: '已删除。',
      graphLoadFailed: '图谱加载失败。',
    }

    const en = {
      nav: 'Memory',
      title: 'Local memory',
      intro: 'Manage the local Markdown vault, memory graph, user profile, and custom instructions injected into the system prompt.',
      tabMemories: 'Memories',
      tabGraph: 'Graph',
      tabProfile: 'Profile',
      tabInstructions: 'Instructions',
      vault: 'Vault',
      notes: 'notes',
      observations: 'observations',
      relations: 'relations',
      unresolved: 'unresolved links',
      loading: 'Loading…',
      refresh: 'Refresh',
      indexRefresh: 'Refresh index',
      indexRefreshed: 'Index refreshed.',
      search: 'Search',
      searchPlaceholder: 'Filter memories by title, path, or body…',
      newMemory: 'New memory',
      emptyMemories: 'No memories found.',
      path: 'Path',
      pathPlaceholder: 'notes/example.md',
      body: 'Body',
      save: 'Save',
      saving: 'Saving…',
      saved: 'Saved.',
      delete: 'Delete',
      confirmDelete: 'Confirm delete',
      cancel: 'Cancel',
      close: 'Close',
      selectMemory: 'Select a memory',
      selectMemoryHint: 'Choose a memory on the left, or create one.',
      noteType: 'Type',
      updated: 'Updated',
      checksum: 'Checksum',
      observationsCount: 'Observations',
      relationsCount: 'Relations',
      graphTitle: 'Memory graph',
      graphHint: 'Nodes are notes and lines are explicit relations. Click a node for details; refresh reindexes before redrawing.',
      graphEmpty: 'There are no notes to draw yet.',
      graphRefresh: 'Refresh graph',
      graphRefreshed: 'Graph refreshed.',
      graphTruncated: 'Too many nodes; the graph shows the most recently updated subset.',
      graphNodes: 'Nodes',
      graphEdges: 'Edges',
      editThisMemory: 'Edit this memory',
      profileTitle: 'User profile',
      profileHint: 'Stored as user.md at the vault root. The agent reads it when it needs to understand you; you can also edit it manually.',
      profileSaved: 'User profile saved.',
      instructionsTitle: 'Custom instructions',
      instructionsHint: 'This text is injected as one system-prompt section into every model request, across all sessions. Put only rules, actions, or constraints the agent must always follow.',
      instructionsLength: 'characters',
      reload: 'Reload',
      reloaded: 'Reloaded.',
      instructionsSaved: 'Instructions saved and injected into the system prompt.',
      error: 'Operation failed',
      pathRequired: 'Enter a memory path.',
      protectedFile: 'user.md and instructions.md are managed by their own tabs.',
      characters: 'characters',
      profileExists: 'Present',
      profileMissing: 'Not created yet',
      noSelection: 'No memory selected',
      created: 'Created.',
      edited: 'Updated.',
      deleted: 'Deleted.',
      graphLoadFailed: 'Graph failed to load.',
    }

    const CSS = `
      .dml-page { display:flex; flex-direction:column; gap:14px; max-width:880px; color:var(--dsw-alias-label-primary); }
      .dml-head { display:flex; flex-direction:column; gap:4px; }
      .dml-head h2 { margin:0; font-size:18px; font-weight:600; }
      .dml-head h3 { margin:0; font-size:15px; line-height:22px; font-weight:600; }
      .dml-intro { margin:0; font-size:13px; line-height:20px; color:var(--dsw-alias-label-secondary); }
      .dml-meta { font-size:12px; line-height:18px; color:var(--dsw-alias-label-secondary); overflow-wrap:anywhere; }
      .dml-tabs { display:flex; align-items:flex-end; gap:22px; border-bottom:0.5px solid var(--dsw-alias-border-l2); }
      .dml-tab { position:relative; border:0; padding:7px 1px 9px; background:transparent; color:var(--dsw-alias-label-secondary); font:inherit; font-size:13px; line-height:20px; cursor:pointer; }
      .dml-tab[data-active="true"] { color:var(--dsw-alias-label-primary); }
      .dml-tab[data-active="true"]::after { position:absolute; right:0; bottom:-1px; left:0; height:2px; border-radius:2px 2px 0 0; background:var(--dsw-alias-label-primary); content:""; }
      .dml-tab:focus-visible { outline:var(--dsw-focus-ring-width, 2px) solid var(--dsw-focus-ring-color, var(--dsw-alias-brand-primary)); outline-offset:2px; border-radius:2px; }
      .dml-toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
      .dml-toolbar input[type="search"], .dml-input, .dml-pathinput { min-width:180px; flex:1 1 220px; border:0.5px solid var(--dsw-alias-border-l2); border-radius:6px; padding:6px 9px; background:var(--dsw-alias-bg-base); color:var(--dsw-alias-label-primary); font:inherit; font-size:13px; }
      .dml-btn { border:0.5px solid var(--dsw-alias-border-l2); border-radius:6px; padding:6px 11px; background:var(--dsw-alias-bg-layer-2); color:var(--dsw-alias-label-primary); font:inherit; font-size:13px; line-height:18px; cursor:pointer; }
      .dml-btn:hover { background:var(--dsw-alias-bg-layer-1); }
      .dml-btn:disabled { opacity:.55; cursor:default; }
      .dml-btn[data-primary="true"] { background:var(--dsw-alias-brand-primary); border-color:transparent; color:#fff; }
      .dml-btn[data-danger="true"] { color:var(--dsw-alias-state-error-primary); border-color:var(--dsw-alias-state-error-primary); }
      .dml-btn:focus-visible, .dml-input:focus-visible, .dml-pathinput:focus-visible, .dml-textarea:focus-visible { outline:var(--dsw-focus-ring-width, 2px) solid var(--dsw-focus-ring-color, var(--dsw-alias-brand-primary)); outline-offset:2px; }
      .dml-list { border:0.5px solid var(--dsw-alias-border-l2); border-radius:8px; background:var(--dsw-alias-bg-layer-1); overflow:auto; max-height:540px; }
      .dml-item { display:flex; flex-direction:column; gap:2px; width:100%; text-align:left; border:0; border-bottom:0.5px solid var(--dsw-alias-border-l1); padding:9px 11px; background:transparent; color:var(--dsw-alias-label-primary); font:inherit; cursor:pointer; }
      .dml-item:last-child { border-bottom:0; }
      .dml-item[data-active="true"] { background:var(--dsw-alias-bg-layer-2); }
      .dml-item-title { font-size:13px; font-weight:600; line-height:18px; }
      .dml-item-meta { font-size:11px; line-height:16px; color:var(--dsw-alias-label-secondary); }
      .dml-item-path { font-size:11px; line-height:16px; color:var(--dsw-alias-label-secondary); overflow-wrap:anywhere; }
      .dml-panel { display:flex; flex-direction:column; gap:10px; border:0.5px solid var(--dsw-alias-border-l2); border-radius:8px; background:var(--dsw-alias-bg-layer-1); padding:13px; min-width:0; }
      .dml-actions { display:flex; gap:8px; flex-wrap:wrap; }
      .dml-textarea { width:100%; box-sizing:border-box; min-height:280px; resize:vertical; border:0.5px solid var(--dsw-alias-border-l2); border-radius:6px; padding:9px; background:var(--dsw-alias-bg-base); color:var(--dsw-alias-label-primary); font:12px/1.55 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
      .dml-panel .dml-textarea { min-height:300px; }
      .dml-dialog { width:min(720px, calc(100vw - 48px)); max-height:min(82vh, 760px); padding:0; border:0.5px solid var(--dsw-alias-border-l2); border-radius:12px; background:var(--dsw-alias-bg-layer-2); color:var(--dsw-alias-label-primary); font:inherit; box-shadow:var(--dsw-elevation-prominent, 0 12px 40px rgba(0,0,0,.28)); overflow:hidden; }
      .dml-dialog::backdrop { background:var(--dsw-alias-bg-mask-1, rgba(0,0,0,.36)); }
      .dml-dialog-inner { display:flex; flex-direction:column; gap:12px; padding:16px; max-height:min(82vh, 760px); overflow:auto; box-sizing:border-box; }
      .dml-dialog-head { display:flex; justify-content:space-between; gap:12px; align-items:flex-start; }
      .dml-dialog-title { margin:0; font-size:16px; line-height:24px; font-weight:600; overflow-wrap:anywhere; }
      .dml-iconbtn { flex:none; width:28px; height:28px; border:0; border-radius:6px; background:transparent; color:var(--dsw-alias-label-secondary); font:20px/1 system-ui, sans-serif; cursor:pointer; }
      .dml-iconbtn:hover { background:var(--dsw-alias-bg-layer-1); color:var(--dsw-alias-label-primary); }
      .dml-dialog .dml-textarea { min-height:320px; }
      .dml-hint { margin:0; font-size:12px; line-height:18px; color:var(--dsw-alias-label-secondary); }
      .dml-alert { border:0.5px solid var(--dsw-alias-state-error-primary); border-radius:6px; padding:8px 10px; color:var(--dsw-alias-state-error-primary); font-size:12px; line-height:18px; background:var(--dsw-alias-bg-layer-1); }
      .dml-notice { border:0.5px solid var(--dsw-alias-state-success-primary); border-radius:6px; padding:8px 10px; color:var(--dsw-alias-state-success-primary); font-size:12px; line-height:18px; background:var(--dsw-alias-bg-layer-1); }
      .dml-empty { padding:24px 12px; text-align:center; font-size:13px; color:var(--dsw-alias-label-secondary); }
      .dml-graphwrap { border:0.5px solid var(--dsw-alias-border-l2); border-radius:8px; background:var(--dsw-alias-bg-layer-1); padding:6px; overflow:auto; }
      .dml-graph { display:block; width:100%; height:auto; min-width:520px; }
      .dml-legend { display:flex; flex-wrap:wrap; gap:12px; font-size:12px; color:var(--dsw-alias-label-secondary); align-items:center; }
      .dml-dot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:5px; vertical-align:middle; }
      .dml-detail { display:flex; flex-direction:column; gap:6px; border:0.5px solid var(--dsw-alias-border-l2); border-radius:8px; padding:11px; background:var(--dsw-alias-bg-layer-1); }
      .dml-detail strong { font-size:13px; }
      .dml-row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
      .dml-sep { color:var(--dsw-alias-label-secondary); }
      @media (max-width:720px) { .dml-list { max-height:260px; } }
    `

    function jsonCodec() {
      return {
        mode: 'strict',
        typeSymbol: 'json',
        create: () => ({ parse: value => value }),
        decode: value => value,
      }
    }

    function descriptor(method, parameters) {
      return {
        id: `${SERVICE}/${method}`,
        service: SERVICE,
        namespace: SERVICE,
        method,
        invocation: { kind: 'direct' },
        parameters: parameters.map(name => ({
          name,
          wire: name,
          source: 'json',
          codec: jsonCodec(),
        })),
        result: jsonCodec(),
        description: method,
      }
    }

    const CONTRIBUTION = {
      package: 'dsh-memory-local',
      descriptors: [
        descriptor('overview', []),
        descriptor('listMemories', ['query', 'limit', 'offset']),
        descriptor('readMemory', ['identifier']),
        descriptor('saveMemory', ['identifier', 'content', 'expectedChecksum']),
        descriptor('deleteMemory', ['identifier']),
        descriptor('graph', ['limit']),
        descriptor('profile', []),
        descriptor('saveProfile', ['content', 'expectedChecksum']),
        descriptor('instructions', []),
        descriptor('saveInstructions', ['content', 'expectedChecksum']),
        descriptor('refresh', ['limit']),
        descriptor('reload', []),
      ],
    }

    async function callRemote(api, method, ...args) {
      const result = await api[method](...args)
      if (!result || result.ok !== true) {
        const error = result && result.error
        throw new Error((error && (error.message || error.code)) || `${method} failed`)
      }
      return result.value
    }

    function whenLabel(value) {
      if (!value) return ''
      const date = new Date(value)
      if (Number.isNaN(date.getTime())) return String(value)
      return date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
    }

    function truncate(value, limit) {
      const text = String(value ?? '')
      return text.length <= limit ? text : `${text.slice(0, Math.max(0, limit - 1))}…`
    }

    function nodeColor(type) {
      switch (type) {
        case 'task':
        case 'plan': return 'var(--dsw-alias-brand-primary)'
        case 'decision': return 'var(--dsw-alias-state-success-primary)'
        case 'capture': return 'var(--dsw-alias-state-warn-primary)'
        case 'session': return 'var(--dsw-alias-state-idle-primary)'
        default: return 'var(--dsw-alias-label-secondary)'
      }
    }

    function layoutGraph(nodes) {
      const width = 820
      const height = 520
      const groups = new Map()
      for (const node of nodes) {
        const type = node.note_type || 'note'
        if (!groups.has(type)) groups.set(type, [])
        groups.get(type).push(node)
      }
      const order = ['task', 'plan', 'decision', 'capture', 'session', 'note', 'profile', 'instructions']
      const types = [...groups.keys()].sort((a, b) => {
        const left = order.indexOf(a)
        const right = order.indexOf(b)
        return (left < 0 ? 99 : left) - (right < 0 ? 99 : right) || a.localeCompare(b)
      })
      const positions = new Map()
      types.forEach((type, groupIndex) => {
        const group = groups.get(type)
        const radius = Math.min(width, height) * (0.24 + (groupIndex % 4) * 0.075)
        const start = groupIndex * 0.7
        group.forEach((node, index) => {
          const angle = start + (Math.PI * 2 * index) / Math.max(1, group.length)
          positions.set(node.id, {
            x: width / 2 + Math.cos(angle) * radius,
            y: height / 2 + Math.sin(angle) * radius,
          })
        })
      })
      return { width, height, positions, types }
    }

    function MemoryNavIcon({ size = 16 }) {
      return h('svg', {
        width: size,
        height: size,
        viewBox: '0 0 16 16',
        fill: 'none',
        'aria-hidden': true,
      },
        h('path', { d: 'M3.5 2.5h6l3 3v8h-9z', stroke: 'currentColor', strokeWidth: 1.2, strokeLinejoin: 'round' }),
        h('path', { d: 'M9.5 2.5v3h3', stroke: 'currentColor', strokeWidth: 1.2, strokeLinejoin: 'round' }),
        h('path', { d: 'M5.5 8.5h5M5.5 10.7h3', stroke: 'currentColor', strokeWidth: 1.1, strokeLinecap: 'round' }),
      )
    }

    function MemoryDialog({ labelId, onDismiss, children }) {
      const ref = useRef(null)
      useEffect(() => {
        const dialog = ref.current
        if (!dialog || dialog.open) return
        try {
          dialog.showModal()
        } catch {
          // A detached or already-owned dialog falls back to its closed state.
        }
      }, [])
      return h('dialog', {
        ref,
        className: 'dml-dialog',
        'aria-labelledby': labelId,
        onClose: onDismiss,
        onCancel: event => {
          event.preventDefault()
          onDismiss()
        },
        onKeyDown: event => {
          if (event.key === 'Escape') event.stopPropagation()
        },
        onClick: event => {
          if (event.target === event.currentTarget) onDismiss()
        },
      }, children)
    }

    function MemorySettingsPage(props) {
      const { api, t } = props
      const [tab, setTab] = useState('memories')
      const [busy, setBusy] = useState(false)
      const [error, setError] = useState('')
      const [notice, setNotice] = useState('')
      const [overview, setOverview] = useState(null)
      const [memories, setMemories] = useState([])
      const [total, setTotal] = useState(0)
      const [query, setQuery] = useState('')
      const [selected, setSelected] = useState(null)
      const [draft, setDraft] = useState(null)
      const [dialogOpen, setDialogOpen] = useState(false)
      const [confirmDelete, setConfirmDelete] = useState(false)
      const [graph, setGraph] = useState(null)
      const [graphSelected, setGraphSelected] = useState(null)
      const [profile, setProfile] = useState({ content: '', checksum: null, exists: false })
      const [profileLoaded, setProfileLoaded] = useState(false)
      const [instructions, setInstructions] = useState({ content: '', checksum: null, exists: false })
      const [instructionsLoaded, setInstructionsLoaded] = useState(false)
      const listToken = useRef(0)

      const perform = useCallback(async (operation, success) => {
        setBusy(true)
        setError('')
        setNotice('')
        try {
          const value = await operation()
          if (success) setNotice(success)
          return value
        } catch (failure) {
          setError(failure instanceof Error ? failure.message : String(failure))
          return undefined
        } finally {
          setBusy(false)
        }
      }, [])

      const loadOverview = useCallback(async () => {
        try {
          const value = await callRemote(api, 'overview')
          setOverview(value)
        } catch (failure) {
          setError(failure instanceof Error ? failure.message : String(failure))
        }
      }, [api])

      const loadList = useCallback(async (text) => {
        const token = ++listToken.current
        setBusy(true)
        setError('')
        try {
          const value = await callRemote(api, 'listMemories', text, 80, 0)
          if (token !== listToken.current) return
          setMemories(Array.isArray(value.items) ? value.items : [])
          setTotal(Number(value.total) || 0)
        } catch (failure) {
          if (token === listToken.current) setError(failure instanceof Error ? failure.message : String(failure))
        } finally {
          if (token === listToken.current) setBusy(false)
        }
      }, [api])

      const openMemory = useCallback(async (item) => {
        setConfirmDelete(false)
        const value = await perform(() => callRemote(api, 'readMemory', item.file_path))
        if (!value) return
        setSelected(value)
        setDraft({
          identifier: value.file_path,
          content: value.body || '',
          checksum: value.checksum || null,
          mode: 'edit',
        })
        setDialogOpen(true)
      }, [api, perform])

      const closeDialog = useCallback(() => {
        setDialogOpen(false)
        setDraft(null)
        setSelected(null)
        setConfirmDelete(false)
      }, [])

      const startNewMemory = useCallback(() => {
        setSelected(null)
        setConfirmDelete(false)
        setError('')
        setNotice('')
        setDraft({ identifier: 'notes/', content: '# ', checksum: null, mode: 'create' })
        setDialogOpen(true)
      }, [])

      const saveDraft = useCallback(async () => {
        if (!draft) return
        const identifier = draft.identifier.trim()
        if (!identifier) {
          setError(t('pathRequired'))
          return
        }
        const result = await perform(
          () => callRemote(api, 'saveMemory', identifier, draft.content, draft.checksum),
          draft.mode === 'create' ? t('created') : t('edited'),
        )
        if (!result) return
        await loadList(query)
        await loadOverview()
        closeDialog()
      }, [api, closeDialog, draft, loadList, loadOverview, perform, query, t])

      const deleteDraft = useCallback(async () => {
        if (!draft || draft.mode === 'create') return
        if (!confirmDelete) {
          setConfirmDelete(true)
          return
        }
        const result = await perform(() => callRemote(api, 'deleteMemory', draft.identifier), t('deleted'))
        if (result === undefined) return
        closeDialog()
        await loadList(query)
        await loadOverview()
      }, [api, closeDialog, confirmDelete, draft, loadList, loadOverview, perform, query, t])

      const refreshIndex = useCallback(async () => {
        const value = await perform(() => callRemote(api, 'refresh', 180), t('indexRefreshed'))
        if (!value) return
        if (value.overview) setOverview(value.overview)
        await loadList(query)
      }, [api, loadList, perform, query, t])

      const loadGraph = useCallback(async () => {
        const value = await perform(() => callRemote(api, 'graph', 180))
        if (value) setGraph(value)
      }, [api, perform])

      const refreshGraph = useCallback(async () => {
        const value = await perform(() => callRemote(api, 'refresh', 180), t('graphRefreshed'))
        if (!value) return
        if (value.graph) setGraph(value.graph)
        if (value.overview) setOverview(value.overview)
      }, [api, perform, t])

      const loadProfile = useCallback(async () => {
        const value = await perform(() => callRemote(api, 'profile'))
        if (!value) return
        setProfile({ content: value.content || '', checksum: value.checksum || null, exists: value.exists === true })
        setProfileLoaded(true)
      }, [api, perform])

      const saveProfile = useCallback(async () => {
        const result = await perform(
          () => callRemote(api, 'saveProfile', profile.content, profile.checksum),
          t('profileSaved'),
        )
        if (!result) return
        setProfile(previous => ({ ...previous, checksum: result.checksum || null, exists: true }))
        await loadOverview()
      }, [api, loadOverview, perform, profile, t])

      const loadInstructions = useCallback(async () => {
        const value = await perform(() => callRemote(api, 'instructions'))
        if (!value) return
        setInstructions({ content: value.content || '', checksum: value.checksum || null, exists: value.exists === true })
        setInstructionsLoaded(true)
      }, [api, perform])

      const saveInstructions = useCallback(async () => {
        const result = await perform(
          () => callRemote(api, 'saveInstructions', instructions.content, instructions.checksum),
          t('instructionsSaved'),
        )
        if (!result) return
        setInstructions(previous => ({ ...previous, checksum: result.checksum || null, exists: true }))
        await loadOverview()
      }, [api, loadOverview, instructions, perform, t])

      const reloadText = useCallback(async () => {
        const value = await perform(() => callRemote(api, 'reload'), t('reloaded'))
        if (!value) return
        if (value.profile) setProfile({ content: value.profile.content || '', checksum: value.profile.checksum || null, exists: value.profile.exists === true })
        if (value.instructions) setInstructions({ content: value.instructions.content || '', checksum: value.instructions.checksum || null, exists: value.instructions.exists === true })
        if (value.overview) setOverview(value.overview)
        setProfileLoaded(true)
        setInstructionsLoaded(true)
      }, [api, perform, t])

      useEffect(() => {
        void loadOverview()
        void loadList('')
      }, [loadOverview, loadList])

      useEffect(() => {
        if (tab === 'graph' && graph === null) void loadGraph()
        if (tab === 'profile' && !profileLoaded) void loadProfile()
        if (tab === 'instructions' && !instructionsLoaded) void loadInstructions()
      }, [graph, instructionsLoaded, loadGraph, loadInstructions, loadProfile, profileLoaded, tab])

      const layout = useMemo(() => layoutGraph(Array.isArray(graph?.nodes) ? graph.nodes : []), [graph])
      const degrees = useMemo(() => {
        const result = new Map()
        for (const edge of graph?.edges ?? []) {
          if (edge.from !== undefined) result.set(edge.from, (result.get(edge.from) ?? 0) + 1)
          if (edge.to !== null && edge.to !== undefined) result.set(edge.to, (result.get(edge.to) ?? 0) + 1)
        }
        return result
      }, [graph])

      const tabs = [
        ['memories', 'tabMemories'],
        ['graph', 'tabGraph'],
        ['profile', 'tabProfile'],
        ['instructions', 'tabInstructions'],
      ]

      const tabBar = h('div', { className: 'dml-tabs', role: 'tablist' }, tabs.map(([id, key]) =>
        h('button', {
          key: id,
          type: 'button',
          role: 'tab',
          className: 'dml-tab',
          'data-active': tab === id ? 'true' : undefined,
          'aria-selected': tab === id,
          onClick: () => setTab(id),
        }, t(key)),
      ))

      const memoryTab = h('div', { className: 'dml-page' },
        h('div', { className: 'dml-toolbar' },
          h('input', {
            type: 'search',
            className: 'dml-input',
            value: query,
            placeholder: t('searchPlaceholder'),
            'aria-label': t('searchPlaceholder'),
            onChange: event => setQuery(event.target.value),
            onKeyDown: event => { if (event.key === 'Enter') void loadList(query) },
          }),
          h('button', { type: 'button', className: 'dml-btn', disabled: busy, onClick: () => void loadList(query) }, t('search')),
          h('button', { type: 'button', className: 'dml-btn', disabled: busy, onClick: () => { setQuery(''); void loadList('') } }, t('refresh')),
          h('button', { type: 'button', className: 'dml-btn', disabled: busy, onClick: () => void refreshIndex() }, t('indexRefresh')),
          h('button', { type: 'button', className: 'dml-btn', disabled: busy, onClick: startNewMemory }, t('newMemory')),
        ),
        h('div', { className: 'dml-meta' }, `${t('notes')}: ${total}`),
        h('div', { className: 'dml-list', role: 'list' },
          memories.length === 0
            ? h('div', { className: 'dml-empty' }, t('emptyMemories'))
            : memories.map(item => h('button', {
                key: item.file_path,
                type: 'button',
                role: 'listitem',
                className: 'dml-item',
                'data-active': draft?.identifier === item.file_path ? 'true' : undefined,
                onClick: () => void openMemory(item),
              },
                h('span', { className: 'dml-item-title' }, item.title || item.file_path),
                h('span', { className: 'dml-item-meta' }, `${item.note_type || 'note'} · ${whenLabel(item.updated_at)}`),
                h('span', { className: 'dml-item-path' }, item.file_path),
              )),
        ),
      )

      const graphTab = h('div', { className: 'dml-page' },
        h('div', { className: 'dml-toolbar' },
          h('button', { type: 'button', className: 'dml-btn', disabled: busy, onClick: () => void refreshGraph() }, busy ? t('loading') : t('graphRefresh')),
          h('button', { type: 'button', className: 'dml-btn', disabled: busy, onClick: () => void loadGraph() }, t('refresh')),
        ),
        h('p', { className: 'dml-hint' }, t('graphHint')),
        graph === null
          ? h('div', { className: 'dml-empty' }, t('loading'))
          : graph.nodes?.length === 0
            ? h('div', { className: 'dml-empty' }, t('graphEmpty'))
            : h(React.Fragment, null,
                h('div', { className: 'dml-meta' },
                  `${t('graphNodes')}: ${graph.nodes.length} · ${t('graphEdges')}: ${graph.edges?.length ?? 0} · ${t('notes')}: ${graph.total ?? graph.nodes.length}`,
                  graph.truncated ? ` · ${t('graphTruncated')}` : '',
                ),
                h('div', { className: 'dml-graphwrap' },
                  h('svg', { className: 'dml-graph', viewBox: `0 0 ${layout.width} ${layout.height}`, role: 'img', 'aria-label': t('graphTitle') },
                    (graph.edges ?? []).map((edge, index) => {
                      const from = layout.positions.get(edge.from)
                      const to = layout.positions.get(edge.to)
                      if (!from || !to) return null
                      return h('line', {
                        key: `e${index}`,
                        x1: from.x, y1: from.y, x2: to.x, y2: to.y,
                        style: {
                          stroke: 'var(--dsw-alias-border-l2)',
                          strokeWidth: 1,
                          opacity: 0.65,
                        },
                      })
                    }),
                    (graph.nodes ?? []).map(node => {
                      const position = layout.positions.get(node.id)
                      if (!position) return null
                      const degree = degrees.get(node.id) ?? 0
                      const active = graphSelected?.id === node.id
                      const showLabel = active || degree >= 2 || (graph.nodes?.length ?? 0) <= 40
                      return h('g', {
                        key: `n${node.id}`,
                        transform: `translate(${position.x} ${position.y})`,
                        style: { cursor: 'pointer' },
                        onClick: () => setGraphSelected(node),
                      },
                        h('circle', {
                          r: 6 + Math.min(7, degree),
                          style: {
                            fill: nodeColor(node.note_type),
                            stroke: active ? 'var(--dsw-alias-label-primary)' : 'var(--dsw-alias-bg-layer-1)',
                            strokeWidth: active ? 2.4 : 1.2,
                          },
                        }),
                        h('title', null, `${node.title || node.file_path} (${node.note_type || 'note'})`),
                        showLabel ? h('text', {
                          x: 0,
                          y: 20 + Math.min(7, degree),
                          textAnchor: 'middle',
                          fontSize: 10,
                          style: { fill: 'var(--dsw-alias-label-secondary)' },
                        }, truncate(node.title || node.file_path, 22)) : null,
                      )
                    }),
                  ),
                ),
                h('div', { className: 'dml-legend' },
                  layout.types.map(type => h('span', { key: type },
                    h('span', { className: 'dml-dot', style: { background: nodeColor(type) } }),
                    type,
                  )),
                ),
                graphSelected ? h('div', { className: 'dml-detail' },
                  h('strong', null, graphSelected.title || graphSelected.file_path),
                  h('div', { className: 'dml-meta' }, `${graphSelected.note_type || 'note'} · \`${graphSelected.file_path}\` · ${whenLabel(graphSelected.updated_at)}`),
                  h('div', { className: 'dml-actions' },
                    h('button', {
                      type: 'button',
                      className: 'dml-btn',
                      onClick: () => {
                        if (graphSelected.file_path === 'user.md') {
                          setTab('profile')
                          void loadProfile()
                          return
                        }
                        if (graphSelected.file_path === 'instructions.md') {
                          setTab('instructions')
                          void loadInstructions()
                          return
                        }
                        void openMemory({ file_path: graphSelected.file_path })
                      },
                    }, t('editThisMemory')),
                  ),
                ) : null,
              ),
      )

      const profileTab = h('div', { className: 'dml-panel' },
        h('h3', { className: 'dml-head' }, t('profileTitle')),
        h('p', { className: 'dml-hint' }, t('profileHint')),
        h('div', { className: 'dml-row' },
          h('span', { className: 'dml-meta' }, `${t('path')}: \`user.md\` · ${profile.exists ? t('profileExists') : t('profileMissing')}`),
          h('span', { className: 'dml-sep' }, '·'),
          h('span', { className: 'dml-meta' }, `${t('characters')}: ${profile.content.length}`),
        ),
        h('textarea', {
          className: 'dml-textarea',
          value: profile.content,
          spellCheck: false,
          'aria-label': t('profileTitle'),
          onChange: event => setProfile({ ...profile, content: event.target.value }),
        }),
        h('div', { className: 'dml-actions' },
          h('button', { type: 'button', className: 'dml-btn', 'data-primary': 'true', disabled: busy, onClick: () => void saveProfile() }, busy ? t('saving') : t('save')),
          h('button', { type: 'button', className: 'dml-btn', disabled: busy, onClick: () => void reloadText() }, t('reload')),
        ),
      )

      const instructionsTab = h('div', { className: 'dml-panel' },
        h('h3', { className: 'dml-head' }, t('instructionsTitle')),
        h('p', { className: 'dml-hint' }, t('instructionsHint')),
        h('div', { className: 'dml-row' },
          h('span', { className: 'dml-meta' }, `${t('path')}: \`instructions.md\` · ${instructions.exists ? t('profileExists') : t('profileMissing')}`),
          h('span', { className: 'dml-sep' }, '·'),
          h('span', { className: 'dml-meta' }, `${t('characters')}: ${instructions.content.length}`),
        ),
        h('textarea', {
          className: 'dml-textarea',
          value: instructions.content,
          spellCheck: false,
          'aria-label': t('instructionsTitle'),
          onChange: event => setInstructions({ ...instructions, content: event.target.value }),
        }),
        h('div', { className: 'dml-actions' },
          h('button', { type: 'button', className: 'dml-btn', 'data-primary': 'true', disabled: busy, onClick: () => void saveInstructions() }, busy ? t('saving') : t('save')),
          h('button', { type: 'button', className: 'dml-btn', disabled: busy, onClick: () => void reloadText() }, t('reload')),
        ),
      )

      const dialog = dialogOpen && draft !== null ? h(MemoryDialog, {
        labelId: 'memory-local-dialog-title',
        onDismiss: closeDialog,
      },
        h('div', { className: 'dml-dialog-inner' },
          h('div', { className: 'dml-dialog-head' },
            h('div', null,
              h('h3', {
                id: 'memory-local-dialog-title',
                className: 'dml-dialog-title',
              }, draft.mode === 'create' ? t('newMemory') : (selected?.title || draft.identifier)),
              h('div', { className: 'dml-meta' },
                draft.mode === 'create' ? t('newMemory') : `${selected?.note_type || 'note'} · ${draft.identifier}`,
              ),
            ),
            h('button', {
              type: 'button',
              className: 'dml-iconbtn',
              'aria-label': t('close'),
              onClick: closeDialog,
            }, '×'),
          ),
          draft.mode === 'create'
            ? h('input', {
                className: 'dml-pathinput',
                value: draft.identifier,
                placeholder: t('pathPlaceholder'),
                'aria-label': t('path'),
                autoFocus: true,
                onChange: event => setDraft({ ...draft, identifier: event.target.value }),
              })
            : null,
          selected
            ? h('div', { className: 'dml-meta' },
                `${t('checksum')}: ${selected.checksum ? selected.checksum.slice(0, 12) : '—'} · ${t('observationsCount')}: ${selected.observations?.length ?? 0} · ${t('relationsCount')}: ${selected.relations?.length ?? 0}`,
              )
            : null,
          error ? h('div', { className: 'dml-alert', role: 'alert' }, `${t('error')}: ${error}`) : null,
          h('textarea', {
            className: 'dml-textarea',
            value: draft.content,
            spellCheck: false,
            'aria-label': t('body'),
            autoFocus: draft.mode === 'edit',
            onChange: event => setDraft({ ...draft, content: event.target.value }),
          }),
          h('div', { className: 'dml-actions' },
            h('button', { type: 'button', className: 'dml-btn', 'data-primary': 'true', disabled: busy, onClick: () => void saveDraft() }, busy ? t('saving') : t('save')),
            draft.mode === 'edit'
              ? h('button', {
                  type: 'button',
                  className: 'dml-btn',
                  'data-danger': 'true',
                  disabled: busy,
                  onClick: () => void deleteDraft(),
                }, confirmDelete ? t('confirmDelete') : t('delete'))
              : null,
            h('button', { type: 'button', className: 'dml-btn', disabled: busy, onClick: closeDialog }, t('cancel')),
          ),
        ),
      ) : null

      return h('div', { className: 'dml-page' },
        h('style', null, CSS),
        h('div', { className: 'dml-head' },
          h('h2', null, t('title')),
          h('p', { className: 'dml-intro' }, t('intro')),
          overview ? h('div', { className: 'dml-meta' },
            `${t('vault')}: \`${overview.vault}\` · ${overview.counts?.notes ?? 0} ${t('notes')} · ${overview.counts?.relations ?? 0} ${t('relations')} · ${overview.counts?.unresolved ?? 0} ${t('unresolved')}`,
          ) : null,
        ),
        tabBar,
        error ? h('div', { className: 'dml-alert', role: 'alert' }, `${t('error')}: ${error}`) : null,
        notice ? h('div', { className: 'dml-notice', role: 'status' }, notice) : null,
        tab === 'memories' ? memoryTab : null,
        tab === 'graph' ? graphTab : null,
        tab === 'profile' ? profileTab : null,
        tab === 'instructions' ? instructionsTab : null,
        dialog,
      )
    }

    return {
      inject: ['remote', 'slots', 'locale'],
      apply(ctx) {
        const locale = ctx.locale.bind(NS)
        ctx.effect(() => ctx.locale.register(NS, { zh, en }), 'memory-local: settings dictionaries')

        const transport = ctx.plugin(async owner => {
          await owner.remote.$mount(CONTRIBUTION)
        })
        const ui = ctx.inject(['remote.memoryLocalSettings', 'slots', 'locale'], inner => {
          inner.slots.inject('settings.section', () => inner.slots.register({
            name: 'settings.section',
            id: 'memory-local',
            order: 25,
            label: () => locale('nav'),
            locale: NS,
            inject: () => ({ api: inner.remote.memoryLocalSettings, t: locale }),
          }, MemorySettingsPage))
          inner.slots.inject('settings.section.icon', () => inner.slots.register({
            name: 'settings.section.icon',
            id: 'memory-local',
            order: 25,
          }, MemoryNavIcon))
        })

        ctx.effect(function* () {
          yield transport.dispose
          yield ui.dispose
        }, 'memory-local: settings page')
      },
    }
  },
})
