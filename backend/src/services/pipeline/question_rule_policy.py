"""按问题类型选择回答规则块（A3，review-bcb6e37 授权）。

原则：
- 纯通用文本特征分类，**不读取题号（如 Q1/Q2）、不硬编码特定文档的字段名或目标短语**；
- `field_list` 与 `general` 画像保留与 v4 逐字节相同的第 10 条规则文本——已在 v4 通过的
  交付列表、字段清单与是/否判断题提示词完全不变，避免对正确题造成新增退化；
- 仅对两类明确的问题类型替换第 10 条规则：
  * `goal_single`（问某里程碑/目标「是什么」，不是要条目清单）：只答所问目标本身，
    不混入相邻阶段/版本目标与判据、不凑编号列表；参考信息未给出目标句时不拿其他阶段顶替；
  * `entity_acceptance`（点名某对象/编号问「验收要点/验收标准」）：只答该对象自身验收条款，
    排除其他编号阶段的设计状态/进度/日期；历史完成日期不得改写成未来截止期限。
- 外层模板 `KB_ANSWER_TEMPLATE` 常量不变，因此 `prompt_template_sha256` 在同批次所有
  Trace 间保持一致；实际命中的画像以 `question_rule_profile` 写入 `runtime_observed` 阶段。
"""

from __future__ import annotations

import re
from typing import Dict, Tuple

from src.services.pipeline.state import KB_ANSWER_TEMPLATE

PROFILE_FIELD_LIST = "field_list"
PROFILE_GOAL_SINGLE = "goal_single"
PROFILE_ENTITY_ACCEPTANCE = "entity_acceptance"
PROFILE_GENERAL = "general"

ALL_PROFILES = (
    PROFILE_FIELD_LIST,
    PROFILE_GOAL_SINGLE,
    PROFILE_ENTITY_ACCEPTANCE,
    PROFILE_GENERAL,
)


def _v4_rule10_text() -> str:
    start = KB_ANSWER_TEMPLATE.index("10. **字段/条目清单类回答")
    end = KB_ANSWER_TEMPLATE.index("\n\n对话历史:", start)
    return KB_ANSWER_TEMPLATE[start:end]


GOAL_SINGLE_RULE_BLOCK = """10. **目标/里程碑定位类问题的范围纪律**（问题在问某个里程碑或目标「是什么」，不是在要条目清单）：
   - 第一句直接回答所问目标或里程碑本身，完整写出该目标的核心表述并标注包含它的来源编号（如 [1]）。
   - 只有在确有必要时才补充**同一条来源中直接修饰该目标本身**的一句属性；除此之外不再展开，绝不把参考信息里其他版本、其他阶段、前置任务或相邻小节的目标、交付物、验收判据、「进入下一阶段/版本的证据」或「用户能够独立完成的事」并入回答。
   - 不使用编号列表凑项，不写「以上共 N 项」，不为了多引用来源而拼接非目标段落。
   - 若参考信息中没有直接写明所问目标/里程碑句子的来源，直接说明参考信息中未找到该目标的明确表述，禁止拿其他阶段、版本或任务名称顶替作答。"""


ENTITY_ACCEPTANCE_RULE_BLOCK = """10. **指定对象验收要点类问题的范围与日期纪律**（问题点名某任务/阶段编号并询问其验收要点或验收标准时）：
   - 只回答**问题所点名的那个编号/对象自身**的验收要点；每条要点后只标注**正文中直接写出该对象验收条款**的来源编号（如 [1]）。
   - 严格排除其他编号或相邻阶段的资料：参考信息中出现的问题未问及的其它阶段/任务编号、其设计边界或「仅设计/待复核/设计状态」、原型或夹具提交进度、「完成证据」列内容、前置依赖与下一阶段说明，**一律不写进回答、不列为条目，也绝不把其他行/其他编号的状态（如「设计待复核、仅涉及设计、未建表」）套到所问对象头上**。
   - 原文日期与进度角色必须原样保留：来源里的「某日：…已提交」是历史完成记录，不得改写为「某日 前提交」、截止期限或「完成证据需满足」；若该日期属于非所问对象的其他来源，连同该来源内容整体省略。
   - **输出边界**：只写一句简短主题句（可选）加验收要点列表；最后一条要点结束后**立即停止输出**，严禁追加任何「注：」「备注：」「附：」「说明：」段落或关于当前状态、完成证据、数据合规背景的后缀段。未直接写出所问对象验收要点的来源编号，一个也不要引用。不套用字段清单格式、不写「以上共 N 项」。"""


def classify_question_rule_profile(question: str) -> str:
    """基于问题文本特征的通用分类（不依赖题号或固定文档字段）。"""
    q = re.sub(r"\s+", " ", (question or "").strip())
    if not q:
        return PROFILE_GENERAL
    # 1) 字段/参数清单类：明确在问字段清单
    if "字段" in q and re.search(r"(哪些|包括|清单|列出|有哪)", q):
        return PROFILE_FIELD_LIST
    # 2) 验收要点/标准类：按指定对象范围回答
    if re.search(r"(验收要点|验收标准|验收判据|验收条件)", q):
        return PROFILE_ENTITY_ACCEPTANCE
    # 3) 单目标/里程碑定位类：问「…里程碑/目标 是什么」，且未要求列举清单
    if re.search(r"(里程碑|核心目标|产品目标)\s*是\s*什么", q) or re.search(r"什么是.{0,10}(里程碑|核心目标)", q):
        return PROFILE_GOAL_SINGLE
    return PROFILE_GENERAL


def get_question_rule_block(profile: str) -> str:
    if profile == PROFILE_GOAL_SINGLE:
        return GOAL_SINGLE_RULE_BLOCK
    if profile == PROFILE_ENTITY_ACCEPTANCE:
        return ENTITY_ACCEPTANCE_RULE_BLOCK
    # field_list 与 general 均保持 v4 第 10 条原文
    return _v4_rule10_text()


def rule_blocks_by_profile() -> Dict[str, str]:
    return {p: get_question_rule_block(p) for p in ALL_PROFILES}


def build_kb_answer_template(question: str) -> Tuple[str, str]:
    """返回 (替换第 10 条规则后的实际生效模板[保留占位符], profile)。

    在 `.format` 填入 history / context / question 之前计算，供 A1a 记录实际生效模板哈希。
    """
    profile = classify_question_rule_profile(question)
    block = get_question_rule_block(profile)
    v4_block = _v4_rule10_text()
    if block == v4_block:
        return KB_ANSWER_TEMPLATE, profile
    if v4_block not in KB_ANSWER_TEMPLATE:
        raise RuntimeError("KB_ANSWER_TEMPLATE 中未找到 v4 第 10 条规则文本，拒绝静默拼装错误提示")
    return KB_ANSWER_TEMPLATE.replace(v4_block, block, 1), profile


def build_kb_answer_prompt_with_meta(
    question: str, *, history: str, context: str
) -> Tuple[str, str, str]:
    """单次分类并渲染提示词，返回 (最终 prompt, 实际使用的 profile, 替换后生效模板原文)。"""
    template, profile = build_kb_answer_template(question)
    prompt = template.format(history=history, context=context, question=question)
    return prompt, profile, template


def build_kb_answer_prompt(question: str, *, history: str, context: str) -> Tuple[str, str]:
    """渲染 KB 回答提示词，返回 (prompt, profile)（与 build_kb_answer_prompt_with_meta 同一模板）。"""
    prompt, profile, _template = build_kb_answer_prompt_with_meta(
        question, history=history, context=context
    )
    return prompt, profile
