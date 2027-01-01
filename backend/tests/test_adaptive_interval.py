"""上传间隔自适应：CPU 算力不够时，让全班一起放慢，而不是丢一部分人的帧。

为什么这条必须存在：
  教师在 i5-13500H 这类机器上开 40 人班，1.5 秒一帧 = 26.7 帧/秒，
  而 8 路 CPU 推理只能做到 5~9 帧/秒。差的那部分如果靠「拒绝」消化，
  结果是随机一半学生一直拿不到判定 —— 学生体感是「AI 不理我」，
  而且谁被丢是随机的，不公平。

  正确做法是把所有人的间隔一起放宽到刚好算得过来：
      新间隔 = 在线人数 ÷ 实测 fps
  这样每个人都会被判定，只是刷新慢一些。这是「一个班」场景下的关键取舍。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.api.student import _adaptive_interval  # noqa: E402
from server import infer_queue as iq  # noqa: E402


class _FakeSnap:
    def __init__(self, fps: float, computing: int, queued: int):
        self._d = {"fps": fps, "computing": computing, "queued": queued}

    def snapshot(self):
        return self._d


def _patch(monkeypatch, fps, computing, queued):
    monkeypatch.setattr(iq, "queue", lambda: _FakeSnap(fps, computing, queued))


def test_no_pressure_keeps_base(monkeypatch):
    """队列空（没人上传）时不许乱调，保持配置值。"""
    _patch(monkeypatch, fps=0.0, computing=0, queued=0)
    assert _adaptive_interval(1500) == 1500


def test_enough_capacity_keeps_base(monkeypatch):
    """算力够（需要的间隔 ≤ base×1.15）时不动，避免抖动。"""
    # 10 人在算、8fps → 需要 1250ms，小于 1500×1.15
    _patch(monkeypatch, fps=8.0, computing=10, queued=0)
    assert _adaptive_interval(1500) == 1500


def test_overloaded_widens_interval(monkeypatch):
    """算不过来时按「人数 ÷ fps」放宽，且不缩回 base 以下。"""
    # 40 人、5fps → 需要 8000ms，被上限截到 4000
    _patch(monkeypatch, fps=5.0, computing=8, queued=32)
    monkeypatch.setenv("UPLOAD_INTERVAL_MAX_MS", "4000")
    assert _adaptive_interval(1500) == 4000

    # 12 人、5fps → 2400ms，不触上限
    _patch(monkeypatch, fps=5.0, computing=12, queued=0)
    assert _adaptive_interval(1500) == 2400


def test_never_below_base(monkeypatch):
    """无论算出什么，都不许比配置的 base 更激进（那只会更堵）。"""
    _patch(monkeypatch, fps=100.0, computing=40, queued=40)
    assert _adaptive_interval(1500) >= 1500


def test_cap_is_respected(monkeypatch):
    """机器太弱时也要有上限，否则学生等 30 秒会直接放弃。"""
    _patch(monkeypatch, fps=1.0, computing=30, queued=10)
    monkeypatch.setenv("UPLOAD_INTERVAL_MAX_MS", "2500")
    assert _adaptive_interval(1500) == 2500
