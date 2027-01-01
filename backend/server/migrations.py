"""可回滚的轻量迁移：每条迁移一个函数，执行记录于 schema_migrations。

为什么不用 Alembic：v2 是 Peewee + create_tables，本次做增量扩展。
迁移只做「加表 / 加列 / 加索引」，不改已有列，老库升级与旧代码共存不冲突。
执行顺序按登记顺序，每个迁移在独立事务内，失败即回滚并中止启动。
"""
from __future__ import annotations

import json
from datetime import datetime

from peewee import BooleanField, CharField, DateTimeField, TextField
from playhouse.migrate import SqliteMigrator, migrate

from .models import db

MIGRATIONS: list[tuple[str, object]] = []


def migration(name: str):
    def deco(fn):
        MIGRATIONS.append((name, fn))
        return fn
    return deco


def _columns(table: str) -> set[str]:
    if not _table_exists(table):
        return set()
    return {row[1] for row in db.execute_sql(f"PRAGMA table_info({table})").fetchall()}


def _table_exists(table: str) -> bool:
    return db.execute_sql(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


@migration("000_baseline")
def _000() -> None:
    """v2 老库补齐新表（create_tables 用 safe=True，不会破坏已有数据）。"""
    from . import models as m
    db.create_tables(m.model_tables(), safe=True)


@migration("001_session_control")
def _001() -> None:
    """会话管控字段：暂停、备注、学生心跳与呼叫状态。"""
    mig = SqliteMigrator(db)
    cols = _columns("session")
    ops = []
    if "paused" not in cols:
        ops.append(mig.add_column("session", "paused", BooleanField(default=False)))
    if "note" not in cols:
        ops.append(mig.add_column("session", "note", TextField(default="")))
    if ops:
        migrate(*ops)

    scols = _columns("studentsession")
    ops = []
    fields = {
        "device_name": CharField(default=""),
        "device_model": CharField(default=""),
        "last_heartbeat": DateTimeField(null=True),
        "call_state": CharField(default="none"),
    }
    for name, field in fields.items():
        if name not in scols:
            ops.append(mig.add_column("studentsession", name, field))
    if ops:
        migrate(*ops)


@migration("002_ext_tables")
def _002() -> None:
    """扩展表：邀请码、API Key、设备、关键帧、命令队列、通知、教师批注、组织、课程。"""
    from . import models_ext as mx
    from . import organizations as org
    from . import jobs as jb
    db.create_tables(mx.ALL_NEW_TABLES + org.ORG_TABLES + [jb.Job], safe=True)


@migration("003_event_keys")
def _003() -> None:
    """事件表：接收者 + 幂等键，支撑实时推送与端侧重传。"""
    mig = SqliteMigrator(db)
    cols = _columns("event")
    ops = []
    from peewee import IntegerField
    if "student_id" not in cols:
        ops.append(mig.add_column("event", "student_id", IntegerField(null=True)))
    if "dedup_key" not in cols:
        ops.append(mig.add_column("event", "dedup_key", CharField(null=True)))
    if ops:
        migrate(*ops)
    db.execute_sql("CREATE INDEX IF NOT EXISTS ix_event_session_id ON event(session_id, id)")
    db.execute_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_event_dedup ON event(session_id, dedup_key) "
        "WHERE dedup_key IS NOT NULL"
    )


@migration("004_experiment_shared")
def _004() -> None:
    """统一实验库：给实验加共享标记。

    DEFAULT 1 让升级前的历史实验一并进入共享池 —— 迁移后管理员/教师不用逐个点开关，
    也能立刻看到「全校的实验」。不共享的本可以随时单独关掉。
    """
    cols = _columns("experiment")
    if "shared" not in cols:
        migrate(SqliteMigrator(db).add_column("experiment", "shared", BooleanField(default=True)))


