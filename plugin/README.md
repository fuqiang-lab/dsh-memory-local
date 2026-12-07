# dsh-memory-local — DeepSeek Harness plugin

A Host plugin that connects a DeepSeek Harness session to the local-first Markdown
memory vault in this repository. The vault stays the source of truth; the plugin only
turns session events into recalls, checkpoints, and captures.

## Hooks

| Trigger | What happens |
|---|---|
| Session start (`agent/created`) | Recalls active tasks, recent work, one-hop graph context, and the newest checkpoint notes, then injects the briefing before the first model step. A briefing already visible on a resumed session is not injected twice. |
| Stable turn (`agent/turn-stopping`) | Appends a checkpoint section to `sessions/<session-id>.md`. The turn's human request, assistant outcome, tool names, and a bounded transcript are written before the turn boundary commits. |
| Before compaction (`compaction/start`) | Copies the visible conversation synchronously, then appends a pre-compaction snapshot. The copy happens before the summarizer replaces the surface, so the checkpoint does not depend on winning a race with compaction. |
| Explicit instruction (`user/message` starting with `记住…`) | Writes a capture note under `captures/`. A bare “记住” captures the preceding assistant reply; the original message is kept in a fenced block. |

All hooks are best-effort. A missing Python, a missing vault, or a failed write logs a
warning and never fails agent creation or turn closure.

## Settings page

Open **Settings → Memory** in the Web UI. The page is registered in
`settings.section` and backed by the Host Remote service `memoryLocalSettings`.

