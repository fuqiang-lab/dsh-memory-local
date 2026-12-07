# dsh-memory-local

本地优先的 Agent 记忆系统。设计见 [DESIGN.md](DESIGN.md)。

**Markdown 是唯一真源；`.memory/index.db` 全部由文件重建。** 删掉 `.memory/` 后
`mem reindex` 必须完整恢复——这是检验索引是否真的只是投影的唯一标准。

## 快速开始

```bash
uv venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -e .
```

```bash
mem --vault my-vault reindex              # 重建索引
mem --vault my-vault read cache-layer     # 按路径 / permalink / 标题读取
mem --vault my-vault doctor               # 报告文件与索引的漂移

# 检索
mem --vault my-vault search "缓存层"
mem --vault my-vault search "缓存层" --items observations
mem --vault my-vault search "缓存层" --valid-at 2026-07-28 --time-kind effective
mem --vault my-vault search "Redis" --valid-overlaps "[2026-06-01,2026-08-01)"
mem --vault my-vault search "Cache" --note-types decision --since 7d

# 写入
mem --vault my-vault write notes/plan.md --content "# Plan`n`n- [goal] ship" --tags release
mem --vault my-vault edit notes/plan.md --section Observations --mode append \
    --content "- [goal] write docs"
mem --vault my-vault move notes/plan.md --to archive/plan.md
mem --vault my-vault delete archive/plan.md

# 监听与体检
mem --vault my-vault watch              # 文件一变，索引跟上
mem --vault my-vault watch --once       # 收敛一次后退出
mem --vault my-vault doctor             # 结构与行数对账
mem --vault my-vault doctor --verify    # 重算哈希，检出静默漂移

# 图与时间线
mem --vault my-vault context cache-layer --depth 2
mem --vault my-vault recent --since 7d

# 面向 Agent（需 .[mcp]）
mem --vault my-vault mcp                # 在 stdio 上提供 MCP 工具
```

CLI 默认以当前目录为 vault。仓库内的 `.demo-vault/` 可直接试用。

## 当前状态

| 里程碑 | 状态 | 内容 |
|---|---|---|
| M1 | **完成** | 解析、投影、读取、对账 |
| M2 | **完成** | FTS、过滤器、时态投影与 `memory_time`、`mem search` |
| M3 | **完成** | 写入路径、`mem write/edit/move/delete`、修订守卫 |
| M4 | **完成** | 文件监听、增量收敛、`doctor --verify` |
| M5 | **完成** | 可选语义检索、`chunk`/`vec0`、RRF 融合 |
| M6 | **完成** | 图上下文、变更时间线、Agent 工具面与 MCP 适配 |
| 插件 | **完成** | DSH Host bundle：启动召回、轮次/压缩前检查点、“记住…”捕获 |
| — | 里程碑全部完成 | 209 个 Python 测试 + 22 个插件测试 |

## 三面依赖的成本实测

这个项目有三处"可能很贵"的依赖，每一处都实测过再决定打包方式：

| 依赖 | 实测 | 处置 |
|---|---|---|
| `fastembed`（embedding） | 633MB / 12 分钟 | 可选 extra |
| `mcp`（协议 SDK） | **>300 秒未装完** | 可选 extra |
| `sqlite-vec`（向量存储） | 15 秒 | 可选 extra，但已装 |

三个都做成 extra，核心因此只依赖 `pyyaml`、`watchfiles` 和 `markdown-it-py`：`uv sync` 后立刻可跑
209 个测试，没有模型下载、没有协议 SDK、没有扩展编译。

`markdown-it-py` 是核心依赖而不是 extra，因为它决定"什么算一条断言"：同一个 `- [cat] x` 在列表里是事实、
在四空格缩进下是代码样例、在 blockquote 里是 callout 外壳，只有真正的 Markdown 解析器能区分。它是纯 Python、
带上 `mdurl` 约 1MB，换来的是解析层不再靠行形状猜结构。

### M6 已验证

