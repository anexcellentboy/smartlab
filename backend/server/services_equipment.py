"""实验器材（备课清单）：归一化、内置基线、历史实验一次性补齐。

为什么单独一个模块：器材是实验库的一个新门类（教师写清「用什么、用多少、怎么准备」），
同时要被三处复用 ——
  1. 推荐链路（SciencePal / 本地模型 / 规则库）的 `equipment` 块；
  2. 预习推送的站内通知正文（学生要提前准备什么）；
  3. 升级时把已有实验一次性补齐（迁移里调用 `backfill_missing()`）。
散在 services.py / infer.py 里必然出现「一处加字段、另一处忘了认」的老问题。

数据形状与 `record_template` 同一套风格，前端可直接渲染：
  {"id": "eq_1", "name": "烧杯", "spec": "250mL", "quantity": "2 个",
   "note": "盛放反应液", "source": "manual|ai|rule"}

`source` 记录这一项的来源：教师手填（manual）、模型给的（ai）、升级时用内置基线补齐的
（rule）。前端据此提示「哪些是模板、建议按本实验实际情况改」。
"""
from __future__ import annotations

from .models import Experiment
from .models_ext import dumps, loads

MAX_ITEMS = 40

SOURCE_MANUAL = "manual"
SOURCE_AI = "ai"
SOURCE_RULE = "rule"
_SOURCES = (SOURCE_MANUAL, SOURCE_AI, SOURCE_RULE)

_LIMITS = {"name": 40, "spec": 40, "quantity": 24, "note": 80}


# ============================================================ 归一化 / 读取
def normalize_equipment(items) -> list[dict]:
    """把前端 / 模型提交的清单收敛成可入库的稳定结构。

    宽容是刻意的（理由同 `services_records.normalize_template`）：教师边填边删常留下
    只有名称的行，模型也可能只给一个名字（甚至给字符串数组）。这里丢掉空行、补 id、
    同名去重，保存按钮不会因为一行没填完就整体失败。
    """
    out: list[dict] = []
    seen_name: set[str] = set()
    used_ids: set[str] = set()
    for i, raw in enumerate(items or [], start=1):
        if isinstance(raw, str):
            raw = {"name": raw}
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or raw.get("label") or "").strip()[: _LIMITS["name"]]
        if not name or name in seen_name:
            continue
        seen_name.add(name)
        eid = str(raw.get("id") or f"eq_{i}").strip()[:24] or f"eq_{i}"
        if not eid.startswith("eq_"):
            eid = f"eq_{eid}"[:24]
        base, n = eid, 1
        while eid in used_ids:
            n += 1
            eid = f"{base}_{n}"
        used_ids.add(eid)
        source = str(raw.get("source") or SOURCE_MANUAL).strip().lower()
        out.append({
            "id": eid,
            "name": name,
            "spec": str(raw.get("spec") or "").strip()[: _LIMITS["spec"]],
            "quantity": str(raw.get("quantity") or raw.get("amount") or "").strip()[: _LIMITS["quantity"]],
            "note": str(raw.get("note") or raw.get("desc") or "").strip()[: _LIMITS["note"]],
            "source": source if source in _SOURCES else SOURCE_MANUAL,
        })
        if len(out) >= MAX_ITEMS:
            break
    return out


def equipment_of(experiment: Experiment | None) -> list[dict]:
    """实验当前生效的器材清单（缺列 / 老库 / 脏数据都返回空数组）。"""
    if not experiment:
        return []
    return normalize_equipment(loads(getattr(experiment, "equipment", "") or "[]", []))


def summary_text(equipment, limit: int = 8) -> str:
    """通知正文 / 卡片上的一行摘要：「烧杯、量筒 等 12 项」。"""
    names = [str(e.get("name") or "") for e in (equipment or []) if e.get("name")]
    if not names:
        return ""
    head = "、".join(names[:limit])
    return head if len(names) <= limit else f"{head} 等 {len(names)} 项"


# ============================================================ 内置基线
def subject_key(subject: str) -> str:
    """学科归一：中英文写法都能落到 chemistry / physics / biology。"""
    text = (subject or "").lower()
    if text.startswith("phys") or "物理" in subject:
        return "physics"
    if text.startswith("bio") or "生物" in subject:
        return "biology"
    if text.startswith("chem") or "化学" in subject:
        return "chemistry"
    return "other"


