# pi-pkg-kb：Pi 扩展知识库

让 agent 能按任务找到合适的 Pi 扩展（extension / skill / theme / prompt），并且只推荐、不安装。

完整使用说明见 [docs/USAGE.md](docs/USAGE.md)（安装、工具与命令、CLI、配置项、排错）。项目记录见 [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md)。编程场景可用扩展与缺口盘点见 [docs/PROGRAMMING.md](docs/PROGRAMMING.md)。

## 组成

| 文件 | 作用 |
|---|---|
| `index.ts` | pi 扩展：工具 `search_pi_packages`、命令 `/pkg-kb`（status/doctor/sync/quick/pin）、启动时惰性刷新与空索引自举 |
| `package.json` | pi 包清单（`pi.extensions`），支持 `pi install git:...` |
| `kb.py` | 同步、评估、检索的命令行（仅用 Python 标准库 + SQLite FTS5） |
| `config.json` | 门槛、刷新周期、检索权重、embedding 与改写配置 |
| `zh_en_terms.json` | 中文能力词 → 英文检索词（可直接编辑） |
| `tests/test_kb.py` | 离线测试（临时库 + 替换抓取函数，不联网） |
| `scripts/eval_ranking.py` | 排序基准与权重调优 |
| `scripts/setup.sh` | 第三方依赖准备：环境检查、确保 embedding 后端、首次建库 |

索引库默认在 `~/.pi/agent/pkg-kb/packages.sqlite`，日志在同目录 `sync.log`。

## 数据来源

- 包元数据：npm registry 搜索接口 `keywords:pi-package`，分页 250 条，去重并在连续两页无新增时停止（该接口约 5250 条后开始重复）。
- 下载量：`api.npmjs.org/downloads/point/last-month`。批量接口不支持 scoped 包，scoped 只能单查。
- 信任信号：packument 里的 `pi` manifest、`repository`、install 脚本、`dist.attestations`（provenance）、maintainers、`time.created`、README 摘要。

## 门槛（config.json）

默认进入 verified 需要同时满足：

- 发布 ≥90 天（用 packument 的 `time.created`，没有时退回搜索结果里的发布时间）
- 月下载 ≥500
- 有 `pi` manifest
- 有公开仓库
- 最近 14 天内仍在搜索结果中出现

其余全部进 quarantined（隔离区），默认检索不返回。不满足门槛但用户已安装的包会被 pin（见下），保持可见。

排序：关键词（FTS5 bm25 × 稀有词 IDF 覆盖率 × 名称命中加权，英文停用词降权）与语义（embedding 余弦，池内 z-score 归一化）按 `text_weight` / `semantic_weight` 加权；再乘可配置的先验 `download_prior`（当前 0）、`pi_specific_boost` / `generic_penalty`（当前 1.15 / 0.85）；年龄未达标的 ×0.5。verified 永远排在 quarantined 之前。

权重用基准调出来，改动前先跑：

```bash
python3 scripts/eval_ranking.py          # hit@3 / hit@5 / MRR
python3 scripts/eval_ranking.py --grid   # download_prior × pi_specific 网格
python3 scripts/eval_ranking.py --show   # 打印每条查询前 5 名
python3 scripts/eval_ranking.py --zh     # 中文任务描述（不翻译直接查）
python3 scripts/eval_ranking.py --full   # 30 条扩展集（scripts/eval_queries.json）
python3 scripts/eval_ranking.py --full --zh --show-weak
```

语义检索：调用 OpenAI 兼容的 `/embeddings`，后端在 `config.json` 的 `embedding_backends` 里按顺序配置。默认用 LM Studio 的 `text-embedding-embeddinggemma-300m`（768 维，多语），并带上任务前缀（`embedding_doc_prefix` / `embedding_query_prefix`）。给 verified、pinned 以及年龄 ≥`embed_age_days`（默认 90）的隔离区包建向量。

