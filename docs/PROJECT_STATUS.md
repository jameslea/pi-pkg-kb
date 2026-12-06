# 项目记录：pi-pkg-kb

Pi 扩展知识库。让 agent 能按任务找到合适的 Pi 扩展（extension / skill / theme / prompt），并且**只推荐、不安装**。

本文记录项目的目标、结构、规则、关键决策与当前状态。已知局限与后续工作见 [WORKLIST.md](../WORKLIST.md)，用法见 [README.md](../README.md)。

## 1. 目标与非目标

- 目标：agent 在当前工具无法完成任务时，能检索到合适的扩展，并给出可执行的安装命令与风险信息。
- 非目标：
  - 不自动安装任何包（扩展代码会在 pi 进程内执行）。
  - 不追求覆盖 npm 上全部 `pi-package` 包，优先保证推荐结果可信。
  - 不做包的功能评测，只做元数据与信任信号层面的筛选。

## 2. 目录结构

```
pi-pkg-kb/
├── index.ts            pi 扩展入口：工具 / 命令 / 启动时惰性刷新与空索引自举
├── package.json        pi 包清单（pi.extensions），支持 pi install git:
├── kb.py               同步、评估、检索的命令行（Python 标准库 + SQLite FTS5）
├── config.json         门槛、周期、embedding 配置
├── tests/test_kb.py    离线测试（临时库 + 替换抓取函数）
├── README.md           用法与规则
├── WORKLIST.md         已知局限与后续工作
├── scripts/            eval_ranking.py（排序基准）、setup.sh（第三方依赖准备）
├── docs/               项目记录（本文）、USAGE.md（使用说明）、PROGRAMMING.md（编程场景盘点）、本地环境记录
└── .gitignore
```

索引库与日志不在仓库内，位于 `~/.pi/agent/pkg-kb/`（可用 `PI_PKG_KB_DIR` 覆盖）。

## 3. 核心规则

**数据源**
- 包元数据：npm registry 搜索接口 `keywords:pi-package`，每页 250 条，去重翻页（该接口约 5250 条后开始重复，需按“本次运行内是否重复”判断停滞）。
- 下载量：`api.npmjs.org/downloads/point/last-month`；批量接口不支持 scoped 包，scoped 只能单查。
- 信任信号：packument 的 `pi` manifest、`repository`、install 脚本、`dist.attestations`、maintainers、`time.created`、README 摘要。
- 语义向量：OpenAI 兼容的 `/embeddings`，后端在 `embedding_backends` 里按顺序配置（默认 LM Studio 的 `text-embedding-embeddinggemma-300m`，768 维，带任务前缀），支持多后端回退与模型一致性校验。

**verified 门槛**（`config.json` 可调）
- 发布 ≥90 天（优先用 packument 的 `time.created`）
- 月下载 ≥500
- 有 `pi` manifest
- 有公开仓库
- 最近 14 天内仍在搜索结果中出现

其余进入 quarantined（隔离区）：默认检索不返回，只有显式 `include_unverified=true` 才返回，并带风险标记。已在 `settings.json` 里的包自动 pin，未过门槛也保持可见，但原因照常显示。

**排序**
- 关键词：FTS5 bm25 × 稀有词 IDF 覆盖率（`idf_lexical_weight`）× 名称/描述命中加权；英文停用词降权
- 语义：查询向量与包向量的余弦，池内 z-score 归一化
- 融合：`text_weight 0.4` + `semantic_weight 0.6`
- 先验（均可配置）：`download_prior`（当前 0）、`pi_specific_boost` / `generic_penalty`（当前 1.15 / 0.85）；年龄未达标 ×0.5
- 权重由 `scripts/eval_ranking.py` 基准调优得出，改动前请先跑基准
- verified 永远排在 quarantined 之前

**安全约定**
- 工具只返回信息与 `pi install` 命令，不执行安装。
- 未验证结果必须标注为不可信。
- 安装前审查源码，由用户确认后自行执行。

## 4. 同步策略

| 数据 | 周期 | 说明 |
|---|---|---|
| 元数据 | 24 小时 | 全量重扫（分页增量会漏） |
| 下载量 | 7 天 | 最老优先、可断点续跑、单次上限 `downloads_max_per_run` |
| 信任信号 | 30 天 | 只对可能转正的候选（年龄达标、pinned 或高下载） |
| 嵌入 | 按内容哈希 | 描述或 README 变化才重算 |
| 评估 | 每次同步末尾 | 纯本地计算，写 `status_audit` |