_SAFETY = [
    {"name": "护目镜", "spec": "防化学飞溅", "quantity": "每人 1 副", "note": "进入实验室全程佩戴"},
    {"name": "乳胶手套", "spec": "一次性", "quantity": "每人 1 双", "note": "接触腐蚀性试剂时更换"},
    {"name": "实验服", "spec": "长袖", "quantity": "每人 1 件", "note": "扣好衣扣，长发束起"},
]

_BASE_EQUIPMENT: dict[str, list[dict]] = {
    "chemistry": [
        {"name": "试管", "spec": "18×180mm", "quantity": "4 支", "note": "少量试剂反应"},
        {"name": "试管架", "spec": "12 孔", "quantity": "1 个", "note": "放置试管"},
        {"name": "烧杯", "spec": "250mL", "quantity": "2 个", "note": "配液与盛放"},
        {"name": "量筒", "spec": "100mL", "quantity": "1 个", "note": "平视凹液面读数"},
        {"name": "胶头滴管", "spec": "", "quantity": "2 支", "note": "滴加试剂，不可交叉使用"},
        {"name": "玻璃棒", "spec": "20cm", "quantity": "1 支", "note": "搅拌与引流"},
        {"name": "酒精灯", "spec": "", "quantity": "1 盏", "note": "加热用外焰"},
        {"name": "铁架台", "spec": "含铁夹、石棉网", "quantity": "1 套", "note": "固定受热容器"},
        {"name": "洗瓶", "spec": "500mL 蒸馏水", "quantity": "1 个", "note": "冲洗仪器"},
        {"name": "废液桶", "spec": "带盖标识", "quantity": "1 个", "note": "废液分类回收，禁止倒入水槽"},
        {"name": "实验试剂", "spec": "按实验清单", "quantity": "1 套", "note": "取用前核对标签与浓度"},
    ],
    "physics": [
        {"name": "学生电源", "spec": "0-12V 可调", "quantity": "1 台", "note": "接线前开关断开"},
        {"name": "开关", "spec": "单刀单掷", "quantity": "2 个", "note": "控制电路通断"},
        {"name": "导线", "spec": "带鳄鱼夹", "quantity": "8 根", "note": "检查绝缘完好"},
        {"name": "电流表", "spec": "0-0.6A / 0-3A", "quantity": "1 只", "note": "串联，先试触大量程"},
        {"name": "电压表", "spec": "0-3V / 0-15V", "quantity": "1 只", "note": "并联，先试触大量程"},
        {"name": "滑动变阻器", "spec": "20Ω 2A", "quantity": "1 个", "note": "接通前置于最大阻值"},
        {"name": "待测元件", "spec": "小灯泡 / 定值电阻", "quantity": "1 套", "note": "按实验内容选取"},
        {"name": "刻度尺", "spec": "30cm 分度 1mm", "quantity": "1 把", "note": "读数估读到分度下一位"},
        {"name": "托盘天平", "spec": "含砝码", "quantity": "1 台", "note": "测质量用，轻拿轻放"},
        {"name": "秒表", "spec": "0.01s", "quantity": "1 只", "note": "计时类实验必备"},
    ],
    "biology": [
        {"name": "显微镜", "spec": "带低倍/高倍物镜", "quantity": "每组 1 台", "note": "先低倍后高倍"},
        {"name": "载玻片", "spec": "76×26mm", "quantity": "每人 3 片", "note": "取用后洗净晾干"},
        {"name": "盖玻片", "spec": "18×18mm", "quantity": "每人 5 片", "note": "盖片时避免气泡"},
        {"name": "镊子", "spec": "不锈钢", "quantity": "每组 2 把", "note": "取材料与撕表皮"},
        {"name": "解剖针", "spec": "", "quantity": "每组 1 支", "note": "展平材料"},
        {"name": "培养皿", "spec": "90mm", "quantity": "每组 3 个", "note": "盛放材料与溶液"},
        {"name": "滴管", "spec": "", "quantity": "每组 2 支", "note": "滴加染液或清水"},
        {"name": "吸水纸", "spec": "滤纸", "quantity": "1 包", "note": "吸去多余染液"},
        {"name": "生理盐水", "spec": "0.9%", "quantity": "100mL", "note": "保持细胞形态"},
        {"name": "消毒酒精", "spec": "75%", "quantity": "100mL", "note": "台面与器具消毒"},
        {"name": "记号笔", "spec": "防水", "quantity": "每组 1 支", "note": "标注玻片与培养皿"},
    ],
    "other": [
        {"name": "实验台垫", "spec": "防滑", "quantity": "每组 1 张", "note": "保护台面"},
        {"name": "计时器", "spec": "", "quantity": "每组 1 个", "note": "控制实验时间"},
        {"name": "记录表", "spec": "打印版", "quantity": "每人 1 份", "note": "记录数据与现象"},
        {"name": "废液桶", "spec": "带盖标识", "quantity": "1 个", "note": "废液分类回收"},
    ],
}