@migration("005_lab_seats")
def _005() -> None:
    """实验室库与实验课座位表。

    两个唯一索引是本功能的核心约束，必须建在数据库里而不是只靠应用层判断：
    40 个学生同时点座位时，先查后写之间必然有竞态，只有唯一索引能保证
    「一个座位只能坐一个人」「一节课一个人只能有一个座位」。
    """
    from peewee import IntegerField

    from . import models_ext as mx
    db.create_tables([mx.LabRoom, mx.SeatAssignment], safe=True)
    if "lab_id" not in _columns("session"):
        migrate(SqliteMigrator(db).add_column("session", "lab_id", IntegerField(null=True)))
    db.execute_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_seat_session_label "
        "ON seatassignment(session_id, seat_label)"
    )
    db.execute_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_seat_session_student "
        "ON seatassignment(session_id, student_id)"
    )


@migration("006_experiment_share_all")
def _006() -> None:
    """实验库改为「一律共享」：把历史上被关掉共享的实验一并放回共享池。

    之前「复制出来的副本默认不共享」，这条迁移让老库里那些副本对同校教师可见，
    与现在的创建/复制行为保持一致。
    """
    if "shared" not in _columns("experiment"):
        return
    db.execute_sql("UPDATE experiment SET shared = 1 WHERE shared IS NULL OR shared = 0")


@migration("007_session_ai_check")
def _007() -> None:
    """「是否开启 AI 实时查验」从实验挪到实验课。

    以前是实验级的开关，等于把同一个实验钉死成一种上法；实际上开课时才决定
    「这节课要不要 AI 盯」。迁移把老数据带过来：已开的课沿用其所属实验的原设置，
    之后新开的课由开课人自己选。实验表的老列保留不删（迁移只做加法）。
    """
    if "ai_auto_check" not in _columns("session"):
        migrate(SqliteMigrator(db).add_column("session", "ai_auto_check", BooleanField(default=True)))
    if "ai_auto_check" in _columns("experiment"):
        db.execute_sql(
            "UPDATE session SET ai_auto_check = COALESCE("
            "(SELECT e.ai_auto_check FROM experiment e WHERE e.id = session.experiment_id), 1)"
        )


@migration("008_lab_share_all")
def _008() -> None:
    """实验室库改为「一律共享」：把历史上被关掉共享的实验室一并放回共享池。

    共享开关已取消（管理员与教师都能编辑任何一间），这里只需把老库里的
    shared=0 纠正掉，避免数据里留着与界面不一致的状态。
    """
    if "shared" not in _columns("labroom"):
        return
    db.execute_sql("UPDATE labroom SET shared = 1 WHERE shared IS NULL OR shared = 0")


@migration("009_teaching_profile")
def _009() -> None:
    """教学属性：学生年级/班级、教师科目、实验年级、实验室科目（多值）+ 统一字典。

    值一律存字符串而不是外键 —— 选项来自 metaoption 字典，删掉一个选项不该让
    历史账号/实验/实验室跟着报错。科目的历史值原本是 chemistry/physics/... 这种
    key（前端自己映射成中文），这里换成字典里的中文名，避免出现两套取值。
    """
    from . import models_ext as mx

    mig = SqliteMigrator(db)
    user_cols = _columns("user")
    for name in ("grade", "class_name", "subject"):
        if name not in user_cols:
            migrate(mig.add_column("user", name, CharField(default="")))
    if "grade" not in _columns("experiment"):
        migrate(mig.add_column("experiment", "grade", CharField(default="")))
    if "subjects" not in _columns("labroom"):
        migrate(mig.add_column("labroom", "subjects", TextField(default="[]")))

    db.create_tables([mx.MetaOption], safe=True)
    db.execute_sql("CREATE UNIQUE INDEX IF NOT EXISTS ux_meta_option_kind_name "
                   "ON metaoption(kind, name)")

    # 初始字典：年级三档 + 原来的四类学科。之后由教师/管理员在下拉里继续扩充。
    stamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S.%f")
    seeds = [("grade", "高一"), ("grade", "高二"), ("grade", "高三"),
             ("subject", "化学"), ("subject", "物理"), ("subject", "生物"), ("subject", "其它")]
    for kind, name in seeds:
        db.execute_sql("INSERT OR IGNORE INTO metaoption (kind, name, created_at) VALUES (?,?,?)",
                       (kind, name, stamp))

    if "subject" in _columns("experiment"):
        db.execute_sql(
            "UPDATE experiment SET subject = CASE lower(subject) "
            "WHEN 'chemistry' THEN '化学' WHEN 'physics' THEN '物理' "
            "WHEN 'biology' THEN '生物' WHEN 'other' THEN '其它' ELSE subject END "
            "WHERE lower(subject) IN ('chemistry','physics','biology','other')"
        )


