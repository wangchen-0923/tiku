"""干扰项四规则（D5）· 单测 = 验收判据。

★ 本文件的样本表就是 23 号文档 P0-4 的验收口径：
  **注入 10 道含弱干扰项样本，检出 ≥8**，同时好题不能误报。

★ 为什么好题样本和弱题样本要写在一起：
  只测「能不能检出」的规则很容易写成「见谁都报」——
  那对老师毫无用处（1945 道题全亮红，他只会关掉提示）。
  误报率必须和检出率一起守。
"""

from __future__ import annotations

import pytest

from apps.questionbank.distractor import (
    RULE_ECHO,
    RULE_LENGTH,
    RULE_POLARITY,
    RULE_SENTINEL,
    check_distractors,
)


def _opts(*texts, correct_index: int = 0) -> list[dict]:
    labels = "ABCDEF"
    return [
        {
            "label": labels[i],
            "content_text": t,
            "is_correct": i == correct_index,
        }
        for i, t in enumerate(texts)
    ]


def _rules(**kw) -> set[str]:
    return {i["rule"] for i in check_distractors(**kw)}


# ══════════════════════════════════════════════════════════════
#  弱干扰项样本（10 道，期望检出 ≥ 8）
# ══════════════════════════════════════════════════════════════

#: `(说明, question_type, 题干, 选项, 期望命中的规则)`
WEAK_SAMPLES: list[tuple[str, str, str, list[dict], str]] = [
    (
        "送分项「以上都对」",
        "SINGLE_CHOICE",
        "关于齿轮传动的特点，下列说法正确的是？",
        _opts(
            "传动比准确", "能缓冲吸振", "制造精度要求高",
            "以上都对",
        ),
        RULE_SENTINEL,
    ),
    (
        "送分项「都不正确」",
        "SINGLE_CHOICE",
        "蜗杆传动的效率通常低于齿轮传动，原因是？",
        _opts(
            "滑动摩擦大", "散热条件差", "加工误差大", "都不正确",
        ),
        RULE_SENTINEL,
    ),
    (
        "正确答案在题干里被回显",
        "SINGLE_CHOICE",
        "螺纹连接的自锁条件是升角小于当量摩擦角，这属于哪种设计准则？",
        _opts(
            "升角小于当量摩擦角", "升角大于当量摩擦角",
            "与升角完全无关", "取决于螺母材料",
        ),
        RULE_ECHO,
    ),
    (
        "正确项明显比其他选项长",
        "SINGLE_CHOICE",
        "螺纹连接实现自锁的根本条件是？",
        _opts(
            "螺纹升角的正切值小于螺旋副的当量摩擦系数",
            "升角大于摩擦角", "与升角无关", "不确定",
        ),
        RULE_LENGTH,
    ),
    (
        "正确项明显比其他选项短",
        "SINGLE_CHOICE",
        "带传动中，用来缓和冲击、吸收振动的是什么？",
        _opts(
            "带", "带的弹性滑动与打滑现象在高速重载工况下会产生的影响",
            "带轮的材料与热处理工艺的选择依据",
            "张紧装置的安装位置与调整方法",
        ),
        RULE_LENGTH,
    ),
    (
        "干扰项全是否定说法（含「不」）",
        "SINGLE_CHOICE",
        "螺纹连接的自锁条件是？",
        _opts(
            "升角小于当量摩擦角", "升角不小于当量摩擦角",
            "与升角无关", "无法确定",
        ),
        RULE_POLARITY,
    ),
    (
        "干扰项全是否定说法（含「无关/不能」）",
        "SINGLE_CHOICE",
        "平键连接主要用来传递什么？",
        _opts(
            "转矩", "与转矩无关", "不能传递转矩", "无法判断",
        ),
        RULE_POLARITY,
    ),
    (
        "正确项否定、干扰项全肯定",
        "SINGLE_CHOICE",
        "关于齿轮传动，下列说法错误的是？",
        _opts(
            "传动比不准确", "传动比准确", "结构紧凑",
            "传动效率高",
        ),
        RULE_POLARITY,
    ),
    (
        "送分项 + 回显（复合）",
        "SINGLE_CHOICE",
        "齿轮传动的传动比等于两轮齿数之反比，这个结论？",
        _opts(
            "齿轮传动的传动比等于两轮齿数之反比",
            "齿数之比", "模数之比", "以上都对",
        ),
        RULE_SENTINEL,
    ),
    (
        "正确项超长 + 干扰项全否定",
        "SINGLE_CHOICE",
        "带传动中弹性滑动产生的主要原因是？",
        _opts(
            "带的弹性变形以及紧边与松边拉力差导致带与带轮之间产生相对滑动",
            "与拉力无关", "不存在这种现象", "无法判断",
        ),
        RULE_LENGTH,
    ),
]


@pytest.mark.parametrize(
    ("name", "qtype", "stem", "options", "expected"),
    WEAK_SAMPLES,
    ids=[s[0] for s in WEAK_SAMPLES],
)
def test_weak_sample_is_detected(name, qtype, stem, options, expected):
    rules = _rules(question_type=qtype, stem_text=stem, options=options)
    assert expected in rules, f"样本「{name}」应命中 {expected}，实际命中 {rules}"


def test_weak_sample_hit_rate_at_least_8_of_10():
    """★ 23 号文档 P0-4 的验收口径：检出 ≥ 8/10。"""
    hit = 0
    for _name, qtype, stem, options, expected in WEAK_SAMPLES:
        if expected in _rules(
            question_type=qtype, stem_text=stem, options=options
        ):
            hit += 1
    assert hit >= 8, f"10 道弱干扰项样本只检出 {hit} 道"


# ══════════════════════════════════════════════════════════════
#  好题样本（期望零误报）
# ══════════════════════════════════════════════════════════════

