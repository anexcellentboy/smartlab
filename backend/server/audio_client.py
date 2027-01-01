"""语音问答：服务端语音识别（ASR）/ 合成（TTS）+ 结合实验上下文的回答。

音频能力是**可选项**（见 launcher/audioapi.py）：
  - 没配任何音频模型 → 识别与朗读都由浏览器完成（离线、零依赖），这里不会发请求；
  - 配了识别模型 → 复用一个 OpenAI 兼容地址的 `/audio/transcriptions`；
  - 配了合成模型 → `/audio/speech` 返回音频字节，前端播放（音色与语速全场统一）。
地址与密钥留空时复用模型 API 的配置，多数网关本来就是同一个地址同一把钥匙。

为什么把识别放服务端（可选）：教室局域网经常没有外网，Chrome 的 SpeechRecognition
把音频送到云端，现场表现就是「点了说话没反应」。服务端识别可跑在教师机上。
"""
from __future__ import annotations

import logging
import os
from typing import Iterable, Optional

import requests

from .launcher import audioapi
from .vision_client import chat_text

log = logging.getLogger("lab.audio")

# 15 秒 opus 录音约 100~200KB，给到 8MB 足够覆盖蓝牙麦等异常编码
MAX_AUDIO_BYTES = int(os.getenv("ASR_MAX_AUDIO_MB", "8")) * 1024 * 1024


def config() -> audioapi.AudioAPIConfig:
    """当前生效的音频配置（每次现取：页面保存后无需重启）。"""
    return audioapi.load_config()


def asr_model() -> str:
    """服务端语音识别模型名；空串表示交给浏览器识别。"""
    return config().asr_model


def asr_enabled() -> bool:
    return audioapi.asr_mode(config()) == "server"


def tts_mode() -> str:
    """`server` / `browser` / `none`。"""
    return audioapi.tts_mode(config())


def target() -> dict:
    """实际请求用的地址 / 密钥 / 超时（自填优先，否则复用模型 API）。"""
    return audioapi.resolve(config())