@migration("010_preview_pushes")
def _010() -> None:
    """实验预习推送：教师把实验推荐给本班学生。

    (experiment_id, student_id) 建唯一索引而不是只靠服务层判断：
    连点两次「推送」或两个标签页同时提交时，先查后写会插出重复行，
    学生的预习列表里就会出现同一个实验两遍。
    """
    from . import models_ext as mx

    db.create_tables([mx.PreviewPush], safe=True)
    db.execute_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_preview_push_exp_student "
        "ON previewpush(experiment_id, student_id)"
    )


@migration("011_experiment_records")
def _011() -> None:
    """实验档案与实验数据记录表。

    两件事：
      1. experiment 加 `record_template`：教师在新建实验/查验点时定义的数据表格
         （字段名、单位、是否由 AI 识别）。默认空数组 —— 老实验升级后行为不变，
         教师需要时再补一版记录表。
      2. 新建 experimentrecord：一个学生在一节课里的一份档案。

    唯一索引建在库里：学生同时开两个标签页各自「建立档案」时，先查后写会插出
    重复行，之后按 (session, student) 取最新一条就会随机挑到别人那份。
    """
    from . import models_ext as mx

    if "record_template" not in _columns("experiment"):
        migrate(SqliteMigrator(db).add_column("experiment", "record_template",
                                              TextField(default="[]")))
    db.create_tables([mx.ExperimentRecord], safe=True)
    db.execute_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_record_session_student "
        "ON experimentrecord(session_id, student_id)"
    )


@migration("012_preview_push_place_time")
def _012() -> None:
    """预习推送带上上课地点与实验课时间。

    教师推送预习时一并告诉学生「在哪上、什么时候上」，通知内容与学生预习
    列表都要用到。两列默认空串：老推送升级后行为不变，教师下次推送时再补。
    """
    mig = SqliteMigrator(db)
    cols = _columns("previewpush")
    ops = []
    if "location" not in cols:
        ops.append(mig.add_column("previewpush", "location", CharField(default="")))
    if "class_time" not in cols:
        ops.append(mig.add_column("previewpush", "class_time", CharField(default="")))
    if ops:
        migrate(*ops)


@migration("013_preview_push_lab")
def _013() -> None:
    """预习推送带上「实验室」：教师从实验室库里选一间，随地点/时间一起下发。

    实验室名存快照（lab_name）而不是只存外键：实验室被删除或改名后，历史推送
    仍能读出当时通知学生的是哪间实验室；lab_id 只用于下次打开推送弹窗时回填。
    """
    from peewee import IntegerField

    mig = SqliteMigrator(db)
    cols = _columns("previewpush")
    ops = []
    if "lab_id" not in cols:
        ops.append(mig.add_column("previewpush", "lab_id", IntegerField(null=True)))
    if "lab_name" not in cols:
        ops.append(mig.add_column("previewpush", "lab_name", CharField(default="")))
    if ops:
        migrate(*ops)