模型选择依据（638 篇文档、10 条中文 + 10 条英文查询的纯向量与全流程评测）：nomic 对中文几乎无效（hit@3 0.03）；EmbeddingGemma 中文 0.39、英文 0.54；bge-m3 中文 0.31、英文 0.46——gemma 全面不差于 bge-m3，所以用 gemma（bge-m3 已删除，不随项目分发）。

**项目只维护代码**：模型文件、索引库等第三方依赖都不在仓库里，用 `scripts/setup.sh` 或文档里的命令获取。

- 查询时依次尝试各后端；全部失败则降级为纯关键词，并在结果里写明失败的后端与错误。
- 建索引只用第一个后端，避免混用不同模型的向量空间；查询也只用与索引向量同模型的后端，否则视为语义不可用。
- 加第二个后端（例如 Ollama）：在 `embedding_backends` 里追加 `{"name": "ollama", "base_url": "http://localhost:11434/v1", "model": "nomic-embed-text"}`，注意模型必须与索引向量一致，否则要先重建索引。

中文查询（三层）：
0. 原文里的英文词（GitHub、issue、shell、MCP 等）始终参与关键词匹配。
1. 词典扩展（默认）：`zh_en_terms.json`（约 100 条中文能力词 → 英文检索词）。`zh_dictionary_mode` 控制作用范围：`fts`（默认，只给关键词用，向量保留中文原文，实测最好）、`both`、`off`。
2. LLM 改写（可选，默认关闭）：`config.json` 的 `rewrite.enabled`，用 LM Studio 的 chat 模型把中文请求改写成英文短语，仅在词典未命中时触发；延迟约 9 秒（思考型模型），失败自动退回纯语义。

工具描述仍建议 agent 优先用英文查询，但中文直查已可用。当前基准（`scripts/eval_ranking.py --full [--zh]`）：

| 查询集 | hit@3 | hit@5 | MRR |
|---|---|---|---|
| 英文 30 条 | 0.619 | 0.729 | 0.886 |
| 中文 30 条（不翻译直接查） | 0.658 | 0.735 | 0.933 |

## 命令

```bash
python3 kb.py doctor                     # 环境自检：python / FTS5 / 索引 / 新鲜度 / 锁 / embedding / 中文词典
python3 kb.py bootstrap                  # 首次快速建库（几分钟）
python3 kb.py status                     # JSON 状态：数量、新鲜度、最近同步记录
python3 kb.py search --query "browser automation"
python3 kb.py search --query "..." --include-unverified --json
python3 kb.py all                        # 依次：pin 已安装 → 元数据 → 下载量 → 信任信号 → 评估 → 嵌入
python3 kb.py metadata | downloads | trust | evaluate | embed
python3 kb.py pin <name> | unpin <name>
```

在 pi 里：

```
/pkg-kb status
/pkg-kb doctor
/pkg-kb quick
/pkg-kb sync
/pkg-kb pin <name>
```

## 同步策略

- 元数据 TTL 24 小时；下载量 TTL 7 天；信任信号 TTL 30 天；嵌入按内容哈希增量更新（描述或 README 变了才重算）。
- pi 启动（`session_start` 的 startup / reload）时检查新鲜度，过期就在后台跑 `kb.py all`，不阻塞会话。
- 所有写库命令用 `sync.lock` 文件锁避免并发；失败的同步保留上一次快照，索引继续可用。
- 转正/降级写入 `status_audit` 表，可追溯。

## 安全约定

- 工具只返回信息和 `pi install` 命令，绝不执行安装。
- quarantined 结果只在显式 `include_unverified=true` 时返回，并带风险标记（年龄、下载量、无仓库、含 install 脚本、无 provenance）。
- 扩展代码会在 pi 进程内执行，安装前应审查源码并由用户确认。

## 环境变量

- `PI_PKG_KB_DIR`：索引目录（默认 `~/.pi/agent/pkg-kb`）
- `PI_PKG_KB_CONFIG`：配置文件路径
- `PI_PKG_KB_SCRIPT`：`kb.py` 路径（扩展用）

## 测试

```bash
python3 -m unittest discover -s tests -v
```
