"""A conservative first-action hint. The host reviews task scope and every action."""
import re
import unicodedata
from memory import match_strength

# Deliberately narrow. Quoted directives, negated phrases and multi-step instructions
# must be reviewed by the host rather than treated as direct action requests.
CLAUSE = re.compile(r"[,。;!\n]|但是|不过|然后")
STOP = re.compile(
    r"^(?:请|你|麻烦|那|好|好的|我们|这个|那个|这里|这块|这部分|先|暂时|现在|还是|等等|算了|不对)*"
    r"(?:(?:不用|不要|别|不许|不准)(?:再|继续|往下)?(?:改|动|做|继续|执行|写|修改|操作|处理)"
    r"|停|暂停|停下|停下来|停止|到这|等一下|等等|停一下|打住|算了|不改了|不做了|取消|stop)"
    r"(?:一下|吧|了|先|啊|哈|后面的操作|当前任务|修改|执行)*$"
)
STOP_IN_SPEECH = re.compile(
    r"(?:先停一下|先停下来|先别动|先别改|不要再改了|不改了|别改了|算了不要改)"
    r"(?:$|先|我|等|再|解释|说|给|让|告诉|看看|列|为什么)"
)
LIMIT = re.compile(r"(?:先)?(?:不要|别)(?:动|改)(?:其他|其它|其余|别的)(?:地方|部分|文件|内容|地方了)?$")
CONTINUE = re.compile(r"^(?:好|好的|请|那就|那|可以|就)?(?:继续|接着)(?:吧|做吧|下一步|执行|做|照计划|检查剩下的文件|检查剩下[一二两三四五六七八九十0-9]+个文件|按原计划|往下做|之前的任务)?$")
WORD = re.compile(r"[^\w]+")
SCOPE = re.compile(r"就这|就改|才改|只改|只有|(?:就|算)(?:改|做|写|调|检查)(?:好|完)|就算|算改完|都改|哪几|多少|遗漏|漏[了掉]|范围|没改|这些|了哪些|改了什么")
METHOD = re.compile(r"为什么|为了什么|为何|理由|怎么改的|怎么做的|怎么实现|思路|原因|怎么设计")
QUESTION = re.compile(r"要不要|能否|怎么|为什么|是不是|可不可以|会不会|该不该|好不好|行不行|对不对|合不合适|怎么样|有没有|不太|不够|不合适|不好|感觉|难道|还是|几个|哪些|多大|多高|要改吗|改吗|你觉得|能不能|可否|还有什么|能.*吗|[吗呢]$|这样改|就这么|真的吗|就这样|算改完")
AMBIGUOUS = re.compile(r"^(?:行[吧啊]?|好[啊吧的]?|可以[啊吧]?|就这样[吧啊]?|嗯+|随便[吧]?|也行|这样可以|你就这么改啊|可以了|就这么改|就这些|这样啊|(?:你|这|那)?就(?:算)?(?:改|做|写|调|检查)(?:好|完)(?:了吗|了)?|你看着办)$")
REQUEST = re.compile(
    r"^(?:请|麻烦你|你|现在|先|就|只|帮我|直接|再|立刻)*"
    r"(?:(?:把|将).+?(?:改成|改到|改为|调整为|调到|调成|替换成|设为|换成|变成|增加|补上).+"
    r"|(?:修改|新增|替换|调整|补上)(?!了|过|的|前|后).{2,})$"
)
READ_ONLY = re.compile(r"列出|列一下|列个|对比|比较|解释|说明|说说|分析|看一看|给我看|给我讲|预览一下|总结|展示|讲讲|看一下|只读")
FORBIDDEN = re.compile(
    r"别动|不要|不用|不需要|先别|别再|不能|取消|暂时不|不许|不准|不想|别改|不改|不做|不对|算了|等等|等一下|停下|暂停|停止"
    r"|删|移除|清空|发布|提交|发给|转账|上线|推送|回滚|撤回|覆盖|发送|部署|如果|假如|假设|比如|举例|是否|先不|而是"
    r"|没让|没说|没叫|没有让|没有要求|不确定|不一定|再想想|再考虑|只是假设|例子|示例|的话|似乎|好像|已经|刚才|刚刚"
)
REPORTED = re.compile(r"(?:[他她]们?|有人|客户|用户|同事|老板)(?:刚才|之前)?(?:说|提到|要求|问)|假设|比如|举例|转述|原话|如果我说|我说过")
ATTRIBUTE = re.compile(r"字号|宽度|颜色|高度|大小|间距|像素|字体|百分之|px")


