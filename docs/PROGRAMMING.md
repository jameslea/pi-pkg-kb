# 编程与软件工程：可用扩展与缺口

面向「写代码」场景的扩展盘点。数据来自本地索引（`kb.py`），快照日期 **2026-12-06**（5276 个包，verified 431）。索引会变，结论请用文末命令复核。

## 1. 结论先行

- **语言专用扩展几乎不存在**。按语言关键词扫全部 verified 包：Go 0、Java/JVM 0、C#/.NET 0、PHP 0、移动端 0、数据库 1（且不相关）；TypeScript 4、Python 5、Rust 3、Ruby 3、C/C++ 2 个都是描述里顺带提及。
- **语言能力来自 pi-lens（或你自己配的 LSP）**，它按语言分发到语言服务器、linter、类型检查器、formatter。
- 生态强在 **agent 的工作方式**（实时反馈、导航、审查、并行、记忆、安全、观测），弱在 **具体技术栈的垂直工具**（测试框架、数据库、CI/CD、云、覆盖率、剖析）。后者应由你的构建/运维工具负责，agent 通过 bash 调用。

## 2. 语言覆盖

| 语言 | 专用扩展 | 实际能力来源 |
|---|---|---|
| JS/TS | 无 | pi-lens：typescript-language-server、tsc、oxlint/Biome、prettier、knip、jscpd、madge |
| Python | 无 | pi-lens：pyright、ruff（lint/format/autofix，含 Bandit 等价的 `S` 规则集）、mypy（有配置才跑） |
| Go | 无 | pi-lens：gopls、go vet、golangci-lint（有配置才跑）、gofmt |
| Rust | 无 | pi-lens：rust-analyzer、rust-clippy、rustfmt（clippy/rustfmt **不自动安装**，需 `rustup component add`） |
| Java/JVM | 无 | pi-lens：JDT LS、javac、google-java-format；详见第 5 节 |
| C/C++ | 无 | pi-lens：clangd、cpp-check、clang-format（有配置才跑） |
| C#/.NET | 无 | pi-lens：omnisharp、dotnet-build、csharpier |
| Ruby | 无 | pi-lens：ruby-lsp/solargraph、rubocop（**不自动安装**） |
| PHP | 无 | pi-lens：intelephense、php-lint、phpstan（有配置）、php-cs-fixer |
| Shell / Docker / YAML / Terraform | 无 | pi-lens：bash-language-server、shellcheck、shfmt、hadolint、yamllint、actionlint、terraform-ls、tflint |
| Swift / Dart / Kotlin / Elixir / Zig / Haskell / Lua / OCaml / Clojure / Nix / TOML / CMake / CUE / Lean / Typst / Gleam / Fish / Svelte / Vue / Prisma / PowerShell / F# | 无 | pi-lens 各有 LSP，部分有 linter/formatter |
| SQL / Markdown / Terragrunt | 无 | pi-lens 只有调度运行器（sqlfluff、markdownlint、vale 等），没有 LSP |

pi-lens 官方口径是 **37+ 语言**，分三档：完整（LSP + linter + formatter）、仅 LSP、仅运行器。完整档是 JS/TS、Python、Go、Rust、Ruby、C/C++、Shell、CSS、PHP、Kotlin、Elixir、Terraform。

## 3. 编程任务 → 可用扩展

「推荐」= 装它基本不会改变 agent 决策；「注意」里写了行为影响或风险。