@migration("014_encrypt_sensitive")
def _014() -> None:
    """把历史明文敏感数据逐行加密（可重复执行）。

    为什么放在迁移里而不是「读的时候顺手加密」：读取路径加密会把一次列表查询
    变成 N 次写事务，40 人同时刷看板时会互相抢写锁；启动时一次性转换最干净。
    密钥先就绪再动数据 —— 密钥不可用就直接让迁移失败，绝不能把数据写成
    一把自己都打不开的密文。
    """
    from . import crypto
    from . import models_ext as mx
    from .models import AuditLog, Event, Experiment, Review, Session, StudentSession

    crypto.master_key()

    targets = [
        (Experiment, ["description", "procedure", "danger_rules", "checkpoints",
                      "record_template"]),
        (Session, ["passcode", "note"]),
        (StudentSession, ["checkpoint_status", "review_json"]),
        (Event, ["content", "data"]),
        (Review, ["content", "lessons"]),
        (AuditLog, ["meta"]),
        (mx.CommandQueue, ["payload"]),
        (mx.Notification, ["title", "body"]),
        (mx.TeacherNote, ["content"]),
        (mx.LabRoom, ["note"]),
        (mx.ExperimentRecord, ["title", "rows", "notes", "comment"]),
        (mx.PreviewPush, ["note"]),
    ]
    rows = 0
    for model, fields in targets:
        if not _table_exists(model._meta.table_name):
            continue
        for row in model.select():
            changed = []
            for name in fields:
                try:
                    value = getattr(row, name)
                except Exception:          # 老库缺列 / 脏数据：跳过，不阻断启动
                    continue
                if value is None:
                    continue
                setattr(row, name, str(value))
                changed.append(name)
            if changed:
                row.save(only=changed)
                rows += 1
    if rows:
        print(f"[migrate] 已加密 {rows} 行敏感数据")


@migration("015_device_accounts_and_bookings")
def _015() -> None:
    """实验室设备账号 + 教师预约实验课。

    设备账号是 `role='device'` 的普通账号，只是额外绑定「实验室 + 座位」：
      1. `user` 加 `lab_id` / `seat_label` 两列（默认空：老账号不受影响）；
      2. 建 `labbooking` 表（预约本身不产生实验课，只用于专用端提前展示）；
      3. 同一间实验室的同一个座位只能有一个**启用中**的设备账号 —— 一个座位
         不可能同时放两台设备。用部分唯一索引兜底：管理员同时点两次「创建」
         或两个窗口并发提交时，先查后写会插出两条，专用端登录后就不知道
         哪个才是这台设备。停用的账号不占位，换设备时可以先停用旧的。
    """
    from peewee import IntegerField

    from . import models_ext as mx

    mig = SqliteMigrator(db)
    cols = _columns("user")
    ops = []
    if "lab_id" not in cols:
        ops.append(mig.add_column("user", "lab_id", IntegerField(null=True)))
    if "seat_label" not in cols:
        ops.append(mig.add_column("user", "seat_label", CharField(default="")))
    if ops:
        migrate(*ops)

    db.create_tables([mx.LabBooking], safe=True)
    db.execute_sql("CREATE INDEX IF NOT EXISTS ix_labbooking_lab_time "
                   "ON labbooking(lab_id, scheduled_at)")
    db.execute_sql("CREATE INDEX IF NOT EXISTS ix_labbooking_teacher_time "
                   "ON labbooking(teacher_id, scheduled_at)")
    db.execute_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_device_seat "
        "ON user(lab_id, seat_label) "
        "WHERE role = 'device' AND lab_id IS NOT NULL AND seat_label <> '' AND active = 1"
    )


@migration("016_booking_preview")
def _016() -> None:
    """预约实验课时顺手推送实验预习：记录推送时间与人数。

    为什么记在预约上而不是只看 PreviewPush：教师需要一眼看出「这个预约还
    没推送预习」，否则学生端看不到要上的实验。两列都可为空/0，老预约按
    「未推送」处理即可，不需要回填。
    """
    from peewee import IntegerField

    cols = _columns("labbooking")
    if "preview_pushed_at" not in cols:
        mig = SqliteMigrator(db)
        migrate(
            mig.add_column("labbooking", "preview_pushed_at", DateTimeField(null=True)),
            mig.add_column("labbooking", "preview_count", IntegerField(default=0)),
        )


@migration("017_lab_join_code")
def _017() -> None:
    """实验室专用识别码：常驻设备凭码加入实验室并选座。

    识别码是「设备准入票据」而不是教学数据：只在专用端校验时使用，不下发给
    登录前的实验室列表，也不出现在学生视图里。老库补一列空串表示「还没生成」，
    老师在实验室页面点一次「生成识别码」即可，不批量回填 —— 回填出来的码
    没人认领，反而会让人以为哪台设备已经绑定过了。
    唯一索引只约束非空值：多间实验室都还没生成时不该互相冲突。
    """
    if "join_code" not in _columns("labroom"):
        migrate(SqliteMigrator(db).add_column("labroom", "join_code",
                                              CharField(default="")))
    db.execute_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_lab_join_code "
        "ON labroom(join_code) WHERE join_code <> ''"
    )