# 标题关键词 → 追加器材：让内置基线尽量贴题（「滴定」「电泳」这类实验一眼能对上）。
# 只是兜底，教师随时可改；关键词用小写匹配，中文按原样匹配。
_KEYWORD_KITS: tuple[tuple[tuple[str, ...], list[dict]], ...] = (
    (("滴定",), [
        {"name": "滴定管", "spec": "50mL 酸式/碱式", "quantity": "1 支", "note": "使用前检漏、润洗"},
        {"name": "滴定管夹", "spec": "", "quantity": "1 个", "note": "固定滴定管"},
        {"name": "锥形瓶", "spec": "250mL", "quantity": "3 个", "note": "盛放待测液"},
        {"name": "移液管", "spec": "25mL", "quantity": "1 支", "note": "准确量取待测液"},
        {"name": "指示剂", "spec": "酚酞 / 甲基橙", "quantity": "各 1 瓶", "note": "按反应类型选择"},
    ]),
    (("电泳",), [
        {"name": "电泳仪电源", "spec": "可调 0-300V", "quantity": "1 台", "note": "通电前确认电极方向"},
        {"name": "电泳槽", "spec": "水平式", "quantity": "1 套", "note": "含梳子与制胶板"},
        {"name": "琼脂糖", "spec": "分析纯", "quantity": "2 g", "note": "按浓度配制凝胶"},
        {"name": "电泳缓冲液", "spec": "TAE 1×", "quantity": "500mL", "note": "浸没凝胶"},
        {"name": "移液器", "spec": "10-100μL", "quantity": "1 支", "note": "加样，枪头一换一用"},
    ]),
    (("组织培养", "培养基"), [
        {"name": "超净工作台", "spec": "紫外灭菌", "quantity": "1 台", "note": "操作前紫外照射 20 分钟"},
        {"name": "培养基", "spec": "MS 固体", "quantity": "按组配制", "note": "高压灭菌后分装"},
        {"name": "培养瓶", "spec": "50mL", "quantity": "每组 4 个", "note": "标明组别与日期"},
        {"name": "培养箱", "spec": "25℃ 光照", "quantity": "1 台", "note": "控制温度与光周期"},
        {"name": "解剖刀", "spec": "无菌", "quantity": "每组 1 把", "note": "切取外植体"},
    ]),
    (("双螺旋", "dna", "模型"), [
        {"name": "双螺旋模型组件", "spec": "碱基/磷酸/脱氧核糖", "quantity": "每组 1 套", "note": "按碱基配对规则组装"},
        {"name": "支架底座", "spec": "", "quantity": "每组 1 个", "note": "固定模型"},
    ]),
    (("喷泉", "氨", "氯化氢"), [
        {"name": "圆底烧瓶", "spec": "500mL", "quantity": "1 个", "note": "干燥，充满待溶气体"},
        {"name": "单孔橡胶塞", "spec": "配烧瓶口径", "quantity": "1 个", "note": "塞紧防漏气"},
        {"name": "玻璃导管", "spec": "带尖嘴", "quantity": "1 支", "note": "插入水中形成喷泉"},
        {"name": "胶头滴管", "spec": "", "quantity": "1 支", "note": "挤入少量水引发溶解"},
        {"name": "水槽", "spec": "透明", "quantity": "1 个", "note": "盛滴有指示剂的水"},
    ]),
    (("斐林", "水浴"), [
        {"name": "水浴锅", "spec": "或大烧杯热水浴", "quantity": "1 套", "note": "水温控制在 50-65℃"},
        {"name": "斐林试剂", "spec": "甲液/乙液", "quantity": "各 1 瓶", "note": "现配现用，等量混合"},
        {"name": "温度计", "spec": "0-100℃", "quantity": "1 支", "note": "监控水浴温度"},
        {"name": "试管夹", "spec": "", "quantity": "每组 1 把", "note": "夹持试管加热"},
    ]),
    (("萃取", "分液"), [
        {"name": "分液漏斗", "spec": "125mL", "quantity": "1 个", "note": "使用前检漏"},
        {"name": "铁圈", "spec": "配铁架台", "quantity": "1 个", "note": "承托分液漏斗"},
    ]),
    (("蒸馏",), [
        {"name": "蒸馏烧瓶", "spec": "250mL", "quantity": "1 个", "note": "加沸石防暴沸"},
        {"name": "冷凝管", "spec": "直形", "quantity": "1 支", "note": "下进上出通冷却水"},
        {"name": "接收瓶", "spec": "锥形瓶", "quantity": "1 个", "note": "收集馏分"},
    ]),
)


