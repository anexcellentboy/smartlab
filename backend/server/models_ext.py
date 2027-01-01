"""增量数据模型（与 v2 models.py 同库同风格，独立文件便于合并）。

设计要点：
- 不改动 v2 已有表结构（只通过 migrations 加列）。
- 新增表：邀请码、API Key（学生端 Android 配对）、设备、检查帧、命令队列、通知、教师批注。
"""
import json
import secrets
from datetime import datetime

from peewee import (BooleanField, CharField, DateTimeField, FloatField,
                    ForeignKeyField, IntegerField, TextField)

from .crypto import EncryptedTextField
from .models import BaseModel, Experiment, Session, StudentSession, User


class Invite(BaseModel):
    """教师添加学生：一次性邀请码，学生端输入后自动建号并绑定到该教师。"""
    code = CharField(unique=True, max_length=16)
    teacher = ForeignKeyField(User, backref="invites", on_delete="CASCADE")
    class_name = CharField(max_length=64, default="")
    expires_at = DateTimeField()
    used_by = ForeignKeyField(User, null=True, backref="used_invites", on_delete="SET NULL")
    used_at = DateTimeField(null=True)
    created_at = DateTimeField(default=datetime.utcnow)


class ApiKey(BaseModel):
    """Android 学生端配对后的长期凭证。库中只存 sha256，明文仅签发时返回一次。"""
    user = ForeignKeyField(User, backref="api_keys", on_delete="CASCADE")
    key_hash = CharField(unique=True, max_length=64, index=True)
    label = CharField(max_length=64, default="android")
    device_id = CharField(max_length=64, default="")
    created_at = DateTimeField(default=datetime.utcnow)
    last_used_at = DateTimeField(null=True)
    revoked = BooleanField(default=False)

    @classmethod
    def owner(cls, raw: str):
        """按明文 Key 查所属用户（校验哈希 + 未吊销）。"""
        import hashlib as _h
        k = cls.get_or_none(cls.key_hash == _h.sha256(raw.encode()).hexdigest(), cls.revoked == False)  # noqa: E712
        if not k:
            return None
        if k.user.active:
            k.last_used_at = datetime.utcnow()
            k.save(only=[cls.last_used_at])
        return k.user


class Device(BaseModel):
    """学生端设备注册：LAN 连接与「教师添加学生」的落地对象。"""
    student = ForeignKeyField(User, backref="devices", on_delete="CASCADE")
    device_id = CharField(max_length=64, unique=True)
    name = CharField(max_length=64, default="")
    model = CharField(max_length=64, default="")
    app_version = CharField(max_length=32, default="")
    model_loaded = CharField(max_length=64, default="")   # 端侧加载的模型标识
    # 历史字段：安卓端曾上报本地 TTS 后端名。端侧已下线，新数据恒为空串。
    # 保留定义是因为迁移只做加法（create_tables(safe=True)），删列会让老库对不上。
    tts_backend = CharField(max_length=32, default="")
    last_seen = DateTimeField(default=datetime.utcnow)
    created_at = DateTimeField(default=datetime.utcnow)


class Frame(BaseModel):
    """抽帧留证：平时只在本地环形缓存，异常/查验时上传关键帧（截图证据）。"""
    session = ForeignKeyField(Session, backref="frames", on_delete="CASCADE")
    student = ForeignKeyField(User, backref="frames", on_delete="CASCADE")
    ts_ms = IntegerField()                 # 会话内相对毫秒
    checkpoint_id = CharField(max_length=32, default="")
    verdict = CharField(max_length=16, default="")
    filename = CharField(max_length=255, default="")
    created_at = DateTimeField(default=datetime.utcnow)


class CommandQueue(BaseModel):
    """下发到端侧的命令：教师强提醒、暂停、推送查验点等。端侧轮询/WS 消费后 ack。"""
    session = ForeignKeyField(Session, backref="commands", on_delete="CASCADE")
    student = ForeignKeyField(User, backref="commands", on_delete="CASCADE")
    kind = CharField(max_length=32)        # teacher_alert|pause|resume|reload_checkpoints|speak
    payload = EncryptedTextField(default="{}")
    status = CharField(max_length=16, default="pending")   # pending|delivered|acked|expired
    created_at = DateTimeField(default=datetime.utcnow)
    acked_at = DateTimeField(null=True)


class Notification(BaseModel):
    """站内通知（教师端未读强提醒计数、管理员操作提醒）。"""
    user = ForeignKeyField(User, backref="notifications", on_delete="CASCADE")
    kind = CharField(max_length=32)
    title = EncryptedTextField(default="")
    body = EncryptedTextField(default="")
    level = CharField(max_length=16, default="info")       # info|warn|danger
    link = CharField(max_length=255, default="")
    read = BooleanField(default=False)
    created_at = DateTimeField(default=datetime.utcnow)


