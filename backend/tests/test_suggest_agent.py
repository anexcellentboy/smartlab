"""SciencePal / 模型推荐「实验设计」的契约。

要守住的事：
  1. 一次推荐产出五块：目标/说明、操作步骤、实验器材、查验点（+危险红线）、数据记录表；
  2. 输出契约只有一份（sciencepal_agent），平台 Agent 与本地回落提示词共用；
  3. 解析宽容：Agent 的草稿/代码块/只给记录表或器材都能取到；
  4. 推回来的记录表与器材字段能原样存进实验（与教师手填走同一套归一化）；
  5. 模型不可用时规则库也要给全五块，教师端不能只拿到查验点。
"""
from __future__ import annotations

from server import sciencepal_agent as spa
from server import services_equipment, services_records


# ---------------------------------------------------------------- 契约
def test_system_prompt_covers_all_sections():
    text = spa.SYSTEM_PROMPT
    for key in ("objective", "description", "procedure", "equipment",
                "checkpoints", "record_template"):
        assert key in text, f"system_prompt 缺少 {key}"
    assert "只输出 JSON" in text
    assert spa.AGENT_NAME == "smartlab_checkpoint_recommender"


def test_build_user_prompt_keeps_teacher_draft():
    prompt = spa.build_user_prompt("钠与水反应", "化学",
                                  description="教师写的原理段落", procedure="1. 取钠")
    assert "钠与水反应" in prompt and "化学" in prompt
    # 教师已写内容必须原样带上，否则模型会另起一套，教师还得再改一遍
    assert "教师写的原理段落" in prompt and "1. 取钠" in prompt
    assert "实验数据记录表" in prompt


def test_normalize_tolerates_aliases_and_missing_fields():
    rec = spa.normalize({
        "goal": "测定中和热",
        "steps": ["1. 量取", "2. 混合"],          # 数组形式的步骤
        "checkpoints": [{"name": "量取体积"}, "不是对象"],
        "data_records": [{"label": "初温"}],       # 记录表的别名
        "apparatus": [{"name": "量热计"}],          # 器材的别名
    })
    assert rec["objective"] == "测定中和热"
    assert rec["procedure"] == "1. 量取\n2. 混合"
    assert rec["checkpoints"] == [{"name": "量取体积"}]
    assert rec["record_template"] == [{"label": "初温"}]
    assert rec["equipment"] == [{"name": "量热计"}]
    assert spa.normalize(None)["checkpoints"] == []
    assert spa.normalize(None)["equipment"] == []


def test_parse_agent_text_takes_last_valid_object():
    draft = '{"checkpoints":[{"name":"草稿点"}]}'
    final = ('{"objective":"目标","procedure":"1. 做","checkpoints":[{"name":"终稿点"}],'
             '"record_template":[{"label":"温度"}]}')
    text = f"我先想想……\n```json\n{draft}\n```\n再改一版：\n{final}\n完成。"
    rec = spa.parse_agent_text(text)
    assert rec["checkpoints"][0]["name"] == "终稿点"
    assert rec["record_template"][0]["label"] == "温度"


def test_parse_accepts_record_template_only():
    """只补数据记录表也是合法输出（老实现只认 checkpoints/危险红线，会误判为失败）。"""
    rec = spa.parse_agent_text('{"record_template":[{"label":"用量","unit":"g"}]}')
    assert rec["record_template"] == [{"label": "用量", "unit": "g"}]


def test_repair_truncated_json_keeps_earlier_blocks():
    """平台输出有长度上限：四块一起要常在中间被截断，不能让整份结果作废。"""
    cut = ('{"objective":"探究温度对酶活性的影响","description":"本实验以过氧化氢酶为对象，'
           '通过改变温度观察反应速率，"procedure":"1. 取两支试管')
    rec = spa.parse_agent_text(cut)
    assert rec["objective"].startswith("探究温度")
    assert rec["description"].startswith("本实验以过氧化氢酶")
    # 截断标记要透出来，前端才会提示「靠后内容可能不完整」
    assert rec["_truncated"] is True
    assert spa.normalize(rec)["truncated"] is True


