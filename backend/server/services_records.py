"""实验档案：过程数据的记录与批阅。

产品定义（与前端页面一一对应）：
  1. 教师**新建实验 / 编辑查验点时**顺带定义「实验数据记录表」——一张字段清单，
     字段可以挂在某个查验点上（记录完这一步的操作数据）；
  2. 学生的**实验过程中**可以建立自己的「实验档案」：按记录表逐项填值，
     值可以自己敲，也可以让模型从摄像头画面里识别后回填（AI 识别填写）；
  3. 实验结束时把档案连同实验过程一起封存提交，**复盘中新增「实验数据记录」一节**；
  4. 教师在复盘管理里逐份**批阅**（打分 + 意见，可退回补填）。

为什么单独一个服务模块：档案的模板归一化、值校验、提交/批阅状态机与复盘生成
是同一套规则的两端，塞进 1000 行的 services.py 会很难看出「谁能改、什么时候锁」。
"""
from __future__ import annotations

from datetime import datetime

from peewee import IntegrityError

from .errors import BizError
from .models import Experiment, Session, StudentSession, User, db
from .models_ext import ExperimentRecord, dumps, loads

FIELD_TYPES = ("text", "number", "select")
MAX_FIELDS = 40
MAX_ROWS_VALUE = 200
MAX_NOTES = 4000

STATUS_TEXT = {
    "draft": "填写中",
    "submitted": "待批阅",
    "reviewed": "已批阅",
    "returned": "已退回",
}

# 学生还能改的状态：草稿与退回（已提交/已批阅要锁定，否则教师批阅的内容会对不上）
EDITABLE = ("draft", "returned")


# ============================================================ 模板
def normalize_template(fields) -> list[dict]:
    """把前端提交的字段清单收敛成可入库的稳定结构。

    宽容是刻意的：教师边填边删，经常留下只有名称的行、或者把 id 复制成两份。
    这里直接丢掉空行、给缺失 id 补号、重复 id 加后缀，保存按钮不会因为一行
    没填完就整体失败（真正的必填校验放到学生提交时做）。
    """
    out: list[dict] = []
    seen: set[str] = set()
    for i, raw in enumerate(fields or [], start=1):
        if not isinstance(raw, dict):
            continue
        label = str(raw.get("label") or raw.get("name") or "").strip()[:40]
        if not label:
            continue
        fid = str(raw.get("id") or f"rf_{i}").strip()[:24] or f"rf_{i}"
        if not fid.startswith("rf_"):
            fid = f"rf_{fid}"[:24]
        base, n = fid, 1
        while fid in seen:
            n += 1
            fid = f"{base}_{n}"
        seen.add(fid)
        ftype = str(raw.get("type") or "text").strip().lower()
        options = [str(o).strip()[:32] for o in (raw.get("options") or []) if str(o).strip()]
        out.append({
            "id": fid,
            "label": label,
            "unit": str(raw.get("unit") or "").strip()[:16],
            "type": ftype if ftype in FIELD_TYPES else "text",
            "options": options[:20],
            "checkpoint_id": str(raw.get("checkpoint_id") or "").strip()[:32],
            "ai_hint": str(raw.get("ai_hint") or "").strip()[:120],
            "required": bool(raw.get("required", True)),
        })
        if len(out) >= MAX_FIELDS:
            break
    return out


def template_of(experiment: Experiment | None) -> list[dict]:
    if not experiment:
        return []
    return normalize_template(loads(getattr(experiment, "record_template", "") or "[]", []))