def hint(evidence, preferences):
    """Generate a bounded suggestion for one task. No file or tool operations."""
    if evidence["status"] == "failed" or evidence.get("source") == "file":
        return None
    text = unicodedata.normalize("NFKC", evidence["text"].strip())
    key = WORD.sub("", text.casefold())
    voice = evidence.get("cue") or {}
    emphasis = voice.get("emphasis") or ""
    cues = voice.get("stance") in {"questioning", "confused", "frustrated", "hesitant"} or voice.get("contour") == "rise"
    question = "?" in text or bool(QUESTION.search(key))
    focus = "method" if METHOD.search(key) else "scope" if SCOPE.search(key) else "attribute" if ATTRIBUTE.search(key) else "unspecified"

    def result(action, attention, *basis, pref=None):
        return dict(version="0.1", turn_id=evidence["turn_id"], action=action, focus=attention,
                    basis=list(basis), preference_ids=[pref["preference_id"]] if pref else [],
                    grants_permission=False)

    quoted = bool(re.search(r"""["'“”‘’「」『』《》`]""", text))
    if quoted or REPORTED.search(key):
        return result("clarify", "scope", "uncertainty")
    clauses = CLAUSE.split(text)
    for clause in clauses:
        part = WORD.sub("", clause.casefold())
        if not part or "?" in clause or QUESTION.search(part):
            continue
        if STOP.fullmatch(part) or (STOP_IN_SPEECH.search(part)
                                    and not re.search(r"如果|假如|[我你他她]说|应该|是否", part)):
            return result("stop", "unspecified", "explicit")
    if re.search(r"^(?:你|请|先)*(?:改了哪几|做了哪几|还有哪些没改|改了什么|修改了哪些)", key):
        return result("explain", "scope", "explicit")
    if (METHOD.search(key) or READ_ONLY.search(key)) and not AMBIGUOUS.fullmatch(key):
        return result("explain", focus, "explicit")
    if evidence["status"] == "partial":
        return result("explain" if focus != "unspecified" or question else "clarify", focus, "uncertainty")
    # "别动其他地方" constrains one request. A separate "别动" withdraws it.
    bounded = LIMIT.sub("", key)
    if FORBIDDEN.search(bounded) or "\n" in text:
        return result("clarify", "scope", "uncertainty")
    proceed = CONTINUE.fullmatch(key)
    change = REQUEST.fullmatch(bounded)
    if (proceed or change) and not question and not AMBIGUOUS.fullmatch(key):
        if cues:
            return result("clarify", "scope", "voice_cue", "uncertainty")
        if proceed:
            return result("continue", "unspecified", "explicit")
        if sum(bool(LIMIT.sub("", WORD.sub("", c))) for c in clauses) > 1:
            return result("clarify", "scope", "uncertainty")
        # A report about a completed edit is not a new instruction.
        if re.search(r"(?:了|过|的吗|这件事|的事|这事)$", bounded):
            return result("clarify", "scope", "uncertainty")
        if not re.search(r"这个|那个|它|然后|接着|再把|说的|指令|以后|先看|等我|之前|先问|先给我|先确认|先发", key):
            return result("revise", "attribute" if ATTRIBUTE.search(key) else "target", "explicit")
    if emphasis:
        if emphasis in {"就", "才", "只", "这些", "这么点"}:
            focus = "scope"
        elif emphasis in {"这么", "这样", "怎么", "为什么"}:
            focus = "method"
        elif ATTRIBUTE.search(emphasis):
            focus = "attribute"
        elif emphasis in {"按钮", "标题", "左边", "右边", "这个", "那个"}:
            focus = "target"
    if question or AMBIGUOUS.fullmatch(key) or focus != "unspecified" or cues:
        # Shared focus alone is never evidence of expression similarity.
        candidates = []
        for pref in preferences:
            strength = match_strength(key, pref["trigger"])
            if strength < 0.8 or pref["preferred_action"] not in ("clarify", "explain"):
                continue
            if focus != "unspecified" and pref["focus"] not in (focus, "unspecified"):
                continue
            candidates.append(((strength, pref["scope"] == "project"), pref))
        if candidates:
            rank = max(r for r, _ in candidates)
            best = [p for r, p in candidates if r == rank]
            if len({(p["preferred_action"], p["focus"]) for p in best}) > 1:
                return result("clarify", focus, "uncertainty")
            pref = best[0]
            return result(pref["preferred_action"], pref["focus"], "confirmed_preference", pref=pref)
        if cues or emphasis:
            return result("clarify" if focus == "unspecified" or AMBIGUOUS.fullmatch(key)
                          else "explain", focus, "voice_cue", "uncertainty")
        if (focus != "unspecified" or question) and not AMBIGUOUS.fullmatch(key):
            return result("explain", focus, "explicit" if question else "uncertainty")
    return result("clarify", focus, "uncertainty")
