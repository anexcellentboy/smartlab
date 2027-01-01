"""复盘生成的降级契约。

真实踩过的坑：复盘与画面判定共用同一个 `/chat/completions` 接口。
当引擎只做视觉判定时，`generate_review` 拿回的是判定 JSON 而不是复盘 Markdown，
而旧代码 `if llm_out:` 只要非空就拼进正文 —— 学生看到的复盘开头是
`{"verdicts":[{"checkpoint_id":"cp_1",...`，后面才是规则要点。

守三件事：
  1. 判定 JSON 必须被识别出来并丢弃
  2. 丢弃后必须回退到规则复盘（标题齐全，学生永远能看到可读的复盘）
  3. 真正的 Markdown 复盘要照常采用，不能矫枉过正
"""
from __future__ import annotations

from server import job_tasks


def test_rejects_verdict_json():
    """视觉判定接口返回的 JSON 不能当复盘正文。"""
    bad = ('{"verdicts":[{"checkpoint_id":"cp_1","verdict":"pass","reason":"ok",'
           '"advice":""}],"danger":false,"danger_level":"low","danger_msg":"",'
           '"call_teacher":false,"summary":"正常"}')
    assert job_tasks._looks_like_review(bad) is False


def test_rejects_other_json_shapes():
    assert job_tasks._looks_like_review("[1,2,3]") is False
    assert job_tasks._looks_like_review('{"error":"model not ready"}') is False
    assert job_tasks._looks_like_review("") is False
    assert job_tasks._looks_like_review(None) is False
    assert job_tasks._looks_like_review("太短") is False


def test_accepts_real_markdown_review():
    good = ("## 总体评价\n\n本次实验得分 **88** 分。操作整体规范，"
            "但在滴定读数环节出现了轻微偏差，建议下次注意视线与液面平齐。\n\n"
            "## 经验教训\n\n1. 读数时视线要与凹液面最低处平齐。\n")
    assert job_tasks._looks_like_review(good) is True


def test_rule_review_has_required_sections():
    """规则复盘必须包含两个固定标题：冒烟脚本与前端都依赖它们。"""
    import inspect
    src = inspect.getsource(job_tasks._rule_review)
    assert "查验点达成情况" in src
    assert "经验教训" in src
