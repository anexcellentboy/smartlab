#!/usr/bin/env python3
"""导出 SciencePal 平台资产（agent 配置），并校验 skill 与代码契约一致。

为什么要这个脚本：agent 的 system_prompt 有三份可能存在的副本 ——
代码里的 `sciencepal_agent.SYSTEM_PROMPT`、平台上的 agent 配置、以及本目录
导出的 JSON。手抄必然漂移（「平台端格式变了、项目端解析不到」的经典故障）。
所以：**代码是唯一事实来源**，平台资产一律由本脚本生成，粘贴前先跑一遍。

用法：
    cd backend
    ./.venv/bin/python sciencepal/export_assets.py          # 生成 + 校验
    ./.venv/bin/python sciencepal/export_assets.py --check   # 只校验，不写文件

生成的 agent JSON 字段与平台 `GET /api/agents/{id}` 的返回保持一致，
方便对照粘贴，也便于以后出现管理接口时直接 PUT 上去。
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)

from server.sciencepal_agent import (  # noqa: E402
    AGENT_NAME,
    RESULT_SCHEMA,
    SYSTEM_PROMPT,
)

SKILL_DIR = os.path.join(HERE, "skills", "smartlab-experiment-design")
AGENT_FILE = os.path.join(HERE, f"agent.{AGENT_NAME}.json")

AGENT_DESCRIPTION = (
    "智能实验教学系统专用：一次推荐实验目标/说明、操作步骤、实验器材准备、"
    "查验点与危险红线、实验数据记录表，严格输出单个紧凑 JSON。"
)

# 五块内容 + 危险红线的键名，skill 与代码都要覆盖
REQUIRED_KEYS = ("objective", "description", "procedure", "equipment", "checkpoints",
                 "danger_rules", "record_template")


def build_agent() -> dict:
    return {
        "name": AGENT_NAME,
        "description": AGENT_DESCRIPTION,
        "system_prompt": SYSTEM_PROMPT,
        # 与平台返回的展示字段对齐，便于对照；上传时按控制台实际字段取舍
        "avatar": "lucide:Telescope",
        "avatar_color": "blue",
        "tags": ["实验教学", "备课", "查验点", "数据记录"],
        "configured_mcps": [],
        "custom_mcps": [],
    }


def check_consistency() -> list[str]:
    """校验：skill 与代码契约没有互相漂移。"""
    problems: list[str] = []
    skill_path = os.path.join(SKILL_DIR, "SKILL.md")
    if not os.path.isfile(skill_path):
        problems.append(f"缺少 skill 文件：{skill_path}")
        return problems
    skill = open(skill_path, encoding="utf-8").read()
    for key in REQUIRED_KEYS:
        if key not in skill:
            problems.append(f"SKILL.md 未提到字段 {key}")
        if key not in RESULT_SCHEMA:
            problems.append(f"RESULT_SCHEMA 未提到字段 {key}")
    # 关键约束：不许出现「要求模型调用工具/写文件」这类会让 agent 跑偏的表述
    for bad, variants in {
        "调用工具": ("不要调用工具",),
        "写文件": ("不要写文件", "不要创建或写入文件"),
    }.items():
        if not any(v in skill for v in variants) and not any(v in SYSTEM_PROMPT for v in variants):
            problems.append(f"skill / system_prompt 缺少「不要{bad}」约束")
    if "JSON" not in skill or "JSON" not in SYSTEM_PROMPT:
        problems.append("缺少 JSON 输出约束")
    return problems


def main() -> int:
    check_only = "--check" in sys.argv
    agent = build_agent()
    if not check_only:
        with open(AGENT_FILE, "w", encoding="utf-8") as fh:
            json.dump(agent, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        print(f"[sciencepal] 已生成 {os.path.relpath(AGENT_FILE, BACKEND)}")

    problems = check_consistency()
    if problems:
        print("[sciencepal] 契约不一致：")
        for p in problems:
            print("  -", p)
        return 1

    print(f"[sciencepal] agent={AGENT_NAME}")
    print(f"[sciencepal] system_prompt {len(SYSTEM_PROMPT)} 字符 · "
          f"skill {os.path.getsize(os.path.join(SKILL_DIR, 'SKILL.md'))} 字节 · 字段齐全")
    print("[sciencepal] 下一步：把生成的 system_prompt 粘贴到平台 Agent（见 docs/SciencePal_Agent.md）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