触发：pi 启动（`session_start` 的 startup / reload）检查新鲜度，过期则在后台跑 `kb.py all`；也可手动 `/pkg-kb sync`。所有写库命令用 `sync.lock` 文件锁避免并发，失败保留上一次快照。

## 5. 关键决策记录

| 日期 | 决策 | 理由 |
|---|---|---|
| 2026-12-06 | 数据源用 npm registry，不以 pi.dev 为主 | pi.dev 对脚本请求有 Cloudflare 校验（curl 403），npm 接口稳定且与官方目录同源 |
| 2026-12-06 | 用下载量过滤，但阈值定在 500–1000/月 | 实测 99.9% 的包 ≥100/月、中位数约 770，低阈值等于没过滤 |
| 2026-12-06 | 增加年龄门槛 ≥90 天 | 约 90% 的包发布不足 90 天；各下载区间里 90%+ 都是新包，且计数扎堆（370–430），说明新包下载量主要来自自动化安装 |
| 2026-12-06 | 取消“新包豁免桶”，改为隔离区 | 豁免桶等于给投毒/仿冒包曝光；新包缺仓库与提交历史，风险最高而可核查信息最少 |
| 2026-12-06 | 下载量只做排序先验，不做信任依据 | 高下载里有大量蹭关键字的通用工具；下载量可被刷 |
| 2026-12-06 | 同步改为 pi 启动时惰性刷新，下载量每周 | 不引入常驻进程；scoped 包单查受限流约束，重任务每周一次足够 |
| 2026-12-06 | 修复元数据翻页 bug | 停滞检测把“库里已有的包”当成重复页，只刷新前 500 个包，其余包会因 `last_seen_at` 过期被降级 |
| 2026-12-06 | 加语义检索（本地 embeddings） | 关键词无法覆盖同义改写与任务式描述；本地模型零成本 |
| 2026-12-06 | 加 `pi_specific` 加权 | 高下载通用工具（上下文压缩、通用 CLI 等）在语义检索里霸榜 |
| 2026-12-06 | 中文查询改为“原文英文词 + 词典扩展 + 可选 LLM 改写” | 纯语义的中文基线 hit@3 只有 0.04；词典扩展零延迟、离线 |
| 2026-12-06 | embedding 从 nomic 换成 EmbeddingGemma-300m | nomic 对中文几乎无效（纯向量 hit@3 0.03），gemma 中文 0.39、英文 0.54；实测 bge-m3 中文 0.31、英文 0.46，不优于 gemma |
| 2026-12-06 | 修正排序基准的相关性判定 | 原先只按包名判定，描述命中不算，导致中文与英文分数被严重低估 |
| 2026-12-06 | 词典默认只作用于关键词（`zh_dictionary_mode=fts`） | 把英文扩展词塞进向量查询会干扰多语模型；实测 `fts` 优于 `both` 与 `off` |
| 2026-12-06 | 项目只维护代码：模型、索引库等第三方依赖一律用脚本/命令获取，不入库 | 仓库里放二进制或数据会让分发、评审和更新都变重；`scripts/setup.sh` 覆盖检查、embedding 后端与首次建库 |
| 2026-12-06 | 空索引/过期时自动后台同步，并在结果里说明 | 新机器上搜索只会返回“没有符合条件的扩展”，用户会以为扩展坏了 |
| 2026-12-06 | `kb.py` 路径相对扩展文件解析、Python 解释器回退 | 装到其他目录时工具会静默失败；没有 python3 的机器只抛原始 stderr |
| 2026-12-06 | 新增 `doctor` 自检与 `bootstrap` 快速建库 | 普通用户缺一个“哪里坏了、怎么修”的入口；首次全量同步受下载量限流影响太久 |
| 2026-12-06 | 关键词加稀有词 IDF 加权 + 英文停用词降权 | take、ask、of 这类词文档频率低、IDF 反而高，会把结果带偏；稀有词（screenshot、mermaid）才是区分信号 |
| 2026-12-06 | LLM 改写默认关闭 | 思考型模型延迟约 9 秒且偶尔解析失败，只适合作为词典未命中时的兜底 |
| 2026-12-06 | embedding 支持多后端，建索引只用主后端 | 不同模型的向量空间不可混用；查询回退到同模型的备用后端即可，异模型视为不可用 |
| 2026-12-06 | 嵌入范围扩到“年龄达标”的包（637），不只 verified（431） | 隔离区里年龄达标的包是 `include_unverified` 查询的主要候选，之前只有关键词分 |
| 2026-12-06 | 去掉下载量排序先验，`pi_specific` 惩罚从 0.6 调到 0.85 | 基准显示下载量先验把高下载但弱相关的包顶上来；0.6 的惩罚会挤掉 `cc-safety-net` 这类相关但非 pi 专用的包 |
| 2026-12-06 | 下载量阈值保持 500，不降到 250 | 仅因下载量被拦的 167 个包下载量集中在 340–440 的扎堆区间（自动化安装噪声），放宽只会引入噪声 |

