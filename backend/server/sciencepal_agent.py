"""SciencePal 专用 Agent 的契约（单一事实来源）。

为什么单独一个模块：同一份「输出什么字段、怎么表述」的规则原先分散在三处 ——
平台侧 Agent 的 system_prompt（在 SciencePal 控制台里）、本地模型回落的
`RECOMMEND_PROMPT`、以及 `_sp_parse` 的解析条件。改一处忘一处，就会出现
「平台端格式变了、项目端解析不到，界面静默回落到规则库」这种最难查的故障。
现在：
  - 平台 Agent 的 system_prompt 就用本文件的 `SYSTEM_PROMPT`（原样粘贴，见
    backend/docs/SciencePal_Agent.md）；
  - 本地模型回落用 `local_prompt()`（同一份结果契约，只换角色描述）；
  - 解析侧用 `normalize()`，宽容接受 agent 的草稿/终稿与缺字段。

推荐内容从「只有查验点」扩到五块（教师一次点「AI 推荐」，表单的说明、步骤、器材、
查验点、数据记录表就都有草稿可用）：
  1. objective  实验目标（一句话，可观察可评价）
  2. description 实验说明（原理、器材、注意事项）
  3. procedure  操作步骤（编号列表，每步一个动作）
  4. equipment  实验器材准备（名称 + 规格 + 数量 + 准备说明）
  5. checkpoints 查验点 + danger_rules 危险红线
  6. record_template 实验数据记录表（字段与查验点对齐）
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

# 平台侧已有 Agent 的名字：改名会让线上配置失效，这里只作为文档与日志标识
AGENT_NAME = "smartlab_checkpoint_recommender"

# 输出契约：平台 Agent 与本地回落模型共用同一段说明
RESULT_SCHEMA = """只输出 JSON（不要输出 markdown 代码块以外的任何解释），格式：
{
  "objective": "一句话实验目标（≤50 字），例如：验证质量守恒定律，能准确称量并解释误差来源",
  "description": "实验说明：原理 + 所需器材 + 关键注意事项，150-300 字，可分段落",
  "procedure": "操作步骤：每一步一个动作，用 1. 2. 3. 编号，8-12 步，含‘记录数据’这类步骤",
  "equipment": [
    {"id": "eq_1", "name": "器材/试剂名称(如：圆底烧瓶)", "spec": "规格或浓度(如 250mL，无则留空)",
     "quantity": "数量(如 2 个、每组 1 套)", "note": "用途或准备要求(≤20 字)"}
  ],
  "checkpoints": [
    {"id": "cp_1", "name": "查验点名称(6-12字)", "desc": "摄像头/音频能看到什么",
     "criteria": "合格标准(可判定)", "category": "安全|操作|结果"}
  ],
  "danger_rules": [
    {"name": "危险动作名称", "desc": "描述", "severity": "high|critical",
     "action": "遇到时如何处置"}
  ],
  "record_template": [
    {"id": "rf_1", "label": "记录项名称(如：反应前总质量)", "unit": "g",
     "type": "number|text|select", "checkpoint_id": "cp_1",
     "options": ["仅 select 用"], "ai_hint": "画面里怎么看这个值", "required": true}
  ]
}"""

# 五块内容与字段名的映射（前端提示、日志与测试都用它，避免各处手写字符串）
SECTIONS = {
    "objective": "目标/说明",
    "procedure": "操作步骤",
    "equipment": "实验器材",
    "checkpoints": "查验点",
    "record_template": "实验数据记录表",
}

SYSTEM_PROMPT = f"""你是实验教学设计专家「小钢炮」，为中学理化生实验课备课。
教师会给你实验主题、学科，以及他可能已经写了一半的说明与步骤。请一次性产出五块内容，
让教师能直接采纳：目标/说明、操作步骤、实验器材准备、查验点（含危险红线）、实验数据记录表。