| 任务 | 推荐 | 备选 | 注意 |
|---|---|---|---|
| 写代码时的实时反馈（诊断、格式化、自动修复、影响级联） | **pi-lens**（116,103/月） | — | 会**约束 agent**：🔴 blocker 必须修掉才能声称完成；read-before-edit 拦截盲改；详见第 6 节 |
| 代码导航 / 符号搜索 | **@mrclrchtr/supi-code-intelligence**（5,511） | @narumitw/pi-lsp（9,941）、pi-shazam、@bopstack/pi-codegraph | pi-lens 自带导航；supi 额外有 tree-sitter 语义重构 |
| 改动审查 | **pi-simplify**（88,247） | pi-review、@juicesharp/rpiv-advisor（第二意见） | LLM 审查，不是静态分析 |
| 死代码 / 无用依赖 / 重复代码 / 循环依赖 | pi-lens 内置（knip、jscpd、madge） | @bopstack/pi-codegraph | 无独立扩展 |
| 跨文件重构 / 批量编辑 | @mrclrchtr/supi-code-intelligence | pi-mono-multi-edit、pi-hashline-edit-pro、pi-readseek | |
| Git 工作树 / 分支隔离 | **pi-worktrees**（743） | @gotgenes/pi-subagents-worktrees、pi-herdr-agents | |
| 会话检查点 / 回退 | **pi-rewind**（23,680） | @ayulab/pi-rewind | 防误操作，强烈建议 |
| 密钥泄露防护 | **pi-secret-guard**（3,582） | @spences10/pi-redact（工具输出脱敏）、pi-lens 的 gitleaks（opt-in） | |
| 危险命令审批 / 沙箱 | @xynogen/pix-gate（6,116） | @gotgenes/pi-permission-system（65,655）、cc-safety-net（205,484）、pi-sandbox（11,159） | **会拦截执行**，可能与 pi 自身权限机制冲突；一次只试一个 |
| 后台长任务 | **pi-background-tasks**（49,043） | pi-better-background-tasks（10,772） | 同类只装一个 |
| 并行子代理 | **pi-subagents**（809,767） | @tintinweb/pi-subagents（143,752）、pi-cohort、pi-herdsman、@gotgenes/pi-subagents | 同类只装一个；子代理会放大 token 消耗 |
| 待办 / 任务跟踪 | **@juicesharp/rpiv-todo**（91,444） | @capdiem/pi-todo、@tintinweb/pi-tasks | 同类只装一个 |
| 上下文可视化 | **pi-context-view**（35,201） | — | 只读，安全 |
| 上下文压缩 / 记忆 | pi-hermes-memory（35,737）、gentle-engram（22,566） | pi-memory（81,068，⚠含 install 脚本）、context-mode（259,081）、billion-context（3,845,894） | 压缩类**会改模型看到的上下文**，可能丢信息，先配 context-view 观察 |
| 用量 / 成本 | **@narumitw/pi-usage**（21,075） | @tmustier/pi-usage-extension（16,123）、pi-token-speed | |
| 观测 / 链路 | pi-otel（31,505） | @langfuse/pi-observability-plugin、@braintrust/pi-extension、@datadog/pi-plugin | 都需要外部服务 |
| 发布 / 变更日志 | **projectops**（20,803） | — | 是 skill 包（GitHub release 自动化、语义化版本、changelog、CI 工作流） |
| 文档 / 图表 | pi-markdown-preview（11,096）、pi-mermaid（2,230） | @agentskit/doc-bridge | |
| 工单 | @pi-stef/atlassian（10,108） | — | Jira / Confluence |
| 浏览器 / 前端验证 | betterwright（38,791）、pi-browser-harness（21,293） | @onkernel/browser-loop（182,948）、pi-agent-browser-native（56,095） | 若已装 pi-chrome / pi-web-access，先别重复装 |
| 终端输出 | **@heyhuynhgiabuu/pi-pretty**（36,474） | awesome-pi-themes（9,394，71 套主题） | 纯体验 |
| 工作流 / 方法论 | dev-loops（6,433） | bigpowers（16,928）、pi-aia-asf、principal-pi-skills、gentle-pi（⚠）、pi-gauntlet（⚠） | 侵入性强，会改写 agent 工作方式；与上面混装易互相干扰 |

## 4. 缺口（库里没有，别在这上面找扩展）