# 所有实验都得准备的通用耗材（标签、记录、废液）
_COMMON_EXTRA = [
    {"name": "标签笔", "spec": "防水", "quantity": "每组 1 支", "note": "标注试剂与玻片"},
    {"name": "实验记录表", "spec": "打印版", "quantity": "每人 1 份", "note": "记录数据与现象"},
    {"name": "废液桶", "spec": "带盖标识", "quantity": "1 个", "note": "废液分类回收"},
]


def rule_equipment(subject: str = "", title: str = "") -> list[dict]:
    """内置基线：按学科给通用清单；标题命中关键词时改用贴题的那一套。

    两档取值是刻意的：
      - 命中关键词（滴定、电泳、组织培养……）说明实验类型明确，就用「安全装备 +
        该类型的专用器材 + 通用耗材」，不再堆显微镜、烧杯这类大概率用不上的东西；
      - 没命中时给学科通用清单，够用但需要教师按实际情况删改。

    用途有两处：规则库兜底（模型只给了查验点 / 完全离线），以及升级时给历史实验
    一次性补齐（迁移里做，绝不能联网）。返回项的 `source` 统一标成 rule。
    """
    key = subject_key(subject)
    lower = (title or "").lower()
    kits = [extra for keywords, extra in _KEYWORD_KITS
            if any(k in lower for k in keywords)]

    raw: list[dict] = []
    if key in ("chemistry", "biology") or kits:
        raw.extend(_SAFETY)
    if kits:
        for extra in kits:
            raw.extend(extra)
        raw.extend(_COMMON_EXTRA)
    else:
        raw.extend(_BASE_EQUIPMENT.get(key) or _BASE_EQUIPMENT["other"])
    # 拷贝一份再补 id/source：模块级常量绝不能被就地改写，否则第二次调用带的是上一轮的位置号
    return normalize_equipment([dict(it, source=SOURCE_RULE) for it in raw])


# ============================================================ 历史实验补齐
def backfill_missing(log=None) -> int:
    """给「器材清单为空」的历史实验写入内置基线，返回补齐条数。

    只补空的：教师已经写过（或模型给过）的清单一律不动，重复执行安全。
    走 ORM 保存而不是 SQL UPDATE —— `equipment` 是加密列，必须由字段层加密后再落盘。
    """
    filled = 0
    for e in Experiment.select():
        if equipment_of(e):
            continue
        items = rule_equipment(getattr(e, "subject", "") or "", e.title or "")
        if not items:
            continue
        e.equipment = dumps(items)
        e.save(only=[Experiment.equipment])
        filled += 1
        if log:
            log(f"[equipment] 补齐实验 #{e.id} {e.title}（{len(items)} 项）")
    return filled