def test_repair_finds_break_far_from_the_end():
    """截断点离最后一个可收尾位置很远（说明写了一半）时也要救回，不能只看末尾一小段。"""
    long_desc = "说明文字" * 500          # ~2000 字符，把有效断点推到很前面
    cut = f'{{"objective":"目标","description":"{long_desc}'
    rec = spa.parse_agent_text(cut)
    assert rec["objective"] == "目标"
    assert rec["description"].startswith("说明文字")


def test_repair_handles_cut_inside_string():
    rec = spa.parse_agent_text('{"objective":"目标","checkpoints":[{"id":"cp_1","name":"取用')
    assert rec["objective"] == "目标"
    assert rec["checkpoints"] and rec["checkpoints"][0]["id"] == "cp_1"


def test_restore_missing_open_brace():
    """平台首帧 `{"` 丢失时，正文从 objective": 起头也要能救回。"""
    broken = 'objective":"探究温度对酶活性的影响","description":"本实验以过氧化氢酶为对象","proce'
    rec = spa.parse_agent_text(broken)
    assert rec["objective"].startswith("探究温度")
    assert rec["description"].startswith("本实验以过氧化氢酶")
    # 正常文本不应被这条启发式改坏
    assert spa._restore_missing_open_brace('{"objective":"x"}') == '{"objective":"x"}'
    assert spa._restore_missing_open_brace("随便一段话") == "随便一段话"


def test_salvage_when_model_emits_unescaped_quote():
    """线上真实样本：值里写了未转义的 `{"`，整段 JSON 结构崩掉，仍要抠出四块。"""
    broken = (
        'objective":"探究温度对酶活性的影响，理解酶活性受环境条件{"制约的规律。",'
        '"description":"本实验以过氧化氢酶为模型反应，观察气泡产生快慢。",'
        '"procedure":"1. 佩戴护目镜\\n2. 取 4 支试管",'
        '"checkpoints":[{"id":"cp_1","name":"护具佩戴","criteria":"全程佩戴"},'
        '{"id":"cp_2","name":"试剂核对","criteria":"核对标签"}],'
        '"danger_rules":[{"name":"加热管口对人","severity":"critical"}],'
        '"record_template":[{"id":"rf_1","label":"反应温度","unit":"℃","type":"number"}]'
    )
    rec = spa.parse_agent_text(broken)
    assert rec["_truncated"] is True                     # 来自抢救路径
    assert "制约的规律" in rec["objective"] and '{"' not in rec["objective"]
    assert rec["description"].startswith("本实验以过氧化氢酶")
    assert "\n" in rec["procedure"]                      # 转义换行已还原
    assert [c["id"] for c in rec["checkpoints"]] == ["cp_1", "cp_2"]
    assert rec["danger_rules"][0]["severity"] == "critical"
    assert rec["record_template"][0]["label"] == "反应温度"


def test_sections_present_reports_what_came_back():
    rec = spa.normalize({"checkpoints": [{"name": "x"}], "record_template": [{"label": "y"}],
                         "equipment": [{"name": "试管"}]})
    assert spa.sections_present(rec) == ["equipment", "checkpoints", "record_template"]


def test_platform_event_extraction_keeps_wrapper_content():
    """平台把正文包在 {"role":..,"content":..} 里；模型自己的结果 JSON 不能被当包装拆掉。"""
    import json as _json

    from server import vision_client as mc

    def ev(obj, status="chunk"):
        return {"is_llm_message": True,
                "metadata": _json.dumps({"stream_status": status}),
                "content": _json.dumps(obj, ensure_ascii=False)}

    # 包装结构 -> 取 content（首帧就是 JSON 开头的那两个字符）
    assert mc._sp_extract_text(ev({"role": "assistant", "content": '{"'})) == '{"'
    # 模型自己的结果 JSON（没有 role/content 包装）-> 原样透传，不能返回空串
    raw = '{"objective":"目标","checkpoints":[{"id":"cp_1"}]}'
    assert mc._sp_extract_text(ev({"objective": "目标"})) is not None
    assert mc._sp_extract_text({"is_llm_message": True, "metadata": "{}", "content": raw}) == raw
    # complete 事件默认丢弃（避免重复累积），显式允许时可单独取全文
    full = ev({"role": "assistant", "content": '{"objective":"目标"}'}, status="complete")
    assert mc._sp_extract_text(full) == ""
    assert mc._sp_extract_text(full, allow_complete=True) == '{"objective":"目标"}'


