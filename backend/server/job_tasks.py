"""后台任务处理器：复盘生成（LLM 优先，规则兜底）与统计重算。"""
from __future__ import annotations

import json
import logging

from .jobs import Job, handler
from .models import Event, Review, Session, StudentSession, User
from .models_ext import TeacherNote, dumps, loads

log = logging.getLogger("lab.tasks")

_KIND_CN = {
    "checkpoint_pass": "通过", "checkpoint_fail": "错误", "checkpoint_warn": "存疑",
    "danger_alert": "危险", "call_teacher": "呼叫老师", "teacher_alert": "教师提醒",
    "notice": "通知", "system": "系统", "ai_hint": "AI 提示",
}


def _rule_review(events: list[Event], points: list[dict], notes: list[dict]) -> tuple[str, list, int]:
    """无 LLM 时的确定性复盘：按查验点归类 + 计分，保证任何情况下学生都能看到复盘。"""
    by_cp: dict[str, list[Event]] = {}
    dangers, helps, other = [], [], []
    for ev in events:
        data = loads(ev.data, {})
        cp = data.get("cp_id") or ""
        if ev.kind in ("checkpoint_pass", "checkpoint_fail", "checkpoint_warn"):
            by_cp.setdefault(cp, []).append(ev)
        elif ev.kind == "danger_alert":
            dangers.append(ev)
        elif ev.kind == "call_teacher":
            helps.append(ev)
        else:
            other.append(ev)

    fails = sum(1 for evs in by_cp.values() for e in evs if e.kind == "checkpoint_fail")
    warns = sum(1 for evs in by_cp.values() for e in evs if e.kind == "checkpoint_warn")
    score = max(0, min(100, 100 - fails * 6 - warns * 2 - len(dangers) * 12 - len(helps) * 3))

    lines = [f"## 总体评价\n\n本次实验得分 **{score}** 分。"
             f"共记录 {len(events)} 条过程事件，其中危险预警 {len(dangers)} 次、"
             f"操作错误 {fails} 次、存疑 {warns} 次、呼叫老师 {len(helps)} 次。"]
    lines.append("## 查验点达成情况\n")
    lines.append("| 查验点 | 结论 | 说明 |")
    lines.append("|---|---|---|")
    for cp in points:
        evs = by_cp.get(cp.get("id"), [])
        if not evs:
            lines.append(f"| {cp.get('name')} | 未查验 | 未在画面中捕捉到该环节 |")
            continue
        last = evs[-1]
        verdict = {"checkpoint_pass": "✅ 通过", "checkpoint_fail": "❌ 错误",
                   "checkpoint_warn": "⚠️ 存疑"}.get(last.kind, "-")
        reason = (loads(last.data, {}) or {}).get("advice") or last.content
        lines.append(f"| {cp.get('name')} | {verdict} | {str(reason)[:60]} |")

    lessons = []
    for cp in points:
        evs = by_cp.get(cp.get("id"), [])
        if evs and evs[-1].kind == "checkpoint_fail":
            advice = (loads(evs[-1].data, {}) or {}).get("advice") or cp.get("criteria") or ""
            lessons.append(f"「{cp.get('name')}」未达标：{advice}（正确做法：{cp.get('criteria') or cp.get('desc','')}）")
    for ev in dangers[:3]:
        lessons.append(f"安全红线：{ev.content[:60]}。下次务必先确认环境安全再操作。")
    for n in notes:
        lessons.append(f"老师批注：{n['content']}")
    if not lessons:
        lessons.append("本次操作规范，建议下次尝试独立完成并记录现象数据。")

    lines.append("\n## 经验教训\n")
    lines.extend(f"{i}. {t}" for i, t in enumerate(lessons, 1))
    lines.append("\n## 时间线摘录\n")
    for ev in events[-12:]:
        lines.append(f"- {ev.created_at.strftime('%H:%M:%S')} [{_KIND_CN.get(ev.kind, ev.kind)}] {ev.content[:80]}")
    return "\n".join(lines), lessons, score


