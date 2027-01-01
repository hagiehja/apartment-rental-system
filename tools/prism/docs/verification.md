# 复现与验收

## 2027-01-01 按原提交补充文件上下文

真实公开提交中有 11 个文件，新增 318 行、删除 16 行。原始差异含 16 个 Python 新增片段，其中 4 个直接解析、4 个恢复解析、8 个未解析。从报告选择 4 个文件补全上下文后，15 个片段放回完整文件解析，剩余 1 个直接解析，未解析数量降为 0。逐项核对提交编号、原始差异和增删行数相同。专项检查从 1 个文件增加到 5 个，另 6 个文件仍为部分覆盖。两次均没有发现，均需复核。此对照验证覆盖变化，无法推算召回率。

| 环境 | 本轮结果 |
| --- | --- |
| Windows Python 3.8.10、3.12.14 | 各 199 项，198 通过。各跳过 1 项独立 Redis 测试 |
| WSL Docker Python 3.12、PostgreSQL 16、Redis 7 | 199 项，195 通过，镜像缺少 Git 与 JDK，跳过 4 项。真实 Redis Streams 测试通过 |
| Edge 和 Playwright | 53 项全部通过，包含补全确认、失败后保留选择、请求中离开再返回、窄屏显示 |
| Python 合成评测 | 100 份样本与既有 JSON 结果一致 |

真实 GitHub 验收通过公开提交完成。PR 变更、截断响应、错误行号、编码、绑定变化和解绑使用受控模拟响应验证。运行 `python -X utf8 -m unittest tests.test_github tests.test_github_web tests.test_coverage` 复查这些边界。

## 2026-12-31 保留新增行的 Python 片段审查

在同一份包含 19 个文件的 GitHub 提交差异上，从原报告发起本地复审。两份记录的来源和差异原文一致。其中有 15 个包含 Python 新增行的片段，原先 5 个可直接解析，另外 10 个因边缘旧代码不完整而跳过。新版整段解析 5 个，排除边缘旧上下文后恢复解析 10 个，未解析 0 个。逐一核对了恢复片段保留的行号与原文。此次没有命中现有规则，报告仍为需复核。这个对照只说明该样本的解析覆盖变化，不能代表缺陷检出率。

| 环境 | 本轮结果 |
| --- | --- |
| Windows Python 3.8.10、3.12.14 | 各 189 项，188 通过。各跳过 1 项独立 Redis 测试 |
| WSL Docker Python 3.12、PostgreSQL 16、Redis 7 | 189 项，185 通过，缺少 Git 和 JDK 跳过 4 项。真实 Redis Streams 测试通过 |
| Edge 和 Playwright | 51 项全部通过。另用本机工作台核对原报告、复审、片段统计、文件筛选和窄屏显示 |
| Python 合成评测 | 100 份样本与原有 JSON 结果一致 |

运行 `python -X utf8 -m unittest tests.test_coverage tests.test_analysis tests.test_analysis_repair` 可验证新增行定位、中文列号、盲审、部分覆盖、跨片段名称变化和按文件限制补丁等行为。

## 2026-12-30 分支切换与 Java 解析恢复

| 环境 | 本轮结果 |
| --- | --- |
| Windows Python 3.8.10、3.12.14 | 各 177 项，176 通过。未单独配置 Redis，各跳过 1 项 |
| WSL Docker Python 3.12、PostgreSQL 16、Redis 7 | 177 项，173 通过。镜像缺少 Git 和 JDK，跳过 4 项。真实 Redis Streams 测试通过 |
| Edge 和 Playwright | 50 项全部通过，覆盖分支切换、失败重试、路径和状态组合筛选、长提示折叠 |
| Python 合成评测 | 100 份样本的结果与 `docs/benchmark.json` 一致 |

在一个公开仓库中从默认分支切换到开发分支，核对最新提交编号并导入完整差异。共 97 个文件，53 个完成专项检查，40 个部分覆盖，4 个二进制文件跳过。切回默认分支后，原有三份审查记录仍指向各自的提交。

首次审查在 Java 解析辅助程序第 40 行发现一处只有注释的异常处理块（REL005）。用同一 JDK 分别检查修复前后的完整源文件，旧文件复现该发现，修复后该项消失。另用一条格式错误的输入和一条正常输入测试同一批次，首条明确返回 ERROR，第二条仍能完成解析。差异片段若缺少上下文，仍需结合完整文件人工复核。

## 2026-12-30 配置、删除影响和复审