`mem_context` 与 `mem_recent` 补齐了 DESIGN §9 里剩下的两个工具，`api/tools.py` 提供
九个不依赖任何协议 SDK 的纯函数，`api/mcp.py` 是唯一的 MCP 感知层。

**图上下文两个方向都跟**：出边走"这条笔记指向什么"，入边走"什么依赖这条笔记"。
后者往往才是关键——一条决策笔记之所以重要，是因为有工作在依赖它。

**一跳就是一跳**。把边拆成"(关系行 → 目标行)"两级的设计必须一跳记两层，于是 `depth=3`
实际只走 1.5 跳。本项目的 `relation` 行直接持有两端，所以 `depth` 就是调用方以为的含义。
这是简化 schema 唯一改变可观察行为的地方，而且是往好的方向。测试钉住了：
`depth=2` 从 A 走到 C（A→B→C）。

**悬空引用单独报告**，不与已解析的邻居混在一起——"这条笔记承诺了一个还不存在的目标"
是需要看见的信息，不是噪音。

**时间线读 change_log 而非笔记时间戳**：一篇笔记只记录终态，三次编辑显示成一个时间戳，
而日志有三行。

**适配层把拒绝分类携带出去**，不压平成"失败"：`checksum_conflict`（重读再试）与
`not_found`（该创建）指向相反的动作，压平会让重试建议有一半是错的。

**代价是 `mcp` SDK 装不动**（>300 秒），所以工具层刻意不 import 它。209 个测试全部
不需要该 SDK；适配层自身的错误映射被提到模块级函数，因此也能脱离 SDK 测试。

### M5 已验证（160 个测试）

语义检索是**可选 extra**，不是必需依赖：

```bash
uv pip install -e '.[semantic]'   # fastembed + sqlite-vec
mem --vault v embed               # 建/刷向量
mem --vault v search "缓存层" --mode hybrid
```

未安装时的行为是**降级而非报错**：

```
$ mem search "缓存层" --mode hybrid
note: semantic search is unavailable (install .[semantic]); searching with text instead
notes/cache-layer.md | Cache Layer          # exit 0，照常回答

$ mem embed
semantic search is not installed; run: uv pip install -e '.[semantic]'   # exit 1
```

**为什么拆成可选**：实测 `fastembed` 的 ONNX 栈要 633MB / 12 分钟，`sqlite-vec` 只要 15 秒。
一个只做关键词检索的 vault 不该为前者付出安装代价——这正是本轮之前那次 12 分钟卡顿的教训。

**为什么用 RRF 而不是分数加权**：bm25 越低越好、余弦有界且越高越好，两者尺度不可比。
加权需要归一化、每条腿一个权重，且语料形态一变就要重调。RRF 只读排名，无参数、无语义漂移，
且结局可解释。

三个额外判断：

- **语义检索按笔记排序**，关键词检索按行（可到单条 observation）——向量属于段落，段落属于笔记。
  因此 `--mode hybrid` 返回笔记。时间过滤器是 statement 级问题，与语义排序组合会**显式报错**
  而不是静默返回空。
- **换 embedding 维度即重建向量表**。不同宽度的向量属于不同空间，混用等于比较两个不同问题的答案。
- **`chunk.checksum` 支持增量重嵌**：只有内容变了的笔记会被重新嵌入。
- **分块不跨标题合并**。两个小节是两个话题，焊成一个向量会让它对两者都不像。

测试用**注入的假 embedder**（词袋向量）驱动真实的分块、向量存储、融合与排序，
所以默认安装即可跑全部测试，不需要下载模型。

### M4 已验证（126 个测试）

监听器只做一件事：把文件系统噪声变成一组路径。它**不判断事件含义**——收敛函数重读磁盘
上的现状并重投影。因此一个过期或重复的事件只会浪费一次投影，而不会写出错误的索引。