GOOD_SAMPLES: list[tuple[str, str, str, list[dict]]] = [
    (
        "结构对齐、同范畴、长度接近",
        "SINGLE_CHOICE",
        "螺纹连接的自锁条件是？",
        _opts(
            "升角小于当量摩擦角", "升角大于当量摩擦角",
            "升角等于当量摩擦角", "与升角无关",
        ),
    ),
    (
        "干扰项同主题、含常见迷思概念",
        "SINGLE_CHOICE",
        "平键连接中，键的截面尺寸按什么确定？",
        _opts(
            "轴的直径", "轮毂的长度", "传递的功率", "轴的材料",
        ),
    ),
    (
        "多选好题（一个正确项、三个结构对齐干扰项）",
        "MULTIPLE_CHOICE",
        "下列属于带传动优点的有？",
        _opts(
            "能缓冲吸振", "过载时打滑起保护作用",
            "传动比准确", "结构紧凑",
        ),
    ),
]


@pytest.mark.parametrize(
    ("name", "qtype", "stem", "options"),
    GOOD_SAMPLES,
    ids=[s[0] for s in GOOD_SAMPLES],
)
def test_good_sample_has_no_warning(name, qtype, stem, options):
    issues = check_distractors(
        question_type=qtype, stem_text=stem, options=options
    )
    assert issues == [], (
        f"好题「{name}」被误报："
        f"{[(i['rule'], i['message']) for i in issues]}"
    )


# ══════════════════════════════════════════════════════════════
#  边界
# ══════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "qtype", ["TRUE_FALSE", "FILL_BLANK", "SHORT_ANSWER", "CALCULATION"]
)
def test_non_choice_types_are_skipped(qtype):
    """非选择题没有「干扰项」这个概念，不该产出任何提示。

    ★ 判断题只有「正确/错误」两行，若对它跑极性规则，
      它 100% 会命中（「错误」含「不」的概率不低），
      于是每道判断题都亮一条提示 —— 老师第一件事就是把提示关掉。
    """
    issues = check_distractors(
        question_type=qtype,
        stem_text="螺纹连接的自锁条件是升角小于当量摩擦角。",
        options=_opts("正确", "错误"),
    )
    assert issues == []


def test_missing_correct_option_does_not_crash():
    """一道没标正确项的题不该让检查崩掉（那是答案校验的职责）。

    ★ 这里只断言「不抛异常且不报干扰项规则」——
      把它判成「干扰项质量差」会让老师去改选项，
      而真正的问题是「没标正确答案」，指错方向比不提示更糟。
    """
    issues = check_distractors(
        question_type="SINGLE_CHOICE",
        stem_text="螺纹连接的自锁条件是？",
        options=_opts("升角小于当量摩擦角", "升角大于当量摩擦角"),
    )
    assert all(i["rule"] == RULE_SENTINEL for i in issues)


def test_option_without_text_is_ignored():
    """空选项（纯图选项）不参与长度/极性比较。

    ★ F3 纯图题的选项 `content_text` 是空的，
      把空串算进中位数会把长度判据整个带偏。
    """
    issues = check_distractors(
        question_type="SINGLE_CHOICE",
        stem_text="下列三视图中，表达正确的是？",
        options=[
            {"label": "A", "content_text": "", "is_correct": True},
            {"label": "B", "content_text": "", "is_correct": False},
        ],
    )
    assert issues == []


# ══════════════════════════════════════════════════════════════
#  接口层：检测能力必须有调用方
# ══════════════════════════════════════════════════════════════


@pytest.mark.django_db
def test_detail_api_returns_quality_warnings():
    """★★ 只写检测函数、不接到任何界面，等于没做。

    这条断言守的是「详情接口真的把提示带出来了」。本项目已经出现过
    「后端四个动作齐全、前端零调用」的先例（配图确认），
    所以新增能力必须有一条断言证明它**能被看到**。
    """
    from rest_framework.test import APIClient

    from apps.accounts.models import Role, User
    from apps.knowledge.models import Course
    from apps.org.models import Org, OrgType
    from apps.questionbank.services import QuestionService

    org = Org.objects.create(name="ZFDIS 干扰项接口校", type=OrgType.SCHOOL)
    course = Course.objects.create(org=org, name="机械基础", code="JXJC")
    teacher = User.objects.create_user(
        username="dis-t1", password="x", org=org, role=Role.TEACHER,
    )

    q = QuestionService.create_question(
        org_id=org.id,
        course_id=course.id,
        question_type="SINGLE_CHOICE",
        stem_text="关于齿轮传动的特点，下列说法正确的是？",
        answer={"value": "A"},
        options=[
            {"label": "A", "content_text": "传动比准确", "is_correct": True},
            {"label": "B", "content_text": "能缓冲吸振", "is_correct": False},
            {"label": "C", "content_text": "制造精度要求高", "is_correct": False},
            {"label": "D", "content_text": "以上都对", "is_correct": False},
        ],
        check_duplicate=False,
        # ★ 归给这位教师（2026-11-22 起「只有创建者能读/改」）。
        #   无主题是「历史公共数据」，教师读详情会 403 —— 而这个用例
        #   要验的是 quality_warnings 有没有带出来。
        created_by_id=teacher.pk,
    )

    client = APIClient()
    client.force_authenticate(user=teacher)
    resp = client.get(f"/api/v1/questions/{q.id}/")

    assert resp.status_code == 200, resp.content
    warns = resp.json()["data"]["quality_warnings"]
    assert isinstance(warns, list) and warns, (
        "详情接口没带出 quality_warnings —— 检测函数写了也没人能看到"
    )
    assert warns[0]["rule"] == RULE_SENTINEL
    assert "D" in warns[0]["labels"]