def test_pick_agent_text_prefers_complete_when_chunks_are_cut():
    """增量被平台切坏（首帧丢失）时，必须改用 complete 全文，否则整份 JSON 解析不出来。"""
    from server import vision_client as mc

    broken = ["过氧化氢酶…", 'objective":"探究温度', '"checkpoints":[]}']
    complete = '{"objective":"探究温度","checkpoints":[]}'
    assert mc.pick_agent_text(broken, complete) == complete
    # 增量本身完好时不必换（两者等价，保留增量路径）
    assert mc.pick_agent_text(['{"objective":1}'], '{"objective":1}') == '{"objective":1}'
    # 没有 complete 事件（个别引擎）时仍用增量
    assert mc.pick_agent_text(["abc"], "") == "abc"
    assert mc.pick_agent_text([], complete) == complete


def test_design_fills_missing_block_by_followup():
    """平台单次输出上限会截掉 record_template；不能靠压字数，要用续聊只补那一块。"""
    from server import vision_client as mc

    first = ('{"objective":"目标","description":"说明","procedure":"1. 做",'
             '"equipment":[{"id":"eq_1","name":"导线","quantity":"8 根"}],'
             '"checkpoints":[{"id":"cp_1","name":"接线"}],"danger_rules":[]}')
    second = ('{"record_template":[{"id":"rf_1","label":"读数","unit":"g",'
              '"type":"number","checkpoint_id":"cp_1","ai_hint":"看刻度","required":true}]}')
    seen = {}

    def fake_run(prompt, on_delta=None):
        return "thread-1", first

    def fake_followup(thread_id, content, on_delta=None):
        seen["thread"] = thread_id
        seen["prompt"] = content
        return second

    orig_run, orig_follow = mc.sciencepal_run, mc.sciencepal_followup
    mc.sciencepal_run, mc.sciencepal_followup = fake_run, fake_followup
    try:
        rec, total = mc.sciencepal_design("测量小灯泡电阻", "物理")
    finally:
        mc.sciencepal_run, mc.sciencepal_followup = orig_run, orig_follow

    assert rec["record_template"][0]["label"] == "读数"
    assert rec["_truncated"] is False           # 补齐后不算截断
    assert total == len(first) + len(second)
    # 追问必须复用同一 thread，并带上已有查验点 id，否则记录表的关联会丢
    assert seen["thread"] == "thread-1"
    assert "record_template" in seen["prompt"] and "cp_1" in seen["prompt"]


def test_design_fills_missing_equipment_by_followup():
    """器材是新加的一块，同样会落在平台长度上限附近，缺了要按同一套办法补。"""
    from server import vision_client as mc

    first = ('{"objective":"目标","description":"说明","procedure":"1. 做",'
             '"checkpoints":[{"id":"cp_1","name":"接线"}],"danger_rules":[],'
             '"record_template":[{"id":"rf_1","label":"读数"}]}')
    second = ('{"equipment":[{"id":"eq_1","name":"电流表","spec":"0-0.6A",'
              '"quantity":"1 只","note":"串联接入"}]}')
    seen = {}

    def fake_followup(thread_id, content, on_delta=None):
        seen["prompt"] = content
        return second

    orig_run, orig_follow = mc.sciencepal_run, mc.sciencepal_followup
    mc.sciencepal_run = lambda prompt, on_delta=None: ("thread-9", first)
    mc.sciencepal_followup = fake_followup
    try:
        rec, _ = mc.sciencepal_design("测量小灯泡电阻", "物理")
    finally:
        mc.sciencepal_run, mc.sciencepal_followup = orig_run, orig_follow

    assert rec["equipment"][0]["name"] == "电流表"
    assert rec["_truncated"] is False
    assert "equipment" in seen["prompt"] and "只输出 equipment" in seen["prompt"]


