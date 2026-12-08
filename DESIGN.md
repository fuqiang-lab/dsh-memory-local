# dsh-memory-local 设计方案

一套**单用户、纯本地**的 Agent 记忆系统。设计蓝本取自 basic-memory，但剥离了所有云/多租户/异步物化设施。

核心命题：**Markdown 文件是唯一真源，SQLite 是全部由文件重建的投影。**

---

## 1. 目标与非目标

**目标**

- Agent 与人在同一个目录里读写同一批 Markdown；Agent 重启不丢上下文。
- 记忆可结构化检索：按分类断言、按有向关系、按**有效时间**检索，而不只是相似度。
- 索引可随时删除重建，不丢任何信息。
- 单进程、单机、无网络也能完整工作。

**非目标**

- 多租户 / 团队共享 / 跨设备同步
- 云端托管、对象存储、快照、备份服务
- 实时协同编辑
- 文档摄取（PDF/Office 解析）、Webhook、运行账本

---

## 2. 与 basic-memory 的取舍

| 能力 | 处置 | 理由 |
|---|---|---|
| Markdown 作为真源 + DB 投影 | **保留** | 全部价值的基础；也是"索引可丢弃"的保证 |
| observation / relation 行内语法 | **保留** | 让普通 Markdown 具备图语义，作者不学新语法 |
| 行内时态限定符 `@effective[..)` | **保留** | 本地记忆最需要的差异化能力：知识的时效性 |
| 搜索行 = entity + observation + relation 三种 | **保留** | 能直接命中单条断言或单条边 |
| DB-first `NoteContent` + `file_write_status` 状态机 | **删除** | 该机制服务于云端（DB 权威、文件异步物化）。本地永远文件优先，写入即落地，"pending/failed/blocked" 状态不存在 |
| Postgres / pgvector / Milvus / asyncpg | **删除** | SQLite + sqlite-vec 足够；单方言免去全部双引擎分支 |
| Redis 读缓存 | **删除** | 本地单进程，OS 页缓存已经够用 |
| WorkOS 鉴权 / workspace / tenant / S3 | **删除** | 单用户单机 |
| `project_id` 贯穿全表 | **保留** | 与 basic-memory 对齐：图、搜索、解析都在项目内闭合。见 §5 的项目维度 |
| `accepted_project_note_change` + 分区水位 | **简化为 `change_log`** | 保留"变更时间线"用于 recent 与增量重索引；去掉"已物化/settled"概念 |
| Wiki 投影、OKF 导出、导入器 | **删除** | 非记忆核心 |
| 语义检索（fastembed + 重排） | **降为可选安装** | 见 §8 |
| 双引擎 SQL 双写 | **删除** | 只写一套 SQLite SQL |

---

## 3. 目录与布局

```
my-vault/                     ← 用户可见的全部内容
  notes/
    cache-layer.md
  .memory/                    ← 机器状态，可整目录删除
    index.db                  ← 派生索引，不是真源
    config.toml
```

`.memory/` 可删除；删除后 `mem reindex` 从 Markdown 完整重建。

项目侧另有**一处与 vault 无关的归档**，落在 `<project>/.agents/memory/`：它是给"迁移后没有本系统的
下一个 Agent"读的 Markdown 日志，不进索引、不进召回，因此不受本节"索引可重建"约束，见 §14。

---

## 4. 笔记语法

完全沿用 basic-memory 的行内语法，新增零概念。

```markdown
---
title: Cache Layer
type: decision
tags: [infra, caching]
permalink: cache-layer          # 可选；缺省由 title 派生
created: 2026-06-10
modified: 2026-07-27
---

# Cache Layer

## Observations
- [decision] @effective[2026-06-10,2026-07-27) 缓存层使用 Redis #infra
- [decision] @effective[2026-07-27,) 缓存层使用 Memcached #infra
- [constraint] 写入 QPS 峰值 12k (来自压测报告)

## Relations
- depends_on [[Cache Client]]
- blocks [[Q3 Migration]]
```

解析规则（与 basic-memory 一致，此处是验收口径）：

| 形态 | 结果 |
|---|---|
| `- [cat] 内容 #tag (context)` | observation（`#tag` 仍留在内容里，同时进 tags 列） |
| `- [ ] [x] [-] [>] [/] [?]` 任务标记 | 不是 observation |
| `- [00:00:11] 内容` 时间码 | 不是 observation（转写文本的时间码会逐行生成垃圾分类） |
| `- [text](url)` Markdown 链接 | 不是 observation |
| 缩进 4 空格 / 围栏内的同样文本 | 代码块，不是 observation |
| `> - [cat] 内容` blockquote 内 | 不是 observation（callout 外壳） |
| `- type [[Target]]` | relation（type 为单 token；含空格须引号） |
| `- [[Target]]` / 散文中的 `[[X]]` | 隐式 `links_to` relation |
| `[text](./path.md)` / `[text][ref]` + `[ref]: ./path.md` | `links_to` relation，`to_name` 是**作者写的路径原文** |
| `https:` / `mailto:` / `file:` / `#fragment` / `![image](x.png)` | 不是 relation（不指向本 vault 的文件） |
| `` `[[X]]` `` / `\[[X]]` / 行内代码里的 `[a](b.md)` | 不是 relation（代码里的、转义的链接是"关于链接的散文"） |
| `- @kind[..)` 前缀 | 该 observation/relation 的时态限定 |

**块级结构由 Markdown 解析器给出，行正则只负责语法。** 同一个 `- [cat] x` 在列表里是事实、在围栏或四空格缩进下是代码样例、在 blockquote 里是 callout 外壳；没有任何行形状能区分这三种情况，之前的近似做法正是从缩进代码里造出 observation、把 `- [>]` 当成 category 的来源。因此 `memory.markdown.parser` 用 markdown-it-py 取块结构（`_blocks()` 只认 `inline` 块），再用本模块的语法读它；缩进代码、围栏、HTML 块、标题根本不会进入语法。