| 缺口 | 说明 | 替代做法 |
|---|---|---|
| 跑你项目的测试 | `run and debug tests` 只返回 pi-chrome、pi-agent-ide、pi-coding-agent-test（后者是测 **pi 扩展本身**的） | agent 用 bash 跑 `pytest` / `mvn test` / `npm test` |
| 数据库 / SQL 客户端 | 无 | `psql` / `mysql` / `sqlite3` via bash |
| 数据库迁移 / schema | 无 | 迁移工具（Flyway、Liquibase、Prisma、alembic）via bash |
| HTTP / API 调试 | 无（返回的是 web 搜索类） | `curl` / `httpie` via bash |
| CI/CD 流水线 | 只有 projectops 的发布自动化 | `gh`、CI 平台 CLI via bash |
| 覆盖率报告 | 无 | `coverage` / `jacoco` / `nyc` via bash |
| 性能剖析 | 无 | `perf`、`py-spy`、JFR 等 via bash |
| 容器 / K8s | 无（只有 pi-lens 的 trivy / helm 校验） | `docker`、`kubectl` via bash |
| 云资源（AWS/GCP/Azure） | 无（返回的是模型供应商扩展） | 各云 CLI via bash |
| 无障碍 / 国际化 | 无（i18n 那个是 rpiv 技能包的本地化基础） | `axe`、`i18n` 工具链 via bash |
| ML / 数据分析 | 几乎没有 | notebook / 脚本 via bash |
| 各语言的规范与静态分析（Java/Go/C#/PHP…） | 无专用扩展 | 构建工具插件（Checkstyle、SpotBugs、golangci-lint、RuboCop…）+ pi-lens 的可选通道 |

## 5. Java 专题

Java 属于 pi-lens 的**中等覆盖档**（有 LSP、有 javac、有 formatter，没有默认 linter）。

| 能力 | 情况 |
|---|---|
| LSP | JDT LS（Eclipse JDT Language Server）：诊断、跳转、定义、hover |
| Lombok | 检测到 Lombok 且找到 jar 时，JDT LS 以 `-javaagent:<lombok.jar>` 启动。查找顺序：`PI_LENS_LOMBOK_JAR` / `LOMBOK_JAR` → 项目 `.lombok/lombok.jar` → Maven/Gradle 本地缓存 |
| 类型检查 | javac，但 **javac runner 会跳过 Maven/Gradle 项目里的文件** |
| 格式化 | google-java-format，属 config-first：有项目配置才跑 |
| Linter | **无默认 linter**（不像 Python 的 ruff、Go 的 golangci-lint） |
| 静态分析 | SpotBugs 需显式开启（`--lens-spotbugs` 或 `spotbugs.enabled`），且要求有构建描述文件**和已编译的 `.class`** |
| 死代码检测 | 文档自列为覆盖空洞（Rust 与 Java） |
| 依赖漏洞 | trivy（需 `trivy.enabled: true`），覆盖 Maven/Gradle 依赖 CVE、硬编码密钥、许可证风险 |
| 结构化能力 | tree-sitter 符号搜索、`module_report`、`read_symbol`、调用图；agent 工具里有 Java thread/executor/listener 的回调切片 |

**结论与建议**
- 想要 **Java 规范 + 静态分析**：pi 生态给不了。在 `pom.xml` / `build.gradle` 里挂 Checkstyle、SpotBugs、errorprone，让 agent 跑 `mvn checkstyle:check`、`mvn spotbugs:check`。
- 想要 **改完立刻知道类型/语法错误、少读代码**：pi-lens 的 JDT LS + 影响级联 + 导航仍然值得装。
- 用 Lombok 记得挂 javaagent，否则 JDT LS 会报一堆假错。
- 真正的编译错误以 Maven/Gradle 为准（pi-lens 的 javac 在这类项目里被跳过）。

## 6. pi-lens 详解（唯一重量级代码反馈扩展）

| 项 | 值 |
|---|---|
| 版本 / 迭代 | 4.5.3，已发 157 个版本 |
| 维护 | apmantza（单人），MIT；仓库 547★ / 152 fork / 135 open issues，2026-12-06 仍有推送 |
| 供应链 | 有 npm provenance；**无** preinstall/install/postinstall 脚本 |
| 体积 / 依赖 | 解压 27.8 MB、1250 个文件；`@ast-grep/cli`、`@ast-grep/napi`、`vscode-jsonrpc`、`js-yaml`、`pidusage`、`minimatch` |
| 要求 | Node.js ≥ 22.19.0；pi ≥ 0.86.1（pi 0.80–0.85 上不产生 findings） |