# ============================================================ 视图
def record_view(rec: ExperimentRecord | None, template: list[dict] | None = None) -> dict | None:
    if not rec:
        return None
    rows = loads(rec.rows, [])
    by_id = {f["id"]: f for f in (template or [])}
    # 补上模板里新增、但学生还没填过的字段：前端只按 rows 渲染会漏掉新加的项
    filled = {r.get("field_id") for r in rows if isinstance(r, dict)}
    for fid, f in by_id.items():
        if fid not in filled:
            rows.append({"field_id": fid, "label": f["label"], "unit": f["unit"],
                         "value": "", "source": "", "ts": None})
    return {
        "id": rec.id,
        "session_id": rec.session_id,
        "student_id": rec.student_id,
        "title": rec.title,
        "rows": rows,
        "notes": rec.notes,
        "status": rec.status,
        "status_text": STATUS_TEXT.get(rec.status, rec.status),
        "score": rec.score,
        "comment": rec.comment,
        "reviewer": (rec.reviewer.display_name or rec.reviewer.username) if rec.reviewer else "",
        "submitted_at": rec.submitted_at.isoformat() if rec.submitted_at else None,
        "reviewed_at": rec.reviewed_at.isoformat() if rec.reviewed_at else None,
        "created_at": rec.created_at.isoformat(),
        "updated_at": rec.updated_at.isoformat() if rec.updated_at else None,
    }


def _student_session(student: User, sid: int) -> StudentSession:
    ss = StudentSession.get_or_none(StudentSession.session_id == sid,
                                    StudentSession.student == student)
    if not ss:
        raise BizError("未加入该实验课", 403, "FORBIDDEN")
    return ss


def _get(rec_id: int) -> ExperimentRecord:
    rec = ExperimentRecord.get_or_none(ExperimentRecord.id == rec_id)
    if not rec:
        raise BizError("实验档案不存在", 404, "NOT_FOUND")
    return rec


# ============================================================ 学生侧
def my_record(student: User, sid: int) -> dict:
    """学生打开档案面板时拉的一份：模板 + 自己的档案（还没有则 record 为 null）。"""
    ss = _student_session(student, sid)
    s = ss.session
    template = template_of(s.experiment)
    rec = ExperimentRecord.get_or_none(ExperimentRecord.session == s,
                                       ExperimentRecord.student == student)
    return {
        "session_id": s.id,
        "experiment_title": s.experiment.title,
        "template": template,
        "record": record_view(rec, template),
        "editable": (rec is None) or rec.status in EDITABLE,
        "has_template": bool(template),
    }


def _normalize_rows(template: list[dict], rows) -> list[dict]:
    """只接受模板里存在的字段；label/unit 取模板快照，避免学生改了名字对不上。"""
    by_id = {f["id"]: f for f in template}
    out: dict[str, dict] = {}
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        fid = str(raw.get("field_id") or raw.get("id") or "").strip()
        f = by_id.get(fid)
        if not f:
            continue
        value = str(raw.get("value") if raw.get("value") is not None else "").strip()[:MAX_ROWS_VALUE]
        source = str(raw.get("source") or "").strip()
        if source not in ("manual", "ai"):
            source = "manual"
        prev = out.get(fid)
        # 同一字段传了两次以最后一条为准，但 AI 识别结果不该覆盖学生亲手改的值
        if prev and prev.get("value") and value == "":
            continue
        out[fid] = {"field_id": fid, "label": f["label"], "unit": f["unit"], "value": value,
                    "source": source, "ts": datetime.utcnow().isoformat()}
    return list(out.values())


def save_record(student: User, sid: int, payload: dict) -> dict:
    """建立 / 保存草稿。第一次调用即「建立实验档案」（幂等，不会插出第二份）。"""
    ss = _student_session(student, sid)
    s = ss.session
    template = template_of(s.experiment)
    rec = ExperimentRecord.get_or_none(ExperimentRecord.session == s,
                                       ExperimentRecord.student == student)
    if rec and rec.status not in EDITABLE:
        raise BizError(f"档案{STATUS_TEXT.get(rec.status, '已提交')}，不能再修改；"
                       "如需补填请联系老师退回", 409, "RECORD_LOCKED")
    rows = _normalize_rows(template, payload.get("rows"))
    notes = str(payload.get("notes") or "").strip()[:MAX_NOTES]
    title = str(payload.get("title") or "").strip()[:128] or (s.experiment.title + " 实验档案")
    if rec is None:
        try:
            rec = ExperimentRecord.create(session=s, student=student, title=title,
                                          rows=dumps(rows), notes=notes)
        except IntegrityError:
            # 两个标签页同时「建立档案」：唯一索引挡掉第二条，取已存在的那份继续写
            rec = ExperimentRecord.get(ExperimentRecord.session == s,
                                       ExperimentRecord.student == student)
            rec.rows = dumps(rows)
            rec.notes = notes
            rec.title = title
            rec.updated_at = datetime.utcnow()
            rec.save()
    else:
        rec.title = title
        rec.rows = dumps(rows)
        rec.notes = notes
        rec.updated_at = datetime.utcnow()
        rec.save()
    return {"record": record_view(rec, template)}


