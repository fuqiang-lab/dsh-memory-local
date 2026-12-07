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
| `project_id` 贯穿全表 | **删除** | 一个 vault（根目录 + 一个 DB）就是全部隔离边界 |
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
| `` `[[X]]` `` / `\[[X]]` | 不是 relation（代码里的、转义的链接是"关于链接的散文"） |
| `- @kind[..)` 前缀 | 该 observation/relation 的时态限定 |

**块级结构由 Markdown 解析器给出，行正则只负责语法。** 同一个 `- [cat] x` 在列表里是事实、在围栏或四空格缩进下是代码样例、在 blockquote 里是 callout 外壳；没有任何行形状能区分这三种情况，之前的近似做法正是从缩进代码里造出 observation、把 `- [>]` 当成 category 的来源。因此 `memory.markdown.parser` 用 markdown-it-py 取块结构（`_blocks()` 只认 `inline` 块），再用本模块的语法读它；缩进代码、围栏、HTML 块、标题根本不会进入语法。

两条随之而来的精度规则：**行内代码与转义**在扫描 wiki 链接时按 CommonMark 的定界符规则掩码，嵌套的 `[[Outer [[Inner]]]]` 按深度配对（得一个目标，不是截断的半个）；**context 用平衡括号反向扫描**，`(see (a) note)` 是一个 context。跨行折行的列表项合成一条 observation——软换行是排版，不是两个事实。

有序列表（`1. [cat] x`）**不**算 observation：枚举不是本 vault 的断言语法，收进来是没人要求的行为变更。

**时态限定符**：五种 kind —— `effective` / `valid` / `occurred` / `due` / `mentioned`，缺省 `valid`。区间用半开数学记号 `[a,b)`。故意**不提供** `recorded`：记录时间由系统生成，不由作者书写。

解析必须克制：`@` 在散文里极多（邮箱、`@todo:`、handle）。只识别三种形态——紧跟范围字面量的平衡括号组、引号包裹的日期、`@kind:token`。**未知 kind 报错而非静默忽略**。

**限定符只在读得懂时才被剥离。** 形态匹配、但内容读不成时间的那一段（`@asserted:2026-06-10`、`@effective[日期,瞬时Z)`、`@occurred:"June 10, 2026"`）**留在 content 里原样不动**，同时写一条带行号的 warning。理由：那段文字只存在于 content 一处，剥掉就永久消失，而区间本来也生不出来——用一份静默的信息损失换零收益。留在原处还意味着它仍可全文检索、仍可被 `note_read` 读回、作者能看见自己写错了什么。`[b,a)` 这类反向区间不在此列：它读得懂，只是不含任何时刻，作为空区间入库。

---

## 5. 数据模型（SQLite）

时间一律存**定宽 UTC 字典序字符串** `2026-07-27T00:00:00.000000Z`，于是文本 `<`/`>` 即时间比较，两端都不需要类型化日期绑定。

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- 一个 Markdown 文件 = 一行
CREATE TABLE entity (
  id          INTEGER PRIMARY KEY,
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

-- 分类断言，归属唯一源实体
CREATE TABLE observation (
  id        INTEGER PRIMARY KEY,
  entity_id INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  ord       INTEGER NOT NULL,              -- 文件中出现序号，保证稳定排序
  category  TEXT NOT NULL,
  content   TEXT NOT NULL,
  context   TEXT,
  tags      TEXT NOT NULL DEFAULT '[]',
  UNIQUE(entity_id, ord)
);

-- 有向边；目标消失时保边不保点
CREATE TABLE relation (
  id            INTEGER PRIMARY KEY,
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
CREATE INDEX ix_time_join ON memory_time(source_type, source_id);

-- 检索行：三种类型同表，(row_type, ref_id) 是其身份
CREATE TABLE search_row (
  id         INTEGER PRIMARY KEY,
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

-- 词法索引；rowid 与 search_row.id 一一对应
CREATE VIRTUAL TABLE search_fts USING fts5(
  stems,
  tokenize = 'unicode61 remove_diacritics 2'
);

-- 变更时间线
CREATE TABLE change_log (
  seq            INTEGER PRIMARY KEY AUTOINCREMENT,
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

**为什么没有 `project_id`**：vault 即隔离边界。需要多套记忆就开多个 vault，用不同根目录和不同 `index.db`，而不是在每张表加一列再处处过滤——后者是所有查询的负担，只为支撑一个本地用不到的场景。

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

---

## 9. MCP 工具面

| 工具 | 职责 |
|---|---|
| `mem_write` | 创建或整篇覆盖（`overwrite` / `expected_checksum` 守卫） |
| `mem_read` | 读取笔记，返回正文与 checksum |
| `mem_edit` | 按 section 局部替换 |
| `mem_search` | FTS / 向量 / 融合 + 过滤 + 时态 + 分页 |
| `mem_context` | 从 identifier 沿关系扩展（depth、since、relation_types） |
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
6. **原文永不规范化。** frontmatter 原样保留，包括不支持的 YAML 别名与合并键——静默丢弃作者写的字节比报错更糟。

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

- **记忆**：列表 + 点击条目/新建记忆打开的独立弹窗编辑器 + 删除。弹窗只显示正文，frontmatter 由
  `note_write` 原样保留；保存时带 `expected_checksum`，冲突会显示而不是覆盖。
- **图谱**：节点 = 笔记，边 = 显式 relation。普通刷新只重读图；"刷新图谱"先 `reindex` 再重读。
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