def test_design_retries_when_first_run_is_empty():
    """实测过「整轮 0 字符」：会话建了、流读完，平台没吐正文且状态不是 failed。

    这种偶发失败不能直接回落规则库（教师拿到的是模板套话），要重开一个会话再试。
    """
    from server import vision_client as mc

    full = ('{"objective":"目标","description":"说明","procedure":"1. 做",'
            '"equipment":[{"id":"eq_1","name":"导线"}],'
            '"checkpoints":[{"id":"cp_1","name":"接线"}],"danger_rules":[{"name":"漏水"}],'
            '"record_template":[{"id":"rf_1","label":"读数"}]}')
    calls = []

    def fake_run(prompt, on_delta=None):
        calls.append(1)
        return (f"thread-{len(calls)}", "" if len(calls) == 1 else full)

    orig_run = mc.sciencepal_run
    mc.sciencepal_run = fake_run
    try:
        rec, total = mc.sciencepal_design("测电阻", "物理")
    finally:
        mc.sciencepal_run = orig_run

    assert len(calls) == 2                     # 空结果重试一次
    assert rec["checkpoints"][0]["id"] == "cp_1"
    assert total == len(full)


def test_design_skips_followup_when_all_blocks_present():
    """一次就给全时不许再追问 —— 追问要多烧一次额度、多等十几秒。"""
    from server import vision_client as mc

    full = ('{"objective":"目标","description":"说明","procedure":"1. 做",'
            '"equipment":[{"id":"eq_1","name":"导线"}],'
            '"checkpoints":[{"id":"cp_1","name":"接线"}],"danger_rules":[{"name":"漏水"}],'
            '"record_template":[{"id":"rf_1","label":"读数"}]}')
    called = []
    orig_run, orig_follow = mc.sciencepal_run, mc.sciencepal_followup
    mc.sciencepal_run = lambda prompt, on_delta=None: ("thread-2", full)
    mc.sciencepal_followup = lambda *a, **k: called.append(1) or ""
    try:
        rec, total = mc.sciencepal_design("粗盐提纯", "化学")
    finally:
        mc.sciencepal_run, mc.sciencepal_followup = orig_run, orig_follow
    assert called == []
    assert total == len(full)
    assert rec["record_template"][0]["label"] == "读数"


# ---------------------------------------------------------------- 服务层
def test_normalize_suggestion_shapes_record_template():
    from server import services
    out = services.normalize_suggestion({
        "objective": " 探究酶活性 ",
        "procedure": "1. 加酶",
        "checkpoints": [{"name": "加酶量", "criteria": "1mL"}],
        "record_template": [
            {"label": "反应时间", "unit": "s", "type": "number", "checkpoint_id": "cp_1"},
            {"label": "  "},                        # 空标签应被丢弃
        ],
    })
    assert out["objective"] == "探究酶活性"
    assert out["checkpoints"][0]["id"] == "cp_1"
    fields = out["record_template"]
    assert [f["label"] for f in fields] == ["反应时间"]
    assert fields[0]["id"].startswith("rf_") and fields[0]["type"] == "number"
    assert out["sections"] == ["objective", "procedure", "checkpoints", "record_template"]


def test_missing_blocks_filled_by_rule():
    """平台 Agent 还没同步新提示词、只返回查验点时，其余几块要用规则模板补齐。"""
    from server import infer
    rec = {"checkpoints": [{"name": "接线"}], "danger_rules": [],
           "objective": "", "description": "", "procedure": "", "record_template": [],
           "equipment": []}
    filled = infer._fill_missing_blocks(rec, "physics", "测量小灯泡电阻")
    assert set(filled) == {"objective", "procedure", "equipment", "record_template"}
    assert rec["description"] and rec["procedure"].startswith("1.")
    assert rec["record_template"] and rec["record_template"][0]["id"].startswith("rf_")
    # 器材兜底必须给出可直接采购/准备的结构（名称、数量），并且标成规则来源
    assert rec["equipment"] and rec["equipment"][0]["name"]
    assert all(item["source"] == "rule" for item in rec["equipment"])


