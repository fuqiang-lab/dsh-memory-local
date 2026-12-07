/**
 * One consolidation pass: read what the archive holds, ask the sidecar model to revise it,
 * write the revised section back.
 *
 * The prompt is the whole product here. The archive is a *lossy* rewrite, so the instruction
 * that matters is "revise, do not append": keep what still holds, replace what was superseded
 * in place, delete what is stale. A model told to "summarize this session" writes another log;
 * the archive is not a log.
 *
 * Everything else in this module is plumbing around that one paragraph, kept separate so the
 * prompt can be read, tested and argued about without touching the merge mechanics.
 */

import { complete } from './model.mjs'

/** The six things a session section may say, and the only headings it may use. */
export const CATEGORIES = ['决策', '理由', '被否决的备选', '约束与坑', '当前状态', '下一步']

export const PROJECT_SYSTEM_PROMPT = `你在维护一份**项目当前真相**的摘要：未来接手这个项目的 Agent 会先读它，
只在需要细节时才去翻按天的记录。

它不是流水账，不是目录，也不是会话列表。它回答四个问题：这个项目是什么、已经定了哪些决策、
哪些路被否决过、现在卡在哪、下一步做什么。

必须遵守：

1. **就地取代。** 你会拿到摘要的当前版本和一段新的会话记录。新记录推翻了旧结论的地方，
   直接改掉旧结论；不要在下面另起一段"更新"。
2. **只写当前真相。** 已经被推翻的历史、被放弃的方案，只保留"被否决过"这一条，
   不要保留它的演变过程。
3. **压缩。** 目标是让读者五分钟内能接手。宁可少写，不要把细节搬进来——细节在按天的记录里。
4. **不写过程度量，也不引用会腐烂的位置。** 行数、百分比、耗时、§编号、行号都不属于当前真相：
   它们描述的是某一次编辑，而且下次编辑就失效。
5. **不要写标题。** 直接从 \`## 项目\` 这样的二级标题开始。
6. **不确定就省略小节。** 没有内容的小节整节省略。`

/**
 * Build the digest prompt: previous digest in, revised digest out.
 *
 * The digest is a second call rather than a second section of the first one. Asking for both in
 * one answer produces a worse version of each: the digest needs to forget detail the session
 * section needs to keep.
 */
export function buildProjectPrompt({ day, projectBody = '', section = '', language = 'zh' } = {}) {
  const english = language === 'en'
  return {
    system: PROJECT_SYSTEM_PROMPT,
    user: [
      english
        ? `# Project digest · folding in ${day}`
        : `# 项目摘要 · 折入 ${day}`,
      english
        ? '## Current digest\n\n'
          + (projectBody.trim() ? projectBody.trim() : '(empty — this is the first fold)')
        : '## 摘要当前版本\n\n'
          + (projectBody.trim() ? projectBody.trim() : '（空 —— 这是第一次合并）'),
      english
        ? `## The session section being folded in\n\n${section.trim()}`
        : `## 本次折入的会话段\n\n${section.trim()}`,
      english
        ? '## What to return\n\nReturn the complete revised digest. Second-level headings only, '
          + 'no preamble, no code fence.'
        : '## 输出要求\n\n返回修订后的完整摘要。只用二级标题，不要开场白，不要代码块。',
    ].join('\n\n'),
  }
}