| 环境 | 本轮结果 |
| --- | --- |
| Windows Python 3.8.10、3.12.14 | 各 170 项，169 通过，未配置独立 Redis 各跳过 1 项。本机 Git 和 JDK 的用例通过 |
| WSL Docker Python 3.12、PostgreSQL 16、Redis 7 | 170 项，166 通过，镜像没有 Git、JDK，跳过 4 项。真实 Redis Streams 用例通过。使用临时卷和只读源码挂载 |
| Edge 和 Playwright | 共 47 项通过。验证旧报告、失败重试、删除侧定位、按路径查看差异、配置证据脱敏、 GitHub 结果摘要和窄屏显示 |
| 三份已保存的公开提交差异 | 配置重复 1 条、删除回归测试 1 条、删除生成物 0 条。三份新报告的提交编号与原文保持一致，命令行复现相符。未将真实差异打包进项目 |
| 既有 Python 合成评测 | 100 份样本与仓库中的 JSON 结果一致。这组评测不衡量 Java、配置及删除检查的准确率 |

在工具目录运行以下命令。示例差异应命中 CFG001、CFG003 和 CHG001，后者使用原文件行号。使用 `rerun` 时，旧报告仍可读取，且会链接至新报告。

```powershell
python -X utf8 -m prism --db .prism/coverage-check.sqlite3 review examples/coverage.diff
python -X utf8 -m unittest tests.test_coverage tests.test_config_review tests.test_binding tests.test_java_review
```

## 2026-12-29 GitHub 和 Java 增量验收

| 环境 | 结果 | 说明 |
| --- | --- | --- |
| Windows Python 3.8.10 与 3.12.14 | 各运行 132 项，131 项通过，1 项跳过 | 两个解释器都通过本机 Git、Java、HTTP、SQLite 和工作台重启测试。缺少单独的 Redis 测试地址 |
| WSL Ubuntu 24.04 的 Python 3.12 容器 | 132 项中 128 项通过，4 项跳过 | 本次只读挂载当前源码，使用独立 PostgreSQL 16、Redis 7 实例。真实 Redis 用例通过，镜像无 Git 与 JDK，各跳过两项。测试栈与临时卷已移除 |
| Edge 与 Playwright | 31 项通过，0 项跳过 | 覆盖 14 个 GitHub 场景、16 个交互场景和 1 个真实本机服务流程。后者从 Java 示例入口检查两条语法树证据 |
| GitHub 公开仓库 | 真实读取通过 | 在独立测试库读到默认分支 4 条提交。前三条可完整导入，含 .txt 中文转码。初始提交有 331 个文件、1,641,078 字节，选取一份说明和一个 Java 文件后报告明确为 2 / 331 |
| Java 17.0.17 | 本地端到端通过 | [人工构造的 Java 示例](../examples/java.diff)产生 REL005 和 REL006 两条中危发现。已核实证据复核、反馈、重放与复现。参见[实际界面](images/java-review.png) |
| Python 合成样本 | 原评测结果一致 | 100 份 Python 合成输入的结果仍与 benchmark.json 相同。该数据集不衡量 Java 检查效果 |

本地测试和容器运行同一组用例，环境间的跳过项互补。Windows 的跨站请求拒绝测试另用临时回环服务复测了 80 次，全部返回预期的 403。GitHub 测试仓库已禁用 PR 功能，真实联调使用提交入口，开放 PR 的变更校验和竞态由模拟响应验证。未更改远端设置、推送代码、发布评论或创建 PR。

只复核新增功能可在仓库目录运行以下命令。集成用例使用临时数据库、临时端口和模拟 GitHub 响应。Java 解析用例还需要安装 JDK 11+。

```powershell
python -X utf8 -m unittest -v tests.test_github tests.test_binding tests.test_github_web tests.test_java_review tests.test_java_helper
python -X utf8 -m prism --db .prism/java-check.sqlite3 review examples/java.diff --repo demo/java
```

## 2026-12-28 本机记录

| 环境 | 本次结果 | 覆盖内容 |
| --- | --- | --- |
| Windows，Python 3.8.10 | 93 项中通过 92，跳过 1 | 本地 SQLite、Git、HTTP、CLI、桌面重启、模型协议。真实 Redis 留到测试容器 |
| Windows，Python 3.12.14 | 93 项中通过 92，跳过 1 | 同上，覆盖第二套解释器 |
| WSL Ubuntu 24.04，Docker Python 3.12 | 93 项中通过 91，跳过 2 | PostgreSQL 16、Redis 7 Streams 的真实写入、读取、确认和死信。镜像内没有 Git，跳过两项 Git 用例 |
| Windows 无头 Edge，Playwright | 15 项通过 | 14 个固定场景加 1 个连接真实 HTTP 与独立 SQLite 的完整流程 |
| Compose 服务联调 | 通过 | 从 Windows 投入订单样例，后台消费完成，发现高危 1 项、中危 2 项，9 条事件，Prometheus 抓取目标为 up |
| 合成评测 | 晋级条件通过 | 60 份训练、20 份验证、20 份留出，见 [JSON 汇总](benchmark.json) |

同一套后端测试在三个环境分别执行，不能把三个环境的通过数相加。可选模型使用本机模拟 HTTP 服务验证请求、受限动作、补充测试建议和异常降级，未对第三方大模型的输出质量做评测。没有向代码托管平台提交内容。