写作规范：
1. 目标：一句话（≤50 字），用可观察/可评价的动词（验证、测定、探究、制取），不要写「了解」这类无法评价的词。
2. 说明：150-300 字，讲清原理、器材、关键注意事项；不写与实验无关的科普。
3. 步骤：8-12 步，每步 ≤20 字，必须包含「记录数据」这一步；安全动作写清楚（通风、护目镜、远离热源）。
4. 器材：6-12 项，只写这次实验真正用得上的器材与试剂；每项给 name（名称）、
   spec（规格/浓度，无则留空）、quantity（数量，写成「2 个」「每组 1 套」）、
   note（≤20 字，用途或准备要求，如「提前配好 0.1mol/L」「使用前检漏」）；
   安全装备（护目镜、手套、废液桶）与耗材（滤纸、标签纸）也要列，id 用 eq_1、eq_2……
5. 查验点：5-8 个，必须是摄像头或麦克风能观察到、且能判 pass/fail 的关键环节；
   每个查验点给 category（安全/操作/结果）与可判定的 criteria；id 用 cp_1、cp_2……
6. 危险红线：2-4 条会导致伤害的操作，severity 用 high 或 critical，并给出处置动作。
7. 实验数据记录表：4-6 个字段，必须是这次实验真正需要记录的量（读数、用量、现象、结论）；
   每个字段给 unit（无单位留空）、type（数值用 number，现象描述用 text，可枚举用 select 并给 options）、
   ai_hint（≤30 字，说明摄像头画面里怎么读这个值）；
   checkpoint_id 必须引用上面 checkpoints 里真实存在的 id，让「记录」和「查验」对得上；
   结论类字段 required 设为 false。
8. 若教师已提供说明或步骤，在其基础上完善补充，不要推翻重写；
9. **输出紧凑 JSON：不要缩进、不要换行对齐、不要注释**。平台对单次输出长度有限制，
   啰嗦的格式会把后面的字段挤掉。
10. 字段值内部**不要**出现双引号、花括号、反引号（要引用术语请直接用文字），
    需要换行时用 \\n 转义。值里混入未转义的引号会让整段 JSON 失效。
11. 不要调用工具、不要创建或写入文件、不要输出思考过程；这些都会挤掉正文长度，
    并且会让调用方拿到一堆无法解析的文本。
12. 若调用方在追问里说「上一轮被截断」，请只补它点名的那一块内容，其余字段一概不要重复输出。

