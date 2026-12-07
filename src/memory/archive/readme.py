"""`.agents/README.md`: the pointer that makes the archive discoverable.

This file exists because discoverability cannot live in the data. An agent that has never heard
of this tool will not list `.agents/memory/`, and a directory it never opens explains nothing.
The explanation therefore sits one level up -- `.agents/`, where a tool scanning a project root
by convention has a chance of looking.

Written once and never rewritten: after the first write the file belongs to the project. A
later version of this tool overwriting an explanation someone improved by hand would be the
same mistake as a merge that ignores a hand edit.
"""

from __future__ import annotations

from pathlib import Path

from memory.vault import atomic_write

README_NAME = "README.md"

README = """\
# .agents

这个目录保存项目级的 Agent 记忆。它不依赖任何工具，纯 Markdown，用 `cat` 就能读。

## 先读这一篇

`memory/project.md` —— 项目的当前真相：已定的决策及其理由、被否决的备选、约束与坑、
当前状态、下一步。

## 再按日期补细节

`memory/yyyy-mm-dd.md` —— 按天的记录，归入**会话开始的那一天**。每个 `# <sessionId>` 是
一次会话。越新的日期越相关；日常只需要读最近几篇，`project.md` 已经是综合过的一份。

记录的是**决策与原因**，不是聊天流水：没有逐条消息、没有工具输出、没有试探过程。同一个
决策被推翻时，旧的那条会被就地替换——所以在同一篇里看到冲突，意味着文件被手工改动过。

## 这是私有目录

`memory/` 里的内容给人读，不建议进版本库。建议在仓库根的 `.gitignore` 里加一行：

```
.agents/memory/
```

`memory/.history/`（上一版快照）、`memory/.pending.jsonl`（待合并轮次）、
`memory/.state.json`（合并水位）是机器状态：删掉只丢增量与撤销，不影响上面任何一篇。
"""


def ensure_readme(project: Path | str) -> Path | None:
    """Write the pointer once. Returns the path written, or None when it already exists."""
    path = Path(project) / ".agents" / README_NAME
    if path.exists():
        return None
    atomic_write(path, README.encode("utf-8"))
    return path
