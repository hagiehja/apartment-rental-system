# 受控 PR 评测

在项目根目录使用 Python 3.8 或更新版本运行。只需标准库，命令不连接模型、不读写工作台数据库，也不会激活候选策略。

```powershell
python -m benchmarks
python -m unittest tests.test_benchmark tests.test_benchmark_cli -v
```

第一条命令输出 JSON。`train` 是空策略在训练集上的结果，`candidate_skills` 是只用训练集误报与漏报生成的一次性候选。`baseline` 和 `candidate` 分别展示两种策略的验证、留出指标。`passed` 与 `reasons` 给出晋级判断。运行成功与否看命令的退出状态，候选能否晋级看 `passed`。

复现入口调用同一个离线 `Runtime().review`，先评测 60 份训练 PR 并调用一次 `propose`，再将两个策略分别用于验证集和留出集，共 140 次审查。审查回调只收到差异文本与独立策略副本。验证和留出结果只参与晋级判断。为避免泄漏样本，命令输出仅保留汇总。要逐条核对训练集，可以从项目根目录运行下列命令。

```powershell
python -c "from prism.benchmark import cases; print(next(row for row in cases() if row['id'] == 'PET-02')['diff'])"
python -c "from prism.benchmark import evaluate; from prism.runtime import Runtime; print(evaluate(Runtime().review, {}, 'train')['errors'])"
```

## 数据来源与分组

100 份 Python PR 均为手工构造的合成数据，覆盖 10 个虚构仓库、110 个文件。每份 JSON 对应一个仓库，一条记录对应一次独立变更。仓库在训练、验证、留出三个目录间互斥。加载时根据目录和文件名确定分组和仓库，按文件路径和文件内记录顺序遍历。没有随机抽样。

| 数据集 | 仓库 | PR | 无标注 PR | 标注总数 | 高危标注 |
| --- | ---: | ---: | ---: | ---: | ---: |
| train | 6 | 60 | 23 | 44 | 15 |
| validation | 2 | 20 | 7 | 16 | 6 |
| holdout | 2 | 20 | 7 | 15 | 6 |

每个文件的 `before` 和 `after` 保存变更前后的完整短源码。省略 `before` 表示新增文件。加载器用 `difflib.unified_diff` 生成保留完整上下文的差异。人工真值在 `expected` 中独立存放，包含规则、严重度、新文件中从 1 开始的行号。路径取自 `files` 的键。源码只作文本和语法树分析，无须安装样本引用的包。测试会核对两端语法、差异范围、标注落点和仓库隔离，并在忽略路径、函数名、常见变量名、数字与字符串后检查语法树重复。

## 标注范围

| 规则 | 严重度 | 标注条件 |
| --- | --- | --- |
| SEC001 | high | 动态求值或执行代码。单参数、纯字面量常量字符串的 `eval` 作为阴性对照 |
| SEC002 | high | requests 或 httpx 请求显式传入 `verify=False` |
| REL001 | medium | requests 请求缺少超时或显式传入 `timeout=None`。常量 localhost 与 127.0.0.1 地址按本基准约定豁免 |
| REL002 | medium | 列表、字典、集合等可变默认参数，含推导式及对应的构造调用 |
| REL003 | medium | 裸捕获、捕获 Exception 或 BaseException 且只执行 pass |
| REL004 | medium | 协程直接调用 time.sleep，含直接导入和别名 |

仅标注变更新引入的问题，删除的风险和未改变的上下文不计。多行调用优先标注调用起始行，可变默认参数标在默认值行，异常处理标在 except 行。当这些行原本存在，仅参数或处理体发生改变时，使用相关的新增行。同一行可以有多条规则。例如 `PET-02` 的第 4 行同时有 SEC002 与 REL001。

## 计分和晋级

每份 PR 内按 `(rule, severity, path, line)` 做一对一精确匹配。每条真值最多消耗一次，额外重复告警计为误报。行号或严重度错误会留下一个误报和一个漏报。汇总时先累加全部 PR 的命中数 TP、误报数 FP 和漏报数 FN，再计算下列指标。

| 字段 | 计算方式 |
| --- | --- |
| precision | TP / (TP + FP) |
| recall | TP / (TP + FN) |
| f1 | 2TP / (2TP + FP + FN) |
| high_recall | 命中的高危真值数 / 高危真值总数 |
| clean_accuracy | 无标注且无告警的 PR 数 / 无标注 PR 数 |

分母为零时记 0。审查中断或结果格式错误会终止评测。报告的 `dataset_id` 是对该切分样本内容和标注做规范化 JSON 序列化后得到的 SHA-256 摘要。摘要不同、样本规模不符、统计矛盾、没有高危真值或缺少阴性样本时拒绝晋级。验证集 F1 必须严格提升，留出集 F1 至少持平。两组的高危召回和无标注 PR 准确率均不得下降。比较使用未舍入的数值。

这些样本刻意覆盖已知规则与例外，采用短文件和完整上下文。结果仅反映本组回归样本的表现。无标注表示在上述规则范围内没有新增问题。实际项目仍需结合团队约定判断，例如本机调用也可能超时。若根据留出集表现调整过规则，应在独立的新仓库上重新评估泛化能力。