class TeacherNote(BaseModel):
    """教师对某学生某查验点的批注（复盘时使用），进入学生复盘报告。"""
    session = ForeignKeyField(Session, backref="notes", on_delete="CASCADE")
    student = ForeignKeyField(User, backref="teacher_notes", on_delete="CASCADE")
    checkpoint_id = CharField(max_length=32, default="")
    content = EncryptedTextField(default="")
    author = ForeignKeyField(User, null=True, backref="authored_notes", on_delete="SET NULL")
    created_at = DateTimeField(default=datetime.utcnow)


class LabRoom(BaseModel):
    """实验室与座位表布局（统一实验室库：教师与管理员共用）。

    layout 只存「布局差异」而不存整张座位表：行列是规则生成的（A1、A2…），
    只有被停用的座位（柱子、水槽、讲台位置）需要落库，改行列时也不会留下
    一堆过期坐标。`{"disabled": ["A1", "B4"]}`。
    """
    name = CharField(max_length=64)
    code = CharField(max_length=32, default="")        # 房间号 / 门牌
    location = CharField(max_length=64, default="")    # 楼栋 / 楼层
    rows = IntegerField(default=6)                     # 行数（A、B、C…）
    cols = IntegerField(default=8)                     # 每行座位数
    layout = TextField(default="{}")                   # JSON: {"disabled": [...]}
    # 覆盖科目（migration 009）：一间实验室可以由化学、生物共用，所以是多值。
    # 存 JSON 数组的科目名（与 metaoption 里的 name 对应），列表筛选在服务层做。
    subjects = TextField(default="[]")
    teacher = ForeignKeyField(User, null=True, backref="lab_rooms", on_delete="SET NULL")
    # 恒为 True：实验室连同座位表布局是全校资产，管理员与教师都能改。
    # 列保留只为兼容老库（迁移只做加法），不再提供共享开关。
    shared = BooleanField(default=True)
    active = BooleanField(default=True)                # 停用后不再出现在开课选择里，历史课不受影响
    # 历史字段（migration 017）：曾经用于「设备凭识别码绑定实验室」的方案，
    # 该方案已取消 —— 专用端改为人工选择实验室与座位。列保留只为兼容老库
    # （迁移只做加法，不删列/表），不再生成、不再下发，也不参与任何校验。
    join_code = CharField(max_length=16, default="")
    note = EncryptedTextField(default="")
    created_at = DateTimeField(default=datetime.utcnow)


class SeatAssignment(BaseModel):
    """某节课某个学生的座位。

    座位占用是「这一节课」的事实，所以挂在 Session 上而不是实验室上：同一间实验室
    一天要上好几节课，上一节课的占座不能带到下一节。
    """
    session = ForeignKeyField(Session, backref="seats", on_delete="CASCADE")
    lab = ForeignKeyField(LabRoom, backref="seat_assignments", on_delete="CASCADE")
    student = ForeignKeyField(User, backref="seat_assignments", on_delete="CASCADE")
    seat_label = CharField(max_length=16)              # A1 / B3
    row = IntegerField(default=0)
    col = IntegerField(default=0)
    status = CharField(max_length=16, default="reserved")   # reserved | checked_in
    created_at = DateTimeField(default=datetime.utcnow)
    updated_at = DateTimeField(null=True)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def loads(text: str, default=None):
    try:
        return json.loads(text) if text else (default if default is not None else {})
    except Exception:
        return default if default is not None else {}


class MetaOption(BaseModel):
    """统一字典：年级 / 班级 / 科目（migration 009）。

    选项由管理员和教师共同扩充（下拉里的「+ 新增」）。业务表仍然存字符串，
    不建外键：删掉一个选项不应让历史账号、实验、实验室变成脏数据。
    唯一性由 (kind, name) 保证，由迁移建索引并在服务层做幂等插入。
    """
    kind = CharField(max_length=16)      # grade | class | subject
    name = CharField(max_length=64)
    created_by = ForeignKeyField(User, null=True, backref="meta_options", on_delete="SET NULL")
    created_at = DateTimeField(default=datetime.utcnow)


