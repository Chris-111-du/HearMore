<p align="center">
  <img src="assets/cover.svg" alt="HearMore · 同一句话，多听懂一点。面向 AI Agent 的中文语音反馈技能" width="100%">
</p>

<p align="center">
  <img src="assets/stack.svg" alt="实验预览 · Python 3.10+ · Qwen Audio · MIT License" width="448">
</p>

<p align="center">
  <strong>说话时，让 Agent 听懂你的语言习惯。打字时，让它记得你确认过的偏好。</strong><br>
  <sub>Help your agent understand how you speak and remember your preferences when you type.</sub>
</p>

<p align="center">
  <a href="#一分钟体验">一分钟体验</a> · <a href="#接入-agent">安装</a> · <a href="#语音与隐私">语音与隐私</a> · <a href="references/evaluation.md">评测</a>
</p>

## 一句「你就这么改啊？」，两种意思

你让 Agent 改三处，预览里只变了一处。你是在问还有哪里没改，还是在问为什么这样改？

<p align="center">
  <img src="assets/scope.svg" width="390" alt="重读「就」，先问范围。要先核对哪几处还没改吗？">
  <img src="assets/method.svg" width="390" alt="重读「这么」，先问方法。要先解释为什么这样改吗？">
</p>

图中的波形仅作示意。HearMore 把转写、语气线索和你确认过的语言习惯交给 Agent，帮它判断该先核对范围，还是先解释改法。语气不会授予修改、提交或发布的权限。

## 一分钟体验

用 Python 3.10+ 在 macOS 或 Linux 上运行。离线演示使用模拟语音，无需麦克风、API Key 或第三方依赖。

```bash
git clone https://github.com/Chris-111-du/HearMore.git
cd HearMore
python3 -IB scripts/rb.py demo | python3 -c '
import json, sys
d = json.load(sys.stdin)
print("模拟语音反馈", d["first"]["evidence"]["text"])
print("你确认的偏好", d["correction"])
for step in ("before", "after"):
    print(step, d[step]["evidence"]["text"], d[step]["decision"]["action"])
'
```

> **你确认了一个习惯**　「以后我这样反问，先列已改和遗漏项。」

下次你打出同一句话，HearMore 给 Agent 的建议就变了。

| 文字反馈 | 确认偏好前 | 确认偏好后 |
| --- | --- | --- |
| 这就算改完了？ | `clarify` 先问你想核对什么 | `explain` 先列已改和遗漏项 |

演示结束后临时记忆会被删除。文字模式只能参考已确认的习惯，听不到你此刻的语气。

<details>
<summary><strong>再试两句文字反馈</strong></summary>

```bash
python3 -IB scripts/rb.py text '把标题改成蓝色，先别动'
python3 -IB scripts/rb.py text '把标题改成 18px 会不会太小'
```

查看输出里的 `decision.action`。第一句应为 `stop`，第二句应为 `explain`。两条命令都不会修改项目。

</details>

## 接入 Agent

以下示例适用于能从 `~/.agents/skills/` 加载技能、可在本地运行 Python 的 Agent。如果你的工具使用其他技能目录，请按它的安装说明加载 [SKILL.md](SKILL.md) 所在的完整目录。

审阅源码后，在 HearMore 仓库根目录运行以下命令。它会创建一个指向当前目录的链接，已有同名安装时会跳过。创建后请保留原目录。

```bash
mkdir -p "$HOME/.agents/skills"
target="$HOME/.agents/skills/hearmore"
if [ -e "$target" ] || [ -L "$target" ]; then
  echo "检测到同名目录，未作改动。"
else
  ln -s "$PWD" "$target"
fi
```

回到正在处理的项目，确认 Agent 加载了这份 HearMore。下表以 `$hearmore` 为调用示例，具体写法取决于你使用的工具。

| 调用示例 | 会发生什么 |
| --- | --- |
| `$hearmore demo` | 体验一次模拟语音纠正如何影响后续文字反馈 |
| `$hearmore text 这就算改完了？` | 结合当前项目的偏好理解文字，不开麦 |
| `$hearmore doctor` | 检查本地依赖、设备和凭据配置，不验证云端鉴权 |
| `$hearmore practice` | 配置并授权后试录一句，原声会上传，不触发任务或学习 |
| `$hearmore` | 配置并授权后录制一句反馈，停顿约一秒结束 |
| `$hearmore memory` | 查看当前可用的偏好，支持[保存、忘记和清空](references/memory.md) |

## 语音与隐私

**录音和本地学习默认关闭，分别授权。** 真机录音面向 macOS，需要 Agent 能在本地运行脚本并访问麦克风。先运行 `$hearmore doctor`，再按[语音设置指南](references/setup.md)配置麦克风、依赖和千问北京地域工作空间。

- **原声去向**　授权后，音频分片会发送至北京地域的 `qwen-audio-3.1-realtime-flash`，可能产生费用。转写和声音线索会进入当前 Agent 会话。取消无法收回已发出的分片。
- **本地记忆**　无需开启学习也能使用语音。开启学习后，本机 SQLite 保存声学统计、短期反馈编号和确认过的偏好。偏好库不保存原音或整段转写。关闭学习会保留旧记录。
- **使用边界**　不支持说话人身份识别。录音前先确认周围没有其他人的声音或敏感信息。请勿在聊天、仓库、Issue 或日志中粘贴密钥。

建议先试录一句，确认转写结果。噪声、长停顿或录音过短都可能导致误判。当前是实验预览版，真机收音、Qwen 在线识别效果，以及能否减少返工仍需实测。

## 开发与评测

<details>
<summary><strong>运行离线测试与合成数据评测</strong></summary>

在仓库根目录运行。安装依赖需要联网，测试本身不调用外部模型或麦克风。请在 `scripts` 目录下运行测试。在根目录直接运行 `unittest` 可能找不到任何用例。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install 'numpy>=1.26.4,<3' 'websockets>=15.0.1,<17'
(cd scripts && ../.venv/bin/python -B -m unittest discover -s tests)
python3 -IB scripts/evaluate.py demo
```

合成数据用来演示评分流程。要测量语音、个人基线和用户纠正各自的贡献，请参考[四组配对实验](references/evaluation.md)。反馈问题时请只提供脱敏后的复现步骤。

</details>

[Qwen Audio WebSocket](https://help.aliyun.com/zh/model-studio/audio-realtime-websocket-access) · [服务端事件](https://help.aliyun.com/zh/model-studio/qwen-audio-realtime-server-events) · [MIT 许可证](LICENSE)