| Tab | What it does |
|---|---|
| Memories | Search and browse vault notes; clicking a note opens a separate modal dialog for reading and editing its Markdown body. Memories are only ever written by the agent or the archive pipeline, never created by hand here, and delete uses two-step confirmation inside the dialog. Edits use the note's checksum as an optimistic guard. |
| Graph | Renders notes as nodes and explicit relations as edges. Entering the tab reloads the current graph; **Refresh index and redraw** reindexes the vault first. Clicking a node shows its path/type/updated time and can jump to the editor. |
| Profile | Edits `user.md` at the vault root. The file is indexed as a normal note; when it exists, the system prompt gains a pointer telling the agent to read it for user information. |
| Instructions | Edits `instructions.md` at the vault root. Its text is injected as one system-prompt section (`memory-local:instructions`, order 700, no interpolation) into every model request. Saving updates the live section immediately. |
| Sidecar model | Chooses the model that consolidates sessions into `<project>/.agents/memory/`. The dropdown lists the models DSH has loaded, read from `ctx.llm.listProviders()`/`listModels()`; **Custom model…** takes a provider id (routes through DSH's registered adapter, DSH owns the credential) or a base URL plus API key (calls an OpenAI-compatible endpoint directly), and any model id. The key is stored in `.memory/plugin.json` and never sent back to the page — only `has_api_key` and the last four characters are. An empty key field means "keep the stored one". |

Both files keep their frontmatter; the editor shows and saves only the Markdown
body, so metadata survives edits. Clearing the instructions text removes the
section content on the next request; the file itself remains until deleted.
Edits made outside the page are picked up by the **Reload** button (profile and
instructions only); the instruction section is read from the in-memory cache on
every prompt assembly, so a page save takes effect on the next model request
without restarting the plugin.

The page talks to the vault through the same Python bridge as the hooks; the
Remote service is a thin JSON layer over `note_read`/`note_write`/`note_delete`,
`bridge.py list-notes/graph/overview`, and `mem reindex`. The service loads the
Typert protocol from the running DSH installation, because a profile-installed
bundle resolves DSH packages from the application archive rather than its own
`node_modules`. If that package cannot be resolved (for example in a headless
composition), the hooks keep working and only the settings page is absent.

## Project archive

Besides the vault, memory lands in the project itself, under
`<project>/.agents/memory/`: `project.md` is a rolling digest of what the project has
decided, and `yyyy-mm-dd.md` holds one `# <sessionId>` section per conversation, one file
per day. These files are written for a reader that has none of this tooling -- a different
agent, on a different machine, after the vault is gone -- so they are plain Markdown and are
never indexed or recalled by this plugin. Design notes: `DESIGN.md` §14.

Three bridge commands serve it, and they are the only ones that take no `--vault`:

| Command | Purpose |
|---|---|
| `archive-append` | Journal one turn as `.pending.jsonl`, model-free, before anything summarizes it |
| `archive-pending` | List the sessions of a project that are journalled but not yet merged |
| `archive-context` | One round trip for everything a merge reads: the existing section, the pending turns, checksums, the digest, and a watermark |
| `archive-merge` | Replace the section, clear only the journalled turns it consumed, fold the digest when it is due |
| `settings-read` / `settings-write` | Read and patch `.memory/plugin.json`, the plugin's own machine-state settings (currently the sidecar model). A `null` value removes a key, which is how a choice is unset |

Merging is a *lossy* rewrite -- superseded decisions are replaced in place, not appended to --
so the previous version is snapshotted to `.agents/memory/.history/` first, and a hand-edited
file is never overwritten: the merge comes back as `status: "conflict"`.

### Run one merge by hand

Two ways, and the difference matters: a model chosen by **provider id** can only be called by a
composition that owns the adapter, and this process is not DSH.

Inside DSH, no key is involved: **Settings → Memory → Sidecar model**, paste the project
directory, **Scan for pending**, then **Merge**.

Outside DSH, `merge.mjs` needs an endpoint route:

```
node plugin/scripts/merge-once.mjs --project <dir> --session <id> \
  [--base-url http://host/v1 --api-key-env VAR] [--day yyyy-mm-dd] [--dry-run]
```

`--dry-run` prints the prompt instead: no model call, no write.

The merge itself (`merge.mjs`) sends the current section plus the journalled turns and asks for
revision, not for another log; `model.mjs` calls the chosen model through either route -- DSH's
LLM service by provider id, or an OpenAI-compatible endpoint by base URL and key. A failed call
throws a typed `ModelError` and leaves the pending journal untouched, so the next run retries the
same material instead of losing it.

## Install

From this checkout, install the `plugin/` directory as a local bundle:

```
Plugins > Add plugin > D:\Coding\dsh-memory-local\plugin
```

or, with the plugin-manager tool available, use `install_bundle` with the absolute
`plugin` directory. The bundle inserts one Host row (`memory-local`) into the profile.

The row is enabled by default. To change it, edit the profile's `cordis.patch.yml` or
add a higher-priority patch entry:

```yaml
- id: memory-local
  name: dsh-memory-local
  config:
    enabled: true
    vaultDir: D:/memory-vault
```

A row override replaces the complete `config`; restate every key you want to keep.
After installing or updating the client half, refresh the Web page once so the
Settings section and its Remote contribution come from the new bundle.

## Configuration

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Turn the plugin off without uninstalling it. |
| `vaultDir` | `$DSH_HOME/memory-vault` | Vault root. `~`, `%VAR%`, `$VAR` are expanded; a relative path resolves against `$DSH_HOME`. |
| `pythonPath` | discovered | Python interpreter. The plugin first looks for the checkout's `.venv/Scripts/python.exe` (or `.venv/bin/python`), then `MEMORY_PYTHON`, then `python`/`python3`. |
| `memoryRoot` | discovered | Directory containing the `memory` package (`src` in this checkout). Used as `PYTHONPATH`. Set it when the engine is installed elsewhere. |
| `skipSubagents` | `true` | Do not recall or checkpoint sessions whose `header.origin` is `subagent`. |
| `recallOnStart` | `true` | Inject the session-start briefing. |
| `recallSince` | `14d` | Window for recent work. |
| `activeCategories` | `goal, task, next, todo, open` | Observation categories that mark an active task. |
| `activeNoteTypes` | `task, plan` | Frontmatter types that also mark an active task, even when it has no task-category observation. |
| `activeLimit` | `6` | Maximum tasks in the briefing. |
| `recentLimit` | `12` | Maximum recent changes in the briefing. |
| `recentExcludePrefixes` | `sessions/` | Path prefixes hidden from “recent work”. Checkpoints are plugin bookkeeping; explicit captures remain visible because they are user memories. |
| `includeCheckpoints` | `true` | Add a “session continuity” list of the newest checkpoint notes to the briefing. |
| `checkpointLimit` | `3` | Maximum checkpoint notes in that list. |
| `contextRoots` | `3` | How many active tasks get a one-hop graph context. |
| `contextDepth` | `1` | Graph depth for those tasks. |
| `contextRelated` | `4` | Maximum related notes per task. |
| `briefingLanguage` | `zh` | `zh` or `en` for the briefing/checkpoint prose. Note content is never translated. |
| `briefingMaxChars` | `6000` | Briefing truncation bound. |
| `checkpointOnTurnEnd` | `true` | Append a checkpoint when a turn is about to close. |
| `checkpointOnCompaction` | `true` | Snapshot the surface at `compaction/start`. |
| `captureOnRemember` | `true` | Capture “记住…” messages. |
| `archiveEnabled` | `auto` | Whether a completed turn is journalled into `<cwd>/.agents/memory/.pending.jsonl`. `true`/`false` are explicit; `auto` (the default when unset) journals once a sidecar model has been chosen, because choosing the model already answers this question. |
| `archiveIdleMs` | `300000` | Quiet gap after the last turn before the journalled turns are consolidated. A shorter gap merges a conversation that may not be over; a longer one leaves turns unsaved if the window closes. |
| `archiveMaxTurns` | `8` | Turn ceiling: merge even without a quiet gap, so a long working session does not push its own merge past the end of the window. |
| `archiveMaxTokens` | `16000` | Output budget for one consolidation. A truncated answer is rejected rather than written. |
| `archiveTimeoutMs` | `180000` | Budget for one merge, model call included. |
| `checkpointDir` | `sessions` | Checkpoint folder, relative to the vault. |
| `captureDir` | `captures` | Capture folder, relative to the vault. |
| `maxMessageChars` | `2000` | Per-message transcript bound. |
| `maxTranscriptChars` | `8000` | Per-checkpoint transcript bound. |
| `maxCaptureChars` | `6000` | Capture text bound. |
| `reindexOnStart` | `true` | Run one incremental reindex after activation so manual file edits are visible. |
| `recallTimeoutMs` | `12000` | Session-start recall budget. |
| `writeTimeoutMs` | `12000` | Per-checkpoint/capture write budget. |
| `commandTimeoutMs` | `20000` | Generic bridge-call budget. |
| `reindexTimeoutMs` | `30000` | Bootstrap reindex budget. |

## Vault conventions

The plugin does not invent a parallel data model. It uses the engine's existing syntax:

- **Active task** — a note with an observation in one of `activeCategories`
  (`- [goal] Ship the release`) or a note of frontmatter type `task`/`plan` (see
  `activeNoteTypes`). A note is excluded when its frontmatter `status` or its last
  `[status]`/`[state]` observation says `done`, `completed`, `closed`, `cancelled`,
  `archived`, or the Chinese equivalents.
- **Checkpoint** — `sessions/<session-id>.md`, note type `session`, with one
  `## Checkpoints` section that grows by one `###` subsection per capture. A
  `<!-- dsh-memory-local:seq=N -->` marker makes repeated captures of the same log
  position idempotent, including across process restarts.
- **Capture** — `captures/remember-<timestamp>-<slug>.md`, note type `capture`. The
  captured text becomes `[capture]` observations, so it is searchable; the untouched
  message is retained in a fenced `## Raw message` block.

**Captured prose can never become a fact about the vault.** Conversation text is written
twice: once verbatim inside a fenced block (the fence grows past any fence the text itself
contains, so a code sample inside a reply cannot close it), and once as a single-line
observation for search. The single-line form escapes the four things the engine reads as
syntax — `[[`, `]]`, a leading `@` (temporal qualifier), and `#tag` — so a reply that talks
about `- [decision] @effective[...)` stays talk, not a decision.

The checkpoint and capture folders are ordinary notes in the graph: they are indexed,
searchable, and can grow relations like any other note.

## Behavior notes

- **Checkpoints contain conversation text.** The vault is local Markdown and is not
  encrypted; anything said in a turn can land in `sessions/`. Disable
  `checkpointOnTurnEnd` / `checkpointOnCompaction` or point `vaultDir` at a protected
  location if that is not acceptable.
- **The checkpoint write is awaited at turn close.** The turn boundary waits for the
  note to land, bounded by `writeTimeoutMs`. This is deliberate: a checkpoint that only
  races the next turn is not a checkpoint. A slow or missing Python degrades to a
  warning, not a failed turn.
- **Compaction capture copies first, writes later.** `session/event` is a synchronous
  publish; the plugin derives the snapshot text before returning, so compaction can
  replace the surface while the note is still being written.
- **No duplicate briefing.** A briefing is identified by
  `source.kind === "memory-local"` and `source.form === "recall"`. If it is still on
  the visible surface after a resume, it is not injected again; if compaction shadowed
  it, a later `agent/created` can restore it.
- **Continuity is explicit.** The newest `type: session` notes appear in a
  “Session continuity” section with a short recap of their latest checkpoint, so the
  next session can identify and read the right note even when checkpoint writes are
  excluded from the ordinary recent-work feed.
- **One note per session.** Checkpoint appends use the note's checksum as an optimistic
  guard and retry on conflict; a human edit to the checkpoint note is never silently
  overwritten. If the `## Checkpoints` section was removed, the body is rewritten with
  the section restored.
- **One vault is one memory space.** The default vault is shared by every session
  in the profile, so careful separation is by profile or `vaultDir`, not by session.
- **No background watcher.** The engine's `mem watch` is not started by the plugin.
  Writes go through the engine's own projection, and `reindexOnStart` catches manual
  edits at activation. Run `mem --vault <vault> watch` if you want continuous
  reconciliation.

## Tool surface

This bundle deliberately adds hooks only. It does not duplicate the engine's nine MCP
tools (`note_write`, `note_search`, `note_context`, …); mount the engine's MCP server
(`mem --vault <vault> mcp`) if the model also needs explicit search/write tools. The
hooks make memory automatic; the MCP surface makes it addressable.

## Development

The plugin's tests start from a temporary vault and exercise the real Python bridge:

```powershell
node --test "plugin/test/*.test.mjs"
```

They cover trigger detection, checkpoint rendering, briefing formatting, real vault
capture/checkpoint/recall/search/list/graph/write/delete, the Host hooks,
duplicate-briefing suppression, a failed interpreter that must not fail agent
creation, the browser bundle's Settings registration, and an initial page render.
The Host Remote service is additionally exercised end to end against a temporary
vault with the real Python bridge.

`test/acceptance.test.mjs` is the post-installation acceptance matrix: the `mem` CLI
(read/write/edit/move/delete, temporal and category filters, `doctor --verify`,
`watch --once` convergence), rebuilding the index after `.memory/` is deleted, the
settings-page bridge surface including checksum-conflict refusal, and all four Host
triggers driven through `apply()`.
