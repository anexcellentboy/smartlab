"""实验库兜底保护：快照、空库自愈、回收站。

为什么需要这一层：实验库曾两次被整体清空，审计日志里都没有对应的
`experiment.delete` 记录 —— 说明删除绕过了应用层（外部脚本 / 手写 SQL /
外键级联）。业务代码里的权限判断挡不住这种删除，所以这里做数据层兜底：

  1. 实验写入后把「未软删除的全部实验」导出到 `data/experiments_snapshot.json`，
     字段保持数据库原始值（含 `enc:v1:` 密文），恢复时不需要解密再加密；
  2. 实验表被清空（0 行）而快照非空时自动写回。软删除不会触发（行还在），
     所以不会把用户主动删掉的实验又变回来；
  3. 物理删除由 migration 020 的 BEFORE DELETE 触发器写入 `experiment_trash`，
     这里提供查看与恢复。

本模块只做「读快照 + 幂等写回」，不改变任何既有业务语义；任何异常都只记日志，
绝不影响正常读写。
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime

from .models import Experiment, db

log = logging.getLogger("lab.experiments")

# 与 experiment 表的列顺序保持一致，恢复时直接按位置绑定
SNAPSHOT_COLUMNS = ("id", "title", "subject", "grade", "description", "procedure",
                    "danger_rules", "checkpoints", "record_template", "equipment",
                    "teacher_id", "created_at", "shared")


def _data_dir() -> str:
    """快照与数据库同目录，备份 data/ 时一并带走。"""
    return os.path.dirname(os.path.abspath(db.database)) or "."


def snapshot_path() -> str:
    return os.path.join(_data_dir(), "experiments_snapshot.json")


def _live_rows() -> list[dict]:
    """未软删除实验的原始行。直接读 SQL，字段保持加密态。"""
    cur = db.execute_sql(
        "SELECT id,title,subject,grade,description,procedure,danger_rules,"
        "checkpoints,record_template,equipment,teacher_id,created_at,shared "
        "FROM experiment WHERE deleted_at IS NULL ORDER BY id"
    )
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def write_snapshot() -> int:
    """把当前实验库导出为快照；返回导出条数（0 表示没有可导出的实验）。"""
    rows = _live_rows()
    if not rows:
        return 0
    path = snapshot_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    payload = {"saved_at": datetime.utcnow().isoformat(timespec="seconds"),
               "count": len(rows), "items": rows}
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".",
                               prefix=".experiments-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return len(rows)


def _read_snapshot() -> list[dict]:
    try:
        with open(snapshot_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return []
    items = data.get("items") if isinstance(data, dict) else data
    return items if isinstance(items, list) else []


def _insert_row(r: dict) -> int:
    cur = db.execute_sql(
        "INSERT OR IGNORE INTO experiment "
        "(id,title,subject,description,procedure,danger_rules,checkpoints,"
        "teacher_id,created_at,shared,grade,record_template,equipment,deleted_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
        (r.get("id"), r.get("title") or "", r.get("subject") or "",
         r.get("description") or "", r.get("procedure") or "",
         r.get("danger_rules") or "[]", r.get("checkpoints") or "[]",
         r.get("teacher_id"), r.get("created_at"), int(r.get("shared") or 0),
         r.get("grade") or "", r.get("record_template") or "[]",
         r.get("equipment") or "[]"),
    )
    return max(cur.rowcount or 0, 0)


def heal_if_empty() -> int:
    """实验表被整体清空时用快照写回；返回恢复条数（0 表示无需处理）。"""
    try:
        if Experiment.select().count() > 0:
            return 0
        items = _read_snapshot()
        if not items:
            return 0
        restored = 0
        with db.atomic():
            for row in items:
                restored += _insert_row(row)
        if restored:
            log.warning("检测到实验表被整体清空：已从快照自动恢复 %d 条（%s）",
                        restored, snapshot_path())
        return restored
    except Exception as exc:          # 兜底失败也不能让列表接口 500
        log.warning("实验快照自愈失败（不影响读取）：%s", type(exc).__name__)
        return 0


def touch() -> None:
    """实验写入后更新快照；失败只记录，不影响业务写入。"""
    try:
        write_snapshot()
    except Exception as exc:
        log.warning("实验库快照更新失败：%s", type(exc).__name__)


def trash_items() -> list[dict]:
    """回收站：软删除的实验 + 被物理删除时兜底保存的实验。"""
    out: list[dict] = []
    try:
        cur = db.execute_sql(
            "SELECT id,title,subject,grade,teacher_id,created_at,deleted_at "
            "FROM experiment WHERE deleted_at IS NOT NULL "
            "ORDER BY deleted_at DESC LIMIT 500")
        for row in cur.fetchall():
            out.append({"experiment_id": row[0], "title": row[1], "subject": row[2],
                        "grade": row[3], "teacher_id": row[4], "created_at": row[5],
                        "deleted_at": row[6], "source": "soft"})
    except Exception:
        pass
    try:
        cur = db.execute_sql(
            "SELECT experiment_id,title,subject,grade,teacher_id,created_at,"
            "trashed_at,reason FROM experiment_trash "
            "ORDER BY trash_id DESC LIMIT 500")
        for row in cur.fetchall():
            out.append({"experiment_id": row[0], "title": row[1], "subject": row[2],
                        "grade": row[3], "teacher_id": row[4], "created_at": row[5],
                        "deleted_at": row[6], "source": row[7] or "sql_delete"})
    except Exception:
        pass
    # 同一实验可能先软删、后又被物理删除：只保留最新一条
    latest: dict[int, dict] = {}
    for it in out:
        prev = latest.get(it["experiment_id"])
        if prev is None or str(it["deleted_at"] or "") > str(prev["deleted_at"] or ""):
            latest[it["experiment_id"]] = it
    return sorted(latest.values(), key=lambda x: str(x["deleted_at"] or ""), reverse=True)


def restore_from_trash(exp_id: int):
    """把回收站里最新的一条同 id 记录写回 experiment；成功返回模型，否则 None。"""
    try:
        cur = db.execute_sql(
            "SELECT experiment_id,title,subject,description,procedure,danger_rules,"
            "checkpoints,teacher_id,created_at,shared,grade,record_template,equipment "
            "FROM experiment_trash WHERE experiment_id=? "
            "ORDER BY trash_id DESC LIMIT 1", (exp_id,))
        row = cur.fetchone()
        if not row:
            return None
        cur = db.execute_sql(
            "INSERT OR IGNORE INTO experiment "
            "(id,title,subject,description,procedure,danger_rules,checkpoints,"
            "teacher_id,created_at,shared,grade,record_template,equipment,deleted_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)", row)
        if max(cur.rowcount or 0, 0) == 0:
            return None
        log.warning("已从回收站恢复实验 #%s %s", exp_id, row[1])
        return Experiment.get_or_none(Experiment.id == exp_id)
    except Exception as exc:
        log.warning("从回收站恢复实验 #%s 失败：%s", exp_id, type(exc).__name__)
        return None


def guard_on_startup() -> None:
    """启动检查：表为空就自愈，否则刷新快照。"""
    try:
        if Experiment.select().count() == 0:
            if heal_if_empty() == 0:
                log.warning("实验库为空且没有可用快照；若并非人为清空，请检查 "
                            "data/lab.db 是否被外部脚本重建")
        else:
            log.info("实验库快照已更新（%d 条）", write_snapshot())
    except Exception as exc:
        log.warning("实验库兜底检查失败（不影响启动）：%s", type(exc).__name__)
