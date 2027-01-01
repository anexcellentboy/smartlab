"""数据库模型：用户(管理员/教师/学生)、实验、查验点、事件、录制、复盘"""
import json
import os
import time
from datetime import datetime

import bcrypt
from peewee import (CharField, DateTimeField, ForeignKeyField, IntegerField,
                    TextField, Model, SqliteDatabase, BooleanField, FloatField)

# 敏感内容一律加密落盘。检索必需的结构（标题、外键、时间、用户名）保持明文，
# 否则登录、列表与索引都会失效；密码用 bcrypt 单向哈希，不走本字段。
from .crypto import EncryptedTextField


def _db_path() -> str:
    """数据库文件位置。

    便携版的硬性要求：数据库必须落在 data/ 这种「可见、可备份、可随目录搬走」的地方，
    绝不能依赖进程的当前工作目录（从快捷方式启动时 cwd 可能是 C:\Windows\System32，
    数据库就跑到系统目录里去了，用户会以为数据丢了）。
    """
    explicit = os.environ.get("LAB_DB")
    if explicit:
        os.makedirs(os.path.dirname(os.path.abspath(explicit)) or ".", exist_ok=True)
        return explicit
    d = os.environ.get("LAB_DATA_DIR")
    if not d:
        try:
            from .launcher.paths import data_dir as _data_dir
            d = _data_dir()
        except Exception:                     # 极端情况下退回 cwd，至少能跑
            d = os.getcwd()
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "lab.db")


DB_PATH = _db_path()
# 并发相关的 pragmas，每一项都有明确理由，不要随手删：
#   journal_mode=wal  读写不互斥，40 台设备同时写时读请求不会卡住（默认 delete 模式会）
#   busy_timeout      写锁被占时的等待毫秒数。默认 0 = 立刻失败重试，高峰期表现为
#                     「心跳 600ms」这类莫名延迟；给到 5 秒后，排队变成有序等待
#   synchronous=normal WAL 下 normal 已足够安全（断电最多丢最后若干事务，不会损坏库），
#                     比默认 FULL 少一次 fsync，写入吞吐提升明显
#   cache_size        页缓存 8MB（负值单位为 KB），减热点表的磁盘读
db = SqliteDatabase(DB_PATH, pragmas={
    "journal_mode": "wal",
    "foreign_keys": 1,
    "busy_timeout": int(os.getenv("LAB_DB_BUSY_TIMEOUT_MS", "5000")),
    "synchronous": "normal",
    "cache_size": -8000,
})


class BaseModel(Model):
    class Meta:
        database = db