| 场景 | 结果 |
|---|---|
| 手工编辑文件（不经 CLI） | 3 秒内索引跟上 |
| 删除文件 | 行被剪除 |
| 事件到达但文件已消失 | 删除而非创建（以磁盘为准，不以事件为准） |
| `doctor` | 只能证明索引**被填满**，看不出内容漂移 |
| `doctor --verify` | 重算每个文件哈希，报出「文件变了但索引没跟上」，退出码 1 |
| `watch --once` | 修复该漂移，`doctor --verify` 转干净 |

过滤器不是优化而是正确性要求：索引数据库就在被监听的目录里，若不过滤，写索引会唤醒监听器，
监听器再写索引。

另有两项性能/安全设计：

- **`trust_stat` 快路径**：mtime 与 size 未变则完全不读文件。全库轮询的代价从「读完每篇笔记」
  降为「每篇一次 stat」。仅监听/轮询路径启用，`reindex` 保持全量读取。
- **`search_row.id` 永不复用**（M2 已引入 `AUTOINCREMENT`），否则全文行会与回收的 id 冲突。

### M4 的教训：CLI 也需要测试

一次补丁脚本按 `def command_doctor` 到 `def command_delete` 的范围替换，把夹在中间的
`command_write/edit/move` 一并删掉了。**126 个测试没有一个发现**——因为除 `cli.py` 自身外
无人 import 它。现已补 `tests/test_cli.py`：校验每个子命令都有可调用的 handler，
并对 write/read/search/delete 做端到端往返。

### M3 已验证（105 个测试）

写入路径的三条硬约束：

1. **原子落盘**：`tmp → fsync → os.replace`。改名是唯一让笔记可见的步骤，所以临时
   文件必须是同目录兄弟——跨目录改名不保证原子。
2. **解析落盘后的字节**，不是想写的字节。索引与文件因此不可能对同一篇笔记各说一套。
3. **修订守卫区分两种拒绝**：`ChecksumConflict`（有人改过，重读再试）与
   `NoteNotFound`（笔记不存在，该创建）。把缺失误判为冲突比反过来安全——冲突会让
   调用方重读，误判为缺失会导致覆盖。

实测（`.demo-vault`）：

| 操作 | 结果 |
|---|---|
| `write` 新笔记 | 文件生成，permalink **写进 frontmatter** |
| `write` 已存在且无 `--overwrite` | 拒绝，退出码 2，文件未变 |
| `edit --section Observations --mode append` | 只改该节，其余节与 frontmatter 不动 |
| `move --to archive/...` | `external_id` 与 permalink 不变，旧文件消失，`change_log` 记 `moved` |
| `delete` | 文件与索引同删；入边保留为未解析 |

`mem write` 的 frontmatter 合并语义：新内容未设置的已有键**保留**。删键必须显式编辑
frontmatter——改写正文不该有删除元数据的副作用。

### M2 已验证（69 个测试）

核心用例是**同一篇笔记里两条矛盾的 `[decision]`**，靠半开区间切点区分：

```markdown
- [decision] @effective[2026-06-10,2026-07-27) 缓存层使用 Redis
- [decision] @effective[2026-07-27,) 缓存层使用 Memcached
```

实测：

| 查询 | 结果 |
|---|---|
| 无时态过滤 | 两条都返回 |
| `--valid-at 2026-07-28 --time-kind effective` | 只返回 Memcached |
| `--valid-at 2026-07-01 --time-kind effective` | 只返回 Redis |
| `--valid-at 2026-07-27`（上界排他） | 不返回 Redis |
| `--valid-overlaps "[2026-06-01,2026-08-01)"` | 两条都返回 |
| 无时态限定的观察 + 任意 `valid_at` | 排除 |

另已覆盖：未知 time kind 报错、自然语言日期拒绝而非猜测、日期轴与时刻轴不互换、
`valid_at` 与 `valid_overlaps` 同时给出被拒、畸形限定符只产生警告而不阻断笔记、
v1 索引自动迁移并强制重建投影。

### 实现要点

- **时态谓词是非相关 `IN` 子查询**。写成关联 `EXISTS` 会让 SQLite 拒绝整条语句
  （`unable to use function MATCH in the requested context`）。
