# 记忆操作

所有命令沿用主文件的脚本入口。文字和规则一律用标准输入，使用带单引号且与内容不冲突的 here-document 或等价的结构化数据通道，不能用 eval、字符串拼接的命令或未转义变量。以下示例的路径和轮次编号需替换成实际值。

## 读取与授权

- `settings` 显示开关。用户同意保留本地统计、30 分钟反馈编号与已确认习惯后才 `settings learning on`，停学用 `settings learning off`。关闭阻止新增记录，已有偏好仍可读取。停学不自动删除。
- `profile` 读取匿名设备和样本数，`memory` 只列本项目与本人通用偏好。有效期 90 天，过期在后续访问时清理。每个设备最多 60 条有效摘要，单项达到 12 条且有足够差异才计算相对偏差。没有声音时不伪造数据。偏好按项目、任务阶段、有效期与表达匹配。仅精确表达和有限的通用评审同义说法参与规则建议。字面部分重合仅供宿主核对。
- 示例仅展示读法。运行前将 `<ROOT>` 替换为技能绝对目录。

```bash
python3 -IB "<ROOT>/scripts/rb.py" text --context review <<'RB_TEXT_PAYLOAD'
你就这么改啊？
RB_TEXT_PAYLOAD
```

## 确认与写入

用户仅纠正当前理解就调整本次答复。出现「以后、请记住」或明确确认后，才允许保存最小化摘要。若关闭学习，先说明会写什么，再根据用户选择打开。禁止保存用户的完整对话、原始音频、密钥或任务代码。

1. 使用上轮回执的 `evidence.turn_id`。只有 `tracked=true`、来源和项目均明确时，`remember --turn-id <实际编号> --confirmed`，由数据库校验绑定与时效。无关、过期、存在多个候选或绑定冲突时不要尝试其他编号。
2. 用户独立声明一条新规则，可用 `remember --new-rule --context review --confirmed`。拒绝把绑定失败的纠正自动转换为新规则。默认作用域为当前项目。仅用户明确说所有项目通用才另加 `--scope personal`。
3. 标准输入提供 JSON，对应 `trigger` 场景摘要（最多 100 字），`action` 仅 `explain` 或 `clarify`，`focus` 从 `scope / method / target / attribute / unspecified` 选择。优先沿用已有的相同触发摘要以覆盖同范围旧规则。新旧冲突时先核对用户希望替换的规则。
4. 仅在 `saved=true` 时告知用户具体记住了什么和适用范围。同一编号同样内容可安全重试。

```bash
python3 -IB "<ROOT>/scripts/rb.py" remember --new-rule --context review --confirmed <<'RB_PREFERENCE'
{"trigger":"评审中反问是否改完","action":"explain","focus":"scope"}
RB_PREFERENCE
```

## 清除

明确请求删除指定规则时，先核对当前可见记录与编号，`forget <编号> --confirmed`。结果为 false 时说明没有匹配项。清空全部数据先运行 `reset` 预览数量，告知包括所有项目、设备基线和待处理反馈。等用户另一次明确确认再运行 `reset --confirm-all`。凭据和设置保留。不能撤回进入宿主会话或模型服务的历史。