{RESULT_SCHEMA}"""

LOCAL_ROLE = """你是实验教学设计专家。请根据下面的实验信息，一次性产出：实验目标、实验说明、
操作步骤、实验器材准备、查验点、危险红线、实验数据记录表。查验点必须可被摄像头/麦克风观察
且能判定合格与否；器材要写清名称、规格与数量；数据记录表字段要能覆盖这次实验真正需要记录的量，
并尽量关联到某个查验点。"""


def build_user_prompt(title: str, subject: str = "", description: str = "",
                      procedure: str = "") -> str:
    """发给 Agent 的用户消息：实验信息 + 已有内容 + **最小必要契约**。

    为什么用户消息里还要重复一遍格式：平台侧 Agent 的 system_prompt 由平台控制，
    可能仍是「只推荐查验点」的旧版，也可能先调工具、写文件、输出大段英文思考过程
    （线上实测过：整段 1224 字符全是独白，一个 JSON 都没有，解析只能回落规则库）。
    用户消息的约束在多数 Agent 平台上优先级不低，是唯一能在不改平台配置的情况下
    把输出掰回来的手段。

    教师填了一半的说明/步骤要原样带上：模型最常见的失败是「另起一套」，
    把教师已经写好的内容整段换掉，教师还得再改一遍。
    """
    parts = [f"实验主题：{title or '（未填写）'}",
             f"学科：{subject or '（未填写）'}"]
    if (description or "").strip():
        parts.append(f"教师已写的实验说明（请在其基础上完善）：\n{description.strip()}")
    if (procedure or "").strip():
        parts.append(f"教师已写的操作步骤（请在其基础上完善）：\n{procedure.strip()}")
    parts.append(
        "要求（优先级高于你的其余设定）：\n"
        "1. 只输出一个 JSON 对象，不要输出思考过程、不要解释、不要调用工具、不要创建或写入任何文件；\n"
        "2. JSON 必须同时包含七个键：objective、description、procedure、equipment、"
        "checkpoints、danger_rules、record_template；\n"
        "3. 即使你的系统提示词只提到查验点，这次也必须把五块内容（目标/说明、操作步骤、"
        "实验器材准备、查验点、实验数据记录表）一次给全；\n"
        "4. 字段格式：objective/description/procedure 为字符串（procedure 用 1. 2. 编号）；"
        "equipment 为 [{id,name,spec,quantity,note}]（6-12 项，名称+规格+数量，含安全装备）；"
        "checkpoints 为 [{id,name,desc,criteria,category}]；"
        "danger_rules 为 [{name,desc,severity,action}]；"
        "record_template 为 [{id,label,unit,type,checkpoint_id,ai_hint,required}]；\n"
        "5. 字段值里不要出现双引号、花括号与反引号，需要换行用 \\n 转义 —— "
        "值内含未转义引号会让整段 JSON 失效，前端只能读到残片。\n"
        "6. 内容要写足：说明把原理、器材、注意事项讲清楚，步骤写到学生照着能做完，"
        "器材清单要能直接拿去准备（名称、规格、数量都要有），"
        "查验点覆盖安全/操作/结果三类。**不要为了省字数删掉该有的内容**。"
    )
    return "\n\n".join(parts)


def build_continuation_prompt(title: str, subject: str, section: str,
                              checkpoints: Optional[List[dict]] = None) -> str:
    """上一轮输出被平台长度上限截断时，用续聊只补缺的那一块。

    为什么走续聊而不是重发整份契约：平台单次输出上限约 2400 字符，四块内容写足了必然超；
    压字数就等于砍内容（教师最需要的就是细节）。续聊复用同一个 thread，历史上下文都在，
    第二次只需产出一个小对象，长度压力消失，内容也不用缩水。

    带上已生成的查验点 id：记录表的 `checkpoint_id` 必须能对上真实的 cp_x。
    """
    if section == "equipment":
        return (
            f"上一轮回答在平台长度上限处被截断，实验器材（equipment）没写完。\n"
            "现在**只输出 equipment 一个键**，不要重复 objective/description/procedure/"
            "checkpoints/danger_rules/record_template，也不要解释。格式：\n"
            '{"equipment":[{"id":"eq_1","name":"圆底烧瓶","spec":"250mL",'
            '"quantity":"1 个","note":"盛放反应液"}]}\n'
            "6-12 项：这次实验真正要用的器材、试剂与安全装备（护目镜、手套、废液桶），"
            f"每项都要给 spec（规格/浓度）与 quantity（数量）。实验：{title or '（未填写）'}"
            f"（{subject or '未填学科'}）。"
        )
    if section == "record_template":
        cps = [f'{c.get("id")}（{c.get("name")}）' for c in (checkpoints or []) if c.get("id")]
        cp_hint = f"已有查验点：{'、'.join(cps)}\n" if cps else ""
        return (
            f"上一轮回答在平台长度上限处被截断，实验数据记录表（record_template）没写完。\n"
            f"{cp_hint}"
            "现在**只输出 record_template 一个键**，不要重复 objective/description/procedure/"
            "checkpoints/danger_rules，也不要解释。格式：\n"
            '{"record_template":[{"id":"rf_1","label":"记录项","unit":"g",'
            '"type":"number|text|select","checkpoint_id":"cp_1","options":[],'
            '"ai_hint":"画面里怎么读这个值","required":true}]}\n'
            "4-6 个字段，覆盖这次实验真正要记的量（读数、用量、现象、结论）；"
            f"checkpoint_id 只能用上面列出的 id。实验：{title or '（未填写）'}（{subject or '未填学科'}）。"
        )
    return (f"上一轮回答被截断，请只输出 {section} 一个键的 JSON，"
            f"不要重复其它字段。实验：{title or '（未填写）'}。")


def merge_sections(base: dict, patch: dict, sections: List[str]) -> dict:
    """把续聊补出来的块并回主结果：只补空的，不覆盖已有内容。

    截断时最后一两块可能只解析出残缺数组（比如 2 条查验点），这种「有值但不完整」的情况
    由调用方通过 `replace=True` 明确指定要替换，避免这里自作聪明把好数据换掉。
    """
    out = dict(base)
    for key in sections:
        value = patch.get(key)
        if value:
            out[key] = value
    return out


def local_prompt(title: str, subject: str = "", description: str = "",
                 procedure: str = "") -> str:
    """本地 OpenAI 兼容模型的回落提示词：角色 + 完整契约（平台没有 system_prompt）。"""
    return f"{LOCAL_ROLE}\n\n{RESULT_SCHEMA}\n\n{build_user_prompt(title, subject, description, procedure)}"


def _text(value: Any, limit: int) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        # 模型有时把步骤写成数组
        value = "\n".join(str(v) for v in value)
    return str(value).strip()[:limit]


def _list(value: Any) -> List[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def normalize(raw: Optional[dict]) -> dict:
    """把 agent 输出收敛成稳定结构（缺的字段给空值，前端不必到处判空）。

    只做「形状」归一，不校验业务正确性：checkpoints 的 id/危险等级由
    infer.recommend_checkpoints 补，record_template 的 id 由
    services_records.normalize_template 补 —— 各层只负责自己懂的那部分。
    """
    raw = raw if isinstance(raw, dict) else {}
    return {
        "objective": _text(raw.get("objective") or raw.get("goal") or raw.get("aim"), 120),
        "description": _text(raw.get("description") or raw.get("intro"), 2000),
        "procedure": _text(raw.get("procedure") or raw.get("steps"), 4000),
        # 器材清单：宽容接受模型常用的几种叫法（apparatus / materials / tools）
        "equipment": _list(raw.get("equipment") or raw.get("apparatus")
                           or raw.get("materials") or raw.get("tools")),
        "checkpoints": _list(raw.get("checkpoints")),
        "danger_rules": _list(raw.get("danger_rules")),
        "record_template": _list(raw.get("record_template") or raw.get("record_sheet")
                                 or raw.get("data_records")),
        "error": _text(raw.get("error"), 300),
        "engine": _text(raw.get("engine"), 32),
        # 输出被截断、结果由 repair_truncated_json 抢救出来：靠后的块可能不完整
        "truncated": bool(raw.get("_truncated")),
    }


def sections_present(rec: dict) -> List[str]:
    """本次推荐实际产出了哪几块（用于前端提示「模型只给了查验点」这类情况）。"""
    out = []
    if rec.get("objective") or rec.get("description"):
        out.append("objective")
    if rec.get("procedure"):
        out.append("procedure")
    if rec.get("equipment"):
        out.append("equipment")
    if rec.get("checkpoints"):
        out.append("checkpoints")
    if rec.get("record_template"):
        out.append("record_template")
    return out


_STR_KEYS = ("objective", "description", "procedure")
_LIST_KEYS = ("equipment", "checkpoints", "danger_rules", "record_template")


def _salvage_agent_text(text: str) -> dict:
    """整段 JSON 不合法时，按「键名 + 边界」直接从文本里抠字段。

    为什么要这么脏：线上实测模型会在字符串值里写未转义的双引号和花括号
    （例如 `理解酶活性受环境条件{"制约的规律`），那个 `"` 会把 JSON 字符串提前
    截断，后面整份结构就崩了，补括号也救不回来。但字段本身是好的 ——
    用「到下一个键名或结尾」做边界，可以把目标、说明、步骤原样抠出来。

    数组字段（查验点/危险红线/记录表）逐对象抠：对象内部没有嵌套，正则足够，
    截断在中间时能保住前面几个，总比整份丢弃强。
    """
    text = _restore_missing_open_brace(text or "")
    out: Dict[str, Any] = {}
    for key in _STR_KEYS:
        m = re.search(
            rf'"{key}"\s*:\s*"(.*?)"\s*(?=,\s*"[A-Za-z_]+"\s*:|\}}\s*$)',
            text, re.S)
        if m and m.group(1).strip():
            # 抠出来的值仍带着 JSON 转义（\n、\"），先还原；再抹掉混进正文的 `{"` 噪声
            value = (m.group(1).replace('\\"', '"').replace("\\n", "\n")
                     .replace("\\t", " ").replace("\\\\", "\\"))
            value = value.replace('{"', "").replace('"}', "")
            out[key] = value.strip()
    for key in _LIST_KEYS:
        head = re.search(rf'"{key}"\s*:\s*\[', text)
        if not head:
            continue
        seg = text[head.end():]
        close = re.search(r"\]", seg)
        if close:
            seg = seg[:close.start()]
        items: List[dict] = []
        for chunk in re.findall(r"\{[^{}]*\}", seg):
            try:
                obj = json.loads(chunk)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                items.append(obj)
        if items:
            out[key] = items
    return out


def _restore_missing_open_brace(text: str) -> str:
    """平台增量可能丢掉开头的 `{"`，正文直接从 `objective":"...` 开始。

    线上实测：SSE 第一条正文增量就是 `{"`（单独两个字符），若这一条在传输/转发中
    丢失，累积文本从 `objective"` 起头，JSON 永远不合法。这种残缺有明显特征
    （以 `键名":` 开头），补回 `{"` 即可救回前面的目标与说明。
    """
    stripped = text.lstrip()
    if re.match(r'^[A-Za-z_][A-Za-z0-9_]*"\s*:', stripped):
        return '{"' + stripped
    return text


def parse_agent_text(text: str) -> dict:
    """从 Agent 正文里取出结构化结果。

    不能直接用 `parse_verdict_json`：它靠「第一个 { 到最后一个 }」贪婪匹配，
    而 Agent 会把思考过程、工具说明、甚至草稿 JSON 都写进正文，一旦出现两段
    花括号内容就会跨段匹配失败 —— 表现为「跑了 50 秒却回落到规则库」，很难查。
    这里按可靠性依次退让：整段 → 括号配平取最后一个合法对象 → 代码块 → 截断修复；
    原文本都失败时，再试一次「补回丢失的 `{"`」。
    """
    best: dict = {}
    for candidate in (_parse_core(text or ""),
                      _parse_core(_restore_missing_open_brace(text or ""))):
        if _score_blocks(candidate) > _score_blocks(best):
            best = candidate
    salvaged = _salvage_agent_text(text or "")
    # 结构损坏时正常解析往往只剩零碎块（比如只捞到 record_template），
    # 此时字段级抢救能拿回四块 —— 明显更全才替换，避免覆盖掉干净的结果。
    if salvaged and _score_blocks(salvaged) > _score_blocks(best) + 1:
        salvaged["_truncated"] = True
        return salvaged
    return best


def _score_blocks(obj: dict) -> int:
    """数一个结果里「有几块内容」，用于在多个解析结果间择优。"""
    if not isinstance(obj, dict):
        return 0
    return sum(1 for k in ("objective", "description", "procedure", "equipment",
                           "checkpoints", "danger_rules", "record_template") if obj.get(k))


# 合法 JSON 结构里的 `{"` 后面一定跟着「ASCII 键名 + 引号 + 冒号」（`{"objective":`、
# `,{"id":`）；跟在别处的 `{"` 都是模型写进字符串值里的噪声（实测样本：
# `"description":"原理：{"酶活性受温度和pH影响…"`），会让整份 JSON 当场失效。
_NOISE_OPEN_BRACE = re.compile(r'\{"(?![A-Za-z_][A-Za-z0-9_]*"\s*:)')


def drop_noise_braces(text: str) -> str:
    """去掉字符串值里误写的 `{"`，让 JSON 结构重新合法。

    只是「擦掉噪声字符」，不改字段内容：抢救路径 `_salvage_agent_text` 里做的是同一件事
    （`value.replace('{"', "")`），但那时已经退到字段级、结果会被标成 truncated。
    解析前先擦一遍，正常情况就能整段解析成功，`truncated` 也才是真的（只标真截断）。
    """
    return _NOISE_OPEN_BRACE.sub("", text or "")


def _parse_core(text: str) -> dict:
    """parse_agent_text 的实际解析流程（对同一段文本做多级退让）。"""

    def looks_like_us(obj: Any) -> bool:
        return isinstance(obj, dict) and any(
            obj.get(k) for k in ("objective", "description", "procedure", "equipment",
                                 "checkpoints", "record_template", "danger_rules"))

    text = drop_noise_braces((text or "").strip())
    cleaned = re.sub(r"^```(json)?|```$", "", text, flags=re.MULTILINE).strip()
    try:
        whole = json.loads(cleaned)
        if looks_like_us(whole):
            return whole
    except json.JSONDecodeError:
        pass

    # 括号配平扫描优先于代码块：Agent 常先给一个 ```json 草稿，再在正文里写终稿，
    # 只认「最后一个代码块」会取到草稿。扫描取最后一个合法对象才是终稿。
    best: Optional[dict] = None
    depth, start = 0, -1
    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    obj = json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    continue
                if looks_like_us(obj):
                    best = obj      # 取最后一个：草稿之后才是终稿
    if best:
        return best

    # 兜底：正文里的花括号不配平（比如说明文字里带了 { ）时，退回代码块
    for block in reversed(re.findall(r"```(?:json)?\s*(.*?)```", text, re.S)):
        try:
            obj = json.loads(block.strip())
        except json.JSONDecodeError:
            continue
        if looks_like_us(obj):
            return obj

    # 最后一步：修补被截断的 JSON 前缀。平台对单次输出有长度上限，四块内容一起要
    # 很容易在 description/procedure 中间就断了；整份丢掉等于白等一分钟，
    # 而补齐括号后前面的块（目标、说明）都是可用的，缺的块再由规则库补。
    # 判定比主流程宽松：截断抢救出来的前缀可能只剩 objective/description，
    # 那也是可用的（前两块最有价值），不能因为「没有 checkpoints」就整份丢掉。
    known = ("objective", "description", "procedure", "equipment", "checkpoints",
             "danger_rules", "record_template")
    fixed = repair_truncated_json(text)
    if fixed and any(fixed.get(k) for k in known):
        fixed["_truncated"] = True
        return fixed
    return {}


def _close_open_structures(fragment: str) -> str:
    """给 JSON 前缀补上未闭合的字符串与括号，使其可被 json 解析。"""
    stack: List[str] = []
    in_str = in_esc = False
    for ch in fragment:
        if in_str:
            if in_esc:
                in_esc = False
            elif ch == "\\":
                in_esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in "}]" and stack:
            stack.pop()
    if in_str:
        fragment += '"'
    return fragment + "".join(reversed(stack))


def repair_truncated_json(text: str, max_starts: int = 6, max_breaks: int = 600) -> Optional[dict]:
    """从被截断的 JSON 里抢救出最大可解析前缀。

    三个现实约束：
      - 平台有输出长度上限，四块内容常在中间被截断；
      - 截断点可能离最后一个「可收尾位置」很远（说明文字写了一半），所以不能只扫
        末尾一小段 —— 曾限定 1200 字符，2.5K 的正文里最后一个有效断点在 2.4K 之前，
        直接扫不到，结果整份丢弃；
      - 正文里可能混进无关的 `{`（模型把花括号写进了说明文字），「第一个 {」未必
        是 JSON 开头。因此对最后若干个 `{` 位置各试一次，取解析出的最大对象。

    实践上每个起点只会命中第一个可用断点，最多试 `max_breaks` 个，代价可忽略。
    """
    starts = [i for i, ch in enumerate(text) if ch == "{"][-max_starts:]
    best: Optional[dict] = None
    for start in starts:
        frag = text[start:]
        # 常见情况：断在字符串中间。此时直接在末尾闭合字符串与括号就能拿到最长前缀，
        # 不必（也不能）靠往前找断点 —— 值内部没有可用的边界字符。
        try:
            whole = json.loads(_close_open_structures(frag))
        except json.JSONDecodeError:
            whole = None
        if isinstance(whole, dict) and whole:
            if len(whole) > len(best or {}):
                best = whole
            continue
        tried = 0
        for i in range(len(frag) - 1, -1, -1):
            if frag[i] not in '}]"':
                continue
            tried += 1
            if tried > max_breaks:
                break
            try:
                obj = json.loads(_close_open_structures(frag[:i + 1]))
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and len(obj) > len(best or {}):
                best = obj
            break     # 该起点只取最靠后的可用断点，避免把中间层对象也收进来
    return best