## 6. 当前状态（2026-12-06）

- 索引：5276 个包，verified 431，quarantined 4845；嵌入 638 条（verified 431 + 年龄达标的隔离区 207）。
- 基准（30 条扩展集）：英文 hit@3 0.619 / hit@5 0.729 / MRR 0.886；中文（不翻译直接查）hit@3 0.658 / hit@5 0.735 / MRR 0.933。
- 同步：元数据、下载量、信任信号、评估、嵌入均已完成，无过期项。
- 测试：26 个离线测试通过（门槛、pin、检索排序、IDF 与停用词、语义与降级、多后端回退与模型一致性、中文词典扩展、doctor 与 quick、同步去重与增量、翻页修复）。
- 仓库：私有，`main` 分支，已推送。
- 已知局限见 [WORKLIST.md](../WORKLIST.md)：中文查询依赖 agent 翻译、语义池偏小导致部分查询召回不足、语义检索依赖 embedding 服务在线。

## 7. 使用说明

安装、工具与命令、CLI、配置项、排错见 [USAGE.md](USAGE.md)。

## 8. 验证方式

```bash
python3 -m unittest discover -s tests -v          # 离线测试
python3 scripts/eval_ranking.py                   # 排序基准（hit@3 / hit@5 / MRR）
python3 scripts/eval_ranking.py --grid            # 权重网格搜索
python3 scripts/eval_ranking.py --zh              # 中文任务描述基准
python3 kb.py status                               # 数量、新鲜度、最近同步
python3 kb.py search --query "browser automation"  # 检索
python3 kb.py all                                  # 全流程同步
```

端到端：启动 pi 后让模型调用 `search_pi_packages`，或执行 `/pkg-kb status`。

## 9. 变更记录

| 日期 | 事项 |
|---|---|
| 2026-12-06 | 建立项目：同步、门槛评估、关键词检索、`search_pi_packages` 工具、`/pkg-kb` 命令 |
| 2026-12-06 | 语义检索、`pi_specific` 加权、中文查询处理、元数据翻页修复、测试扩充 |
| 2026-12-06 | 独立 git 仓库并推送；建立 WORKLIST 与本文档 |
| 2026-12-06 | 语义池扩容（637 条向量）、排序权重按基准调优、新增 `scripts/eval_ranking.py` |
| 2026-12-06 | 中文查询：新增 `zh_en_terms.json` 词典扩展与可选 LLM 改写，中文基准 hit@3 0.04 → 0.40 |
| 2026-12-06 | embedding 多后端回退、模型一致性校验、降级提示增强；P0 三项全部完成 |
| 2026-12-06 | 中文检索第二轮：换 EmbeddingGemma、修基准判定与 ASCII 词缺陷、词典模式可配 |
| 2026-12-06 | 30 条扩展基准（`scripts/eval_queries.json`）、词典补词至 119 条、稀有词 IDF 加权与停用词降权 |
| 2026-12-06 | 普通用户安装与首次体验：package.json、路径自解析、Python 回退、空索引自举、doctor、quick、status 可读化；USAGE 增加快速开始 |
| 2026-12-06 | 新增 `scripts/setup.sh`；删除本机 bge-m3 GGUF；文档写明第三方依赖不入库 |
| 2026-12-06 | 新增 `docs/PROGRAMMING.md`：编程场景可用扩展、缺口、Java 专题、pi-lens 详解（含提升维度与边界） |
