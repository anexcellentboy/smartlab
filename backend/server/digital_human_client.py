"""数字人指导：把实验上下文变成一段可上屏、可朗读、可驱动形象的讲解。

职责边界：
  - 步骤从 `Experiment.procedure`（Markdown 文本）里切，本项目没有独立步骤表；
  - 话术由「模型 API」生成，严格输出一段 JSON（文字 / 情绪 / 手势 / 步骤号 / 安全标记）；
  - 模型不可用、超时、返回不是 JSON 时一律走 `fallback_guide()` 的规则话术 ——
    实验进行中「数字人没反应」比「说得不够聪明」糟糕得多；
  - 形象默认由前端内置 SVG 渲染；配置了外部渲染服务才把话术 POST 出去换音视频。

与 `audio_client.ASK_SYSTEM` 的区别：那是学生提问的短答，这里多输出表情/动作/步骤号，
因为数字人要驱动形象和步骤进度，不只是念一句话。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Optional

import requests

from .launcher import digitalhumanapi

log = logging.getLogger("lab.digitalhuman")

MAX_STEPS = 24
MAX_STEP_CHARS = 400
EMOTIONS = ("smile", "calm", "serious", "alert")
GESTURES = ("explain", "point", "stop", "none")

# 步骤行的常见写法：`1. xxx` `2、xxx` `一、xxx` `- xxx` `* xxx`
_STEP_RE = re.compile(r"^\s*(?:\d+[.、)．]|[一二三四五六七八九十]+[、.．]|[-*•])\s*(.+)$")
# `## 实验步骤` 这类章节标题不是步骤，跳过
_HEADING_RE = re.compile(r"^\s*#{1,4}\s+\S")
# 标题里残留的序号前缀，展示时去掉
_PREFIX_RE = re.compile(r"^\s*(?:\d+[.、)．]|[一二三四五六七八九十]+[、.．]|[-*•])\s*")

GUIDE_SYSTEM = (
    "你是实验室里的数字人指导教师，正站在学生旁边看他做实验。\n"
    "根据实验步骤、查验点、危险红线和当前进度，给出**当下这一句**指导。\n"
    "只输出一个 JSON 对象，不要 Markdown、不要解释、不要代码块，字段如下：\n"
    '{"text":"","emotion":"smile|calm|serious|alert","gesture":"explain|point|stop|none",'
    '"step_index":0,"focus_checkpoint":"","safety":false,"cue":""}\n'
    "要求：\n"
    "1. text 用口语化中文，1-3 句、不超过 120 字，先说现在该做什么，再说为什么；\n"
    "2. 必须紧扣给定的当前步骤与查验点，不要复述整个实验流程，不要输出列表符号；\n"
    "3. 涉及危险操作或 trigger=danger 时，safety 为 true 且 text 以「危险」开头，"
    "emotion=alert、gesture=stop，并给出立即停止的动作；\n"
    "4. 查验点失败时先纠正错误再给下一步；全部合格时给一句鼓励并提示收尾；\n"
    "5. step_index 是你要讲的这一步在 steps 数组里的下标，从 0 开始，越界会被夹回；\n"
    "6. cue 是不超过 20 字的动作口令，写在字幕下方，例如「先关电源再接线」。"
)


def split_steps(procedure: str) -> list[dict]:
    """把实验步骤 Markdown 切成前端可点的步骤列表。

    有序号/项目符号时按符号切，没有符号时按空行切；两种都切不出来就把整段
    当成一个步骤。绝不返回空列表 —— 前端的步骤导航要有东西可点。
    """
    text = (procedure or "").replace("\r\n", "\n").strip()
    if not text:
        return [{"index": 0, "title": "按实验要求操作", "text": "老师尚未填写详细步骤，请按查验点完成操作。"}]

    chunks: list[str] = []
    cur: list[str] | None = None
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or _HEADING_RE.match(line):
            continue
        m = _STEP_RE.match(line)
        if m:
            if cur:
                chunks.append("\n".join(cur))
            cur = [m.group(1).strip()]
        elif cur is not None:
            cur.append(line)
    if cur:
        chunks.append("\n".join(cur))

    if len(chunks) <= 1:
        # 没有步骤符号：按空行分段；还是一段就用整段文本
        paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        chunks = paras if len(paras) > 1 else [text]

    steps = []
    for i, chunk in enumerate(chunks[:MAX_STEPS]):
        body = _PREFIX_RE.sub("", chunk.strip()).strip()
        title = body.split("\n", 1)[0][:28] or f"第 {i + 1} 步"
        steps.append({"index": i, "title": title, "text": body[:MAX_STEP_CHARS]})
    return steps or [{"index": 0, "title": "按实验要求操作", "text": text[:MAX_STEP_CHARS]}]


def build_context(*, title: str, subject: str, description: str, steps: list[dict],
                  checkpoints: list[dict], danger_rules: list[dict], progress: str,
                  done: dict, trigger: str = "step", step_index: int = 0,
                  message: str = "", verdict: str = "") -> dict:
    """接口层把库里的加密字段解出来后，统一压成提示词用的上下文。"""
    return {
        "title": title, "subject": subject, "description": description,
        "steps": steps, "step_index": step_index,
        "checkpoints": checkpoints, "danger_rules": danger_rules,
        "progress": progress, "done": done,
        "trigger": trigger, "message": message, "verdict": verdict,
    }


def _bullets(rows: list[dict], fmt) -> str:
    return "\n".join(fmt(r) for r in rows) or "(未配置)"


def build_guide_prompt(context: dict) -> str:
    steps: list[dict] = context.get("steps") or []
    idx = max(0, min(int(context.get("step_index") or 0), max(0, len(steps) - 1)))
    step_text = "\n".join(
        f"[{i}] {s.get('title', '')}：{str(s.get('text', ''))[:160]}" for i, s in enumerate(steps)
    ) or "(未填写步骤)"
    cp_text = _bullets(
        context.get("checkpoints") or [],
        lambda c: "- " + str(c.get("id", "")) + " " + str(c.get("name", "")) + "：" +
                  str(c.get("criteria") or c.get("desc") or "") +
                  "（当前 " + str((context.get("done") or {}).get(c.get("id"), "pending")) + "）",
    )
    danger_text = _bullets(
        context.get("danger_rules") or [],
        lambda d: "- " + str(d.get("name", "")) + "：" + str(d.get("desc", "")),
    )
    trigger_text = {
        "start": "学生刚开始实验，请开场并讲第一步",
        "step": "学生点开了某一步，请讲这一步怎么做",
        "checkpoint_fail": "AI 查验判定这一步不合格，请纠正并给出重做要点",
        "danger": "检测到危险操作，请立即制止",
        "question": "学生向数字人提问，请结合当前步骤回答",
    }.get(str(context.get("trigger") or ""), "请讲当前步骤")
    return (
        GUIDE_SYSTEM + "\n\n"
        f"实验：{context.get('title') or '未命名实验'}（{context.get('subject') or '未注明学科'}）\n"
        f"描述：{str(context.get('description') or '未填写')[:300]}\n"
        f"步骤（方括号内是下标）：\n{step_text}\n"
        f"当前步骤下标：{idx}\n"
        f"查验点：\n{cp_text}\n"
        f"危险红线：\n{danger_text}\n"
        f"学生进度：{context.get('progress') or '尚未开始'}\n"
        f"触发原因：{trigger_text}\n"
        f"查验结论：{context.get('verdict') or '无'}\n"
        f"学生的话：{str(context.get('message') or '无')[:200]}"
    )


def fallback_guide(context: dict) -> dict:
    """模型不可用时的规则话术：内容朴素但一定紧扣当前步骤，学生不会卡住。"""
    steps: list[dict] = context.get("steps") or []
    idx = max(0, min(int(context.get("step_index") or 0), max(0, len(steps) - 1)))
    step = steps[idx] if steps else {"title": "当前步骤", "text": ""}
    body = str(step.get("text") or step.get("title") or "").replace("\n", " ")[:110]
    trigger = str(context.get("trigger") or "step")
    points = context.get("checkpoints") or []

    if trigger == "danger":
        text = f"危险，先停手并放下手中的器材。{('注意：' + str((context.get('danger_rules') or [{}])[0].get('name', ''))) if context.get('danger_rules') else ''}确认安全后再继续。"
        return {"text": text[:160], "emotion": "alert", "gesture": "stop", "step_index": idx,
                "focus_checkpoint": "", "safety": True, "cue": "立即停手，举手示意老师"}
    if trigger == "checkpoint_fail":
        name = str(context.get("message") or "")
        text = f"这一步还没过关：{name}。先停下来对照查验要求检查一遍，再做「{step.get('title', '')}」。{body}"
        return {"text": text[:160], "emotion": "serious", "gesture": "point", "step_index": idx,
                "focus_checkpoint": "", "safety": False, "cue": "对照查验点重做这一步"}
    if trigger == "start":
        text = f"我们开始做「{context.get('title') or '这个实验'}」。第一步是{step.get('title', '')}：{body}做完对照查验点自查。"
        return {"text": text[:160], "emotion": "smile", "gesture": "explain", "step_index": idx,
                "focus_checkpoint": str(points[0].get("id", "")) if points else "",
                "safety": False, "cue": "先看一遍器材再动手"}
    if trigger == "question":
        text = f"先看当前这一步：{step.get('title', '')}。{body}按查验点确认后再往下做，拿不准就举手叫老师。"
        return {"text": text[:160], "emotion": "calm", "gesture": "explain", "step_index": idx,
                "focus_checkpoint": "", "safety": False, "cue": "对照查验点自查"}
    text = f"现在做第 {idx + 1} 步，{step.get('title', '')}。{body}完成后对照查验点自查。"
    return {"text": text[:160], "emotion": "calm", "gesture": "explain", "step_index": idx,
            "focus_checkpoint": "", "safety": False, "cue": "完成后对照查验点自查"}


def _parse_guide(raw: str, context: dict) -> dict:
    """模型输出宽容解析：允许裹 ```json 代码块、允许前后有多余文字。"""
    s = (raw or "").strip()
    if "```" in s:
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = s.split("```", 1)[0]
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型没有输出 JSON 对象")
    data = json.loads(s[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("模型输出不是 JSON 对象")

    steps: list[dict] = context.get("steps") or []
    last = max(0, len(steps) - 1)
    try:
        idx = int(data.get("step_index", context.get("step_index") or 0))
    except (TypeError, ValueError):
        idx = 0
    emotion = str(data.get("emotion") or "calm")
    gesture = str(data.get("gesture") or "explain")
    text = re.sub(r"[#*`>\[\]|]", "", str(data.get("text") or "")).strip()
    if not text:
        raise ValueError("模型输出了空讲解")
    safety = bool(data.get("safety")) or str(context.get("trigger")) == "danger"
    if safety and not text.startswith("危险"):
        text = "危险，" + text
    return {
        "text": text[:160],
        "emotion": emotion if emotion in EMOTIONS else "calm",
        "gesture": gesture if gesture in GESTURES else "explain",
        "step_index": max(0, min(idx, last)),
        "focus_checkpoint": str(data.get("focus_checkpoint") or "")[:64],
        "safety": safety,
        "cue": re.sub(r"[#*`]", "", str(data.get("cue") or "")).strip()[:40],
    }


def generate_guide(context: dict, cfg: Optional[digitalhumanapi.DigitalHumanConfig] = None) -> dict:
    """生成一条指导；任何异常都回落规则话术，绝不把 5xx 抛到学生屏幕上。"""
    cfg = cfg or digitalhumanapi.load_config()
    try:
        from .vision_client import chat_text
        raw = chat_text(
            [{"role": "system", "content": GUIDE_SYSTEM},
             {"role": "user", "content": build_guide_prompt(context)}],
            max_tokens=500, temperature=0.4, model=cfg.guide_model or "",
        )
        return _parse_guide(raw, context)
    except Exception as exc:
        log.warning("数字人话术生成失败，使用规则兜底：%s", exc)
        return fallback_guide(context)


def render_guide(guide: dict, cfg: Optional[digitalhumanapi.DigitalHumanConfig] = None,
                 session_id: int = 0, student_id: int = 0) -> dict:
    """可选的外部数字人渲染：返回视频/音频/口型时间轴。

    渲染服务失败不能让指导消失：`fallback=true` 时前端用内置形象 + 本地朗读。
    """
    cfg = cfg or digitalhumanapi.load_config()
    out = {"provider": "builtin", "video_url": "", "audio_url": "",
           "visemes": [], "fallback": False, "message": ""}
    if cfg.provider != "external" or not cfg.base_url:
        return out

    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    payload = {
        "text": guide.get("text", ""),
        "cue": guide.get("cue", ""),
        "emotion": guide.get("emotion", "calm"),
        "gesture": guide.get("gesture", "explain"),
        "avatar_id": cfg.avatar_id,
        "session_id": session_id,
        "student_id": student_id,
    }
    url = cfg.base_url.rstrip("/") + "/" + cfg.render_path.lstrip("/")
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=cfg.timeout)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:120]}")
        data = r.json()
        if not isinstance(data, dict):
            raise RuntimeError("返回的不是 JSON 对象")
        vis = []
        for v in (data.get("visemes") or [])[:200]:
            if isinstance(v, dict):
                vis.append({"t": float(v.get("t") or 0), "v": str(v.get("v") or "")[:16]})
        video_url = str(data.get("video_url") or "")
        audio_url = str(data.get("audio_url") or "")
        if not (video_url or audio_url):
            raise RuntimeError("渲染服务没有返回视频或音频地址")
        out.update({"provider": "external", "video_url": video_url,
                    "audio_url": audio_url, "visemes": vis})
    except Exception as exc:
        log.warning("外部数字人渲染失败，回落内置形象：%s", exc)
        out.update({"fallback": True, "message": f"数字人渲染不可用，已用内置形象：{exc}"[:200]})
    return out