@migration("018_retire_device_accounts")
def _018() -> None:
    """下线「实验室设备账号」：专用端改为识别码 / 实验室列表现场登记位置。

    账号体系里不再有 device 角色，因此把老库里的设备账号停用（保留记录，审计可查），
    并清空它们占用的 lab_id / seat_label —— 座位绑定已无意义，空出来也让
    `ux_device_seat` 这个历史唯一索引不再拦住任何真实数据。
    列本身不删：迁移只做加法，老库原地升级。
    """
    db.execute_sql("UPDATE user SET active = 0 WHERE role = 'device'")
    db.execute_sql("UPDATE user SET lab_id = NULL, seat_label = ''")


@migration("019_admin_permissions")
def _019() -> None:
    """管理员分两级：超级管理员可配置普通管理员能进入哪些管理模块。

    老库升级的取舍：
      1. 最早创建的那名管理员设为超级管理员。否则升级后没有任何人能改权限，
         功能等于不可用；选最早的一名也最接近「系统初始管理员」的直觉。
      2. 其余管理员一次性授予全部权限，保持升级前后能做的事情完全一致；
         之后由超级管理员按需收窄。
    新库没有管理员，列建好后由 _seed() 在创建第一个管理员时直接标为超级管理员。
    """
    from .security import ADMIN_PERMISSIONS

    mig = SqliteMigrator(db)
    cols = _columns("user")
    ops = []
    if "is_super" not in cols:
        ops.append(mig.add_column("user", "is_super", BooleanField(default=False)))
    if "permissions" not in cols:
        ops.append(mig.add_column("user", "permissions", TextField(default="[]")))
    if ops:
        migrate(*ops)

    # 至少留一名超级管理员：优先启用中的，其次任意管理员
    db.execute_sql(
        "UPDATE user SET is_super = 1 WHERE id = ("
        "SELECT id FROM user WHERE role = 'admin' ORDER BY active DESC, id ASC LIMIT 1)"
    )
    # 其余管理员补齐全部权限，升级后行为不变
    db.execute_sql(
        "UPDATE user SET permissions = ? WHERE role = 'admin' "
        "AND (permissions IS NULL OR permissions = '' OR permissions = '[]')",
        (json.dumps(list(ADMIN_PERMISSIONS)),),
    )


@migration("020_experiment_soft_delete")
def _020() -> None:
    """实验软删除 + 物理删除兜底回收站。

    背景：实验库曾两次被清空，且都没有留下 `experiment.delete` 审计 —— 说明删除
    绕过了应用层（脚本 / 手写 SQL / 外键级联）。仅靠业务代码的权限校验挡不住这种
    情况，所以这里做两层数据库级兜底：

      1. `deleted_at`：应用层删除改为打时间戳，行本身永远保留，历史课堂也不会
         再因为 `Session.experiment` 的 CASCADE 被连带清掉；
      2. `experiment_trash` + BEFORE DELETE 触发器：任何 `DELETE FROM experiment`
         （不论来自应用层、脚本还是 SQLite 外键级联）都先把整行复制进回收站，
         并记下删除原因。即使有人再次清库，数据也能原样恢复。

    触发器只做 INSERT，不阻断删除，因此不影响既有删除语义与性能。
    """
    if "deleted_at" not in _columns("experiment"):
        migrate(SqliteMigrator(db).add_column("experiment", "deleted_at",
                                              DateTimeField(null=True)))
    db.execute_sql(
        "CREATE TABLE IF NOT EXISTS experiment_trash ("
        " trash_id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " experiment_id INTEGER NOT NULL, title TEXT NOT NULL, subject TEXT,"
        " grade TEXT, description TEXT, procedure TEXT, danger_rules TEXT,"
        " checkpoints TEXT, record_template TEXT, teacher_id INTEGER,"
        " created_at TEXT, shared INTEGER, deleted_at DATETIME, reason TEXT,"
        " trashed_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
    )
    db.execute_sql(
        "CREATE INDEX IF NOT EXISTS ix_experiment_trash_exp "
        "ON experiment_trash(experiment_id)"
    )
    db.execute_sql(
        "CREATE TRIGGER IF NOT EXISTS trg_experiment_before_delete "
        "BEFORE DELETE ON experiment BEGIN "
        "INSERT INTO experiment_trash (experiment_id,title,subject,grade,description,"
        "procedure,danger_rules,checkpoints,record_template,teacher_id,created_at,"
        "shared,deleted_at,reason) VALUES (OLD.id,OLD.title,OLD.subject,OLD.grade,"
        "OLD.description,OLD.procedure,OLD.danger_rules,OLD.checkpoints,"
        "OLD.record_template,OLD.teacher_id,OLD.created_at,OLD.shared,"
        "OLD.deleted_at,'sql_delete'); END"
    )