class PreviewPush(BaseModel):
    """教师给本班学生推送的实验预习（migration 010）。

    实验库是全校共享池，任何教师都能看/改任何实验；但学生端「我的实验」只列
    自己老师创建的实验。这张表单独记录「谁把哪个实验推荐给了哪个学生」，
    学生端据此把被推荐的实验并进预习列表，并显示推送人的留言。

    (experiment, student) 唯一：同一个实验重复推送只更新留言与时间，
    不会在学生的预习列表里出现两遍。
    """
    experiment = ForeignKeyField(Experiment, backref="preview_pushes", on_delete="CASCADE")
    teacher = ForeignKeyField(User, backref="preview_pushes", on_delete="CASCADE")
    student = ForeignKeyField(User, backref="preview_inbox", on_delete="CASCADE")
    note = EncryptedTextField(default="")              # 推送留言（可选）
    # 上课地点与实验课时间（migration 012）：教师推送预习时一并告诉学生
    # 「在哪上、什么时候上」。存字符串而不是外键：地点可以手填，且实验室被
    # 删除/改名后历史推送仍要能读出当时通知学生的信息。
    location = CharField(max_length=128, default="")
    class_time = CharField(max_length=64, default="")
    # 实验室（migration 013）：教师从实验室库里选一间，名字快照下来一起下发。
    # lab_id 只用于回填下拉，实验室被删后名字仍留在推送记录里。
    lab_id = IntegerField(null=True)
    lab_name = CharField(max_length=64, default="")
    read = BooleanField(default=False)                 # 学生是否已读（保留，供后续已读统计）
    created_at = DateTimeField(default=datetime.utcnow)
    updated_at = DateTimeField(null=True)


class ExperimentRecord(BaseModel):
    """学生的实验档案（一份档案 = 一次实验课的过程记录）。

    为什么要单独一张表而不是塞进 StudentSession：
      - 档案里有「数据记录表」的逐条数值、实验现象与结论，是一份可批阅的文档，
        生命周期（草稿 → 已提交 → 已批阅/退回）和实时状态没有关系；
      - (session, student) 唯一：一次实验课一个学生只有一份档案，重复保存是覆盖草稿，
        不会因为学生刷新页面就长出两份。
    数据行的值存 JSON 而不是一列一字段：记录表的字段由教师在实验上随时调整，
    建不了固定列；`rows` 里带上 label 快照，教师后来改模板也不会把历史档案搞乱。
    """
    session = ForeignKeyField(Session, backref="records", on_delete="CASCADE")
    student = ForeignKeyField(User, backref="experiment_records", on_delete="CASCADE")
    title = EncryptedTextField(default="")
    # JSON: [{field_id,label,unit,value,source,ts}]
    rows = EncryptedTextField(default="[]")
    notes = EncryptedTextField(default="")        # 实验现象 / 结论（文字记录）
    status = CharField(max_length=16, default="draft")  # draft|submitted|reviewed|returned
    score = IntegerField(null=True)               # 教师给出的档案分（0-100）
    comment = EncryptedTextField(default="")      # 教师批阅意见
    reviewer = ForeignKeyField(User, null=True, backref="reviewed_records", on_delete="SET NULL")
    submitted_at = DateTimeField(null=True)
    reviewed_at = DateTimeField(null=True)
    created_at = DateTimeField(default=datetime.utcnow)
    updated_at = DateTimeField(null=True)


class LabBooking(BaseModel):
    """教师提前预约实验课（migration 015）。

    为什么要预约而不是「开始上课时再说」：实验室专用端常驻在教室门口/座位旁，
    它的价值是提前把「什么时间、哪间实验室、哪个实验」显示出来，学生和巡课
    老师不用等到开课才知道。预约本身不产生实验课，也不占座位：真正的课堂仍由
    教师点「发布实验课」开出来，那时再把预约标记成已完成并关联 session_id。
    """
    experiment = ForeignKeyField(Experiment, backref="bookings", on_delete="CASCADE")
    teacher = ForeignKeyField(User, backref="bookings", on_delete="CASCADE")
    lab = ForeignKeyField(LabRoom, backref="bookings", on_delete="CASCADE")
    scheduled_at = DateTimeField()                     # 开始时间（UTC naive，与其它时间字段一致）
    duration_min = IntegerField(default=45)            # 用课时长：用于同一实验室的时间冲突判断
    status = CharField(max_length=16, default="scheduled")   # scheduled | canceled | done
    # 开课后的关联课程。只存 id：实验课被删除时预约记录仍保留（状态改由状态字段表达）
    session_id = IntegerField(null=True)
    note = EncryptedTextField(default="")              # 给专用端看的提示（如「带计算器」）
    # 预约时顺手推送的实验预习（migration 016）：记时间与人数，教师端据此提示
    # 「还有预约没推送预习」。推送内容本身在 PreviewPush / Notification 里。
    preview_pushed_at = DateTimeField(null=True)
    preview_count = IntegerField(default=0)
    created_at = DateTimeField(default=datetime.utcnow)


ALL_NEW_TABLES = [Invite, ApiKey, Device, Frame, CommandQueue, Notification, TeacherNote,
                  LabRoom, SeatAssignment, MetaOption, PreviewPush, ExperimentRecord,
                  LabBooking]


def new_invite_code() -> str:
    """6 位大写字母数字，排除易混字符 0O1I。"""
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    return "".join(secrets.choice(alphabet) for _ in range(6))