def test_rule_equipment_matches_subject_and_title():
    """内置基线：学科决定大类，标题关键词追加贴题器材（生物实验不能拿到化学器皿）。"""
    bio = services_equipment.rule_equipment("生物", "观察植物细胞")
    names = [i["name"] for i in bio]
    assert "显微镜" in names and "烧杯" not in names

    ele = services_equipment.rule_equipment("生物", "琼脂糖凝胶电泳")
    assert "电泳槽" in [i["name"] for i in ele]


def test_normalize_equipment_drops_empty_and_dedupes():
    items = services_equipment.normalize_equipment([
        {"name": "试管", "quantity": "4 支"},
        {"name": "  "},                       # 空行丢掉
        {"name": "试管", "quantity": "8 支"},  # 同名去重（保留第一条）
        "量筒",                                # 纯字符串也接受
    ])
    assert [i["name"] for i in items] == ["试管", "量筒"]
    assert items[0]["quantity"] == "4 支"
    assert items[0]["id"].startswith("eq_") and items[1]["id"] != items[0]["id"]
    assert items[1]["spec"] == "" and items[1]["source"] == "manual"


# ---------------------------------------------------------------- 接口（mock 走规则库）
def test_api_returns_all_five_sections(teacher, student, monkeypatch):
    from server import vision_client
    # 这条用例测的是「模型都不可用时的规则库兜底」。开发机的 .env 里可能配了真实的
    # SciencePal key，不关掉就会真的联网跑一次 Agent，断言 engine == "rule" 必然失败
    # （表现为「只有某台机器上这条测试挂」）。这里显式关掉平台链路。
    monkeypatch.setattr(vision_client, "sciencepal_enabled", lambda: False)
    r = teacher.post("/api/teacher/experiments/suggest-checkpoints",
                     json={"title": "粗盐提纯", "subject": "化学"})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["engine"] == "rule"                   # conftest 固定 mock 模式
    assert body["objective"] and "粗盐提纯" in body["objective"]
    assert body["description"] and body["procedure"].startswith("1.")
    assert body["checkpoints"] and body["danger_rules"]
    assert body["record_template"], "规则库兜底也必须给出数据记录表"
    assert body["equipment"], "规则库兜底也必须给出实验器材清单"
    first = body["record_template"][0]
    assert {"id", "label", "unit", "type"} <= set(first)
    assert {"id", "name", "spec", "quantity", "note"} <= set(body["equipment"][0])
    # 整份来源都是规则库：sections（模型给出的）为空，filled_by_rule 记录五块
    assert body["engine"] == "rule"
    assert body["provider"] == "rule"          # 推荐来源可观测：rule / local_model / sciencepal
    assert body["sections"] == []
    assert set(body["filled_by_rule"]) == {"objective", "procedure", "equipment",
                                          "checkpoints", "record_template"}

    # 学生无权调用
    assert student.post("/api/teacher/experiments/suggest-checkpoints",
                        json={"title": "x"}).status_code == 403


def test_suggestion_can_be_saved_as_experiment(teacher):
    """推荐结果要能原样存进实验：前端「应用所选」后保存的就是这个结构。"""
    rec = teacher.post("/api/teacher/experiments/suggest-checkpoints",
                       json={"title": "测量小灯泡电阻", "subject": "物理"}).get_json()
    payload = {
        "title": "测量小灯泡电阻",
        "subject": "物理",
        "description": rec["description"],
        "procedure": rec["procedure"],
        "equipment": rec["equipment"],
        "checkpoints": rec["checkpoints"],
        "danger_rules": rec["danger_rules"],
        "record_template": rec["record_template"],
    }
    r = teacher.post("/api/teacher/experiments", json=payload)
    assert r.status_code == 201, r.get_json()
    exp = r.get_json()["experiment"]
    assert len(exp["record_template"]) == len(rec["record_template"])
    assert len(exp["checkpoints"]) == len(rec["checkpoints"])
    assert len(exp["equipment"]) == len(rec["equipment"])
    # 存进去的字段仍然是可用的归一化结构（id 唯一、type 合法）
    ids = [f["id"] for f in exp["record_template"]]
    assert len(ids) == len(set(ids))
    assert all(f["type"] in services_records.FIELD_TYPES for f in exp["record_template"])
    eq_ids = [i["id"] for i in exp["equipment"]]
    assert len(eq_ids) == len(set(eq_ids))