@migration("021_experiment_equipment")
def _021() -> None:
    """实验器材门类：给实验加「器材清单」，并把已有实验一次性补齐。

    三个动作：
      1. `experiment` 加 `equipment`（默认空数组，老库原地升级）；
      2. 回收站表与 BEFORE DELETE 触发器同步带上器材列 —— 否则物理删除后从回收站
         恢复的实验会丢掉器材；
      3. 给所有还没有器材的历史实验写入内置基线（`services_equipment.rule_equipment`）。

    为什么补齐用内置基线而不是调 SciencePal：迁移在启动路径上，**绝不能联网**，
    一次超时就会让整个服务起不来。基线按学科 + 标题关键词给（滴定、电泳、组织培养
    这类实验能直接对上贴题的清单），教师进编辑器改一改即可；新建实验的器材由推荐
    链路给出（SciencePal → 本地模型 → 同一份基线）。补齐只填空值，重复执行安全。
    """
    if "equipment" not in _columns("experiment"):
        migrate(SqliteMigrator(db).add_column("experiment", "equipment",
                                              TextField(default="[]")))
    _sync_trash_equipment()
    from .services_equipment import backfill_missing
    filled = backfill_missing()
    if filled:
        print(f"[migrate] 已为 {filled} 条历史实验补齐实验器材清单")


def _sync_trash_equipment() -> None:
    """回收站表 + 物理删除触发器带上 equipment（020 建的那版没有这一列）。"""
    if not _table_exists("experiment_trash"):
        return
    if "equipment" not in _columns("experiment_trash"):
        db.execute_sql("ALTER TABLE experiment_trash ADD COLUMN equipment TEXT")
    db.execute_sql("DROP TRIGGER IF EXISTS trg_experiment_before_delete")
    db.execute_sql(
        "CREATE TRIGGER IF NOT EXISTS trg_experiment_before_delete "
        "BEFORE DELETE ON experiment BEGIN "
        "INSERT INTO experiment_trash (experiment_id,title,subject,grade,description,"
        "procedure,equipment,danger_rules,checkpoints,record_template,teacher_id,"
        "created_at,shared,deleted_at,reason) VALUES (OLD.id,OLD.title,OLD.subject,"
        "OLD.grade,OLD.description,OLD.procedure,OLD.equipment,OLD.danger_rules,"
        "OLD.checkpoints,OLD.record_template,OLD.teacher_id,OLD.created_at,"
        "OLD.shared,OLD.deleted_at,'sql_delete'); END"
    )


def run_migrations(log=print) -> None:
    db.connect(reuse_if_open=True)
    db.execute_sql(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "name TEXT PRIMARY KEY, applied_at DATETIME NOT NULL)"
    )
    applied = {r[0] for r in db.execute_sql("SELECT name FROM schema_migrations").fetchall()}
    for name, fn in MIGRATIONS:
        if name in applied:
            continue
        with db.atomic():
            fn()
            db.execute_sql(
                "INSERT INTO schema_migrations (name, applied_at) VALUES (?, ?)",
                (name, datetime.utcnow()),
            )
        log(f"[migrate] applied {name}")


def current_version() -> str:
    rows = db.execute_sql("SELECT name FROM schema_migrations ORDER BY name").fetchall()
    return rows[-1][0] if rows else "000_none"
