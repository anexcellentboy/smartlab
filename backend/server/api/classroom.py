"""教室专用端（班级大屏）API。

教室专用端常驻教室讲台，用来告诉全班「现在要做什么实验、预习要求是什么」。
和实验室专用端一样是公用设备：学生还没登录，所以必须在登录前可用，
先选年级与班级，之后只读展示。

下发范围刻意收窄：
  - 实验任务 = 本班老师创建的实验 + 已经推送给本班学生的实验（含预习详情，
    与学生在「我的实验」里看到的同一份内容）；
  - 进行中的实验课只给班内老师开的课（不含课堂口令）。
刻意不给学生姓名、学号、判定结果 —— 大屏挂在教室里，路过的人都能看到。
"""
from __future__ import annotations

import re

from flask import Blueprint, jsonify, request

from .. import services as svc
from ..errors import BizError
from ..models import Experiment, Session, User
from ..models_ext import MetaOption, PreviewPush

bp = Blueprint("api_classroom", __name__, url_prefix="/api/classroom")

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
# 学段顺序：初一 < 初三 < 高一 < 高三。不写学段的年级（「1 年级」「2024 级」）排在最后
_STAGES = (("幼", 0), ("学前", 0), ("小", 1), ("初", 2), ("高", 3), ("大", 4))
_NO_STAGE = 9
_NO_NUMBER = 10 ** 6


def grade_order(name: str) -> tuple[int, int, str]:
    """年级排序键：学段 → 名称里的序号 → 名称。

    年级是字典里的自由字符串，直接按字符编码排会得到「初一、初三、初二」
    （三 U+4E09 的码位比 二 U+4E8C 小），按名称整体排又会把高一排到初二前面。
    这里先按学段、再按阿拉伯/中文数字解析出的序号排，支持「高一」「初3」
    「一年级」「2024级」等写法；解析不出数字的排在同学段末尾。
    """
    text = (name or "").strip()
    stage = _NO_STAGE
    for word, rank in _STAGES:
        if word in text:
            stage = rank
            break
    hit = re.search(r"\d+", text)
    if hit:
        return stage, int(hit.group()), text[:hit.start()] + text[hit.end():]
    for i, ch in enumerate(text):
        if ch in _CN_DIGITS:
            return stage, _CN_DIGITS[ch], text[:i] + text[i + 1:]
    return stage, _NO_NUMBER, text


def _students_of(class_name: str, grade: str = "") -> list[User]:
    """本班在读学生（班级、年级都是账号上的字符串，不是独立表）。

    grade 留空表示不按年级筛选：不同年级可能有同名的班（「1 班」），
    大屏选定年级后才会把范围收窄到那一个年级。
    """
    query = User.select().where(
        (User.role == "student") & (User.class_name == class_name) &
        (User.active == True))  # noqa: E712
    if grade:
        query = query.where(User.grade == grade)
    return list(query)


@bp.get("/classes")
def classes():
    """可选年级与班级。

    年级/班级都是账号上的字符串：这里按学生实际的（年级, 班级）组合聚合，
    再并上字典里还没分配到学生的班（这类班没有年级信息，年级留空）。
    """
    counts: dict[tuple[str, str], int] = {}
    rows = User.select(User.grade, User.class_name).where(
        (User.role == "student") & (User.active == True))  # noqa: E712
    for row in rows:
        name = (row.class_name or "").strip()
        if not name:
            continue
        key = ((row.grade or "").strip(), name)
        counts[key] = counts.get(key, 0) + 1

    items = [{"grade": g, "name": n, "students": c} for (g, n), c in counts.items()]
    listed = {i["name"] for i in items}
    for o in MetaOption.select().where(MetaOption.kind == "class"):
        # 字典里的班不带年级：已经有同名班级落到某个年级时就不再重复补一条
        if o.name not in listed:
            items.append({"grade": "", "name": o.name, "students": 0})
            listed.add(o.name)
    items.sort(key=lambda i: (grade_order(i["grade"]), i["name"]))

    grades = {o.name for o in MetaOption.select().where(MetaOption.kind == "grade")}
    grades |= {g for g, _ in counts if g}
    return jsonify({"items": items, "grades": sorted(grades, key=grade_order),
                    "total": len(items)})