def submit_record_sheet(student: User, sid: int) -> dict:
    """提交给老师批阅。必填字段没填时明确列出缺哪几项（学生才知道去补什么）。"""
    ss = _student_session(student, sid)
    s = ss.session
    template = template_of(s.experiment)
    rec = ExperimentRecord.get_or_none(ExperimentRecord.session == s,
                                       ExperimentRecord.student == student)
    if not rec:
        raise BizError("还没有建立实验档案", 404, "NOT_FOUND")
    if rec.status not in EDITABLE:
        raise BizError(f"档案{STATUS_TEXT.get(rec.status, '')}，无需重复提交", 409, "RECORD_LOCKED")
    if not template:
        raise BizError("本实验没有配置实验数据记录表", 400, "NO_TEMPLATE")
    filled = {r.get("field_id"): r.get("value") for r in loads(rec.rows, [])
              if isinstance(r, dict)}
    missing = [f["label"] for f in template if f.get("required") and not filled.get(f["id"])]
    if missing:
        raise BizError("还有必填项没填：" + "、".join(missing[:6]), 400, "VALIDATION")
    with db.atomic():
        rec.status = "submitted"
        rec.submitted_at = datetime.utcnow()
        rec.updated_at = datetime.utcnow()
        rec.save()
    return {"record": record_view(rec, template)}


def seal_drafts(s: Session, student_id: int | None = None) -> int:
    """实验结束时把有内容的草稿自动转为「待批阅」。

    不封存的话，教师名册里永远显示「填写中」，而学生已经回不去了 ——
    他只能看不能改，教师又不知道该不该催。空档案（一个字都没填）不封存，
    避免名册里出现一堆没人写过的空表。
    """
    q = ExperimentRecord.select().where(ExperimentRecord.session == s,
                                        ExperimentRecord.status.in_(EDITABLE))
    if student_id is not None:
        q = q.where(ExperimentRecord.student == student_id)
    sealed = 0
    for rec in q:
        has_value = any(str(r.get("value") or "").strip()
                        for r in loads(rec.rows, []) if isinstance(r, dict))
        if not has_value and not (rec.notes or "").strip():
            continue
        rec.status = "submitted"
        rec.submitted_at = datetime.utcnow()
        rec.updated_at = datetime.utcnow()
        rec.save()
        sealed += 1
    return sealed


def _mock_values(fields: list[dict]) -> list[dict]:
    """无模型时的确定性回填：让「AI 识别填写」这条链路在演示环境里也是通的。"""
    out = []
    for f in fields:
        if f["type"] == "number":
            seed = sum(ord(ch) for ch in f["label"]) % 60
            value = f"{seed + 15}.{seed % 10}"
        elif f["type"] == "select" and f.get("options"):
            value = f["options"][0]
        else:
            value = f"{f['label']}正常"
        out.append({"field_id": f["id"], "value": value, "confidence": 0.6,
                    "reason": "演示模式（未接入模型）"})
    return out


