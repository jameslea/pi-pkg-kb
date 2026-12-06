# 使用说明

pi-pkg-kb 是 Pi 的扩展知识库：它把 npm 上带 `pi-package` 关键字的包同步到本地，按门槛分成 **verified**（可信）和 **quarantined**（隔离区），并提供关键词 + 语义混合检索，让 agent 在当前工具不够用时找到合适的扩展。

**它只推荐，不安装。** 安装命令由你确认后自己执行。

---

## 0. 快速开始（3 步）

1. 确认扩展目录在 `~/.pi/agent/extensions/pi-pkg-kb`（pi 会自动发现），启动 pi。
2. 第一次使用：在 pi 里执行 `/pkg-kb quick`（几分钟建出可用索引），或命令行 `python3 kb.py bootstrap`。
3. 直接问需求即可，例如「找找能让 agent 记住上次会话的扩展」。agent 会调用 `search_pi_packages`。

出问题就先跑 `/pkg-kb doctor`，它会逐项检查并给出处理办法。

---

## 1. 准备：第三方依赖

**本项目只维护代码**，不附带模型文件、索引库或任何二进制。所有第三方依赖都用命令获取：

| 依赖 | 是否必需 | 获取方式 |
|---|---|---|
| Python 3.10+（含 FTS5 的 SQLite） | 必需 | 系统包管理器 / pyenv / brew |
| pi 1.8+ | 必需 | 已有 |
| embedding 模型 | 可选 | LM Studio 加载、llama-server 跑 GGUF、或 Ollama；见下方命令 |
| 索引数据 | 自动生成 | `scripts/setup.sh index` 或 `kb.py bootstrap` |

一条命令检查并准备：

```bash
scripts/setup.sh check        # 检查 python / FTS5 / 词典 / embedding / 索引
scripts/setup.sh embedding    # 确保 embedding 后端可用（会尝试 lms load）
scripts/setup.sh index        # 首次快速建库（几分钟）
scripts/setup.sh all          # 以上全部
```

embedding 模型的三种获取方式（任选其一，**不要把模型文件放进本仓库**）：

```bash
# 1) LM Studio（默认配置）
lms get <huggingface 模型地址> --gguf -y     # 下载
lms load text-embedding-embeddinggemma-300m   # 加载

# 2) llama-server 跑 GGUF
scripts/setup.sh llama-server /path/to/model.gguf 8081
#   然后把 config.json 的 embedding_backends 指向 http://127.0.0.1:8081/v1

# 3) Ollama
ollama pull nomic-embed-text
#   然后把 embedding_backends 指向 http://localhost:11434/v1
```

换模型后必须重建向量：`python3 kb.py embed`。

> 备注：`bge-m3` 曾用于对比评测（中文/英文均不优于 EmbeddingGemma），已删除，不随项目分发。

## 2. 安装与启用

### 本机（当前方式）

扩展目录 `~/.pi/agent/extensions/pi-pkg-kb` 会被 pi 自动发现，无需改配置。启动 pi 后：

- 工具 `search_pi_packages` 自动注册
- 命令 `/pkg-kb` 可用
- 启动时如果索引过期，会在后台自动同步

改完代码或配置后，在 pi 里执行 `/reload`。

### 别的机器

```bash
pi install git:github.com/jameslea/pi-pkg-kb      # 私有仓库需要 SSH 或 gh 认证
```

仓库带 `package.json`（含 `pi.extensions` 清单），脚本路径会相对扩展文件自动解析，一般不需要额外配置。需要覆盖时用环境变量：

```bash
export PI_PKG_KB_SCRIPT=/path/to/pi-pkg-kb/kb.py   # kb.py 路径
export PI_PKG_KB_PYTHON=/usr/local/bin/python3.12  # Python 解释器
export PI_PKG_KB_DIR=/path/to/index                 # 索引库目录
```

索引库默认在 `~/.pi/agent/pkg-kb/`（不在仓库里），新机器上第一次要建索引：

```bash
python3 /path/to/pi-pkg-kb/kb.py bootstrap   # 快速：几分钟，只抓可能转正的包
python3 /path/to/pi-pkg-kb/kb.py all         # 完整：补齐全部下载量与信任信号
```

## 3. 在 pi 里使用

### 让 agent 自己找

直接说需求即可，agent 会在工具不够用时调用 `search_pi_packages`：

> 我想让 agent 能记住上次会话的内容，找找有什么扩展

工具描述里要求 agent **用英文描述能力**再查（包元数据是英文的）；中文直查也可用，但长尾词靠词典覆盖。

### 工具 `search_pi_packages`

| 参数 | 类型 | 说明 |
|---|---|---|
| `query` | string | 能力或任务的英文描述，如 `browser automation` |
| `limit` | number? | 返回条数，默认 8 |
| `include_unverified` | boolean? | 是否也返回隔离区的包（默认 false） |

返回示例：