两条随之而来的精度规则：**行内代码与转义**在扫描 wiki 链接时按 CommonMark 的定界符规则掩码，嵌套的 `[[Outer [[Inner]]]]` 按深度配对（得一个目标，不是截断的半个）；**context 用平衡括号反向扫描**，`(see (a) note)` 是一个 context。跨行折行的列表项合成一条 observation——软换行是排版，不是两个事实。

有序列表（`1. [cat] x`）**不**算 observation：枚举不是本 vault 的断言语法，收进来是没人要求的行为变更。

**路径型链接的解析规则。** `to_name` 存作者写的原文（`./deep/same.md`、`../guide.md`、`/notes/a.md`），
解析时才相对**所在笔记**的目录展开——这样远程存储解析、事后移动都不改变结果。前导 `/` 指向项目根；
`#fragment` 与 `?query` 不影响指向哪个文件，先剥掉；爬出项目根的路径（`../../outside.md`）**不解析**，
因为 vault 里没有它指的东西。**路径是独立命名空间**：`[g](./guide.md)` 只匹配文件路径，永不匹配
标题恰好叫 `guide.md` 的笔记——写路径的全部意义就是排除这种猜测。反向也一样：标题 `getting-started`
不会被补成 `getting-started.md`。

这是**唯一**能把两条同名笔记分开的写法：`[[Shared]]` 在两条同名笔记之间无从选择，`./one/shared.md` 可以。

**时态限定符**：五种 kind —— `effective` / `valid` / `occurred` / `due` / `mentioned`，缺省 `valid`。区间用半开数学记号 `[a,b)`。故意**不提供** `recorded`：记录时间由系统生成，不由作者书写。

解析必须克制：`@` 在散文里极多（邮箱、`@todo:`、handle）。只识别三种形态——紧跟范围字面量的平衡括号组、引号包裹的日期、`@kind:token`。**未知 kind 报错而非静默忽略**。

**限定符只在读得懂时才被剥离。** 形态匹配、但内容读不成时间的那一段（`@asserted:2026-06-10`、`@effective[日期,瞬时Z)`、`@occurred:"June 10, 2026"`）**留在 content 里原样不动**，同时写一条带行号的 warning。理由：那段文字只存在于 content 一处，剥掉就永久消失，而区间本来也生不出来——用一份静默的信息损失换零收益。留在原处还意味着它仍可全文检索、仍可被 `note_read` 读回、作者能看见自己写错了什么。`[b,a)` 这类反向区间不在此列：它读得懂，只是不含任何时刻，作为空区间入库。

---

## 5. 数据模型（SQLite）

时间一律存**定宽 UTC 字典序字符串** `2026-07-27T00:00:00.000000Z`，于是文本 `<`/`>` 即时间比较，两端都不需要类型化日期绑定。

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- 项目 = 隔离与命名边界。name 是项目名，root_path 是它拥有的目录前缀（'' 表示 vault 根）
CREATE TABLE project (
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL UNIQUE,
  root_path  TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);