def _looks_like_review(text: str | None) -> bool:
    """判断模型返回的是不是一篇可用的复盘。

    为什么要判断：复盘与画面判定走的是同一个 OpenAI 兼容接口。当后端接入的是
    **只做视觉判定的服务**（很常见的部署方式），`generate_review` 会拿回一段
    判定 JSON（`{"verdicts":[...]}`）而不是复盘 Markdown。若不加校验直接拼进正文，
    学生看到的复盘开头就是一串花括号 JSON —— 实测确实这样发生过。

    判定标准放宽到「像一篇给人看的文字」：有长度、不是纯 JSON、没有判定字段。
    """
    if not text:
        return False
    t = text.strip()
    if len(t) < 60:
        return False
    if t.startswith("{") or t.startswith("["):
        return False
    if '"verdicts"' in t or '"checkpoint_id"' in t or '"danger_level"' in t:
        return False
    return True


@handler("generate_review")
def generate_review(payload: dict) -> None:
    session_id = int(payload["session_id"])
    student_id = int(payload["student_id"])
    s = Session.get_or_none(Session.id == session_id)
    st = User.get_or_none(User.id == student_id)
    if not s or not st:
        return  # 数据已删，任务视为成功（幂等）
    if Review.get_or_none(Review.session == s, Review.student == st):
        return  # 已生成，幂等返回
    events = list(Event.select().where(Event.session == s, Event.student == st).order_by(Event.id))
    points = loads(s.experiment.checkpoints, [])
    notes = [{"checkpoint_id": n.checkpoint_id, "content": n.content}
             for n in TeacherNote.select().where(TeacherNote.session == s, TeacherNote.student == st)]

    content, lessons, score = _rule_review(events, points, notes)
    # 实验档案（过程数据记录）是复盘的一部分：数据缺项/未提交本身就会变成一条经验教训
    from .services_records import review_block
    record_md, record_lessons = review_block(s, st)
    if record_md:
        content += "\n\n" + record_md
        lessons = lessons + record_lessons
    generated_by = "rule"
    from .infer import generate_review as llm_review
    text = "\n".join(f"[{e.created_at:%H:%M:%S}][{_KIND_CN.get(e.kind, e.kind)}] {e.content}"
                     for e in events[-80:])
    if record_md:
        text += "\n\n" + record_md
    llm_out = llm_review(text)
    if _looks_like_review(llm_out):
        content = llm_out + "\n\n---\n\n### 规则引擎要点\n\n" + "\n".join(lessons[:6])
        generated_by = "llm"
    elif llm_out:
        log.warning("review llm output rejected (not markdown), fallback to rule; sample=%r",
                    llm_out[:80])

    # 生成期间教师可能点了删除：任务行已被撤销就不许把报告写回来，否则会「删了又长」
    job = Job.get_or_none(Job.idempotency_key == f"review:{session_id}:{student_id}")
    if job is None or job.status != "running":
        log.info("review cancelled before write session=%s student=%s", session_id, student_id)
        return

    Review.create(session=s, student=st, content=content, lessons=dumps(lessons), score=score)
    ss = StudentSession.get_or_none(StudentSession.session == s, StudentSession.student == st)
    if ss:
        ss.review_json = dumps({"score": score, "generated_by": generated_by})
        ss.save()
    log.info("review ready session=%s student=%s score=%s by=%s", session_id, student_id, score, generated_by)


@handler("cleanup_stale_sessions")
def cleanup_stale(payload: dict) -> None:
    """心跳超时的会话标记为 done，避免教师看板长期显示「在线」。"""
    from datetime import datetime, timedelta
    cutoff = datetime.utcnow() - timedelta(minutes=10)
    StudentSession.update(status="done").where(
        (StudentSession.status == "running") & (StudentSession.last_heartbeat < cutoff)).execute()