def ai_fill(student: User, sid: int, image_b64: str) -> dict:
    """AI 识别填写：把一帧画面读成记录表的值，**只返回建议值，不落库**。

    为什么不直接写进档案：模型读仪器读数会错（反光、角度、量程），
    学生必须看到「AI 读到了什么」再确认，否则批阅时全是说不清的错值。
    """
    ss = _student_session(student, sid)
    s = ss.session
    template = template_of(s.experiment)
    if not template:
        raise BizError("本实验没有配置实验数据记录表", 400, "NO_TEMPLATE")
    if not image_b64:
        raise BizError("缺少画面数据，请先开始采集再让 AI 识别", 400, "VALIDATION")
    from .infer import INFER_MODE
    if INFER_MODE == "mock":
        return {"values": _mock_values(template), "engine": "mock"}
    from .vision_client import fill_record_fields
    out = fill_record_fields(template, image_b64)
    by_id = {f["id"]: f for f in template}
    values = []
    for v in out.get("values") or []:
        if not isinstance(v, dict):
            continue
        fid = str(v.get("field_id") or "").strip()
        f = by_id.get(fid)
        if not f:
            continue
        raw = v.get("value")
        if raw is None or str(raw).strip() == "":
            continue
        values.append({"field_id": fid, "label": f["label"], "unit": f["unit"],
                       "value": str(raw).strip()[:MAX_ROWS_VALUE],
                       "confidence": v.get("confidence"),
                       "reason": str(v.get("reason") or "")[:120]})
    if not values:
        return {"values": [], "engine": "llm",
                "error": "AI 没读出可用的数值，请自己填写或调整仪器位置后重试"}
    return {"values": values, "engine": "llm"}


# ============================================================ 教师侧
def roster(teacher: User, sid: int) -> dict:
    """实验档案名册：每个学生一份，含状态、分数与已填条目数。"""
    from .services import review_session   # 局部导入：避免 service 之间循环引用
    s = review_session(teacher, sid)
    template = template_of(s.experiment)
    recs = {r.student_id: r for r in ExperimentRecord.select().where(ExperimentRecord.session == s)}
    items = []
    for row in (StudentSession.select(StudentSession, User).join(User)
                .where(StudentSession.session == s).order_by(StudentSession.id)):
        rec = recs.get(row.student_id)
        rows = loads(rec.rows, []) if rec else []
        filled = sum(1 for r in rows if isinstance(r, dict) and str(r.get("value") or "").strip())
        ai_count = sum(1 for r in rows if isinstance(r, dict) and r.get("source") == "ai"
                       and str(r.get("value") or "").strip())
        items.append({
            "student_id": row.student_id,
            "username": row.student.username,
            "name": row.student.display_name or row.student.username,
            "status": rec.status if rec else "",
            "status_text": STATUS_TEXT.get(rec.status, "未建立") if rec else "未建立",
            "score": rec.score if rec else None,
            "filled": filled,
            "total": len(template),
            "ai_count": ai_count,
            "submitted_at": rec.submitted_at.isoformat() if rec and rec.submitted_at else None,
            "reviewed_at": rec.reviewed_at.isoformat() if rec and rec.reviewed_at else None,
            "comment": rec.comment if rec else "",
        })
    counts = {k: sum(1 for i in items if i["status"] == k) for k in STATUS_TEXT}
    scores = [i["score"] for i in items if i["score"] is not None]
    return {
        "session": {"id": s.id, "title": s.title},
        "template": template,
        "summary": {
            "students": len(items),
            "missing": sum(1 for i in items if not i["status"]),
            "draft": counts["draft"],
            "submitted": counts["submitted"],
            "reviewed": counts["reviewed"],
            "returned": counts["returned"],
            "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
        },
        "items": items,
    }


def detail(teacher: User, sid: int, student_id: int) -> dict:
    from .services import review_session
    s = review_session(teacher, sid)
    st = User.get_or_none(User.id == student_id, User.role == "student")
    if not st:
        raise BizError("学生不存在", 404, "NOT_FOUND")
    template = template_of(s.experiment)
    rec = ExperimentRecord.get_or_none(ExperimentRecord.session == s,
                                       ExperimentRecord.student == student_id)
    return {
        "template": template,
        "student": {"id": st.id, "name": st.display_name or st.username, "username": st.username},
        "record": record_view(rec, template),
    }


