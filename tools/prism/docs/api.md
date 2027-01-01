# Prism 本地接口

工作台和命令行共享服务，浏览器通过同源请求操作启动时绑定的租户。时间为带 Z 的 ISO 8601，数值占比为 0 到 1。POST 请求需 application/json。HTTP 4xx 或 5xx 返回 {"error":"可直接显示的中文"}。路径不带结尾斜线。

## 公开 GitHub 仓库

浏览器只访问同源服务，仓库地址由后端校验。外部访问仅限匿名 HTTPS GET 到 GitHub REST API。每个租户保存一个仓库快照。绑定、同步、请求分支或文件列表、导入审查和主动补全上下文需要联网。所有写入都在本地数据库完成。

| 方法及路径 | 输入和结果 |
| --- | --- |
| `GET /api/github` | 返回 `{"binding":null}` 或当前仓库快照，读取缓存不联网 |
| `POST /api/github/bind` | `{"repo":"owner/repo"}`，也接受 GitHub 仓库主页，返回快照 |
| `POST /api/github/branches` | 提交当前 `revision`，返回 `{"branches":["main","feature/orders"]}`。不修改快照 |
| `POST /api/github/sync` | 提交当前 `revision`，可选 `branch` 指定最近提交的来源分支。成功后返回新快照，失败保留旧快照 |
| `POST /api/github/files` | 输入 `revision`、`kind`、`id`，返回 `files`，各项含 `path`、`bytes`、`hunks`、`binary` |
| `POST /api/github/review` | 同上，可加非空 `files` 字符串数组选取部分路径，201 返回任务详情 |
| `POST /api/github/unbind` | 提交当前 `revision`，返回 `{"binding":null}`。解绑保留已有审查 |

快照含 `repo`、`repo_id`、`branch`、`language`、`pulls_enabled`、`revision`、`synced_at`、`pulls`、`commits`。两个列表各最多 20 条。选择项的 `kind` 取 `pull` 或 `commit`，`id` 取对应列表原值，分别是 PR 编号字符串或完整 SHA。各项含 `sha`、`title`、`author`、`date` 和最近一次未归档审查的 `run_id` 或 null。PR 还记录 `base_sha`。若最近一次审查已归档，列表不再显示该结果。

