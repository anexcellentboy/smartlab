"""组织：班级、课程、教师-学生归属。

v2 的 User 只有一个 teacher 外键，扩展为「组织」维度：
- Org          班级/组织（管理员或教师可建）
- OrgMember    成员（教师/学生，可多组织）
- Course       课程（可跨班发布实验）

关键：多教师支持做成开关（MULTI_TEACHER=1）。单教师学校保持 v2 行为（全局唯一教师）。
兼容策略：User.teacher_id 仍是主归属，Org 只做补充，不改 v2 逻辑。
"""
from __future__ import annotations

import json
import os
from datetime import datetime

from peewee import (BooleanField, CharField, DateTimeField, ForeignKeyField,
                    IntegerField, TextField)

from .models import BaseModel, User, db

MULTI_TEACHER = os.getenv("MULTI_TEACHER", "0") == "1"


def multi_teacher_infer() -> bool:
    if MULTI_TEACHER:
        return True
    # 单教师推断：已有多个教师账号时自动放开（管理员建了第二个教师即生效）
    try:
        return User.select().where(User.role == "teacher", User.active == True).count() > 1  # noqa: E712
    except Exception:
        return False


class Org(BaseModel):
    name = CharField(max_length=64, unique=True)
    kind = CharField(max_length=16, default="class")     # class | school | grade
    owner = ForeignKeyField(User, null=True, backref="owned_orgs", on_delete="SET NULL")
    created_at = DateTimeField(default=datetime.utcnow)


class OrgMember(BaseModel):
    org = ForeignKeyField(Org, backref="members", on_delete="CASCADE")
    user = ForeignKeyField(User, backref="org_memberships", on_delete="CASCADE")
    role = CharField(max_length=16, default="student")   # teacher | student
    joined_at = DateTimeField(default=datetime.utcnow)

    class Meta:
        indexes = ((("org", "user"), True),)


class Course(BaseModel):
    org = ForeignKeyField(Org, null=True, backref="courses", on_delete="SET NULL")
    teacher = ForeignKeyField(User, backref="courses", on_delete="CASCADE")
    title = CharField(max_length=128)
    description = TextField(default="")
    experiment_ids = TextField(default="[]")             # JSON [int]
    active = BooleanField(default=True)
    created_at = DateTimeField(default=datetime.utcnow)

    def experiment_list(self) -> list[int]:
        try:
            return [int(i) for i in json.loads(self.experiment_ids or "[]")]
        except Exception:
            return []


ORG_TABLES = [Org, OrgMember, Course]


def ensure_org_schema() -> None:
    db.connect(reuse_if_open=True)
    db.create_tables([Org, OrgMember, Course], safe=True)


def bind_orgs() -> None:
    """把 v2 的 teacher_id 关系补进组织成员表（幂等）。"""
    if db.table_exists("orgmember") is False:
        return
    for s in User.select().where(User.role == "student", User.teacher.is_null(False)):
        if not OrgMember.select().where(OrgMember.user == s).exists():
            org, _ = Org.get_or_create(name=s.teacher.display_name or f"教师{s.teacher_id}班")
            OrgMember.get_or_create(org=org, user=s, defaults={"role": "student"})
            OrgMember.get_or_create(org=org, user=s.teacher, defaults={"role": "teacher"})


def org_members(org_id: int, role: str | None = None) -> list[User]:
    q = (User.select().join(OrgMember, on=(User.id == OrgMember.user))
         .where(OrgMember.org == org_id))
    if role:
        q = q.where(OrgMember.role == role)
    return list(q)


def teachers_students(teacher: User) -> list[User]:
    """教师在多教师模式下可看到本组织所有学生；单教师模式即其名下学生。"""
    if not multi_teacher_infer():
        return list(User.select().where(User.role == "student", User.teacher == teacher,
                                        User.active == True))  # noqa: E712
    org_ids = [m.org_id for m in OrgMember.select().where(OrgMember.user == teacher)]
    if not org_ids:
        return list(User.select().where(User.role == "student", User.teacher == teacher,
                                        User.active == True))  # noqa: E712
    return list(User.select().join(OrgMember, on=(User.id == OrgMember.user))
                .where((OrgMember.org.in_(org_ids)) & (OrgMember.role == "student")
                       & (User.role == "student")))


def int_or_zero(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
