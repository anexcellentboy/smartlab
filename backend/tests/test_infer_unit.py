"""单元测试：模型输出解析、查验点归一化、规则复盘、Hub 补发。"""
from __future__ import annotations

from server.infer import parse_model_output
from server.models import db  # noqa: F401
from server.services import _normalize_points


CP = [{"id": "cp_1"}, {"id": "cp_2"}]


def test_parse_clean_json():
    out = parse_model_output(
        '{"verdicts":[{"checkpoint_id":"cp_1","verdict":"pass","advice":"很好"}],'
        '"danger":false,"danger_level":"low","summary":"正常"}', CP)
    assert out.verdicts[0].verdict == "pass"
    assert out.danger is False


def test_parse_fenced_and_noisy():
    """小模型常见输出：```json 包裹 + 前后废话。"""
    text = '好的，判断如下：\n```json\n{"verdicts":[{"checkpoint_id":"cp_2","verdict":"失败","advice":"远离"}],' \
           '"danger":true,"danger_level":"high"}\n```\n以上。'
    out = parse_model_output(text, CP)
    assert out.verdicts[0].verdict == "warn"      # 非法枚举值 → 降级 warn，不炸
    assert out.danger is True                     # high 自动视为危险


def test_parse_unknown_checkpoint_dropped():
    out = parse_model_output('{"verdicts":[{"checkpoint_id":"cp_99","verdict":"fail"}]}', CP)
    assert out.verdicts == []


def test_parse_garbage_returns_empty_not_crash():
    out = parse_model_output("我无法判断", CP)
    assert out.verdicts == [] and out.danger is False


def test_normalize_points_fills_defaults():
    pts = _normalize_points([{"name": "读数", "criteria": "平视"}])
    assert pts[0]["id"] == "cp_1"
    assert pts[0]["danger"] == "low"
    assert pts[0]["category"] == "操作"


def test_normalize_points_keeps_ai_ids():
    pts = _normalize_points([{"id": "cp_7", "name": "x"}, {"id": "abc", "name": "y"}])
    assert [p["id"] for p in pts] == ["cp_7", "cp_abc"]
