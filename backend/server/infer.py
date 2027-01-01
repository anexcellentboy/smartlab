"""端侧推理服务抽象：统一「在哪推理」的差异。

三种部署形态（环境变量 INFER_MODE）：
  - server     判定在服务端完成（调用本地或云端的模型 API），学生端只抽帧上传，
               由 server/infer_queue.py 做有界排队后调用模型判定
  - local_edge 学生端本地部署视觉模型（Android APK 内置），服务端只做：
               ① 下发提示词与查验点 schema ② 接收端侧判定结果 ③ 兜底复核
  - mock       无模型时演示（返回可预测的结构化判定）

服务层只依赖本模块的接口，不感知 HTTP 细节。
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from . import vision_client as mc
# 器材清单的内置基线：与迁移补齐、预习推送共用同一份定义（见 services_equipment）
from .services_equipment import rule_equipment

log = logging.getLogger("lab.infer")

# 运行形态：
#   server      模型部署在教师机/服务器（本系统的默认形态：一台 Windows 一体机全包）
#   local_edge  模型部署在学生设备（Android 端侧），服务端只下发提示词与兜底复核
#   mock        无模型演示
INFER_MODE = os.getenv("INFER_MODE", "server")


@dataclass
class Verdict:
    checkpoint_id: str
    verdict: str            # pass | fail | warn
    reason: str = ""
    advice: str = ""
    confidence: float = 0.0
    severity: str = "info"  # info | warn | danger


@dataclass
class CheckResult:
    verdicts: List[Verdict] = field(default_factory=list)
    danger: bool = False
    danger_level: str = "low"
    danger_msg: str = ""
    call_teacher: bool = False
    summary: str = ""
    engine: str = INFER_MODE
    latency_ms: int = 0


# --------------------------------------------------------------------------
# 提示词：服务端生成 schema 下发给端侧，端侧本地模型按同一契约输出
# --------------------------------------------------------------------------
def build_edge_prompt(checkpoints: List[dict], danger_rules: List[dict],
                      focus_ids: Optional[List[str]] = None) -> str:
    """给端侧模型的紧凑提示词（端侧算力有限：只问聚焦查验点，强制 JSON）。"""
    points = checkpoints
    if focus_ids:
        points = [c for c in checkpoints if c.get("id") in focus_ids] or checkpoints
    lines = [
        f"- {c.get('id')}: {c.get('name')}｜观察:{c.get('desc','')}｜合格:{c.get('criteria','')}"
        for c in points[:6]
    ]
    danger = "; ".join(f"{r.get('name')}:{r.get('desc')}" for r in danger_rules[:4]) or "无"
    return (
        "你是实验安全助教。看画面，逐条判断查验点：pass正确/fail错误/warn看不清。\n"
        "查验点:\n" + "\n".join(lines) + "\n"
        f"危险红线:{danger}\n"
        '只输出JSON:{"verdicts":[{"checkpoint_id":"cp_1","verdict":"pass","advice":"不超过12字"}],'
        '"danger":false,"danger_level":"low|medium|high|critical","summary":"一句话"}'
    )


def parse_model_output(text: str, checkpoints: List[dict], engine: str = INFER_MODE,
                       latency_ms: int = 0) -> CheckResult:
    """宽容解析（小模型 JSON 易带噪声）：去思考段/代码块、截取首个 JSON、逐字段校验。

    Qwen3 系列偶尔在正文前吐 `<think>…</think>`，或把 JSON 包进 ```json 围栏；
    不先剥掉的话「截取首个花括号」会拿到空结果，判定静默变成「无结论」。
    """
    raw = (text or "").strip()
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I)
    raw = re.sub(r"</?think>", "", raw, flags=re.I)
    raw = re.sub(r"^\s*```(?:json)?|```\s*$", "", raw, flags=re.MULTILINE).strip()
    data: Dict[str, Any] = {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            try:
                data = json.loads(m.group(0))
            except json.JSONDecodeError:
                data = {}
    valid_ids = {c.get("id") for c in checkpoints}
    verdicts: List[Verdict] = []
    for v in data.get("verdicts", []) or []:
        cid = str(v.get("checkpoint_id", ""))
        if cid not in valid_ids:
            continue
        status = str(v.get("verdict", "warn")).lower()
        if status not in ("pass", "fail", "warn"):
            status = "warn"
        verdicts.append(Verdict(
            checkpoint_id=cid, verdict=status,
            reason=str(v.get("reason", ""))[:200],
            advice=str(v.get("advice", ""))[:40],
            confidence=float(v.get("confidence") or 0.0),
            severity="danger" if v.get("danger") else ("warn" if status != "pass" else "info"),
        ))
    level = str(data.get("danger_level", "low")).lower()
    if level not in ("low", "medium", "high", "critical"):
        level = "low"
    return CheckResult(
        verdicts=verdicts,
        danger=bool(data.get("danger")) or level in ("high", "critical"),
        danger_level=level,
        danger_msg=str(data.get("danger_msg", ""))[:200],
        call_teacher=bool(data.get("call_teacher", False)),
        summary=str(data.get("summary", ""))[:200],
        engine=engine,
        latency_ms=latency_ms,
    )


# --------------------------------------------------------------------------
# 复核：端侧给出 fail/danger 时，服务端可再核一次（降低端侧误报）
# --------------------------------------------------------------------------
def recheck(frame_b64: str, checkpoints: List[dict], danger_rules: List[dict],
            session_key: str = "") -> Optional[CheckResult]:
    """单帧判定。server 模式是主路径；local_edge 模式仅用于端侧 fail 的二次复核。

    AI 实时查验的默认模型是 qwen3.8-omni-flash-realtime：配置就绪时优先走它，
    用 Realtime 专用提示词与按 session_key 复用的长连接；失败只回落本次调用。
    """
    if INFER_MODE == "mock":
        return None
    prompt = mc.build_checkpoint_prompt(checkpoints, danger_rules)
    if mc.qwen_realtime_available():
        try:
            out = mc.qwen_realtime_check(frame_b64, prompt, system=mc.QWEN_CHECK_SYSTEM,
                                         max_tokens=600, temperature=0.1, stream=False,
                                         session_key=session_key)
            return parse_model_output(out, checkpoints, engine="qwen_omni_realtime")
        except Exception as exc:
            log.warning("qwen3.8-omni-flash-realtime 判定失败，回落到通用模型：%s", exc)
    out = mc.chat_vision(frame_b64, prompt, system=mc.SAFETY_SYSTEM,
                         max_tokens=600, temperature=0.1)
    return parse_model_output(out, checkpoints, engine="server_recheck")


def recheck_stream(frame_b64: str, checkpoints: List[dict], danger_rules: List[dict],
                   on_delta: Optional[Callable[[str], None]] = None,
                   max_tokens: int = 600, session_key: str = "") -> CheckResult:
    """流式单帧判定：逐段回调 on_delta，返回与 recheck 完全同构的结果。

    刻意让返回值和 recheck 保持一致（同一个 parse_model_output），这样上层
    「流式 / 非流式」只是一种过程差异，落库与推送逻辑不需要分叉。

    引擎不支持 stream 时自动降级为非流式，并通过 engine 后缀标记出来，
    便于统计「有多少引擎其实不支持流式」。
    """
    if INFER_MODE == "mock":
        return mock_result(checkpoints, None)
    prompt = mc.build_checkpoint_prompt(checkpoints, danger_rules)

    def safe_delta(piece: str) -> None:
        """推送失败（前端掉线、队列满、序列化异常）绝不能中断推理本身。

        在【这一层】兜住而不是只依赖 chat_vision_stream 内部兜底：
        底层实现可能被替换（换引擎、换客户端），这一层才是唯一稳定的边界。
        """
        if not on_delta:
            return
        try:
            on_delta(piece)
        except Exception:
            pass

    if mc.qwen_realtime_available():
        try:
            out = mc.qwen_realtime_check(frame_b64, prompt, system=mc.QWEN_CHECK_SYSTEM,
                                         max_tokens=max_tokens, temperature=0.1,
                                         stream=True, on_delta=safe_delta,
                                         session_key=session_key)
            return parse_model_output(out, checkpoints,
                                      engine="qwen_omni_realtime_stream")
        except mc.StreamUnsupported:
            # 服务端不认 stream=true：仍用同一个专用模型改成一次性调用，
            # engine 的 _nostream 后缀会被 infer_queue 计入流式降级统计
            try:
                out = mc.qwen_realtime_check(frame_b64, prompt, system=mc.QWEN_CHECK_SYSTEM,
                                             max_tokens=max_tokens, temperature=0.1,
                                             stream=False, session_key=session_key)
                return parse_model_output(out, checkpoints,
                                          engine="qwen_omni_realtime_nostream")
            except Exception as exc:
                log.warning("qwen3.8-omni-flash-realtime 非流式重试失败，回落到通用模型：%s", exc)
        except Exception as exc:
            log.warning("qwen3.8-omni-flash-realtime 流式判定失败，回落到通用模型：%s", exc)

    try:
        out = mc.chat_vision_stream(frame_b64, prompt, system=mc.SAFETY_SYSTEM,
                                    max_tokens=max_tokens, on_delta=safe_delta)
        res = parse_model_output(out, checkpoints, engine="server_stream")
        return res
    except mc.StreamUnsupported:
        # 引擎不认 stream=true：退回一次性调用，结果口径与今天完全一致
        out = mc.chat_vision(frame_b64, prompt, system=mc.SAFETY_SYSTEM,
                             max_tokens=max_tokens, temperature=0.1)
        return parse_model_output(out, checkpoints, engine="server_recheck_nostream")


# --------------------------------------------------------------------------
# 查验点推荐（教师端）：有模型走模型，无模型走领域规则库降级
# --------------------------------------------------------------------------
_RULE_LIBRARY: Dict[str, List[dict]] = {
    "chemistry": [
        {"id": "cp_1", "name": "穿戴防护", "desc": "是否佩戴护目镜、实验服、手套",
         "criteria": "全程佩戴护目镜与实验服", "category": "安全", "danger": "medium"},
        {"id": "cp_2", "name": "试剂核对", "desc": "取用前是否核对试剂标签与浓度",
         "criteria": "标签朝前、逐瓶核对", "category": "操作", "danger": "high"},
        {"id": "cp_3", "name": "量取规范", "desc": "量筒/移液管读数是否平视凹液面",
         "criteria": "视线与凹液面最低处平齐", "category": "操作", "danger": "low"},
        {"id": "cp_4", "name": "加热安全", "desc": "试管加热是否倾斜45°、管口不对人",
         "criteria": "管口朝无人方向、均匀加热", "category": "安全", "danger": "critical"},
        {"id": "cp_5", "name": "现象记录", "desc": "关键现象（变色/沉淀/气泡）是否被记录",
         "criteria": "记录现象与时间点", "category": "结果", "danger": "low"},
        {"id": "cp_6", "name": "废液处理", "desc": "废液是否倒入指定废液桶",
         "criteria": "分类倒入废液桶，不冲入水槽", "category": "安全", "danger": "high"},
    ],
    "physics": [
        {"id": "cp_1", "name": "电路连接", "desc": "是否断电接线、开关处于断开状态",
         "criteria": "接线前开关断开", "category": "安全", "danger": "critical"},
        {"id": "cp_2", "name": "量程选择", "desc": "电表量程是否匹配被测值",
         "criteria": "先用大量程试触", "category": "操作", "danger": "medium"},
        {"id": "cp_3", "name": "读数记录", "desc": "读数是否平视并估读一位",
         "criteria": "平视表盘，估读到最小分度下一位", "category": "结果", "danger": "low"},
        {"id": "cp_4", "name": "数据处理", "desc": "是否按表格记录并画图",
         "criteria": "数据表格完整、图线平滑", "category": "结果", "danger": "low"},
    ],
}
_RULE_DANGER = {
    "chemistry": [
        {"name": "加热管口对人", "desc": "试管口朝向自己或他人", "severity": "critical",
         "action": "立即停止加热并远离"},
        {"name": "试剂混加", "desc": "未经老师允许混合未知试剂", "severity": "critical",
         "action": "立即停止，报告老师"},
        {"name": "未戴护目镜", "desc": "进行有飞溅风险的操作未佩戴护目镜", "severity": "high",
         "action": "立即佩戴后再继续"},
    ],
    "physics": [
        {"name": "带电操作", "desc": "电路通电状态下改接线", "severity": "critical",
         "action": "立即断开电源"},
        {"name": "短路", "desc": "电源直接短接", "severity": "critical", "action": "立即断开电源"},
    ],
}


# 规则库兜底同样要凑齐五块：模型离线时只给查验点，教师还得从零写说明、
# 步骤、器材清单和数据记录表，等于功能缺一半。这里的模板保持「通用但可改」。
_RULE_DESIGN: Dict[str, Dict[str, str]] = {
    "chemistry": {
        "objective": "通过本实验掌握基本操作规范，能准确读取并记录实验数据，说明现象与结论的对应关系。",
        "description": "本实验需要用到的器材与试剂按实验清单准备。操作前检查装置气密性与试剂标签，"
                       "全程佩戴护目镜与实验服；涉及加热或挥发性试剂时在通风橱内进行，"
                       "废液分类回收，不得直接倒入水槽。",
        "procedure": "1. 清点器材与试剂，核对标签与浓度\n2. 穿戴护目镜、实验服、手套\n"
                     "3. 按装置图组装仪器并检查气密性\n4. 按用量规范量取试剂\n"
                     "5. 按条件进行反应/加热，注意管口方向\n6. 观察并记录现象与读数\n"
                     "7. 反应结束按要求停止加热或终止反应\n8. 拆卸装置、清洗仪器\n"
                     "9. 废液分类倒入指定容器\n10. 整理台面并填写实验数据记录表",
    },
    "physics": {
        "objective": "通过本实验理解相关物理规律，能正确选择量程、规范读数并处理实验数据。",
        "description": "实验前检查电源与导线绝缘，接线时开关必须断开；电表先选大量程试触再换小量程。"
                       "通电时间不宜过长，避免元件过热；发现异常发热或异味立即断电并报告老师。",
        "procedure": "1. 清点器材，检查导线与元件完好\n2. 断开开关，按电路图连接电路\n"
                     "3. 电表选择合适量程并试触\n4. 检查连接无误后闭合开关\n"
                     "5. 调节变量，待示数稳定后读数\n6. 平视表盘读数并估读一位\n"
                     "7. 记录多组数据，重复测量减少误差\n8. 断开开关，拆除电路\n"
                     "9. 整理器材并填写实验数据记录表",
    },
}
_RULE_RECORD: Dict[str, List[dict]] = {
    "chemistry": [
        {"label": "实验环境温度", "unit": "℃", "type": "number", "ai_hint": "温度计或环境温度显示屏读数", "required": False},
        {"label": "取用试剂体积/质量", "unit": "mL 或 g", "type": "number", "ai_hint": "量筒液面最低处或天平示数", "required": True},
        {"label": "反应现象描述", "unit": "", "type": "text", "ai_hint": "溶液颜色、气泡、沉淀等可见变化", "required": True},
        {"label": "实验结论", "unit": "", "type": "text", "ai_hint": "结论文本，无需识别", "required": False},
    ],
    "physics": [
        {"label": "电源电压", "unit": "V", "type": "number", "ai_hint": "电压表示数", "required": True},
        {"label": "电流表示数", "unit": "A", "type": "number", "ai_hint": "电流表指针位置，注意量程", "required": True},
        {"label": "待测物理量", "unit": "", "type": "number", "ai_hint": "按实验内容读取对应仪表", "required": True},
        {"label": "实验结论", "unit": "", "type": "text", "ai_hint": "结论文本，无需识别", "required": False},
    ],
}


def _rule_design(key: str, title: str, subject: str = "") -> Dict[str, object]:
    design = _RULE_DESIGN[key]
    return {
        "objective": f"【{title or '本实验'}】{design['objective']}",
        "description": design["description"],
        "procedure": design["procedure"],
        # 器材清单按「真实学科 + 标题关键词」取（生物实验不能拿到化学器皿清单）。
        # key 只决定说明/步骤/记录表用哪套模板，器材走的是同一份内置基线。
        "equipment": rule_equipment(subject or key, title),
        "record_template": [
            dict(f, id=f"rf_{i}", checkpoint_id="")
            for i, f in enumerate(_RULE_RECORD[key], start=1)
        ],
    }


def _subject_key(subject: str) -> str:
    return "physics" if (subject or "").lower().startswith("phys") or "物理" in subject else "chemistry"


def _fill_missing_blocks(rec: dict, key: str, title: str, subject: str = "") -> list[str]:
    """模型只给了部分内容时，用规则库把缺的块补齐。

    这不是「凑数」：SciencePal 平台上的 Agent 可能还没同步新提示词，仍然只返回
    查验点。此时教师点一次「推荐实验设计」，除了查验点什么都拿不到，说明、步骤、
    器材清单、记录表还得从零写 —— 功能等于缺一半。补上的块在 `filled_by_rule` 里
    标出来，前端会提示「这几块由内置模板补齐」，教师知道哪些是模型给的、哪些是模板。
    """
    design = _rule_design(key, title, subject)
    filled: list[str] = []
    if not rec.get("objective") and not rec.get("description"):
        rec["objective"] = design["objective"]
        rec["description"] = design["description"]
        filled.append("objective")
    elif not rec.get("description"):
        rec["description"] = design["description"]
        filled.append("description")
    if not rec.get("procedure"):
        rec["procedure"] = design["procedure"]
        filled.append("procedure")
    if not rec.get("equipment"):
        rec["equipment"] = design["equipment"]
        filled.append("equipment")
    if not rec.get("record_template"):
        rec["record_template"] = design["record_template"]
        filled.append("record_template")
    return filled


def rule_suggestion(title: str, subject: str, description: str, procedure: str) -> dict:
    """内置学科规则库的推荐（离线兜底）。

    单独暴露出来，是因为流式入口也要用它：管理员在「AI 推荐服务商」里选了规则库时
    模型链路返回空内容，流式接口得用这一份补上，否则弹窗会空着。
    """
    key = _subject_key(subject)
    points = [dict(c, source="ai") for c in _RULE_LIBRARY[key]]
    design = _rule_design(key, title, subject)
    return {
        "objective": design["objective"],
        "description": description.strip() or design["description"],
        "procedure": procedure.strip() or design["procedure"],
        "equipment": design["equipment"],
        "checkpoints": points,
        "danger_rules": _RULE_DANGER[key],
        "record_template": design["record_template"],
        "engine": "rule",
        "provider": "rule",
        # 整份都是规则库给的：前端据此提示「离线兜底模板」
        "filled_by_rule": ["objective", "procedure", "equipment", "checkpoints",
                           "record_template"],
    }


def recommend_checkpoints(title: str, subject: str, description: str, procedure: str) -> dict:
    """AI 推荐实验设计（目标/说明、步骤、实验器材、查验点、数据记录表）。

    模型不可用/失败时用规则库：教师端永远有可用草稿，只是不够贴题。
    """
    if INFER_MODE != "mock":
        rec = mc.recommend_checkpoints(title, subject, description, procedure)
        # 判定标准不再只看 checkpoints：模型可能只补了器材、记录表或步骤
        if any(rec.get(k) for k in ("checkpoints", "record_template", "procedure",
                                    "equipment")):
            rec["engine"] = "llm"
            # 把模型的 name/desc/criteria 统一成端侧可用的结构
            for i, c in enumerate(rec.get("checkpoints") or [], start=1):
                c.setdefault("id", f"cp_{i}")
                c.setdefault("danger", "low")
                c["source"] = "ai"
            for i, it in enumerate(rec.get("equipment") or [], start=1):
                it.setdefault("id", f"eq_{i}")
                it["source"] = "ai"
            rec["filled_by_rule"] = _fill_missing_blocks(rec, _subject_key(subject), title,
                                                         subject)
            return rec
    return rule_suggestion(title, subject, description, procedure)


# --------------------------------------------------------------------------
# 复盘生成
# --------------------------------------------------------------------------
def generate_review(events_text: str) -> Optional[str]:
    if INFER_MODE == "mock":
        return None
    try:
        return mc.generate_review(events_text)
    except Exception:
        return None


def mock_result(checkpoints: List[dict], focus_ids: Optional[List[str]] = None) -> CheckResult:
    """演示模式：随机但结构化，便于前端联调。"""
    points = [c for c in checkpoints if not focus_ids or c.get("id") in focus_ids] or checkpoints
    verdicts = []
    for c in points[:2]:
        status = random.choices(["pass", "fail", "warn"], weights=[6, 3, 1])[0]
        verdicts.append(Verdict(
            checkpoint_id=c.get("id", ""), verdict=status,
            reason="演示模式随机判定", advice=c.get("criteria", "")[:12],
            confidence=0.8,
        ))
    danger = random.random() < 0.05
    return CheckResult(verdicts=verdicts, danger=danger,
                       danger_level="critical" if danger else "low",
                       danger_msg="演示：检测到危险动作" if danger else "",
                       summary="演示模式判定完成", engine="mock")