快照中的 `branch` 是仓库默认分支，`commit_branch` 是最近提交列表对应的分支。旧快照缺少后者时使用默认分支。选择器读取[分支列表](https://docs.github.com/en/rest/branches/branches#list-branches)前 100 个结果，并保留默认分支。选择非默认分支时，服务核对远端返回的名字和提交编号，再按该编号读取[提交列表](https://docs.github.com/en/rest/commits/commits#list-commits)。普通同步保留所选非默认分支。手动指定的名字失效时不会改选其他分支。

同步后请使用新版本。过期选择、已变更的 PR 或仓库、不可用的分支返回 409。无权限或目标不存在时返回 404，限流返回 429，连接或响应异常返回 502。导入结果的 `source` 记录 GitHub 来源和原始文件数。提交额外记录 `source.branch`，同一仓库中同一 SHA 可跨分支查看已有结果。PR 额外记录基准 SHA，发生文本转码时附带 `converted` 路径列表。手工输入不接受来源字段。任务详情会明确列出部分审查范围。

## 审查

已关联的 GitHub 条目通过 `run_id` 指向最近的可见报告，`review` 摘要包含 `status`、`verdict`、`counts`、`file_count` 和可选的 `total_files`。列表不返回差异原文。

`POST /api/runs/{id}/rerun` 接收空对象 `{}`，按当前策略新建一次审查并以 201 返回任务详情。未完成的任务返回 409。新报告的 `rerun_of` 指向直接来源，旧报告可经 `latest_rerun_id` 找到最新复审。原始差异、仓库、提交编号和已选文件均沿用保存的输入。解绑后也可复查，只有相同仓库身份的绑定才更新本地关联。复审不访问 GitHub。

完成的新报告包含按路径匹配的 `coverage` 数组。`change` 可为 added、modified、deleted、renamed、copied、binary 或 metadata。`status` 可为 checked、partial 或 skipped，分别表示列出的专项检查已执行、范围受限或未执行内容检查。`checks` 和 `details` 记录检查项、数量与限制。旧报告缺少 coverage 时不追填未经执行的结果。删除侧证据以 `evidence.side=old` 标识，行号指向原文件。其他证据默认使用变更后行号。报告中的 `diff` 为完整输入，可能含环境配置原值。

对于检查过新增代码的 Python 文件，`coverage[].python_hunks` 记录整段成功解析的 `full`、按完整文件解析的 `context`（可缺省，默认 0）、排除边缘旧上下文后恢复解析的 `recovered` 和未能解析的 `failed` 数量。四项之和为该文件含新增行的片段数。后两项任一非零时，该文件标为 `partial`。缺少 `python_hunks` 时不能推断解析数量。行、列以原始新文件为准。

可补全的 GitHub 报告会包含 `context_paths` 路径列表。`POST /api/runs/{id}/context` 接收 `{"files":["src/tasks.py"]}`，路径必须来自该报告，不能重复。每次限 1 到 8 个文件。服务按报告的原始提交 SHA 从 [GitHub Contents API](https://docs.github.com/en/rest/repos/contents#get-repository-content) 读取对应文件，检查文件标识、大小、原差异内容和行号，保留原始缩进解析完整文件。单文件不超过 256 KiB，包含已有补全内容在内合计不超过 1 MiB。不会接收自填地址、提交号、源码或令牌。

成功返回 201，新报告的 `source.context_files` 列出累计补全文件，`rerun_of` 指向原报告。补全源码只保存到任务输入，下载报告保留原差异及证据。后续普通复审可离线复用。失败时整批不创建新记录。路径或内容不匹配返回 400，仓库解绑或读取期间快照改变返回 409。PR 导入还会在选择文件前核对完整差异的文件数、增删行数和下载前后版本。

- GET /api/state 返回 {runs:[RunSummary], version:"v1", mode:"offline" 或 "model", storage:"sqlite" 或 "postgres", rules:{规则ID:"标题"}, tenant:"local", demo:{title,repo,diff}}。任务按最近在前排列。GET /api/runs?limit=50&offset=0 返回 {runs:[RunSummary],total:int}。
- 状态还包含 `github`（null 或仅含 repo 的对象）、`java_demo`（格式同 demo）和 `java_available`。后者只表示当前主机可定位 Java 工具和解析器，实际执行取决于工作进程的 JDK 与解析结果。
- Java 规则 `REL005` 至 `REL008` 的证据包含 `kind=ast`、`node`、`end_line` 和 `detail`。对应节点为 CatchTree、BinaryTree 或 ReturnTree。未命中也有范围提醒。
- POST /api/runs 使用 {title,repo,diff}，可选 max_steps（默认 80）、timeout（秒，默认 30）、token_budget（默认 4096）。返回 Run 详情，本地同步，队列模式可能为 queued 或 running，轮询详情直到结束。
- GET /api/runs/{id} 返回 Run 详情。POST /api/runs/{id}/resume 使用 {} 恢复中断或死信任务。手工恢复有新的预算，attempt 展示单次额度和剩余量，steps 为累计用量，max_steps 为累计上限。GET /api/runs/{id}/report 和 GET /api/runs/{id}/patch 为附件下载，未通过复扫的补丁返回 404。
- POST /api/feedback 使用 {run_id,kind:"fp",finding_id,note:"可选"} 或 {run_id,kind:"fn",rule:"已有规则ID",note:"可选"}。返回 {created:bool}，相同反馈幂等。详情含已记录的反馈，误报可显示已标记。

RunSummary 示例如下。status 取 queued/running/paused/completed/dead，verdict 为 block（高危）、review（有中低风险、退回或警告）、pass（未命中）、pending（未完成）。version 为策略版本。

```json
{"id":"123abc","title":"调整订单同步逻辑","repo":"demo/orders","created_at":"2026-12-27T13:00:00Z","status":"completed","verdict":"block","version":"v1","duration_ms":12,"added":20,"removed":5,"file_count":2,"counts":{"high":1,"medium":0,"low":0}}
```

Run 包含以上全部字段，加以下字段。trace 可做按顺序播放、前后步进和查看 JSON 明细。所有数据包括路径、事件都当作不可信文本。gates 代表对该条发现能否发布的检查，和整体 PR 是否通过相互独立。

```json
{
  "diff":"...", "error":"", "warnings":[], "files":[{"path":"app.py","added":20,"removed":5}],
  "coverage":[{"path":"app.py","change":"modified","status":"checked","checks":["合并冲突标记","Python 新增代码语法树与可靠性规则"],"details":["新增 20 行，整段解析 1 / 1 个含新增行的片段。"],"python_hunks":{"full":1,"recovered":0,"failed":0}}],
  "roles":["security","reliability"],"steps":9,"rounds":0,"max_steps":80,"timeout":30,"token_budget":4096,
  "findings":[{"id":"f1","rule":"rule.id","title":"标题","role":"security","severity":"high","path":"app.py","line":8,"snippet":"...","confidence":0.95,"evidence":{"kind":"ast","detail":"证据说明"},"fix":"修复建议","test":"测试建议","gates":{"format":true,"evidence":true,"confidence":true,"release":true}}],
  "rejected":[{"rule":"rule.id","reason":"证据不足"}],
  "repair":{"patch":"...","verified":true,"summary":"说明","fixed":["f1"]},
  "trace":[{"seq":1,"at":"2026-12-27T13:00:00Z","agent":"planner","action":"plan","message":"选派安全与可靠性审查","data":{},"elapsed_ms":1}],
  "feedback":[{"kind":"fp","rule":"rule.id","finding_id":"f1","note":"","created_at":"..."}]
}
```

## 评测与策略

- GET /api/evolution 返回 Evolution。POST /api/evaluate 使用 {} 仅测当前版本。POST /api/evolve 使用 {train:true} 允许使用受控训练集误漏与已收集人工反馈，{train:false} 仅使用人工反馈。通过验证和留出集门槛后才启用候选。POST /api/rollback 使用 {} 回滚至 rollback_to 指向的上一个实际启用版本。这三个 POST 都返回更新后的 Evolution 和 message 字段。
- Evaluation 中 validation 与 holdout 各一个 Metrics，均含 count,tp,fp,fn,precision,recall,f1,high_recall,clean_accuracy (后三项和精确率召回率为 0~1)。无报告时 report 为 null。对比模式 report.candidate 有值，单独评测为 null。版本按新到旧排序，决策用 passed 和 reasons。clusters 为用户反馈汇总，版本按租户生效。
- GET /healthz 和 /metrics 用于状态检查与 Prometheus。

```json
{
  "version":"v1","can_rollback":false,
  "versions":[{"version":"v1","parent":null,"created_at":"...","skills":{"enable":[],"suppress":[]}}],
  "feedback_count":1, "clusters":[{"kind":"fp","rule":"rule.id","count":1}],
  "dataset":{"train":60,"validation":20,"holdout":20},
  "report":{"created_at":"...","version":"v1","baseline":{"validation":{},"holdout":{}},"candidate":null,"passed":null,"reasons":[]},
  "message":""
}
```

trace_clusters 将反馈按规则、类型与最后可观察的审查阶段分组。report.failure_clusters 是训练集误报和漏报汇总，candidate_guidance 是从规则枚举生成的角色提示词。评测报告不包含逐条留出标签。versions.parent 是版本首次登记时的父版本，与重新启用时的回滚目标可能不同。
