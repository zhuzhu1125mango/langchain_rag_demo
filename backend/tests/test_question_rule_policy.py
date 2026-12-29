"""A3 按问题类型规则画像的纯通用回归测试（不读题号、不绑特定文档字段名）。"""
from __future__ import annotations

from pathlib import Path

from src.services.pipeline.question_rule_policy import (
    ALL_PROFILES,
    ENTITY_ACCEPTANCE_RULE_BLOCK,
    GOAL_SINGLE_RULE_BLOCK,
    build_kb_answer_prompt,
    classify_question_rule_profile,
    get_question_rule_block,
)
from src.services.pipeline.state import KB_ANSWER_TEMPLATE


def test_classifier_is_generic_and_type_driven():
    assert classify_question_rule_profile("某项服务 字段清单有哪些？") == "field_list"
    assert classify_question_rule_profile("配置参数 包括哪些字段？") == "field_list"
    assert classify_question_rule_profile("首个个人产品里程碑是什么？") == "goal_single"
    assert classify_question_rule_profile("本阶段的核心目标 是什么") == "goal_single"
    assert classify_question_rule_profile("P8-77 子模块的验收要点是什么？") == "entity_acceptance"
    assert classify_question_rule_profile("X 模块的验收标准") == "entity_acceptance"
    # 交付内容列举、是非判断、普通问答不进 goal_single/entity_acceptance
    assert classify_question_rule_profile("P8-01 数据接口需要交付哪些内容？") == "general"
    assert classify_question_rule_profile("记忆能否直接沿用共享命名空间？") == "general"
    assert classify_question_rule_profile("") == "general"


def test_classifier_source_contains_no_question_ids_or_doc_codes():
    src = Path(__file__).resolve().parents[1] / "src/services/pipeline/question_rule_policy.py"
    text = src.read_text(encoding="utf-8")
    code_only = "\n".join(line.split("#", 1)[0] for line in text.splitlines() if not line.strip().startswith('"'))
    for token in ('"Q1"', '"Q2"', '"Q3"', '"Q4"', '"Q5"', "P1-00", "P1-01", "P1-02", "P2a-01", "用一周真实随笔"):
        assert token not in code_only, token


def test_field_and_general_prompts_byte_identical_to_v4_template():
    for q in ["P8-01 数据接口需要交付哪些内容？", "某账本的最小字段包括哪些？", "记忆能否沿用共享空间？"]:
        prompt, profile = build_kb_answer_prompt(q, history="H", context="C")
        expected = KB_ANSWER_TEMPLATE.format(history="H", context="C", question=q)
        assert prompt == expected
        assert profile in ("field_list", "general")
        assert get_question_rule_block(profile) == get_question_rule_block("field_list")


def test_goal_single_and_entity_acceptance_replace_only_rule10():
    for q, profile, block, must_have, must_not in [
        (
            "首个个人产品里程碑是什么？",
            "goal_single",
            GOAL_SINGLE_RULE_BLOCK,
            "第一句直接回答所问目标或里程碑本身",
            ["不使用编号列表凑项", "把参考信息里其他版本"],
        ),
        (
            "P8-02 页面的验收要点是什么？",
            "entity_acceptance",
            ENTITY_ACCEPTANCE_RULE_BLOCK,
            "原文日期与进度角色必须原样保留",
            ["必须原样保留"],
        ),
    ]:
        prompt, got_profile = build_kb_answer_prompt(q, history="H", context="C")
        assert got_profile == profile
        assert block in prompt
        # 不携带字段清单规则里的「逐条列出全部字段」引导
        assert "逐条列出参考信息中当前问题所指条款名下的全部字段" not in prompt
        assert must_have in prompt
        for needle in must_not:
            assert needle in block
        # 其余模板部分与基础模板一致（仅第 10 条被替换）
        base = KB_ANSWER_TEMPLATE.format(history="H", context="C", question=q)
        rule10_start = base.index("10. **")
        rule10_end = base.index("\n\n对话历史:")
        expected_prompt = base[:rule10_start] + block + base[rule10_end:]
        assert prompt == expected_prompt


def test_all_profiles_render_with_identical_outer_template_hash():
    import hashlib

    hashes = set()
    for p in ALL_PROFILES:
        assert get_question_rule_block(p)
    for q in ["最小字段包括哪些", "里程碑是什么", "验收要点是什么", "需要交付哪些"]:
        _, _ = build_kb_answer_prompt(q, history="", context="ctx")
        hashes.add(hashlib.sha256(KB_ANSWER_TEMPLATE.encode("utf-8")).hexdigest())
    assert len(hashes) == 1
