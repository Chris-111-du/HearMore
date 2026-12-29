# HearMore

**同一句话，多听懂一点。**

A Codex skill that combines voice cues with confirmed preferences to interpret Chinese feedback.

假设你让 Codex 改三个地方，预览却只改了一处。你说「你就这么改啊？」。重读「就」时，你可能想核对还有什么没改。重读「这么」时，你可能想问为什么用这种方法。HearMore 把转写、声音线索和已确认的偏好交给 Codex，由它对照实际任务回答。语气无法授权写文件、提交代码或对外发送。

**实验预览。** 离线示例只演示判断流程。真机收音、Qwen 在线识别、语气是否能减少返工还需实测。文字模式只复用确认过的偏好，不推断打字时的声音。

## 先花一分钟试一下

```bash
git clone https://github.com/Chris-111-du/HearMore.git
cd HearMore
```

在项目根目录使用 Python 3.10+。目标环境是 macOS 上的本地 Codex，离线演示也可在 Linux 上运行。演示不需要额外依赖、麦克风或 API Key。

```bash
python3 -IB scripts/rb.py demo | python3 -c '
import json, sys
d = json.load(sys.stdin)
print("模拟语音反馈", d["first"]["evidence"]["text"])
print("用户确认", d["correction"])
print("再次打字", d["before"]["evidence"]["text"])
print("纠正前", d["before"]["decision"]["action"])
print("纠正后", d["after"]["decision"]["action"])
'
```

同一句「这就算改完了？」从 `clarify`（先问清楚）变为 `explain`（优先核对范围）。演示用完会删除临时记忆。你也可以单独试试这两句，检查输出中的 `decision.action`。

```bash
python3 -IB scripts/rb.py text '把标题改成蓝色，先别动'
python3 -IB scripts/rb.py text '把标题改成 18px 会不会太小'
```

预期分别是 `stop` 和 `explain`。这是给宿主的首步建议，脚本没有修改项目的工具。

## 在本地 Codex 中试用

审阅源码后，从包含 `SKILL.md` 的项目根目录运行下方命令。它只在目标路径不存在时创建个人目录链接，需保留当前项目路径。

```bash
mkdir -p "$HOME/.agents/skills"
target="$HOME/.agents/skills/hearmore"
if [ -e "$target" ] || [ -L "$target" ]; then
  echo "检测到同名目录，未作改动。"
else
  ln -s "$PWD" "$target"
fi
```

在目标项目中显式输入 `$hearmore demo`。若已通过其他方式安装同名版本，先确认调用的是哪一份。参考 [Codex 的加载路径与调用方式](https://developers.openai.com/codex/skills/)。

| 入口 | 用途 |
|---|---|
| `$hearmore doctor` | 检查本地依赖、凭据是否已配置、设备可见性。不会验证云端鉴权。 |
| `$hearmore text 这就算改完了？` | 结合当前项目的偏好理解文字，不开麦。 |
| `$hearmore practice` | 需先完成语音配置并授权。原声会上传，结果只用于检查，不进入个人基线。 |
| `$hearmore` | 在明确请求并获准后录制一句，停顿约一秒结束。 |
| `$hearmore memory` | 查看可见偏好。保存、忘记和清空见[记忆说明](references/memory.md)。 |

## 使用真实声音之前

1. 先运行 `python3 -IB scripts/rb.py doctor`，再按[本地设置](references/setup.md)在个人终端准备音频依赖和北京地域工作空间。不要把 API Key 粘贴到对话、代码、Issue 或日志。
2. 录音和本地学习默认关闭，分别授权。开始录音前确认周围没有其他人的声音或敏感信息。获得音频授权后，录音分片会通过网络发给北京地域的 `qwen-audio-3.1-realtime-flash`，可能产生费用。转写和分析结果会进入当前 Codex 会话。
3. 先用试录确认转写。语气线索可能错误，录音过短、噪声和长停顿也可能导致误判。取消或关闭授权不能收回已发送的音频。用户不必为体验语音开启学习。
4. 开启学习后，本机用 SQLite 保存声学统计、短期反馈编号和确认过的偏好。程序不把原音或整段转写存入偏好库。关掉学习不会自动清除旧记录。应用没有说话人身份识别能力。

参考 [Qwen Audio WebSocket](https://help.aliyun.com/zh/model-studio/audio-realtime-websocket-access) 及[服务端事件](https://help.aliyun.com/zh/model-studio/qwen-audio-realtime-server-events)。

## 开发验证

从项目根目录运行。第一段命令会安装测试依赖，测试本身不访问外部模型、不录音。不要仅用根目录默认的 unittest 自动发现，可能发现零项。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install 'numpy>=1.26.4,<3' 'websockets>=15.0.1,<17'
(cd scripts && ../.venv/bin/python -B -m unittest discover -s tests)
python3 -IB scripts/evaluate.py demo
```

评测演示使用合成数据。详见[四组配对实验](references/evaluation.md)，包括如何单独测量语音信息、个人基线、明确纠正以及历史声学信息的增量。反馈问题时请只提交脱敏后的复现步骤。

## 许可证

[MIT](LICENSE)