## 默认环境

在项目根目录执行。默认不需要 pip。测试会在临时目录创建 SQLite 数据库与隔离的 Git 仓库，部分测试需要允许本机回环网络。不要将测试环境变量指向已有业务数据库。

```powershell
python -X utf8 -m unittest discover -v
python -X utf8 -m benchmarks
python -X utf8 -m prism --db .prism/check.sqlite3 review --demo
```

若要比对评测输出与随附 JSON，执行下面的只读核对。经过 JSON 解析后比较，可避开 Windows 换行差异。

```powershell
python -X utf8 -c "import json, pathlib; from benchmarks.__main__ import compare; from prism.runtime import Runtime; assert compare(Runtime().review) == json.loads(pathlib.Path('docs/benchmark.json').read_text(encoding='utf-8')); print('OK')"
```

`tests/test_analysis_repair.py` 会在临时目录还原新文件并执行 `git apply --check` 和 `git apply`，逐字节比较结果。手工检查时可直接对照 [输入](../examples/demo.diff) 和 [修复输出](../examples/verified.patch)。

## 在当前 Windows 电脑启动可选服务栈

这台电脑的 Docker 位于 WSL 的 Ubuntu-24.04 中。打开 PowerShell，进入仓库目录，然后按顺序执行。前台保留第二条命令，确保当前 WSL 会话在使用期间保持运行。

```powershell
wsl.exe -d Ubuntu-24.04 --exec docker compose build app
wsl.exe -d Ubuntu-24.04 --exec docker compose up --no-build
```

从 Linux 或已有 Docker 的终端执行时，去掉 `wsl.exe -d Ubuntu-24.04 --exec` 前缀即可。首次启动需要拉取镜像和安装两个 Python 客户端。若在 Windows 关闭最后一个 WSL 前台会话后发现连接被拒绝，先查看 `wsl.exe --list --running`，再用上述前台方式启动。

- [工作台](http://127.0.0.1:18765/) 使用独立的 PostgreSQL，和默认桌面 SQLite 分开。
- [Prometheus](http://127.0.0.1:19090/targets) 采集 [工作台指标](http://127.0.0.1:18765/metrics)，可查询 `prism_runs`、`prism_trace_events_total` 和 `prism_feedback_total`。
- Redis 与 PostgreSQL 只在 Compose 内网提供服务。`PRISM_PORT`、`PRISM_PROM_PORT`、`PRISM_TENANT` 和 `PRISM_PG_PASSWORD` 可通过 Compose 的本地 `.env` 覆盖。示例数据库凭据仅用于本机开发。自定义密码请使用 URI 安全字符，并在首次初始化数据卷前设置。
- 队列只发送任务编号，Redis 消费组为 `prism-workers`。数据库租约阻止重复写入。每 30 秒核对待投递任务，待确认消息空闲 160 秒后可接管。失败记录以数据库中的 `dead` 状态为准，死信流保留最近的失败事件。
- 容器工作台将新审查排队，手动恢复命令与 CLI 的 `review` 同步执行。数据库写入失败时工作进程不会提前确认对应消息。

在同目录另一终端执行以下测试。`smoke_stack` 需要已启动的栈，会新建一条订单演示记录。容器测试使用随机租户和独立 Redis 测试库，推荐在专用验收环境运行。

```powershell
wsl.exe -d Ubuntu-24.04 --exec docker compose ps
wsl.exe -d Ubuntu-24.04 --exec docker compose run --rm --no-deps test
python -X utf8 -m tests.smoke_stack
wsl.exe -d Ubuntu-24.04 --exec docker compose logs --tail 30 worker
```

按 Ctrl+C 结束前台服务。要移除已停止的容器和网络，并保留数据库卷，执行 `wsl.exe -d Ubuntu-24.04 --exec docker compose down`。不需要删除任何已有数据目录。

## 浏览器验收

浏览器测试是可选开发工具。需要 Node.js、可被 `require('playwright')` 解析的 Playwright 和浏览器。当前机器可直接使用 Codex 自带的模块和 Edge。其他电脑可在独立测试环境中安装 Playwright，并将 `PRISM_BROWSER` 设为已安装的浏览器通道。

```powershell
$env:NODE_PATH = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\node_modules"
$env:PRISM_BROWSER = 'msedge'
node --test --test-concurrency=1 tests/ui/live.cjs tests/ui/workbench.cjs tests/ui/github.cjs tests/ui/coverage.cjs
```

`live.cjs` 将拉起使用临时数据库的真实 Python 服务，运行完成后关闭。用例通过网页上传样例，触发步数暂停与恢复，下载并比对 JSON 和补丁，记录误报与漏报，评测、演进、回滚，最后在 390 像素宽度检查手机显示。`workbench.cjs` 单独校验大文件、长路径、危险文本转义、键盘、失败恢复和窄屏。设置 `PRISM_SHOTS=1` 后重新运行会更新 [界面截图](images/review.png)。