```
扩展知识库（数据截至 2026-12-06T11:34:54+00:00；verified 431 / 共 5276 条）
查询: 'browser automation' — 命中 3 条

1. pire-browser@0.2.35  ✓verified  匹配: 关键词+语义
   Cross-platform Pi extension and Firefox bridge for local browser automation
   类型 extensions/skills | 月下载 1748 | 发布 187 天前 | 仓库 https://github.com/ryenwang/pire-browser
   安装: pi install npm:pire-browser
   风险: 含 install 脚本

仅推荐，不安装。安装前请审查源码，并由用户确认后自行执行 pi install。
```

怎么读结果：

- `✓verified` / `⚠unverified`：是否通过全部门槛
- `匹配`：这条是靠关键词、语义，还是两者都命中
- `类型`：包提供的资源类型（extensions / skills / prompts / themes）
- `风险`：新包、低下载、无 manifest、无仓库、含 install 脚本、无 provenance
- `未通过门槛`：隔离区包会写明原因
- 顶部的 `注意:` 行：本次查询的降级或改写说明（例如语义检索不可用）

### 命令 `/pkg-kb`

```
/pkg-kb status          # 数量、各数据时间、是否待刷新、是否在同步
/pkg-kb doctor          # 环境自检：python / FTS5 / 索引 / 新鲜度 / 锁 / embedding / 中文词典
/pkg-kb quick           # 后台快速建库（首次用，几分钟）
/pkg-kb sync            # 后台完整同步
/pkg-kb pin <包名>      # 固定某个包：即使没过门槛也保持可见
/pkg-kb unpin <包名>
```

索引为空或过期时，pi 启动会自动在后台同步；`search_pi_packages` 也会在结果开头说明「索引为空/待刷新，已在后台同步」。

`pin` 适合你已经审查过、信任但没达到门槛的包。`kb.py all` 还会自动把 `~/.pi/agent/settings.json` 里已安装的包标成 pinned。

## 4. 命令行使用

```bash
cd ~/.pi/agent/extensions/pi-pkg-kb

python3 kb.py status                                  # JSON：数量、新鲜度、最近同步
python3 kb.py search --query "browser automation"     # 检索
python3 kb.py search --query "记忆" --limit 3          # 中文也可以
python3 kb.py search --query "..." --include-unverified --json
python3 kb.py all                                     # 全流程：pin → 元数据 → 下载量 → 信任信号 → 评估 → 嵌入
python3 kb.py all --quick                             # 同上，但下载量只抓可能转正的包
python3 kb.py bootstrap                               # 首次快速建库（等价于 all --quick）
python3 kb.py doctor                                  # 环境自检（--json 输出结构化结果）
python3 kb.py metadata                                # 只同步包元数据
python3 kb.py downloads --workers 1 --sleep 0.25      # 只同步下载量（限流时调小）
python3 kb.py trust --limit 200                       # 只补信任信号
python3 kb.py evaluate                                # 只重算门槛（纯本地）
python3 kb.py embed                                   # 只重建/补齐向量
python3 kb.py pin <包名> / unpin <包名> / pin-installed
```

`--json` 输出结构：

```json
{
  "results": [ { "name": "...", "status": "verified", "match": "关键词+语义", "risk_flags": [], "install": "pi install npm:..." } ],
  "notes": [],
  "semantic": { "available": true, "backend": "lm-studio" }
}
```

## 5. 配置（`config.json`）

### 门槛与新鲜度

| 键 | 默认 | 说明 |
|---|---|---|
| `min_age_days` | 90 | 发布天数门槛（用 packument 的 `time.created`） |
| `min_downloads_month` | 500 | 月下载门槛 |
| `require_pi_manifest` | true | 必须有 `pi` manifest |
| `require_repo` | true | 必须有公开仓库 |
| `not_seen_days` | 14 | 超过这么多天没在搜索结果出现就降级 |
| `metadata_ttl_hours` | 24 | 元数据刷新周期 |
| `downloads_ttl_days` | 7 | 下载量刷新周期 |
| `trust_ttl_days` | 30 | 信任信号刷新周期 |
| `downloads_max_per_run` | 1500 | 单次下载量同步上限（防限流） |

### 检索

| 键 | 默认 | 说明 |
|---|---|---|
| `text_weight` / `semantic_weight` | 0.4 / 0.6 | 关键词与语义的权重 |
| `idf_lexical_weight` | 0.6 | 稀有词 IDF 覆盖率在关键词分里的权重 |
| `download_prior` | 0.0 | 下载量排序先验（0 表示不用） |
| `pi_specific_boost` / `generic_penalty` | 1.15 / 0.85 | pi 专用包加权、通用工具降权 |
| `search_default_limit` | 8 | 默认返回条数 |
| `max_unverified_results` | 5 | 隔离区最多返回条数 |

### 语义向量

| 键 | 默认 | 说明 |
|---|---|---|
| `embedding_backends` | LM Studio + `text-embedding-embeddinggemma-300m` | 按顺序尝试；全部失败才降级 |
| `embedding_doc_prefix` / `embedding_query_prefix` | gemma 任务前缀 | 换模型时要一起改 |
| `embed_statuses` | `["verified"]` | 哪些状态要建向量 |
| `embed_age_days` | 90 | 年龄达标的隔离区包也建向量（供 `include_unverified` 用） |
| `embedding_batch` | 32 | 每批条数 |