- **FTS 用 `trigram` 分词器**：支持子串、大小写折叠与中文。代价是查询短于 3 字符
  （多数中文词）无法使用索引，故 `retrieval/search.py` 对该情形走 `LIKE` 回退，
  两条路径共用同一套过滤与时态谓词。
- **`search_row.id` 用 `AUTOINCREMENT`**：该 id 同时是全文行的 rowid，而全文表无法
  参与外键，回收 id 会与遗留全文行冲突。
- **时态查询自动下沉到 statement 粒度**：笔记本身没有区间，只有其内的观察与关系有。
  显式指定 `--items notes` 时仍尊重调用方选择。

- 观测 / 关系行内语法解析，含复选框与 Markdown 链接的排除
- 显式与隐式（`links_to`）关系、多词关系类型的引号形式
- 代码围栏内的内容不被解析
- 时态限定符从正文剥离（完整语法留待 M2）
- 投影幂等：同一文件二次投影为 `unchanged`
- 派生 permalink 一次赋值，改标题不重算；frontmatter 显式 permalink 则覆盖
- 同标题不同目录得到不同 permalink
- **删除目标保留入边**为未解析状态（`to_id` 为 NULL、`to_name` 保留），目标重建后自动接回
- `created_at` 在内容编辑中保持稳定
- 重索引会剪除已删除文件的行，并对整个图解析一次

## DeepSeek Harness 插件

`plugin/` 是 Harness 的 Host bundle `dsh-memory-local`，把记忆系统接到会话生命周期上：

| 触发点 | 行为 |
|---|---|
| 会话启动（`agent/created`） | 从图中召回活跃任务、近期工作、一跳上下文与最新检查点，注入启动简报；已在可见历史中的简报不重复注入 |
| 轮次稳定（`agent/turn-stopping`） | 在轮次边界提交前，把本轮的人类请求、助手结果、工具名与有界对话摘录追加到 `sessions/<session-id>.md` |
| 压缩之前（`compaction/start`） | 先同步复制可见对话，再异步追加压缩前快照；复制发生在表面被替换之前 |
| 用户说“记住…”（`user/message`） | 写入 `captures/` 下的捕获笔记；只写“记住”时捕获上一条助手回复，原始消息保留在围栏块中 |

设置页 **设置 → 记忆**（英文界面 Settings → Memory）提供四个标签：记忆的查看/编辑/删除（点击条目或新建记忆都在独立弹窗中编辑）、可刷新的图谱、`user.md`
用户画像、注入系统提示词的 `instructions.md` 自定义指令。用户画像存在时，系统提示词会带一条
指向它的说明，Agent 需要了解用户时读取该文件。

所有钩子都是尽力而为：Python 缺失、vault 不可用或写入失败只记警告，不会让 Agent 创建或轮次关闭失败。

安装：在 **Plugins > Add plugin** 选择 `D:\Coding\dsh-memory-local\plugin`，或用
plugin-manager 的 `install_bundle` 指向该绝对目录。默认 vault 是
`$DSH_HOME/memory-vault`；插件从本仓库的链接安装中自动发现 `.venv` 与 `src/`。
完整配置、约定与限制见 [plugin/README.md](plugin/README.md)。

插件不复制引擎的九个 MCP 工具；需要模型显式检索/写入时，另挂
`mem --vault <vault> mcp`。

插件测试（真实 Python 桥 + 临时 vault）：

```bash
node --test "plugin/test/*.test.mjs"
```

`plugin/test/acceptance.test.mjs` 是安装后的验收矩阵：CLI 的读写改移删、时态与过滤器、删掉
`.memory/` 后重建、`doctor --verify`、`watch --once` 收敛、设置页桥面（含校验和冲突拒绝）、
以及四个 Host 触发点（启动简报、轮次检查点、压缩快照、“记住…”捕获）。

## 运行测试

```bash
.venv/Scripts/python.exe -m pytest -q
```

`conftest.py` 会把 `src/` 加入 `sys.path`，因此裸检出也能直接跑测试。