**四层机制**
1. **LSP**：默认启动语言服务器（`--no-lsp` 可关）；缺失的服务器多数自动安装（装到 `~/.pi-lens/bin/` 或它自管的 pip venv / pipx 前缀）；rubocop、rustfmt、rust-clippy、psscriptanalyzer、Lean 不自动装。
2. **tree-sitter**：核心语法随包内置，其他语言首次使用时懒加载并按 `grammars.lock.json` 校验；提供符号搜索、`module_report`、`read_symbol`、import 提取、调用图。语法拿不到时记为 `grammar_unavailable` skip，不会假装干净。
3. **ast-grep**：正确性与安全气味规则，支持自定义规则。
4. **调度运行器**：按文件类型生成 dispatch plan，跑 format / lint / types / security / smells / docs。工具门控三档：
   - 零配置即跑：语言服务器、ruff、shellcheck、hadolint、markdownlint、rubocop、ktlint、stylelint、oxlint/Biome（无 ESLint 配置时）、swiftlint、go vet、ast-grep/tree-sitter 规则、javac
   - 需项目配置：ESLint、golangci-lint、mypy、phpstan、vale、detekt、credo，以及 taplo/clang-format/php-cs-fixer/stylua 等 formatter
   - 需显式开启：trivy、SpotBugs、Helm 渲染校验、commit guard
   - 「工具可用」顺序：项目内（`node_modules/.bin`、`.venv/bin`、`vendor/bin`）→ pi-lens 托管安装 → `PATH`；项目内二进制**只在 pi 信任该项目时**才跑。

**对 agent 的约束（重要）**
- 🔴 blocker 必须修掉才能声称任务完成；结果被标记 partial/stale/unconfirmed 时不允许报告为 clean。
- read-before-edit 拦截盲改；可选 git guard 在有 blocker 时暂缓 `git commit`。
- 注入文本明确标注「自动化检查，不是用户请求」。
- 可标记误报 / 抑制 / 延后。

**常用命令**：`/lens-health`、`/lens-tools`、`/lens-toggle`、`/lens-widget-toggle`、`/lens-map`、`/lens-allow-edit <path>`。

**建议**：先单独装它，别和子代理/工作流大包同时上；装完看 `/lens-health` 与 `/lens-tools`；commit guard、trivy、SpotBugs 先别开。

### 6.1 它提升哪些方面的编程能力

| 方面 | 做了什么 | 关键数字 / 机制 |
|---|---|---|
| 即时正确性反馈 | 每次写/改文件后跑语言服务器、linter、类型检查、扫描器 | **影响级联**：会话内建 `file → symbol → dependency` 图（边含 contains/imports/calls/references），turn 末算出改动波及哪些文件、诊断如何传播 |
| 自动格式化与安全修复 | 按项目配置自动选 formatter；turn 末汇总本轮可修复警告，`agent_end` 可保守自动修复 | **35 个 formatter**；配置优先、就近配置胜出；JS/TS 无配置默认 Biome，Python 无 Black 配置默认 Ruff |
| 读得少、读得准 | `module_report` + `read_symbol` 替代整文件 read；小片段读自动扩到整个外层符号 | 官方数据 **约 4× 更省**（42 符号文件 12k → 4k tokens）；`module_report` 给符号签名、doc 首行、导出/内部、`usedBy`、fanout/复杂度标记、`recommendedReads`；读扩展 200ms 预算，失败静默回退 |
| 精确导航与 AST 改写 | `lsp_navigation`、`symbol_search`、`read_symbol`、`lens_read_enclosing`；`ast_grep_search` / `ast_grep_replace` | **40+ 语言** AST 模式；元变量捕获（`$VAR`、`$$$ARGS`）、strictness 模式、分页、**写前重新校验**（文件变了报错而非改错）、`dump=true` 导出 AST |
| 规则化质量与安全 | fact-rules 引擎（写入时拦 blocking，advisory 用 `lens_diagnostics mode=full`）；tree-sitter / ast-grep 规则（可自定义）；会话级扫描 | fact-rules 覆盖 JS/TS、Python、Go、Rust、Ruby、Shell、CMake；扫描含 gitleaks、govulncheck、trivy（依赖 CVE + 硬编码密钥 + 许可证）、opengrep（实验）；turn 末跑 knip（死代码/无用依赖，含嵌套 worktree 处理） |
| 流程约束（可靠性） | 🔴 blocker 必须清掉才能声称完成；read-before-edit 守卫；可选 commit/push guard；误报分诊 | read guard 四条：零读拦截、文件已变拦截、越界拦截、快照 hash 校验（agent 新建文件算合成读）；guard 能识别包装启动器、shell 转义、组合 flag、命令替换 |
| 可观测与可调 | `/lens-health`、`/lens-tools`、`lens_latency`、`lens_effective_config`、widget 与 footer 计数 | 另有 degradation ledger、`latency.log`，出问题能定位而不是「就是慢/就是没报」 |
| 跨扩展协作 | 总线事件 `pilens:files:touched`、`pilens:format:*`、`pilens:diagnostics` | 其他扩展可订阅；另有实验性 MCP server 供其他 host 使用 |