export const SYSTEM_PROMPT = `你是一个项目记忆的整理者。你的读者是**未来接手这个项目的另一个 Agent**：
它没有本次对话、没有原始日志，只有你写的这几段 Markdown。

你的任务不是记录发生了什么，而是把这次会话里**仍然有约束力的东西**留下：

- 决策：做了什么选择，以及为什么。
- 理由：让这个决策成立的事实；没有理由的决策，未来会被无谓地推翻。
- 被否决的备选：考虑过但否掉的路，以及否掉的原因。这条最容易被省略，也最能防止后人重走。
- 约束与坑：环境限制、踩过的坑、不能碰的东西。
- 当前状态：现在到哪一步了。
- 下一步：接手的人该做什么。

必须遵守：

1. **修订，不是追加。** 你会拿到这段记忆的当前版本和新产生的材料。保留仍然成立的，
   把被取代的**就地替换**，删掉过时的。不要在末尾堆一段新的。
2. **不要写过程。** 没有逐条消息、没有工具输出、没有"我先试了 A 又试了 B 最后发现"。
   判据是一句话：这条在三个月后还有约束力吗？没有就不写。
3. **不写过程度量。** 行数、百分比、耗时、文件大小、"改了 N 处"——这些描述的是刚才那次操作，
   不是项目本身。三个月后没人需要知道修剪掉多少行。
4. **不引用会腐烂的位置。** 写"见解析命令一节"，不写"见 §4"；写"在 AGENTS.md 的坑列表里"，
   不写"第 87 行"。编号和行号下次编辑就失效，而失效的引用比没有引用更糟——它看起来是对的。
5. **每条决策写成三段之内**：一句加粗的结论，然后 \`理由：…\`，必要时再加 \`影响：…\`。
   不要把证据链、章节清单、脚本路径塞进同一条。细节属于日志，这里只要结论和它成立的原因。
6. **不要写标题。** 直接从 \`## 决策\` 这样的二级标题开始；一级标题和文件名由系统维护。
7. **保留原有措辞。** 没有被新信息推翻的句子，原样留着；改写它们只会丢掉细节。
8. **"下一步"只写尚未发生的事。** 不要复述"当前状态"里已经完成的内容。
9. **不确定就留白。** 没有内容的小节整节省略，不要写"暂无"来占位。`

/**
 * Build the one prompt a merge sends.
 *
 * Both halves of a merge are included because the job is *revision*: without the current
 * section the model can only append, and without the pending turns it has nothing to revise
 * with. The digest is offered as context, not as text to rewrite -- it is folded separately,
 * once a day, and asking for both in one answer produces a worse version of each.
 */
export function buildMergePrompt({
  day,
  segment,
  pending = [],
  projectBody = '',
  projectDue = false,
  language = 'zh',
} = {}) {
  const english = language === 'en'
  const parts = []

  parts.push(english
    ? `# Project memory · session section for ${day}`
    : `# 项目记忆 · ${day} 的会话段`)

  parts.push(english
    ? '## Current version of this session section\n\n'
      + (segment.trim() ? segment.trim() : '(empty — this session has no record yet)')
    : '## 这段记忆的当前版本\n\n'
      + (segment.trim() ? segment.trim() : '（空 —— 这次会话还没有记录）'))

  parts.push(english
    ? '## New material since the last revision\n\n'
      + (pending.length > 0
        ? pending.map((turn, index) => `### Turn ${index + 1}\n\n${turn.trim()}`).join('\n\n')
        : '(nothing new)')
    : '## 上次修订之后新产生的材料\n\n'
      + (pending.length > 0
        ? pending.map((turn, index) => `### 第 ${index + 1} 轮\n\n${turn.trim()}`).join('\n\n')
        : '（没有新材料）'))

  if (projectBody.trim()) {
    parts.push(english
      ? `## The project digest, for context only\n\n${projectBody.trim()}`
      : `## 项目摘要，仅供参考\n\n${projectBody.trim()}`)
  }

  parts.push(english
    ? '## What to return\n\n'
      + 'Return the **complete revised section** for this session, replacing the current version.\n'
      + `Use only these second-level headings, and omit any that has nothing in it: ${CATEGORIES.join(' / ')}.\n`
      + 'No preamble, no explanation, no code fence around the answer.'
    : '## 输出要求\n\n'
      + '返回这一段**修订后的完整内容**，用来替换当前版本。\n'
      + `只使用这些二级标题，没有内容的小节整节省略：${CATEGORIES.join(' / ')}。\n`
      + '不要开场白、不要解释、不要用代码块包起来。')

  if (projectDue) {
    parts.push(english
      ? 'The project digest is due for its own fold; that is handled separately. Do not write it here.'
      : '项目摘要本次也要合并，但那是另一次调用，不要写进这里的输出。')
  }

  return {
    system: SYSTEM_PROMPT,
    user: parts.join('\n\n'),
  }
}