class User(BaseModel):
    """统一账号表, role: admin / teacher / student / device"""
    username = CharField(unique=True, max_length=64)
    password_hash = CharField(max_length=128)  # bcrypt
    role = CharField(max_length=16)            # admin | teacher | student | device
    display_name = CharField(max_length=64, default="")
    teacher = ForeignKeyField("self", null=True, backref="students", on_delete="SET NULL")
    # 教学属性（migration 009）。存字符串而不是外键：选项来自 metaoption 字典，
    # 但删掉一个选项不该让历史账号对不上；学生用 grade/class_name，教师用 subject。
    grade = CharField(max_length=32, default="")
    class_name = CharField(max_length=32, default="")
    subject = CharField(max_length=32, default="")
    # 历史列（migration 015）：曾用于「实验室设备账号」绑定实验室 + 座位。
    # 设备账号已下线（migration 018），专用端改为现场登记位置，这两列不再读写；
    # 保留定义只为迁移只做加法、老库可原地升级。
    lab_id = IntegerField(null=True)
    seat_label = CharField(max_length=16, default="")
    # 管理员分两级（migration 019）：
    #   - is_super=True：超级管理员，拥有全部管理权限，并可配置普通管理员的权限；
    #   - is_super=False：普通管理员，只能进入 permissions 里列出的管理模块。
    # 非 admin 角色这两列无意义。
    is_super = BooleanField(default=False)
    permissions = TextField(default="[]")      # JSON 数组，取值见 security.ADMIN_PERMISSIONS
    created_at = DateTimeField(default=datetime.utcnow)
    active = BooleanField(default=True)

    def set_password(self, raw: str):
        self.password_hash = bcrypt.hashpw(raw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    def check_password(self, raw: str) -> bool:
        try:
            return bcrypt.checkpw(raw.encode("utf-8"), self.password_hash.encode("utf-8"))
        except ValueError:
            return False


class Experiment(BaseModel):
    """实验：教师/管理员创建, 含文本/查验点/危险检查点

    实验库是全校共享的唯一池子：不论谁建的（管理员或教师），其他教师都能看到、
    直接拿来开课；只有作者（或管理员）能改，避免同事之间互相覆盖查验点。
    「是否开启 AI 实时查验」不在这里 —— 它属于「这一节课怎么上」，放在 Session 上。
    """
    title = CharField(max_length=128)
    subject = CharField(max_length=64, default="")
    grade = CharField(max_length=32, default="")      # 适用年级（migration 009，取自统一字典）
    # 实验正文、步骤、危险规则、查验点、记录表模板都属于实验数据，加密落库。
    description = EncryptedTextField(default="")
    procedure = EncryptedTextField(default="")   # 实验步骤/要点
    danger_rules = EncryptedTextField(default="[]")       # JSON: [{name,desc,severity,action}]
    checkpoints = EncryptedTextField(default="[]")        # JSON: [{id,name,desc,expected,criteria,danger,stage}]
    # 实验数据记录表模板（migration 011）。JSON: [{id,label,unit,type,options,
    # checkpoint_id,ai_hint,required}]。字段可以挂在某个查验点上，学生的实验档案
    # 按这张表填写；空数组表示这个实验没有数据记录要求。
    record_template = EncryptedTextField(default="[]")
    # 实验器材（migration 021）。JSON: [{id,name,spec,quantity,note,source}]。
    # 教师备课写清「用什么、用多少、怎么准备」；预习推送与专用端大屏都要显示，
    # 推荐链路（SciencePal / 本地模型 / 规则库）也会产出这一块。空数组表示还没填写。
    equipment = EncryptedTextField(default="[]")
    teacher = ForeignKeyField(User, backref="experiments", on_delete="CASCADE")
    created_at = DateTimeField(default=datetime.utcnow)
    # 保留列不删（迁移只做加法）：历史上按「实验」维度的开关已废弃，读取一律看 Session。
    shared = BooleanField(default=True)          # 恒为 True；保留列以兼容老库
    # 软删除（migration 020）。删除实验只打时间戳，不再 delete_instance()：
    #   1. 实验库是全校资产，一次误删/脚本清空曾导致整库实验消失且无法追溯；
    #   2. Session.experiment 是 CASCADE，物理删除会连带抹掉历史课堂与录像。
    # 列表/详情/推送等读路径统一过滤 `deleted_at IS NULL`，回收站接口可恢复。
    deleted_at = DateTimeField(null=True)


class Session(BaseModel):
    """一次实验课(教师发起, 可多个学生加入)"""
    experiment = ForeignKeyField(Experiment, backref="sessions", on_delete="CASCADE")
    teacher = ForeignKeyField(User, backref="sessions", on_delete="CASCADE")
    title = CharField(max_length=128)
    status = CharField(max_length=16, default="live")  # live | ended
    started_at = DateTimeField(default=datetime.utcnow)
    ended_at = DateTimeField(null=True)
    # 加入口令与课堂备注：加密存储。口令是在 Python 层比对的（不是 SQL 条件），
    # 所以加密后「学生输口令加入」的逻辑不受影响。
    passcode = EncryptedTextField(default="")
    paused = BooleanField(default=False)               # 教师暂停（migration 001）
    note = EncryptedTextField(default="")              # 课堂备注（migration 001）
    # 本节使用的实验室（migration 005）。用整数而非外键：LabRoom 定义在 models_ext，
    # 反向引用会让两个模型文件互相 import；历史课的实验室被删除时也只需把这里留空。
    lab_id = IntegerField(null=True)
    # 是否开启 AI 实时查验（migration 007）。这是「每节课」的开课选项：
    # 同一个实验，A 班要 AI 判定、B 班只人工巡查，各开各的课即可，不必改实验。
    ai_auto_check = BooleanField(default=True)


class StudentSession(BaseModel):
    """学生与实验课的关联 + 实时状态"""
    session = ForeignKeyField(Session, backref="students", on_delete="CASCADE")
    student = ForeignKeyField(User, backref="student_sessions", on_delete="CASCADE")
    status = CharField(max_length=16, default="idle")  # idle | running | done
    joined_at = DateTimeField(default=datetime.utcnow)
    ended_at = DateTimeField(null=True)
    # 实时检查点状况: {"cp_xxx": "pass"|"fail"|"warn"|"pending"}
    checkpoint_status = EncryptedTextField(default="{}")
    # 记录所有 AI/人工提醒事件计数
    alert_count = IntegerField(default=0)
    danger_alert_count = IntegerField(default=0)
    # 复盘
    review_json = EncryptedTextField(default="{}")
    # 扩展字段（migration 001）
    device_name = CharField(max_length=64, default="")
    device_model = CharField(max_length=64, default="")
    last_heartbeat = DateTimeField(null=True)
    call_state = CharField(max_length=16, default="none")   # none | sos | danger | help

    def get_cp(self) -> dict:
        return json.loads(self.checkpoint_status or "{}")

    def set_cp(self, cp_id: str, verdict: str):
        d = self.get_cp()
        d[cp_id] = verdict
        self.checkpoint_status = json.dumps(d, ensure_ascii=False)
        self.save()


class Event(BaseModel):
    """实验过程中的事件流(查验/提醒/呼叫/强提醒/录制)"""
    session = ForeignKeyField(Session, backref="events", on_delete="CASCADE")
    student = ForeignKeyField(User, backref="events", on_delete="CASCADE")
    kind = CharField(max_length=32)   # checkpoint_pass|checkpoint_fail|ai_hint|call_teacher|danger_alert|notice|system
    severity = CharField(max_length=16, default="info")  # info|warn|danger
    content = EncryptedTextField(default="")
    data = EncryptedTextField(default="{}")    # 附加JSON: 查验点id、截图等
    student_id_ext = IntegerField(null=True)   # 真实接收者（migration 003 加列）
    dedup_key = CharField(null=True, max_length=64)                     # 幂等键（migration 003）
    created_at = DateTimeField(default=datetime.utcnow)


class Recording(BaseModel):
    """实验录制(WebRTC MediaRecorder 分片上传)"""
    session = ForeignKeyField(Session, backref="recordings", on_delete="CASCADE")
    student = ForeignKeyField(User, backref="recordings", on_delete="CASCADE")
    filename = CharField(max_length=255)
    mime = CharField(max_length=64, default="video/webm")
    size = IntegerField(default=0)
    duration = FloatField(default=0.0)
    uploaded_at = DateTimeField(default=datetime.utcnow)


class Review(BaseModel):
    """复盘报告(AI生成+人工补充)"""
    session = ForeignKeyField(Session, backref="reviews", on_delete="CASCADE")
    student = ForeignKeyField(User, backref="reviews", on_delete="CASCADE")
    content = EncryptedTextField(default="")     # 完整复盘 Markdown
    lessons = EncryptedTextField(default="[]")   # 经验教训列表
    score = IntegerField(default=0)     # 0-100
    created_at = DateTimeField(default=datetime.utcnow)


class RefreshToken(BaseModel):
    """刷新令牌：只存 sha256。客户端拿到的是 HttpOnly cookie（Web）或安全存储（Android）。"""
    user = ForeignKeyField(User, backref="refresh_tokens", on_delete="CASCADE")
    token_hash = CharField(unique=True, max_length=64, index=True)
    device_name = CharField(max_length=64, default="web")
    expires_at = DateTimeField()
    revoked = BooleanField(default=False)
    created_at = DateTimeField(default=datetime.utcnow)
    last_used_at = DateTimeField(null=True)


class AuditLog(BaseModel):
    """管理员/教师的敏感操作留痕。"""
    actor = ForeignKeyField(User, null=True, backref="audit_logs", on_delete="SET NULL")
    action = CharField(max_length=64, index=True)
    target = CharField(max_length=128, default="")
    meta = EncryptedTextField(default="{}")
    ip = CharField(max_length=64, default="")
    created_at = DateTimeField(default=datetime.utcnow)


def model_tables():
    return [User, Experiment, Session, StudentSession, Event, Recording, Review, RefreshToken, AuditLog]


def init_db():
    db.connect(reuse_if_open=True)
    db.create_tables(model_tables(), safe=True)
    db.close()