@bp.get("/tasks")
def tasks():
    """本班当前的实验任务（含预习详情）。

    `?class_name=` 必填，`?grade=` 可选（不传/空 = 该班所有年级）。
    同一条实验可能被多位老师、多次推送 —— 这里按实验合并，
    只保留最近一次推送的留言/地点/时间，并把推送教师合并成一个字符串。
    """
    name = (request.args.get("class_name") or "").strip()
    grade = (request.args.get("grade") or "").strip()
    if not name:
        raise BizError("请先选择班级", 400, "VALIDATION")

    students = _students_of(name, grade)
    student_ids = [s.id for s in students]
    teacher_ids = {s.teacher_id for s in students if s.teacher_id}

    pushes = []
    if student_ids:
        pushes = list(PreviewPush.select(PreviewPush, Experiment)
                      .join(Experiment, on=(PreviewPush.experiment == Experiment.id))
                      .where((PreviewPush.student.in_(student_ids)) &
                             Experiment.deleted_at.is_null())
                      .order_by(PreviewPush.id.desc()))

    own = []
    if teacher_ids:
        own = list(Experiment.select().where(
            (Experiment.teacher.in_(list(teacher_ids))) &
            Experiment.deleted_at.is_null()).order_by(Experiment.id.desc()))

    # experiment_id -> 聚合后的任务
    merged: dict[int, dict] = {
        e.id: {"experiment": e, "teachers": [], "note": "", "lab_name": "", "location": "",
               "class_time": "", "pushed_at": None, "students": 0, "read": 0}
        for e in own
    }
    for p in pushes:
        task = merged.get(p.experiment_id)
        if task is None:
            task = merged[p.experiment_id] = {
                "experiment": p.experiment, "teachers": [], "note": "", "lab_name": "",
                "location": "", "class_time": "", "pushed_at": None,
                "students": 0, "read": 0,
            }
        task["students"] += 1
        if p.read:
            task["read"] += 1
        # 推送按 id 倒序遍历：第一次见到的就是最近一次推送，留言/地点只认它
        if not task["pushed_at"]:
            task["note"] = p.note
            task["lab_name"] = p.lab_name
            task["location"] = p.location
            task["class_time"] = p.class_time
            task["pushed_at"] = p.created_at
        teacher_name = p.teacher.display_name or p.teacher.username
        if teacher_name not in task["teachers"]:
            task["teachers"].append(teacher_name)

    live_rows = []
    if teacher_ids:
        live_rows = list(Session.select().where(
            (Session.teacher.in_(list(teacher_ids))) & (Session.status == "live"))
            .order_by(Session.id.desc()))
    live_by_exp = {s.experiment_id: s for s in live_rows}

    def sort_key(t: dict):
        # 已推送的排在前面（越近越前），没推送的按创建时间倒序
        pushed = t["pushed_at"]
        return (1 if pushed else 0, pushed or t["experiment"].created_at, t["experiment"].id)

    items = []
    for task in sorted(merged.values(), key=sort_key, reverse=True):
        exp = task["experiment"]
        live = live_by_exp.get(exp.id)
        items.append({
            "experiment": svc.experiment_view(exp),
            "preview": {
                "note": task["note"],
                "lab_name": task["lab_name"],
                "location": task["location"],
                "class_time": task["class_time"],
                "teacher_name": "、".join(task["teachers"]),
                "pushed_at": task["pushed_at"].isoformat(),
                "students": task["students"],
                "read": task["read"],
            } if task["pushed_at"] else None,
            "live_session": svc.session_view(live, include_code=False) if live else None,
        })

    return jsonify({
        "grade": grade,
        "class_name": name,
        "students": len(students),
        "live": [svc.session_view(s, include_code=False) for s in live_rows],
        "items": items,
    })
