"""统一字典：年级 / 班级 / 科目。

为什么是字典而不是枚举：学校口径各不相同（有的叫「高一」有的叫「2024级」），
写死在前端就会出现「高一 / 高1 / 高一（1）」三种写法并存。这里存一份全校共用
的选项表，教师和管理员都能在统一管理页里新增 / 重命名 / 删除。

业务表（user.grade / experiment.subject / labroom.subjects）存的仍是字符串，
不建外键：删掉一个选项不该让历史账号、实验、实验室跟着变成脏数据或报错。
重命名时会把这些历史字符串一并替换，保证口径统一。
"""
from __future__ import annotations

from .errors import BizError
from .models import Experiment, User
from .models_ext import LabRoom, MetaOption, dumps, loads

KINDS = ("grade", "class", "subject")
MAX_NAME = 64


def _kind(kind: str) -> str:
    k = (kind or "").strip().lower()
    if k not in KINDS:
        raise BizError("字典类型不合法（grade / class / subject）", 400, "VALIDATION")
    return k


def option_view(o: MetaOption) -> dict:
    return {"id": o.id, "kind": o.kind, "name": o.name}


def list_options(kind: str = "") -> list[dict]:
    """kind 留空时一次返回全部三本字典，前端首屏一次拉完就不必来回请求。"""
    q = MetaOption.select()
    if kind:
        q = q.where(MetaOption.kind == _kind(kind))
    return [option_view(o) for o in q.order_by(MetaOption.kind, MetaOption.id)]


def add_option(actor: User, kind: str, name: str) -> dict:
    """新增选项。同名重复不报错，直接返回已有项 —— 下拉里的「+ 新增」是幂等的。"""
    from .services import _audit

    k = _kind(kind)
    n = (name or "").strip()[:MAX_NAME]
    if not n:
        raise BizError("请填写名称", 400, "VALIDATION")
    o = MetaOption.get_or_none((MetaOption.kind == k) & (MetaOption.name == n))
    if o:
        return option_view(o)
    o = MetaOption.create(kind=k, name=n, created_by=actor)
    _audit(actor, "meta.create", f"meta:{o.id}", {"kind": k, "name": n})
    return option_view(o)


def rename_option(actor: User, option_id: int, new_name: str) -> dict:
    """重命名选项，并把历史业务数据里引用旧名的字符串一并替换为新名。

    不同步的话，重命名和「删了重建」就没区别了：下拉出现新名，但历史账号、
    实验、实验室里还是旧字符串，口径照样分裂。这里按 kind 对应到各表字段：
    grade → user.grade / experiment.grade；class → user.class_name；
    subject → user.subject / experiment.subject / labroom.subjects（JSON 数组）。
    """
    from .services import _audit

    n = (new_name or "").strip()[:MAX_NAME]
    if not n:
        raise BizError("请填写名称", 400, "VALIDATION")

    o = MetaOption.get_or_none(MetaOption.id == option_id)
    if not o:
        raise BizError("选项不存在", 404, "NOT_FOUND")
    if o.name == n:
        return option_view(o)

    dup = MetaOption.get_or_none((MetaOption.kind == o.kind) & (MetaOption.name == n))
    if dup:
        raise BizError("该名称已存在", 409, "CONFLICT")

    old_name = o.name
    o.name = n
    o.save()

    if o.kind == "grade":
        User.update(grade=n).where(User.grade == old_name).execute()
        Experiment.update(grade=n).where(Experiment.grade == old_name).execute()
    elif o.kind == "class":
        User.update(class_name=n).where(User.class_name == old_name).execute()
    elif o.kind == "subject":
        User.update(subject=n).where(User.subject == old_name).execute()
        Experiment.update(subject=n).where(Experiment.subject == old_name).execute()
        for lab in LabRoom.select():
            subs = loads(lab.subjects, [])
            if isinstance(subs, list) and old_name in subs:
                lab.subjects = dumps([n if x == old_name else x for x in subs])
                lab.save(only=[LabRoom.subjects])

    _audit(actor, "meta.rename", f"meta:{option_id}", {"kind": o.kind, "old": old_name, "name": n})
    return option_view(o)


def delete_option(actor: User, option_id: int) -> None:
    """删除选项（教师与管理员均可）。已被引用的旧值留在业务表里，只是下拉不再提供。"""
    from .services import _audit

    o = MetaOption.get_or_none(MetaOption.id == option_id)
    if not o:
        raise BizError("选项不存在", 404, "NOT_FOUND")
    kind, name = o.kind, o.name
    o.delete_instance()
    _audit(actor, "meta.delete", f"meta:{option_id}", {"kind": kind, "name": name})