/**
 * Strip what a model wraps around an answer when it ignores "no code fence".
 *
 * Only the outermost fence is removed: an inner fence is content (someone's code sample), and
 * a body carrying a level-1 heading is refused by the writer, so the caller learns about it
 * instead of losing a session to a silent overwrite.
 */
export function cleanModelOutput(text) {
  let body = String(text ?? '').trim()
  const fence = /^(`{3,}|~{3,})[A-Za-z0-9_-]*\n([\s\S]*?)\n\1\s*$/.exec(body)
  if (fence) body = fence[2].trim()
  return body
}

/**
 * Run one merge for one session.
 *
 * Order matters and is enforced here: context first (so the checksum and watermark are the
 * state the model actually saw), then the model, then the write. A failure before the write
 * leaves the pending journal intact, so the next run retries the same material.
 */
export async function runArchiveMerge({
  client,
  project,
  sessionId,
  day,
  selection,
  llm,
  env,
  fetchImpl,
  timeoutMs,
  maxTokens,
  force = false,
  language = 'zh',
} = {}) {
  const context = await client.archiveContext({ project, sessionId, day })
  const pending = Array.isArray(context.pending) ? context.pending : []
  const hasSegment = Boolean(String(context.segment ?? '').trim())
  // Nothing new means nothing to revise: merging again would spend a model call to rewrite a
  // section from the material it was already written from, and usually return the same text.
  // `force` exists for the repair case -- a truncated or mistaken answer that must be redone
  // from the same material.
  if (pending.length === 0 && !(force && hasSegment)) {
    return {
      status: 'nothing-to-merge',
      day: context.day ?? day ?? null,
      reason: hasSegment ? 'no-pending-turns' : 'empty-session',
    }
  }

  const prompt = buildMergePrompt({
    day: context.day ?? day,
    segment: context.segment ?? '',
    pending,
    projectBody: context.project_body ?? '',
    projectDue: context.project_due === true,
    language,
  })

  const answer = await complete({
    selection: { ...selection, system: prompt.system, user: prompt.user },
    llm,
    env,
    fetchImpl,
    timeoutMs,
    maxTokens,
  })
  const body = cleanModelOutput(answer)
  if (!body) return { status: 'empty-answer', day: context.day ?? day ?? null }

  // The digest is a separate answer: it must forget detail this section keeps. A failed digest
  // call does not fail the merge -- the section is the record, the digest is the convenience.
  //
  // A forced repair folds the digest too, even when it is not due: the repair just changed the
  // material the digest was written from, and leaving the old wording there for a day is how a
  // digest ends up contradicting the section it summarizes.
  const foldDigest = context.project_due === true || (force && hasSegment)
  let digest
  let digestError
  if (foldDigest) {
    try {
      const projectPrompt = buildProjectPrompt({
        day: context.day ?? day,
        projectBody: context.project_body ?? '',
        section: body,
        language,
      })
      digest = cleanModelOutput(await complete({
        selection: { ...selection, system: projectPrompt.system, user: projectPrompt.user },
        llm,
        env,
        fetchImpl,
        timeoutMs,
        maxTokens,
      }))
    } catch (error) {
      digestError = error instanceof Error ? error.message : String(error)
    }
  }

  const result = await client.archiveMerge({
    project,
    sessionId,
    day: context.day ?? day,
    body,
    expectedChecksum: context.checksum,
    watermark: context.watermark,
    projectBody: digest || undefined,
    projectChecksum: digest ? context.project_checksum : undefined,
    force: force === true && Boolean(digest),
  })
  return {
    ...result,
    answer_chars: body.length,
    pending_merged: pending.length,
    ...(digestError ? { project_error: digestError } : {}),
  }
}