-- 一个 Markdown 文件 = 一行
CREATE TABLE entity (
  id          INTEGER PRIMARY KEY,
  project_id  INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  external_id TEXT NOT NULL UNIQUE,        -- 稳定外部标识，移动不变
  file_path   TEXT NOT NULL UNIQUE,        -- vault 相对路径，正斜杠
  permalink   TEXT UNIQUE,                 -- 语义地址；一次派生，永不静默重算
  title       TEXT NOT NULL,
  note_type   TEXT NOT NULL DEFAULT 'note',
  metadata    TEXT NOT NULL DEFAULT '{}',  -- 自定义 frontmatter 字段
  checksum    TEXT,                        -- 变更检测
  mtime       REAL,
  size        INTEGER,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX ix_entity_type    ON entity(note_type);
CREATE INDEX ix_entity_updated ON entity(updated_at);
CREATE INDEX ix_entity_project ON entity(project_id);

-- 分类断言，归属唯一源实体
CREATE TABLE observation (
  id         INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  entity_id  INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  ord        INTEGER NOT NULL,             -- 文件中出现序号，保证稳定排序
  category   TEXT NOT NULL,
  content    TEXT NOT NULL,
  context    TEXT,
  tags       TEXT NOT NULL DEFAULT '[]',
  UNIQUE(entity_id, ord)
);
CREATE INDEX ix_observation_entity ON observation(project_id, entity_id);

-- 有向边；目标消失时保边不保点。project_id 冗余一份，遍历靠它做项目内闭合
CREATE TABLE relation (
  id            INTEGER PRIMARY KEY,
  project_id    INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  from_id       INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  to_id         INTEGER REFERENCES entity(id) ON DELETE SET NULL,
  to_name       TEXT NOT NULL,             -- 作者原文；未解析时也保留
  relation_type TEXT NOT NULL,
  context       TEXT,
  ord           INTEGER NOT NULL
);
CREATE INDEX ix_relation_from       ON relation(from_id);
CREATE INDEX ix_relation_to         ON relation(to_id);
CREATE INDEX ix_relation_unresolved ON relation(to_name) WHERE to_id IS NULL;

-- 时态投影：一条断言 → 若干区间
CREATE TABLE memory_time (
  id              INTEGER PRIMARY KEY,
  project_id      INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  source_type     TEXT NOT NULL,           -- 'observation' | 'relation'
  source_id       INTEGER NOT NULL,
  entity_id       INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  time_kind       TEXT NOT NULL,
  range_axis      TEXT NOT NULL,           -- 'date' | 'instant'
  lower_value     TEXT,
  upper_value     TEXT,
  lower_inclusive INTEGER NOT NULL DEFAULT 1,
  upper_inclusive INTEGER NOT NULL DEFAULT 0,
  is_empty        INTEGER NOT NULL DEFAULT 0,
  source_text     TEXT NOT NULL
);
CREATE INDEX ix_time_join  ON memory_time(source_type, source_id);
CREATE INDEX ix_time_project ON memory_time(project_id);

-- 检索行：三种类型同表，(row_type, ref_id) 是其身份
CREATE TABLE search_row (
  id         INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  row_type   TEXT NOT NULL,                -- 'entity' | 'observation' | 'relation'
  ref_id     INTEGER NOT NULL,
  entity_id  INTEGER NOT NULL,
  permalink  TEXT,
  title      TEXT,
  snippet    TEXT,                         -- 正文；读取时再截断
  metadata   TEXT NOT NULL DEFAULT '{}',   -- note_type / category / tags / relation_type
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(row_type, ref_id)
);
CREATE INDEX ix_search_row_project ON search_row(project_id);

-- 词法索引；rowid 与 search_row.id 一一对应
CREATE VIRTUAL TABLE search_fts USING fts5(
  stems,
  tokenize = 'unicode61 remove_diacritics 2'
);

-- 变更时间线
CREATE TABLE change_log (
  seq            INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id     INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  entity_id      INTEGER NOT NULL,
  operation      TEXT NOT NULL,            -- created|updated|moved|deleted
  file_path      TEXT NOT NULL,
  prev_file_path TEXT,
  checksum       TEXT,
  source         TEXT NOT NULL,            -- 'agent' | 'human' | 'watch'
  at             TEXT NOT NULL
);
```

可选（仅在启用语义检索时创建，见 §8）。这两张表需要 sqlite-vec 扩展，所以按需创建而非并入
基础 schema。向量列宽是表定义的一部分，`{dimensions}` 由 embedding 提供方测量得出：
换模型即换向量空间，此时删除重建，绝不与旧向量混用。

```sql
CREATE TABLE chunk (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  ord       INTEGER NOT NULL,
  text      TEXT NOT NULL,
  permalink TEXT,
  checksum  TEXT NOT NULL,      -- 该块对应的笔记版本，用于增量重嵌
  UNIQUE(entity_id, ord)
);
CREATE VIRTUAL TABLE chunk_vec USING vec0(
  embedding float[{dimensions}] distance_metric=cosine
);
```

**为什么有 `project_id`（v3 起）**：与 basic-memory 的隔离规则对齐——一个 entity、它拥有的
observation 与 relation、以及这些边解析到的目标，全部属于同一个项目；边不跨项目。

> 早期版本没有这一列，理由是"vault 即隔离边界"。那在只有一篇目录树时成立，但一旦 vault 里同时有
> 知识目录与工具目录（插件写的 `sessions/`、`captures/`），"vault 即项目"就让两者共用一张命名空间：
> 两处同名的笔记互相抢 `[[Title]]`，而工具目录里的检查点又必须和知识目录互相可见。项目维度把这两件事
> 分开：**命名空间按项目分，链接按项目闭合**。

**项目怎么划分**：默认规则零配置——**路径的第一段即项目**，`notes/a.md` 归 `notes`，
`work/deep/b.md` 归 `work`，vault 根目录的笔记归特殊项目 `''`。

默认规则表达不了的是"若干顶层目录本属同一个项目"。`.memory/config.toml` 因此可以合并：

```toml
[projects]
"" = ["notes", "sessions", "captures"]
```

键是项目名，值是它拥有的目录前缀；最长前缀胜出。未列出的顶层目录仍按默认规则各自成项目。
配置里指向不存在目录的条目会被忽略——它不能凭空造出一个空项目，也不该吞掉真正存在的目录。
配置损坏时退回默认规则：默认规则本身是合法的布局，损坏只该损失合并，不该阻塞索引。

**谁决定 layout**：`reindex_vault` 一次读定 layout 并在整轮里复用；逐篇重读会让一次运行中途的
配置编辑把同一项目的两篇笔记分到两个项目里。投影时由 `index/project.py` 按路径解析并写入
`project_id`——笔记无法被投影进"没有项目"的状态，因为行本身写不出来。

**插件侧**：`sessions/` 与 `captures/` 是工具目录而非知识边界，所以 `bridge.py` 在启动简报时
把 `notes`/`sessions`/`captures` 合并成一个项目，并**把这份合并写进 `config.toml`**。写而不是只
在读取时应用，是因为 layout 决定行被写进哪个项目，而那些行由 `reindex_vault` 写；只读时合并的
话，简报会按一个没有任何行归属的 project id 去过滤。显式配置永远优先。

**`ON DELETE SET NULL` 依旧成立**：删目标不删边。项目维度加在这之上而不改变它——边在项目内
保持未解析，等项目内那篇笔记被创建时再由前向引用解析接上。

**为什么 `ON DELETE SET NULL` 而不是级联删边**：删除目标实体不该抹掉源笔记里的引用。源笔记 Markdown 里那段 `[[X]]` 还在，图就必须还在，表现为"未解析"（`to_id` 为 NULL、`to_name` 保留）——这正是链接到尚未创建的笔记时的同一状态。目标重建后，前向引用解析会把它接回去。**静默丢边等于在坏链之上报告一切正常。**

---

## 6. 模块结构

严格单向依赖，方向不可逆：

```
markdown/      纯函数：字符串 → 结构化模型。不碰数据库
    ↓
store/         SQLite schema 与各 repository。只知道表，不知道业务
    ↓
index/         投影：解析结果 → 实体/观察/关系/时态/检索行
    ↓
retrieval/     查询编译与执行：FTS、向量、融合、过滤
    ↓
sync/          监听与对账
    ↓
api/           MCP 工具与 CLI（薄适配层）
```

```
src/memory/
  markdown/  parser.py  sections.py  temporal.py  render.py
  store/     schema.py  db.py
  index/     project.py  resolve.py  search.py  temporal_index.py
  retrieval/ query.py  search.py  temporal_sql.py
  vault.py   写入边界：文件 I/O + 修订守卫，调用投影
  sync/      watch.py  reconcile.py
  api/       tools.py  mcp.py
  stdio.py   非终端流的 UTF-8 约定：CLI 与 bridge 共用，stdin 用 strict 错误处理
```

关键约束：`store/` **不得** import `index/`；`markdown/` 不得 import 其他任何业务模块。这样解析器可以独立单测，投影可以独立重放。

---

## 7. 写入路径

文件优先，写入即真相。

1. **定位目标**：按路径、permalink、标题依次解析；标题命中多篇时**报歧义错，不猜**。
2. **准备**：合并 frontmatter，新笔记派生 permalink（已有笔记永不重算）。
3. **渲染**：在内存里生成最终 Markdown 字节，且只生成一次。
4. **原子落盘**：写 `*.tmp` → `fsync` → `os.replace`。同目录改名保证读者永不见半截文件。
5. **解析落盘后的字节**——不是你想写的字节。这一步是"索引与文件必然一致"的关键：写盘与解析若各自处理输入，两者迟早分歧。
6. **投影（单事务）**：upsert entity；删除并重建该实体的 observations / relations / memory_time / search_row / search_fts；记录未解析的 `to_name`。
7. **前向引用解析**：用本次新笔记的 title 与 permalink 匹配其他实体的 `to_id IS NULL` 边并接上。
8. **追加 change_log**。
9. **向量**：后台按 checksum 差异增量补，**永不阻塞写入**（语义检索是可选能力）。

并发控制：`mem_write` 接受 `expected_checksum`（来自 `mem_read`）。校验不符则拒绝，区分"版本冲突"与"笔记不存在"——**把缺失误判为冲突比反过来安全**，因为冲突可以让调用方重读重试，缺失误判会导致覆盖。

`mem_edit` 有别于 `mem_write`：它按标题定位 section，只替换该段，保留其余内容。整篇覆盖与局部编辑是两种不同意图，不能用同一个入口。

---

## 8. 检索路径

```
identifier ──► 直接寻址（path / permalink / memory:// / glob）

query ──┬──► FTS 腿 ─────────┐
        └──► 向量腿（可选）──┴──► 融合 ──► 分页
                                     ▲
        过滤 + 时态谓词 ─────────────┘（进入两条腿的 WHERE，不做后过滤）
```

**过滤与时态必须是 SQL 谓词，不能取回后再过滤**：后过滤会让分页上限失真（你只要 10 条，但为了凑够 10 条得先取不知道多少条）。

过滤器形态：等值、`null`（缺失）、列表（全包含）、操作符 `$gt/$gte/$lt/$lte/$in/$between/$contains/$exists`，嵌套用点号。

### 四个必须踩对的坑

**坑 1：时态谓词必须是非相关子查询。**

```sql
(search_row.row_type, search_row.id) IN (
  SELECT source_type, source_id FROM memory_time WHERE ...
)
```

不能写成关联 `EXISTS`。SQLite 的默认词搜索会生成按列的 `MATCH ... OR MATCH ...`；在同样的 WHERE 里加关联 `EXISTS`，SQLite 会直接拒绝执行（`unable to use function MATCH in the requested context`）。非相关 `IN` 独立求值，能与任何 FTS 形态共存，且保留 bm25 排序。

**坑 2：时态边界必须先规范化为定宽字典序。**

否则 `2026-7-1` 与 `2026-07-01` 文本比较错序。规范化之后，纯文本列的 `<` 就是时间比较。另外**日期轴与时刻轴永不互换**——互换必然凭空发明一个时区或一天中的某个时刻。

**坑 3：区间重叠的判定要重用。**

两个区间重叠 ⟺ 谁也不完全早于谁。把 `valid_at=p` 视为退化闭区间 `[p,p]`，于是"某点成立"与"区间相交"可以共用一份实现，两者**不可能漂移**。空区间直接编译成 `1 = 0`。

**坑 4：排序阶段不要读正文。**

先用 `search_fts` 拿到 id 与分数，命中集合确定后再回 `search_row` 取正文，且按上限截断（4000 字符）。basic-memory 的教训很具体：生产项目里单篇 `content_snippet` 平均 41KB，不截断时一次搜索要搬几 MB。

### 融合

用 **RRF**（倒数排名融合），不用分数加权。

理由：bm25 越低越好、余弦越高越好，尺度不可比；分数加权需要归一化和调参，而本地语料的分布会随使用漂移。RRF 只吃排名，无参数、无需归一化，两种腿的语义差异不构成风险。

### 图遍历

`mem_context` 从起点沿关系扩展。**一跳就是一层，没有乘数。** 对外 `depth` 数的是"关系跨了几步"，实现里 `level + 1` 直接就是下一层。

这能成立是因为 relation 行自己就含两端（`from_id` 与 `to_id` 同在一行）。把边存成"relation 行 → 目标行"的模型必须每跳收两层——一层找到 relation 行，一层沿它找到 entity——于是 `depth=3` 只走完 1.5 跳，用户拿到比他以为的少一半的结果。这里是 schema 简化唯一改变可观察行为的地方，改的方向是变好。

验收口径（笔记链 `a → b → c → d`，起点 `a`）：

| `depth` | 返回 |
|---|---|
| 0 | `a` |
| 1 | `a → b` |
| 2 | `a → b → c` |
| 3 | `a → b → c → d` |

**方向也是双向的。** 出边说这篇指向谁，入边说谁指向这篇——决策笔记靠入边才能浮出依赖它的工作，所以每项结果带 `direction`（`out` / `in`）。方向只影响报告，不影响计数：出边和入边都只消耗一层。未解析的边不进 `related`，单独进 `dangling`。

**两种边同表，但可以只要一种。** 作者写的 `- depends_on [[X]]` 和解析器从散文里任何 `[[X]]` 推断出的 `links_to` 进同一张表。`relation_types` 过滤让"只沿声称的语义遍历"成为可选：被排除的边在遍历之前就被丢弃，所以既不消耗一跳，也不能作为通路走到更远的笔记——遍历之后再筛会让被丢弃的边把路堵死，报出一张比请求更小的图。空集合等于不过滤，比较大小写无关。响应里回显 `relation_types`，让空图能读对：是"没有这些类型的边"，不是"根本没有边"。

**遍历在项目内闭合。** 起点笔记的 `project_id` 在整个游走过程中固定，出边与入边都只沿同一项目的 relation 行。正常情况下这只是多余的守卫——边本来就不可能指向别的项目——它的价值在于兜住旧版本写的行、手工挪动的行，以及迁移后残留的边：跟着一条这样的边走，会把调用方无权读取的笔记报进结果。

**为什么边不跨项目。** 项目是命名空间，不是权限：两个项目可以各有一篇 `[[Notes]]`，各自解析到自己的那篇。若边允许跨项目，第一个项目里的 `[[Notes]]` 就只能在两篇之间猜一个，前向引用解析也会把一条本属于别处的链接接上来。**跨项目的知识不是"看不见"，而是"不存在"**——需要两个项目互相引用时，它们是同一个项目，只是被配置拆开了。

### 看一个项目的子图

`mem_context` 回答的是"这篇笔记附近有什么"，起点是一篇笔记。要看"这个项目长什么样"是另一个问题，起点是项目本身，所以是另一个入口：

```
mem graph <project> [--connected-only] [--limit N] [--offset N] [--relation-types ...]
```

`project_subgraph()` 返回该项目全部节点与它们声明的全部边，没有种子、不游走、不限跳数：

| 字段 | 含义 |
|---|---|
| `nodes` | 项目内的全部笔记（分页后） |
| `edges` | `from_id` 与 `to_id` 都解析成功的边 |
| `dangling` | 目标不在本项目内的边（含跨项目引用与尚未创建的笔记） |
| `total_nodes` / `total_edges` | 描述**整个项目**而非当前页，用来分辨"被截断"与"本来就这么小" |
| `project` | `id` / `name` / `root_path`；未索引过的项目 `id` 为 `null` |

三条与游走一致的规矩：**边只报一次**，不镜像成入边副本——调用方要双向自己按 `to_id` 分组，镜像会让 `len(edges)` 变成真实条数的两倍；**过滤在分页之前**，`--connected-only` 先剔除孤立笔记再切页，否则一页里会塞满没有边可看的节点；**未知项目不是错误**，是一个没有笔记的项目，`nodes` 为空而不是抛异常。

---

## 9. MCP 工具面

| 工具 | 职责 |
|---|---|
| `mem_write` | 创建或整篇覆盖（`overwrite` / `expected_checksum` 守卫） |
| `mem_read` | 读取笔记，返回正文与 checksum |
| `mem_edit` | 按 section 局部替换 |
| `mem_search` | FTS / 向量 / 融合 + 过滤 + 时态 + 分页 |
| `mem_context` | 从 identifier 沿关系扩展（depth、since、relation_types） |
| `mem_graph` | 一个项目的子图：全部节点与它们之间的边（不游走） |
| `mem_recent` | 按 change_log 的时间线 |
| `mem_move` | 改路径，保 external_id，按策略处理 permalink |
| `mem_delete` | 删除；入边保留为未解析 |
| `mem_doctor` | 对账：文件 ↔ 索引 不一致项 |

工具描述里必须带行为标签（只读 / 破坏性 / 幂等），Agent 才能在不试错的情况下选对工具。

---

## 10. 不变量

实现与测试都应围绕这几条，其余都是细节：

1. **文件是真源。** 删掉 `.memory/` 后 `reindex` 必须完整恢复，且恢复结果与删除前一致。
2. **permalink 一次派生，永不静默重算。** 移动文件不改它；改了就等于断掉所有指向它的链接。
3. **`(row_type, ref_id)` 是检索行身份。** 时态子查询靠这个三元组接进检索表。
4. **索引与文件解析同一份字节。** 先落盘，再解析落盘结果。
5. **删目标保边。** `to_id` 置空、`to_name` 留存，等待前向引用解析。
6. **图在项目内闭合。** 边只连接同一项目的两篇笔记；解析、遍历、检索都在 `project_id` 内进行。
   一个项目内的 `[[Notes]]` 永远指该项目自己的那篇，不与别处同名笔记竞争。
7. **项目由路径决定，不由内容决定。** layout 在每轮索引开始时读定一次并在整轮复用。
8. **未指定项目 ≠ 匹配不到项目。** `project_ids=None` 是"全部项目"，空集合是"无结果"——
   调用方问了某个项目却拿到整个 vault，是读起来像"过滤没生效"的静默错误。
9. **原文永不规范化。** frontmatter 原样保留，包括不支持的 YAML 别名与合并键——静默丢弃作者写的字节比报错更糟。
10. **归档与索引单向隔离。** `.agents/memory/` 永不被索引；索引的存在与否永不影响归档。归档的机器状态
    （校验和、pending 轮次）只能待 `.state.json`，不得写进 Markdown——那一份要能在没有本系统的机器上被读懂。

---

## 11. 里程碑

| 阶段 | 交付 | 验收 |
|---|---|---|
| M1 | `markdown/` + `store/` + `index/project.py` + `mem_read` | 一个文件能解析成实体/观察/关系并落库；重跑结果幂等 |
| M2 | `retrieval/` FTS + 过滤 + 时态谓词 + `mem_search` | 半开区间切点测试：`valid_at=2026-07-28` 只命中 Memcached，`2026-07-01` 只命中 Redis；**同一篇笔记内的两条矛盾断言可分** |
| M3 | 写入路径全套 + `mem_write/edit/move/delete` + `change_log` | 移动后 external_id 不变、入边存活；`expected_checksum` 冲突被正确分类 |
| M4 | `sync/watch` + `reconcile` + `mem_doctor` | 手改文件后索引自动跟上；`doctor` 能检出人工制造的索引漂移 |
| M5 | 可选语义检索 + RRF 融合 | 未安装语义依赖时自动退化为纯 FTS，不报错 |

M2 的验收用例是整套设计里最容易实现错、也最能说明价值的一条：**同一篇笔记里两条互相矛盾的 `[decision]`，靠时态区间区分**。按笔记粒度过滤在这里必然失败，只有把投影下沉到单条 observation 才能答对。

---

## 12. 已知取舍

- **observation 的 permalink 不稳定**（形如 `entity/observations/{id}`，重建后可能变化）。这是投影的必然结果，故不应作为对外持久地址；持久地址只有 entity 的 permalink 与 external_id。
- **FTS 与 `search_row` 各存一份正文**，本地语料规模下可接受，省去了 contentless FTS5 的删除复杂度。
- **单一写入进程假设**。多进程并发写需要额外的文件锁；当前设计只保证单进程内的串行化与多进程下的原子改名安全。
- **无撤销**。`mem_delete` 是物理删除；需要版本历史就靠 git，而不是自建快照——这也是选择纯文本真源的直接收益。

## 13. DSH 插件侧（`plugin/`）

插件不重写记忆引擎，只把 Harness 的会话生命周期翻译成三种 vault 操作。桥接进程
（`plugin/bridge.py`）导入 `memory` 包，Host 半（`plugin/index.js`）只负责事件、超时与
失败降级。这样"文件是真源"仍由 `vault.py` 的写入边界保证，插件不会绕过原子落盘、校验和
守卫与投影。

### 触发点

| Harness 事件 | 插件动作 | 为什么是这里 |
|---|---|---|
| `agent/created` | 召回活跃任务、近期工作与一跳图上下文，`agent.inject()` 一条 `form: 'recall'` 的用户消息 | 这是创建完成、第一步尚未开始的位置；`inject` 不加唤醒，正好作为背景上下文进入下一次 pre-step |
| `agent/turn-stopping` | 追加本轮检查点到 `sessions/<id>.md` | 事件在轮次边界提交前被 await，写入落在"旧对话即将不再变化"之后 |
| `compaction/start` | 同步复制当前 surface，再异步追加压缩前快照 | `compaction/start` 是压缩锁的起点，此时旧 surface 仍完整；复制先于摘要发生，写入不必与替换竞速 |
| `user/message` 以“记住”开头 | 写 `captures/remember-*.md` | 显式指令是最可靠的捕获信号；只写“记住”时回退到上一条助手回复 |

### 四个设计判断

1. **检查点按会话聚合，而不是每轮一个文件。** 下一次会话只需要读一篇笔记就能恢复"质感"；
   追加通过 `expected_checksum` 做乐观并发，冲突重读重试，人改过笔记不会被静默覆盖。
   每节末尾的 `<!-- dsh-memory-local:seq=N -->` 让同一日志位置的重复捕获幂等，进程重启也成立。
2. **压缩捕获先复制后写入。** `session/event` 是同步发布；在回调返回前把消息文本取出来，
   压缩随后替换 surface 也不会丢内容。异步写入失败只影响这一篇笔记。
3. **简报有身份。** 注入消息带 `source.kind = 'memory-local'` 与 `form: 'recall'`；
   恢复会话时若它仍在可见 surface 上就不重复注入，若已被压缩遮蔽则允许补回。
4. **写入降级而不是阻塞会话。** `turn-stopping` 等待写入，但有 `writeTimeoutMs` 上限；
   Python 缺失、超时或 vault 损坏都只产生警告。记忆是增强，不是会话的前置条件。

### 召回口径

活跃任务 = 具有 `goal/task/next/todo/open` 观察的笔记，或 `type: task|plan` 的笔记；
frontmatter `status` 或最后一条 `[status]/[state]` 观察为 done/完成/关闭/取消/归档时排除。
近期工作读 `change_log`，默认隐藏 `sessions/`——检查点是插件自己的账本；`captures/`
保留在近期工作中，因为“记住…”是用户显式要求留下的记忆，下次会话必须看得见。否则插件自己的
检查点会把真正的近期工作挤出简报。最新的 `type: session` 检查点另列进“会话连续性”小节，
让下一次会话知道该先读哪一篇来恢复“质感”。图上下文只对前三个活跃任务做一跳扩展，并单列悬空引用。

### 设置页

设置页挂在 `settings.section`，由一个 Host Remote 服务（`memoryLocalSettings`）和一个纯浏览器
模块组成。Host 侧的方法仍是 JSON 薄层：`list-notes` / `graph` / `overview` / `read-note` /
`write` / `delete` 都走 `bridge.py`，因此 UI 与 CLI、MCP 共用同一套写入边界和校验和守卫。

- **记忆**：列表 + 点击条目打开的独立弹窗编辑器 + 删除。记忆只由 Agent 与归档流水线写入，页面不提供手动新建。弹窗只显示正文，frontmatter 由
  `note_write` 原样保留；保存时带 `expected_checksum`，冲突会显示而不是覆盖。
- **图谱**：节点 = 笔记，边 = 显式 relation。进入标签页即重读当前图；"刷新索引并重绘"先 `reindex` 再重读。
  布局在浏览器内做确定性的分层圆环，不引入图形库。
- **用户画像**：vault 根目录的 `user.md`。存在时系统提示词增加一条"需要了解用户时读取它"的
  指针——画像本身不自动塞进提示词，保持"用户手动维护、Agent 按需读取"的边界。
- **自定义指令**：vault 根目录的 `instructions.md`。Host 注册一个
  `memory-local:instructions` 系统提示词 section（order 700，`interpolate: false`），文本函数
  读取内存缓存；设置页保存后更新缓存，下一次模型请求即可见。只注册 section，不替换
  `system-prompt/assemble`。

Host 侧动态从运行中的 DSH 安装解析 Typert 协议包。profile 安装的 bundle 不能假设
`node_modules/@deepseek-ai` 在自己旁边；安装根目录也不一定在环境变量里，因此按
`DSH_INSTALL_DIR` → `process.resourcesPath` → `execPath` 的顺序找锚点。找不到时设置页缺席，
钩子不受影响。

### 已知边界

- 插件不启动 `mem watch`；手工改文件在插件激活时靠一次增量 `reindex` 收敛。
- 不复制 MCP 工具面；需要模型显式检索/写入时另挂 `mem mcp`。
- 单写入进程假设仍然成立；插件与 CLI 并发写同一笔记时依赖校验和冲突重试，而不是文件锁。
- 检查点写入会延长轮次关闭的最坏时间（以 `writeTimeoutMs` 为界），这是"强制写入"的代价。

---

## 14. 项目内记忆归档（`<project>/.agents/memory/`）

第二处落盘位置。它不是 vault 的镜像，也不是索引的输入，而是一份**跟着项目走的纯文本记忆**：
项目迁移到没有本系统的机器、记忆数据库丢失之后，下一个 Agent 靠读它了解这个项目。

读者决定一切。`sessions/<id>.md` 的读者是本插件（下一次会话恢复"质感"），可以带 seq 注释与
checksum；归档的读者是**一个不知道我们存在的 Agent**，因此它必须零依赖可读、可发现、可自我说明。

### 目录与文件

```
<project>/
  .agents/
    README.md            ← 这是什么、怎么读、建议加 .gitignore
    memory/
      project.md         ← 滚动综合：项目当前真相。迁移时唯一必读的一篇
      yyyy-mm-dd.md      ← 按天归档，当天所有会话都在同一份里
      .state.json        ← 合并水位（project.md 上次合并的日期）。可删
      .pending.jsonl     ← 待合并轮次，只追加。可删
      .history/          ← "上一版"快照：每会话每天一份 + project.md 每天一份。可删
```

- 日期取**会话开始日**（本地时区）；跨零点的会话整体归入开始日，不在两天里劈成两半。
- 日文件内以 `# <sessionId>` 分段（一级标题）。同日不同会话互不覆盖；同日同会话是**重写该段**，不是追加。
  一级而不是二级：段内正文自带 `## Decisions` 这类标题，同级分隔会把它们当成另一个会话。
- `project.md` 是唯一跨会话、跨天的文档，作用域是整个项目。
- `.state.json` / `.pending.jsonl` / `.history/` 是机器状态：删掉只丢"增量"和"撤销"，不丢任何内容。
- **校验和不落盘。** 文件是真源，每次合并从磁盘读，所以 `.state.json` 只剩一个日期水位；把它做成
  校验和账本就会多出一份可以和磁盘不一致的真源。
- 实现落在 `src/memory/archive/`：`document`（分段替换）、`paths`（布局与保留策略）、`pending`
  （崩溃日志）、`writer`（会话段：守卫 + 快照 + 落盘）、`project`（每日折叠与冷启动）、`state`
  （水位）、`readme`（`.agents/README.md` 指针，写一次不再覆盖）。这一层不调用模型。
- 插件通过 `bridge.py` 的三个命令使用它：`archive-append`（记一轮）、`archive-context`（一次往返
  拿到"要改的段 + 待合并轮次 + 摘要与 checksum"）、`archive-merge`（落段、按 `watermark` 清日志、
  折叠 `project.md`）。这是桥接口上第一批**不需要 `--vault`**的命令：归档属于项目，不属于 vault，
  因此也不会顺手创建一个空 vault。

**两个作用域，两种节奏**——这是刻意的，不要统一：

| 作用域 | 合并频率 | 重写前快照 |
|---|---|---|
| 会话段 | 每次 flush（空闲去抖 / 轮次上限 / dispose） | `.history/<yyyy-mm-dd>.<sessionId>.md`，每次覆盖 |
| `project.md` | 每个本地日期一次，由当天第一次成功合并触发 | `.history/project.<yyyy-mm-dd>.md`，每天覆盖 |

- 快照按"会话 × 天"命名，保存的始终是**该会话当天上一版**：撤销深度是 1，不是无限。按 mtime 保留最新
  10 份。副作用要认：一个忙碌的日子超过 10 个会话，就会把其他日期的快照挤掉。
- `project.md` 每天一次的滞后有兜底：当天 09:00 的决策要到次日第一次合并才进 `project.md`，在这之前它
  只存在于日文件——而日文件本身就是可读的。代价是"要多读一篇"，不是"信息丢了"。
- 冷启动例外：项目**第一次**合并时立刻建 `project.md`，否则第一天就迁移会看到一个空文件。

### 内容规范

纯 Markdown + 标准 frontmatter（`title` / `type` / `created` / `modified` / `tags`）。不引入本插件私有
字段、不写 seq 注释、不内联校验和。一个只能用 `cat` 的 Agent 必须能完整读懂它。

记录六类：**决策**及其理由、**被否决的备选**（和为什么否决）、**约束与坑**、**当前状态**、**下一步**。

不记录：逐条消息、工具输出、试探过程、被自己推翻的中间结论。判据是一句话——这条内容在三个月后
还有约束力吗？没有就不写。

### 合并语义：更新而非追加

一次合并的输入 = 该作用域**现有段落** + 自上次合并以来的 pending 轮次；输出是**整段替换**，不是新节。

- 保留仍然有效的决策；被取代的决策**就地替换**；过时的上下文**删除**。
- 日文件的作用域 = 一个会话段；`project.md` 的作用域 = 整个项目，它是**跨天矛盾的唯一裁决点**——
  "用 Redis" 到 "改用 Memcached" 在 `project.md` 里是在原处改掉，而不是两个日期各留一条让读者自己排先后。
- 合并是有损写入。失败不降级：旁路模型不可用、超时、输出不合规 → 保留 pending、保留旧段落。
  绝不写半成品，绝不用更差的输出覆盖已合并的内容。

### 触发

| 条件 | 动作 |
|---|---|
| `agent/turn-stopping` | 标脏，并把本轮**确定性**写入 pending 草稿（无模型、无网络） |
| 空闲 3–10 分钟且脏，或累计 ≥8 轮 / ≥8k token | 合并该会话段；若本地日期还没合并过 `project.md`，顺带合并它 |
| 插件 `disposed` | 尽力 flush 一次，有时间上限 |
| 同项目下次 `agent/created` | 补合上次残留的 pending |

空闲只是**合并的触发点**，不是"会话结束"——用户吃饭回来接着聊是同一会话，而"安静"不是可观测状态。
pending 草稿是崩溃安全的唯一保障：进程被杀、机器睡眠只损失"还没合并"，不损失内容。它同时补上另一个
缺口——压缩之后的会话模型看不到早段决策，草稿里还在。

`project.md` 每天一次的输入是**上一版 `project.md` + 尚未折入的日文件**，不重读全部历史，因此每项目每天
恒定一次模型调用，不随项目寿命增长。

### 旁路模型

专用 provider / baseURL / model / key，与会话模型分离。不只是"不分散会话模型的注意力"：压缩后会话
模型已经看不到早段，让它总结会**系统性地丢掉最早、也最可能是根因的那几条**。旁路模型读完整轮次，才有
能力判断"哪条已被取代"。

- **模型由用户在设置页选**，不写死在配置里。下拉列表读 DSH 已加载的目录
  （`ctx.llm.listProviders()` / `listModels()`）；"自定义"是两条不同的调用路线：给 provider id
  就走 DSH 已注册的适配器（凭证由 DSH 管），给 base URL + API key 就直接打 OpenAI 兼容接口。
  两条都不给会被拒绝——否则会存下一条没有任何代码能调用的记录。一个未配置的 provider 列不出模型
  时只报它自己，不拖空整个下拉列表；完全没有 `llm` 服务时（headless 组合）明说"无法列出"。
- **key 只进不出**。存在 `.memory/plugin.json`，页面只拿得到 `has_api_key` 与末四位；空输入表示
  "不修改"，否则每次改模型 ID 都会静默丢掉凭证。也支持填 `$ENV_NAME`，调用时从环境变量读。
- 选择存在 `vault/.memory/plugin.json`，不是笔记：它属于机器状态，做成笔记就会被索引、被召回、
  出现在图谱里——三条都不成立。
- key 存在 DSH 设置里，不进 `.agents/`，不进日志。

- 输入有界：现有段落 + 新轮次超限时先分段蒸馏再合并，成本不随会话长度无上限增长。
- 输出有界：六类、每组条数设上限，否则每次合并都膨胀一点，几周后不可读。
- key 存在 DSH 设置里，不进 `.agents/`，不进日志。

### 已知取舍

- **不做脱敏。** 归档会把路径、内网地址、凭据原文一起跟项目拷到陌生机器上。这是明确接受的风险，换取的
  是写入不会因为误判"这行像 token"而被拒。
- **不进 git。** `.history/` 是唯一撤销手段——会话段每会话每天一版、`project.md` 每天一版，撤销深度是 1。
  靠它兜底有损写入，所以 `.history` 不可省。风险在于任何人一次 `git add -A` 就会把"不进 git"静默作废——
  `README.md` 里写明建议加一行 `.gitignore`，但插件不代改别人的仓库。
- **日期分片让跨天矛盾只能由 `project.md` 裁决。** `project.md` 一旦落后，读者就会看到互相冲突的两天。
  这是分片换来的代价，不是缺陷。
- **归档不参与召回。** 本插件不读它、不索引它，因此它对当前会话毫无帮助；它的全部价值在下一次迁移。

### 当前状态

已落地：`src/memory/archive/`（分段替换、崩溃日志、每日折叠、指针文件）、桥的三个命令、
客户端的三个方法、`turn-stopping` 上的**入队**（`archiveEnabled`）、设置页的侧写模型选择与
「立即合并」、`plugin/merge.mjs` + `scripts/merge-once.mjs` 的手动合并，以及
`plugin/archive-scheduler.mjs` 的**自动合并**：空闲 `archiveIdleMs` 后合并，或累计
`archiveMaxTurns` 轮直接合并，插件 dispose 时尽力刷一次；下次会话启动时补合**早于今天**且最多
两个残留会话（会话启动必须便宜，这是补救不是日常）。

`archiveEnabled` 是三值的：`true` / `false` 是明确指令，未设置时（默认）跟着"是否已选侧写模型"
走。一值默认关会把用户带到"模型配好了、项目目录却是空的"这种状态，而屏幕上什么都不说——这个坑
踩过一次，所以默认值改成了跟随意图。

未落地：无。自动合并已经接上，剩下的都是调参与观察。

手动链路已在真实项目上跑通并被验证过：入队 → 合并出会话段 → 折叠摘要 → 强制重合并修复 →
摘要跟着重折。三个由此暴露并修掉的缺陷记在这里，因为它们是设计缺口而不是笔误：

1. **截断被当成成功。** `max-tokens` 结束时把半句话写进记忆，读起来像结论。现在截断即失败，
   pending 保留，`archiveMaxTokens` 给足预算。
2. **修复够不到摘要。** 会话段换了，摘要还留着旧措辞，于是两篇互相矛盾。`force` 现在一路透传到
   摘要，修复时一起重折。
3. **摘要提示词缺"不写过程度量"这条。** 会话段的规则不会自动作用于摘要——两段提示词要各自写全。