def review(teacher: User, sid: int, student_id: int, score=None,
           comment: str = "", action: str = "approve") -> dict:
    """教师批阅：打分 + 意见，可退回让学生补填。

    允许重复批阅（第一次改错了分数很常见），但只有「已提交 / 已批阅」的档案
    才能批 —— 学生还在填的草稿批了没意义，也会被下一次保存覆盖掉意见。
    """
    from .services import review_session
    s = review_session(teacher, sid)
    rec = ExperimentRecord.get_or_none(ExperimentRecord.session == s,
                                       ExperimentRecord.student == student_id)
    if not rec:
        raise BizError("该学生还没有建立实验档案", 404, "NOT_FOUND")
    if rec.status == "draft":
        raise BizError("学生还在填写，暂不能批阅", 409, "RECORD_NOT_SUBMITTED")
    if action not in ("approve", "return"):
        raise BizError("批阅动作不合法", 400, "VALIDATION")
    if score is not None and score != "":
        try:
            score = int(score)
        except (TypeError, ValueError):
            raise BizError("分数必须是 0-100 的整数", 400, "VALIDATION")
        if score < 0 or score > 100:
            raise BizError("分数必须在 0-100 之间", 400, "VALIDATION")
    else:
        score = None
    with db.atomic():
        rec.score = score
        rec.comment = (comment or "")[:1000]
        rec.reviewer = teacher
        rec.reviewed_at = datetime.utcnow()
        rec.updated_at = datetime.utcnow()
        rec.status = "reviewed" if action == "approve" else "returned"
        rec.save()
    template = template_of(s.experiment)
    return {"record": record_view(rec, template)}


# ============================================================ 复盘联动
def review_block(s: Session, student: User) -> tuple[str, list[str]]:
    """给复盘用的「实验数据记录」片段 + 经验教训候选。

    返回 (markdown, lessons)：markdown 直接拼进复盘正文（规则复盘与报告末尾都用），
    lessons 供复盘的经验教训列表使用（数据缺失/未提交会成为一条可执行的建议）。
    """
    template = template_of(s.experiment)
    if not template:
        return "", []
    rec = ExperimentRecord.get_or_none(ExperimentRecord.session == s,
                                       ExperimentRecord.student == student)
    if not rec:
        return ("## 实验数据记录\n\n本次没有建立实验档案（未记录过程数据）。",
                ["本次实验没有留下数据记录，下次请边做边记："
                 + "、".join(f["label"] for f in template[:4])])
    rows = {r.get("field_id"): r for r in loads(rec.rows, []) if isinstance(r, dict)}
    lines = ["## 实验数据记录", "", "| 记录项 | 数值 | 单位 | 来源 |", "|---|---|---|---|"]
    empty: list[str] = []
    for f in template:
        r = rows.get(f["id"]) or {}
        value = str(r.get("value") or "").strip()
        if not value:
            # 选填项留空是正常情况，只有必填项缺失才算「记录不全」
            if f.get("required"):
                empty.append(f["label"])
            value = "—"
        source = {"ai": "AI 识别", "manual": "手动填写"}.get(r.get("source") or "", "—")
        lines.append(f"| {f['label']} | {value} | {f['unit'] or '—'} | {source} |")
    if (rec.notes or "").strip():
        lines += ["", "**现象与结论**", "", rec.notes.strip()]
    status = STATUS_TEXT.get(rec.status, rec.status)
    lines += ["", f"> 档案状态：{status}"
              + (f" · 教师评分 {rec.score}" if rec.score is not None else "")]
    if (rec.comment or "").strip():
        lines.append(f"> 教师批阅：{rec.comment.strip()}")
    lessons: list[str] = []
    if empty:
        lessons.append("数据记录有缺项：" + "、".join(empty[:6]) + "，下次请完整记录过程数据")
    if rec.status in EDITABLE:
        lessons.append("实验档案未提交，过程数据没有进入批阅")
    return "\n".join(lines), lessons


def student_review_extra(student: User, sid: int) -> dict | None:
    """学生复盘里附带的档案（含教师批阅意见）。"""
    s = Session.get_or_none(Session.id == sid)
    if not s:
        return None
    template = template_of(s.experiment)
    if not template:
        return None
    rec = ExperimentRecord.get_or_none(ExperimentRecord.session == s,
                                       ExperimentRecord.student == student)
    return record_view(rec, template)