换 embedding 模型后必须重跑 `python3 kb.py embed`（哈希含模型名，会自动全量重建）。查询只会用与索引向量同模型的后端。

### 中文

| 键 | 默认 | 说明 |
|---|---|---|
| `zh_terms_file` | `zh_en_terms.json` | 中文能力词 → 英文检索词，可直接编辑 |
| `zh_dictionary_mode` | `fts` | `fts`：扩展词只给关键词；`both`：也给向量；`off`：不用 |
| `rewrite.enabled` | false | 词典未命中时用本地 chat 模型改写查询（慢，约 9 秒） |
| `rewrite.base_url` / `model` / `max_tokens` / `timeout` / `max_queries` | LM Studio + gemma-4-e4b | 改写用的 chat 后端 |

中文查询效果不好时，先看结果顶部的 `注意:` 行：是没命中词典、还是改写失败。补 `zh_en_terms.json` 通常最有效。

## 6. 数据与文件

| 路径 | 内容 |
|---|---|
| `~/.pi/agent/pkg-kb/packages.sqlite` | 索引库：`packages`、`package_fts`、`embeddings`、`status_audit`、`sync_runs`、`meta` |
| `~/.pi/agent/pkg-kb/sync.lock` | 同步互斥锁 |
| `~/.pi/agent/pkg-kb/*.log` | 同步日志 |
| `docs/LOCAL_ENV.md` | 本机环境记录（已被 git 忽略，不推送） |

环境变量：`PI_PKG_KB_DIR`（索引目录）、`PI_PKG_KB_CONFIG`（配置文件）、`PI_PKG_KB_SCRIPT`（`kb.py` 路径）、`PI_PKG_KB_PYTHON`（解释器）。

## 7. 同步机制

- pi 启动时检查新鲜度，过期就在后台跑 `kb.py all`，不阻塞会话。
- 所有写库命令用文件锁，并发时后来的会直接跳过（日志里有“已有同步在运行”）。
- 同步失败保留上一次快照，索引继续可用。
- 转正/降级写入 `status_audit`，可追溯。
- 元数据必须全量重扫（npm 搜索接口约 5250 条后开始重复）；下载量的 scoped 包只能单查，容易被限流（429），所以放慢并支持断点续跑。

## 8. 评测与调参

```bash
python3 scripts/eval_ranking.py                    # 英文 10 条
python3 scripts/eval_ranking.py --zh               # 中文 10 条（不翻译直接查）
python3 scripts/eval_ranking.py --full             # 英文 30 条
python3 scripts/eval_ranking.py --full --zh --show-weak   # 中文 30 条，只列弱项
python3 scripts/eval_ranking.py --grid             # download_prior × pi_specific 网格
python3 scripts/eval_ranking.py --show             # 打印每条查询前 5 名
```

指标：hit@3 / hit@5（期望片段命中比例）与 MRR；相关性按「包名 + 描述」判定。查询集在 `scripts/eval_ranking.py` 与 `scripts/eval_queries.json`，可以换成你自己常问的句子。

当前基准：英文 30 条 hit@3 0.619 / hit@5 0.729 / MRR 0.886；中文 30 条 0.658 / 0.735 / 0.933。

**改权重前先跑基准**，样本小（30 条）时 1–2 个片段的差异属于噪声。

## 9. 排错

| 现象 | 处理 |
|---|---|
| 扩展没加载 | 看启动报错；`pi -ne` 可临时禁用全部扩展；修好后 `/reload` |
| 工具报「未找到可用的 Python」 | 安装 Python 3.10+，或用 `PI_PKG_KB_PYTHON` 指定解释器；`/pkg-kb doctor` 会确认 |
| 新机器搜不到任何包 | 索引为空：运行 `/pkg-kb quick` 或 `python3 kb.py bootstrap` |
| 结果里写“语义检索不可用” | LM Studio 没跑或没加载 embedding 模型；会自动退化为纯关键词，也可检查 `embedding_backends` |
| 换了 embedding 模型后语义结果乱 | 跑 `python3 kb.py embed` 重建向量 |
| 中文查询不准 | 看 `注意:` 行；补 `zh_en_terms.json`；或打开 `rewrite.enabled` |
| 一直显示“已有同步在运行” | 有同步在跑或锁文件残留；确认没有 `kb.py` 进程后删除 `~/.pi/agent/pkg-kb/sync.lock` |
| 下载量同步大量 429 | 用 `--workers 1 --sleep 0.25`，并靠 `downloads_max_per_run` 限流；任务可断点续跑 |
| `database is locked` | 同步在写库；等它结束，或重试（已设 30 秒 busy timeout） |
| 想要某个未过门槛的包一直可见 | `/pkg-kb pin <包名>` |

## 10. 安全约定

- 工具只返回信息和 `pi install` 命令，**绝不执行安装**。
- 隔离区结果默认不返回；显式返回时带风险标记，应视为不可信。
- 扩展代码会在 pi 进程内执行，安装前请审查源码（结果里带仓库地址）。
- 门槛是启发式筛选，不等于安全审计：`含 install 脚本`、`无 provenance` 等标记值得多看一眼。