def transcribe(blob: bytes, filename: str = "ask.webm", language: str = "") -> str:
    """调 OpenAI 兼容的 /audio/transcriptions，返回识别出的文字。

    不吞异常：接口层要把「模型没起 / 不认识这个端点」翻成可操作的提示，
    而不是让前端看到一句「语音识别失败」却不知道是配置问题还是麦克风问题。
    """
    cfg = config()
    if not asr_enabled():
        raise RuntimeError("服务端语音识别未启用（音频 API 模型中识别项为空）")
    eff = target()
    headers = {"Authorization": f"Bearer {eff['api_key']}"} if eff["api_key"] else {}
    files = {"file": (filename or "ask.webm", blob, "audio/webm")}
    data = {"model": cfg.asr_model, "language": language or cfg.asr_language or "zh",
            "response_format": "json"}
    resp = requests.post(f"{eff['base_url']}/audio/transcriptions", headers=headers,
                         files=files, data=data, timeout=eff["timeout"])
    if resp.status_code >= 400:
        raise RuntimeError(f"ASR HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        return str(resp.json().get("text") or "").strip()
    except ValueError:
        return resp.text.strip()


def synthesize(text: str, voice: str = "", fmt: str = "mp3") -> bytes:
    """调 OpenAI 兼容的 /audio/speech，返回音频字节（调用方直接回给浏览器）。

    只在配置了合成模型时可用；否则抛错，由接口层回 TTS_UNAVAILABLE，
    前端据此退回浏览器朗读 —— 绝不能因为「没配 TTS」让告警变成哑巴。
    """
    cfg = config()
    if tts_mode() != "server":
        raise RuntimeError("服务端语音合成未启用（音频 API 模型中合成项为空）")
    eff = target()
    headers = {"Content-Type": "application/json"}
    if eff["api_key"]:
        headers["Authorization"] = f"Bearer {eff['api_key']}"
    body = {"model": cfg.tts_model, "input": text,
            "voice": voice or cfg.tts_voice or "alloy", "response_format": fmt}
    resp = requests.post(f"{eff['base_url']}/audio/speech", headers=headers, json=body,
                         timeout=eff["timeout"])
    if resp.status_code >= 400:
        raise RuntimeError(f"TTS HTTP {resp.status_code}: {resp.text[:200]}")
    if not resp.content:
        raise RuntimeError("TTS 返回空音频")
    return resp.content


# ---------------------------------------------------------------------------
# 现场问答：学生问的是「下一步怎么做 / 我这个操作对不对 / 这个现象正常吗」，
# 需要的不是通用科普，而是结合当前实验与进度的短答（要念出来，不能长篇大论）。
# ---------------------------------------------------------------------------
ASK_SYSTEM = (
    "你是实验室现场 AI 助教「小钢炮」，学生在做实验时用语音向你提问。\n"
    "回答要求：\n"
    "1. 用口语化中文，1-3 句、不超过 120 字，先给结论再给做法；\n"
    "2. 只回答与本实验、操作规范、安全相关的问题；无关问题一句话婉拒并提醒专注实验；\n"
    "3. 涉及危险操作时，开头必须说「危险」，并给出立即停止的动作；\n"
    "4. 不要输出 Markdown 标题、代码块或列表符号——这段文字会被朗读出来。"
)


def _bullets(rows: Iterable[dict], fmt) -> str:
    return "\n".join(fmt(r) for r in rows) or "(未配置)"


def build_question_prompt(question: str, context: dict) -> str:
    """把实验上下文压成一段提示词。

    context 由接口层从库里取，字段缺失时全部退化为「未配置」，
    这样即使实验信息不全，模型也能凭问题本身回答，不会因为 KeyError 整条失败。
    """
    checkpoints = context.get("checkpoints") or []
    dangers = context.get("danger_rules") or []
    cp_text = _bullets(
        checkpoints,
        lambda c: "- " + str(c.get("name", "")) + "：" +
                  str(c.get("criteria") or c.get("desc") or ""),
    )
    danger_text = _bullets(
        dangers,
        lambda d: "- " + str(d.get("name", "")) + "：" + str(d.get("desc", "")) +
                  "（" + str(d.get("severity", "")) + "）",
    )
    return (
        ASK_SYSTEM + "\n\n"
        f"实验：{context.get('title') or '未命名实验'}（{context.get('subject') or '未注明学科'}）\n"
        f"描述：{context.get('description') or '未填写'}\n"
        f"步骤：{context.get('procedure') or '未填写'}\n"
        f"查验点：\n{cp_text}\n"
        f"危险红线：\n{danger_text}\n"
        f"学生当前进度：{context.get('progress') or '尚未开始'}\n\n"
        f"学生的问题：{question}"
    )


# 附带画面时给模型的说明（告诉它这些图是什么、按什么顺序看）
FRAMES_NOTE = (
    "以上 {n} 张图片是学生刚才的操作画面，按时间先后排列（最后一张是当前画面）。\n"
    "回答时结合画面里真正看到的东西，画面看不清就说看不清，不要猜。"
)


def _strip_data_url(data: str) -> str:
    """把 `data:image/jpeg;base64,xxx` 剥成纯 base64（视觉接口要的是后者）。"""
    s = (data or "").strip()
    if s.startswith("data:"):
        idx = s.find("base64,")
        if idx >= 0:
            return s[idx + 7:]
    return s


def answer_question(question: str, context: Optional[dict] = None,
                    frames: Optional[list] = None) -> str:
    """结合实验上下文回答一个问题（同步调用，超时走模型 API 配置）。

    带 `frames`（最近几帧 base64 JPEG，按时间顺序）时走多帧视觉链路：
    学生问的常常是「刚才这一步做得对不对」，只给当前一帧看不出过程。
    画面链路失败/模型不支持多图时退回纯文本回答 —— 画面是加分项，
    不能因为它坏了就让学生问不了问题。
    """
    prompt = build_question_prompt(question, context or {})
    shots = [s for s in (_strip_data_url(f) for f in (frames or [])) if s][:6]
    if shots:
        try:
            from .vision_client import chat_video_frames
            text = chat_video_frames(
                shots, prompt + "\n\n" + FRAMES_NOTE.format(n=len(shots)),
                max_tokens=400, temperature=0.3,
            ).strip()
            if text:
                return text
            log.warning("问答附带画面得到空回答，退回纯文本")
        except Exception as exc:
            log.warning("问答附带画面调用失败，退回纯文本回答：%s", exc)
    return chat_text([{"role": "user", "content": prompt}],
                     max_tokens=400, temperature=0.3).strip()