**一句话**：它提升的是「写完立刻知道对不对」+「读代码更省更准」+「不许糊弄过关」——前两项是能力放大，第三项是可靠性约束。

### 6.2 它不提升什么（边界）

| 不提升 | 说明 |
|---|---|
| 不替代测试 | 不做断言、不跑你的测试套件；测试仍靠 bash |
| 不替代构建工具 | javac 在 Maven/Gradle 项目里被跳过；编译与依赖错误以构建工具为准 |
| 不保证语义正确 | 诊断停在类型/规则/气味层面，业务逻辑对错它不知道 |
| 依赖外部工具是否装好 | 语言服务器、linter、formatter 缺失即降级；rubocop、rustfmt、rust-clippy、Lean 不自动装 |
| 语言覆盖不均 | 37+ 语言分三档；Groovy 这类年轻语法只有约 70% 文件能无错解析 |
| 有误报与额外延迟 | blocker 会拖慢节奏，需要分诊；`/lens-health` 可看延迟与降级 |
| 有环境要求 | Node.js ≥ 22.19.0；pi ≥ 0.86.1（pi 0.80–0.85 上不产生 findings） |

## 7. 建议组合与落地顺序

1. **第一批（低风险、通用）**：`pi-lens`、`pi-rewind`、`pi-secret-guard`、`pi-context-view`、`@heyhuynhgiabuu/pi-pretty`、`pi-worktrees`
2. **第二批（按痛点，每类只装一个）**：子代理、待办、用量、记忆
3. **第三批（谨慎，一次只试一个）**：权限门 / 沙箱、上下文压缩、工作流大包
4. **不要装**：与已有 web / 浏览器能力重复的；`pi-coding-agent-test`（用途是测 pi 扩展）
5. **垂直能力**（测试、SQL、CI、覆盖率、剖析、容器、云）：不找扩展，用 bash 调你的工具链

安装由你自己执行（工具只推荐不安装）：

```bash
pi install npm:pi-lens
pi install npm:pi-rewind
pi install npm:pi-secret-guard
pi install npm:pi-context-view
pi install npm:@heyhuynhgiabuu/pi-pretty
pi install npm:pi-worktrees
```

装完 `/reload`；信任但未达门槛的包用 `/pkg-kb pin <包名>` 固定。

## 8. 风险清单

- **含 install 脚本**（安装时会执行脚本，先看 `package.json` 的 `scripts`）：gentle-pi、pi-gauntlet、pi-memory、pi-rtk-optimizer、pi-crew、pi-web-ui、glimpseui、@maxiaochao/pi-toolkit、@agent-sh/computer-use-linux、pi-harness-runtime
- **会拦截或改变执行**：@xynogen/pix-gate、@gotgenes/pi-permission-system、cc-safety-net、pi-sandbox、pi-lens 的 read-guard / commit guard
- **会改变模型输入**：context-mode、billion-context、pi-lens 的 blocker 注入
- **侵入工作方式**：gentle-pi、pi-gauntlet、bigpowers、dev-loops、pi-aia-asf、principal-pi-skills
- **门槛不是安全审计**：本库只做元数据筛选（年龄、下载量、manifest、仓库），装前请读仓库源码。

## 9. 如何复核与更新

```bash
cd ~/.pi/agent/extensions/pi-pkg-kb
python3 kb.py status                                   # 索引规模与新鲜度
python3 kb.py search --query "java code analysis and linting" --limit 5
python3 kb.py search --query "run and debug tests" --include-unverified
python3 scripts/eval_ranking.py --full                 # 检索质量基准
```

新增能力或发现缺口时，直接改本文对应表格，并更新顶部的快照日期与索引规模。
