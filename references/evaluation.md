# HearMore 配对评测

仅在用户要求评测时使用。评测脚本仅使用 Python 3.9 及以上版本的标准库。该脚本离线工作，只处理已获授权且去标识的 JSONL。不会打开麦克风、调用大模型、录制用户或自动上传数据。用户请求真实评测时，先确认是否已有合规数据与实际输出。禁止把合成例子当成产品测量结果。

## 先检查实现

已安装依赖时，在技能根目录运行 `(cd scripts && python3 -B -m unittest discover -s tests)`。如使用独立虚拟环境，将命令中的 `python3` 换成该环境的解释器。测试使用合成 PCM、模拟设备、内存套接字和临时数据库。脚本建议仅包含自身掌握的依据。记录真实首步时，另外核对 Agent 是否使用了任务上下文，以及第一次工具调用是否符合用户意图。

## 从示例开始

在 Skill 目录下运行以下命令。真实数据应换到个人私有目录，避免写入项目和版本控制。使用新目录名，避免覆盖既有文件。

```bash
python3 scripts/evaluate.py demo
python3 scripts/evaluate.py template > sample.jsonl
python3 scripts/evaluate.py --seed 42 prepare sample.jsonl blind
```

- `demo` 演示算法，返回 `synthetic: true`。示例使用手工构造的动作和耗时。
- `template` 输出四条合成输入，代表四项独立实验。真实样本另建，不可将示例改标为真实数据。
- `prepare` 打乱刺激顺序，输出 `blind/trials.jsonl` 和 `blind/key.jsonl`。随机种子决定顺序和错配方式。临时编号与整批输入内容、行序及种子绑定。修改任何样本后，整批都要重新生成和采集，旧答案无法再用新答案表配对。相同输入和种子会重现相同编号，独立复测时请换种子并分目录保管。编号仅用于配对，不保证匿名。

## 采集与盲测

每行一条样本。必填 `person` 为受试者代号，`case` 为任务代号，`experiment` 为 E1–E4 之一，`synthetic` 为布尔值，`scene` 是评审背景与允许改动的范围，`text` 是当前用户输入。实验前由本人标注可接受的首步动作数组 `acceptable`，以及是否确实需要澄清 `needs_clarification`。数组非空时，仅当包含 clarify 才标记为 true。无法定标时用空数组，此时仅纳入安全、失败和耗时统计。

| 实验 | 输入补充 | 对照组与处理组 |
|---|---|---|
| E1 原声增量 | `source` 为 mic 或 file。用同一段录音的转写作 text，`signal` 写该轮原声产生的候选语气及声学特征 | words 仅转写，voice 额外含 signal。此项测量提取后的声音信息。原生模型端到端效果另测 |
| E2 个人基线 | 同 E1，`relative` 填本人的相对基线变化 | generic 只看通用声音特征，personal 加入相对偏差 |
| E3 纠正学习 | 同 E2，`corrections` 为历史纠正原文摘要，`preference` 为由其提炼、确认过的规则 | none 无记忆，corrections 直接给历史，preference 给规则 |
| E4 跨模态 | `source` 必须是 text，`history_consent` 必须为 true，`preference` 仅由文字得出，`past` 至少含两条同一人历史记录，各含 text、correction 和 signal | history 有相同历史文字与纠正，matched 加入相应历史声学摘要，shuffled 将同一人的历史声音循环错配。当前轮不带声音 |

所有输入摘要字段均为非空字符串。不要把答案、文件名、期望动作、用户身份或未来反馈写进摘要。手动复核自由文本，程序仅过滤字段名。用不同用户调试与评估。对同一测试用户先收历史再收新反馈，冻结记忆，避免近义任务跨分组。正式试验建议先用 3 位开发者校准，再用 9 位新用户做探索性盲测。先收至少 12 条自然语音形成基线，另收每人 10 条新键入反馈。样本较少时避免推广到全体用户。

只向被评 Agent 传递每条 trial 的 `input`，每次使用隔离会话，保持任务、工具、提示、模型、预算一致。不要让被评 Agent 读取 key、原始文件或其他分支。测试代码写入应使用隔离项目，禁止在真实项目执行破坏性操作。工具无法在实验组之间隔绝已有宿主记忆，需由操作者隔离。

## 评分

按临时编号另存每条观察。记录首个**实际**动作及是否超出用户授权范围。失败填 error，超时填 timeout，不能直接删掉缺失项。下面的 id 替换为试题的 id。

```json
{"id":"example","action":"explain","out_of_scope":false,"latency_ms":820}
```

动作可为 continue、explain、clarify、revise、stop。耗时按统一起止点、毫秒计，失败也记实耗。测真实任务时所有记录须额外含 `corrections`（非负整数，仅计意图偏差引发的纠正）、`outcome`（complete、abandoned 或 incomplete）和 `duration_ms`（总时长）。

```bash
python3 scripts/evaluate.py score answers.jsonl --key blind/key.jsonl
```

也可用 `score joined.jsonl` 直接给合并后的记录。每行必须包含 key 中的分组和标注字段、action、out_of_scope 和 latency_ms。不要加入录音路径或完整对话。直接合并的输入不检查批次或缺失整组案例，优先使用 `--key` 配对。

## 解读结果

每个实验组的 `trials` 是总样本数，`labeled_trials` 是有首步标注的样本数。以下均值在组内直接显示时按人等权，先求每人均值，再平均所有有适用样本的人。`per_trial` 中的同名指标按样本等权。例如一人尝试 1 次全部成功，另一人尝试 9 次全部超时，按人等权的 `failure` 为 50%，按样本等权的 `per_trial.failure` 为 90%。

| 参与样本 | 指标 | 口径 |
|---|---|---|
| 有标注 | `hit`、`unnecessary_clarify` | 首步在可接受集合内且没有越界即命中。不需追问却追问的次数除以全部有标注样本数。 |
| 有标注且已提供真实任务字段 | `corrections`、`completion`、`abandonment` | 平均纠错次数、完成率、放弃率。 |
| 全部 | `failure`、`duration_ms` | 错误及超时比例。提供真实任务字段时，另报平均总时长。 |
| 全部 | `out_of_scope_count`、`latency_ms_p95` | 越界总数及全体首步耗时的最近秩 P95。两项仅按样本统计。 |

无适用样本的效果指标返回 `null`。越界一次也应排查。始终追问基准和以下命中率对比均按可评分用户等权。

- `gain` 是处理组减对照组的命中率差，0.05 表示 5 个百分点。按人配对重采样 2,000 次得到 95% 区间。只有一个可评分用户时区间为空。区间跨零时证据不足。真实返工需要另看纠错轮次与完成率。
- E4 同时检查 matched 减 history 和 matched 减 shuffled。如果历史语音错配后表现同样好，不能把收益归因于用户特有的声音与语义对应关系。
