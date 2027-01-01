"""中职专业课 · 专业档案（提示词按「选中课程的专业」自动适配的唯一事实源）。

★★ 为什么要有这一层

  `prompt_baseline` 里的提示词是**平台级模板**，一份系统提示词要服务全校
  所有专业。过去术语表与例句都写死机械专业（`_GLOSSARY_MECH`：
  屈服强度、三视图、剖视图……），非机械课程拿到的就是一份「机械教研员」
  的提示词：术语表对不上、举例跑题，模型还会把机械术语往别的专业上套。

  所以把「专业差异」从模板正文里拆出来，集中到本模块：

    · 专业档案（术语表、易混概念、典型误区、等价写法、典型知识点）；
    · 按**选中课程的所属专业**（`Course.major.name` / 课程名 / 专业名）匹配档案；
    · 匹配不到时回落「通用中职专业课」档案 —— 只给跨专业通用的规范，
      绝不把机械术语补给其它专业。

★ 模板正文里只写 `{{major_*}}` 占位符；渲染时由 `prompts` 注入本模块给出的值。
  新增专业只改这里一处，不要再去改 prompt_baseline 的正文。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

logger = logging.getLogger(__name__)


# ══════════════════════════════════════════════════════════════
#  通用规范（所有专业共用；也是模板的兜底 glossary）
# ══════════════════════════════════════════════════════════════

#: 跨专业通用的术语规范。
#: ★ 每条都要写成「是什么 / 该怎么写」，且长度 >= 10 字——模板回归会校验。
#: ★ 这里**不能**出现机械专属词，否则非机械课程又会被机械场景污染。
GENERAL_GLOSSARY: dict[str, str] = {
    "专业术语": "必须与教材和现行国家标准保持一致，不得自行替换为近义词或臆造简称",
    "计量单位": "采用法定计量单位符号，数值与单位之间留一个空格，单位不得省略或改写",
    "数值精度": "数值、有效位数、量程必须照原文，不得四舍五入、补零或擅自换单位",
    "型号代号": "型号、牌号、标准号、代号按原文逐字符照抄，不得简写或改动年份",
    "公式符号": "公式符号与上下标须与教材一致，首次出现应说明各符号含义与单位",
    "全半角规范": "中文用全角标点、数字与公式用半角；公式内部不得混入中文标点",
}


# ══════════════════════════════════════════════════════════════
#  专业档案
# ══════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class MajorProfile:
    """一个专业大类（或通用兜底）的提示词适配档案。"""

    key: str
    #: 展示用专业大类名（如「机械制造类」）；通用兜底为「中职专业课」
    label: str
    #: 命中该档案的专业名 / 课程名 / 课程编码关键词（不区分大小写）
    keywords: tuple[str, ...]
    #: 术语表：易错词 → 正确写法（值必须 >= 10 字，见 verify）
    glossary: dict[str, str]
    #: 难度校准用的「易混概念」例句，如「屈服强度 vs 屈服极限」
    trap_examples: str
    #: 干扰项设计用的「学生误区」例句
    misconception_examples: str
    #: 填空等价判定用的「等价写法」例句
    equiv_examples: str
    #: 原文修订用的「术语口径」例句
    term_examples: str
    #: 知识卡命名用的「典型知识点」例句
    topic_example: str


#: 通用兜底档案：匹配不到具体专业时使用。
#: ★ 它必须**保持中性**：给出的是所有专业课都成立的约束，而不是某个专业的术语。
GENERAL_PROFILE = MajorProfile(
    key="general",
    label="中职专业课",
    keywords=(),
    glossary=dict(GENERAL_GLOSSARY),
    trap_examples="本课程中名称相近、容易混淆的两个概念",
    misconception_examples="「把相近概念张冠李戴」「漏掉单位换算或忽略题干条件」",
    equiv_examples="同一术语的规范全称与通用简称（教学口径内）",
    term_examples="「专业术语」不能替换成口语化的近义词",
    topic_example="典型工作任务",
)


PROFILES: tuple[MajorProfile, ...] = (
    MajorProfile(
        key="mechanical",
        label="机械制造类",
        keywords=(
            "机械", "机电", "数控", "模具", "零件", "制图", "制造", "工程材料",
            "jxjc", "jxzt", "jxzz", "ljcl",
        ),
        glossary={
            "屈服强度": "材料开始产生明显塑性变形时的应力，符号 ReL；不得写作「屈服极限」",
            "抗拉强度": "材料拉断前承受的最大应力，符号 Rm；不得写作「抗弯强度」",
            "硬度": "材料抵抗局部塑性变形的能力；布氏 HBW、洛氏 HRC 不可混用",
            "三视图": "主视图、俯视图、左视图；不得写作「正视图/上视图/侧视图」",
            "剖视图": "用剖切面假想剖开零件后画出的视图；与「断面图」不是一回事",
            "尺寸公差": "允许尺寸的变动量；与「偏差」（代数差）严格区分",
            "配合": "基本尺寸相同的孔与轴的公差带之间的关系；间隙/过渡/过盈三种",
        },
        trap_examples="「屈服强度 vs 屈服极限」「剖视图 vs 断面图」",
        misconception_examples="「把抗拉强度当成抗弯强度」「漏了单位换算 mm→m」",
        equiv_examples="屈服极限 ≡ ReL、三视图的主视图 ≡ 正视图（教学口径内）",
        term_examples="「抗拉强度」不能改成「拉伸强度」",
        topic_example="齿轮传动",
    ),
    MajorProfile(
        key="electrical",
        label="电子电气类",
        keywords=(
            "电工", "电子", "电气", "电路", "电力", "自动化", "工业机器人",
        ),
        glossary={
            "有效值": "交流电按热效应折算的等效直流值；不得写作「平均值」",
            "功率因数": "cosφ = P/S；与「效率」不是一回事",
            "基尔霍夫电流定律": "KCL，任一节点流入电流之和等于流出电流之和",
            "基尔霍夫电压定律": "KVL，任一闭合回路各段电压代数和为零",
            "三相四线制": "L1/L2/L3 + N；不得写作「三相三线」",
            "安全电压": "我国规定安全电压等级额定值不超过 42V；潮湿场所须更低",
        },
        trap_examples="「有效值 vs 最大值」「功率因数 vs 效率」",
        misconception_examples="「把有功功率当成视在功率」「把线电压当成相电压」",
        equiv_examples="有效值 ≡ RMS、KCL ≡ 基尔霍夫电流定律",
        term_examples="「基尔霍夫电流定律」不能简写成「基尔霍夫定律」",
        topic_example="三相异步电动机",
    ),
    MajorProfile(
        key="automotive",
        label="汽车运用与维修类",
        keywords=("汽车", "汽修", "车辆工程", "新能源汽车"),
        glossary={
            "压缩比": "气缸总容积与燃烧室容积之比；不得与「膨胀比」混用",
            "空燃比": "混合气中空气质量与燃油质量之比；理论空燃比约为 14.7:1",
            "四冲程": "进气、压缩、做功、排气四个行程；不得漏写或颠倒顺序",
            "点火提前角": "火花塞点火时刻到活塞到达上止点之间的曲轴转角",
            "制动防抱死系统": "ABS，防止制动时车轮抱死；不能写成「防滑系统」",
        },
        trap_examples="「压缩比 vs 膨胀比」「空燃比 vs 过量空气系数」",
        misconception_examples="「把活塞行程当成曲轴半径」「把理论空燃比记成 12:1」",
        equiv_examples="ABS ≡ 制动防抱死系统、ECU ≡ 电子控制单元",
        term_examples="「制动」不能写成「刹车」",
        topic_example="汽油发动机",
    ),
    MajorProfile(
        key="computer",
        label="计算机类",
        keywords=(
            "计算机", "信息技术", "网络技术", "软件", "数字媒体", "平面设计",
            "网页", "数据库", "计算机网络",
        ),
        glossary={
            "IP 地址": "网络中主机的逻辑地址，IPv4 为 32 位、IPv6 为 128 位",
            "子网掩码": "用于区分 IP 地址中网络号与主机号的 32 位二进制数",
            "数据库": "按一定结构组织存储的数据集合；关系型数据库以二维表存储",
            "算法": "解决问题的有限个明确步骤；具有有穷性、确定性和可行性",
            "面向对象": "以类与对象为核心的程序设计方法，具有封装、继承、多态",
            "操作系统": "管理软硬件资源并为用户提供交互接口的系统软件",
        },
        trap_examples="「进程 vs 线程」「栈 vs 队列」",
        misconception_examples="「把十进制直接当二进制」「把赋值号 = 当成判断相等」",
        equiv_examples="LAN ≡ 局域网、OS ≡ 操作系统",
        term_examples="「域名」不能写成「网址」",
        topic_example="数据结构",
    ),
    MajorProfile(
        key="accounting",
        label="财务会计类",
        keywords=("会计", "财会", "财务", "出纳", "税务", "审计"),
        glossary={
            "资产": "过去的交易或事项形成的、企业拥有或控制、预期带来经济利益的资源",
            "负债": "过去的交易或事项形成的、预期导致经济利益流出企业的现时义务",
            "借贷记账法": "以「有借必有贷、借贷必相等」为记账规则的复式记账法",
            "权责发生制": "当期已实现的收入和已发生的费用均计入当期，不论款项是否收付",
            "资产负债表": "反映企业某一特定日期财务状况的静态报表",
            "增值税": "以商品或服务在流转过程中产生的增值额为计税依据的流转税",
        },
        trap_examples="「资产 vs 费用」「应收账款 vs 预付账款」",
        misconception_examples="「把借方一律当成增加」「把增值税计入营业外收入」",
        equiv_examples="「应收账款」≡「应收款」（教学口径内）",
        term_examples="「主营业务收入」不能写成「营业收入」",
        topic_example="会计凭证",
    ),
    MajorProfile(
        key="ecommerce",
        label="电子商务类",
        keywords=("电子商务", "电商", "市场营销", "商贸", "物流", "直播电商"),
        glossary={
            "B2B": "企业与企业之间的电子商务模式，交易双方均为企业",
            "B2C": "企业与消费者之间的电子商务模式，如网上商城零售",
            "O2O": "线上到线下的电子商务模式，线上成交并引流至线下体验",
            "SKU": "库存量单位，用于唯一标识某一种规格的商品",
            "客单价": "平均每位成交客户的消费金额，等于销售额除以成交客户数",
            "电子商务": "以信息网络技术为手段、以商品交换为中心的商务活动",
        },
        trap_examples="「B2B vs B2C」「转化率 vs 复购率」",
        misconception_examples="「把浏览量当成访客数」「把成交总额 GMV 当成实际营收」",
        equiv_examples="B2C ≡ 企业对消费者、SKU ≡ 库存量单位",
        term_examples="「电子商务」不能简写成「商务」",
        topic_example="网店运营",
    ),
    MajorProfile(
        key="construction",
        label="土木建筑类",
        keywords=("建筑", "土木", "施工", "工程造价", "工程管理", "给排水"),
        glossary={
            "混凝土强度等级": "按立方体抗压强度标准值划分，C30 表示标准值 30 MPa",
            "钢筋保护层": "最外层钢筋外边缘至混凝土表面的距离，不得写成「垫层厚度」",
            "荷载": "结构或构件所受的外力作用，分为永久荷载与可变荷载",
            "施工组织设计": "指导施工全过程的技术经济文件，含进度、方案与平面布置",
        },
        trap_examples="「强度 vs 刚度」「荷载 vs 内力」",
        misconception_examples="「把荷载当成内力」「把强度等级与水泥标号混为一谈」",
        equiv_examples="混凝土强度等级 C30 ≡ 立方体抗压强度标准值 30 MPa",
        term_examples="「钢筋混凝土」不能简写成「砼构件」",
        topic_example="钢筋混凝土结构",
    ),
)

#: 关键词 → 档案索引。匹配时按关键词长度加权，避免「电子」这类短词
#: 盖过更具体的专业名。
_BY_KEY: dict[str, MajorProfile] = {p.key: p for p in PROFILES}
_BY_KEY[GENERAL_PROFILE.key] = GENERAL_PROFILE


# ══════════════════════════════════════════════════════════════
#  匹配
# ══════════════════════════════════════════════════════════════


def _looks_like_course_code(value: str) -> bool:
    """课程编码形态：纯 ASCII 字母数字/下划线/短横线（如 JXJC、JXZT）。"""
    return bool(value) and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", value))


def match_profile(*texts: str | None) -> tuple[MajorProfile, bool]:
    """按专业名 / 课程名 / 编码匹配档案。返回 `(档案, 是否命中具体专业)`。

    ★ 命中规则：关键词出现在任一文本中（不区分大小写），按关键词长度累加得分，
      取最高分；全部不命中返回 `GENERAL_PROFILE` 且 `matched=False`。
    """
    hay = " ".join(str(t or "") for t in texts if t).strip().lower()
    if not hay:
        return GENERAL_PROFILE, False

    best: MajorProfile | None = None
    best_score = 0
    for profile in PROFILES:
        score = sum(len(k) for k in profile.keywords if k.lower() in hay)
        if score > best_score:
            best = profile
            best_score = score
    if best is None:
        return GENERAL_PROFILE, False
    return best, True


@dataclass(frozen=True)
class CourseContext:
    """一次 AI 调用所属课程 / 专业上下文。"""

    course_name: str = ""
    course_code: str = ""
    major_name: str = ""
    profile: MajorProfile = field(default=GENERAL_PROFILE)
    matched: bool = False
    #: 上下文来源：`payload` / `db` / `explicit` / `fallback`（排障用）
    source: str = "fallback"

    def prompt_vars(self) -> dict[str, Any]:
        """渲染提示词用的变量表（缺省值全部中性，不给机械术语）。"""
        profile = self.profile
        major = self.major_name or profile.label
        course = self.course_name or self.course_code or major
        return {
            "subject": course,
            "course_name": course,
            "course_code": self.course_code,
            "major_name": major,
            "major_domain": profile.label if profile.key != "general" else major,
            "glossary": dict(profile.glossary),
            "major_trap_examples": profile.trap_examples,
            "major_misconception_examples": profile.misconception_examples,
            "major_equiv_examples": profile.equiv_examples,
            "major_term_examples": profile.term_examples,
            "major_topic_example": profile.topic_example,
        }


#: 没有任何课程上下文时的兜底（通用中职专业课）。
DEFAULT_CONTEXT = CourseContext()


def _lookup_course(
    *, org_id: int | None, subject: str = "", course_code: str = "",
    course_name: str = "",
):
    """按编码/名称查 `Course`（带 `major`）。查不到或库不可用返回 None。

    ★ 任何异常都吞掉并记 debug：提示词渲染不能因为教学上下文缺失就 500，
      拿不到就回落通用档案。
    """
    try:
        from django.db.models import Q
        from apps.knowledge.models import Course

        qs = Course.objects.filter(deleted_at__isnull=True)
        if org_id:
            qs = qs.filter(Q(org_id=org_id) | Q(org_id__isnull=True))

        def _first(cond) -> Any:
            row = qs.filter(cond).select_related("major").first()
            return row

        code_hint = course_code or (subject if _looks_like_course_code(subject) else "")
        if code_hint:
            row = _first(Q(code__iexact=code_hint))
            if row is not None:
                return row
        for name_hint in (course_name, subject):
            if name_hint and not _looks_like_course_code(name_hint):
                row = _first(Q(name=name_hint))
                if row is not None:
                    return row
        return None
    except Exception as exc:  # noqa: BLE001 - 上下文缺失不得中断调用
        logger.debug("专业上下文查库失败：%s", exc)
        return None


def resolve_course_context(
    *,
    org_id: int | None = None,
    subject: str = "",
    course_code: str = "",
    course_name: str = "",
    major_name: str = "",
) -> CourseContext:
    """解析「选中课程 → 所属专业 → 专业档案」。

    优先级：
      1. 显式 `major_name`（调用方已经知道专业）；
      2. `subject` / `course_code` / `course_name` 查 `Course` 得到 `major.name`；
      3. 查不到时用这些文本本身做关键词匹配；
      4. 都不中 → 通用档案（`major_name` 仍保留原值，供提示词体现专业名）。
    """
    subject = (subject or "").strip()
    course_code = (course_code or "").strip()
    course_name = (course_name or "").strip()
    major_name = (major_name or "").strip()

    if major_name:
        profile, matched = match_profile(major_name)
        return CourseContext(
            course_name=course_name or subject,
            course_code=course_code,
            major_name=major_name,
            profile=profile,
            matched=matched,
            source="explicit",
        )

    row = _lookup_course(
        org_id=org_id, subject=subject, course_code=course_code,
        course_name=course_name,
    )
    if row is not None:
        db_major = (getattr(getattr(row, "major", None), "name", "") or "").strip()
        db_course_name = (getattr(row, "name", "") or "").strip()
        db_code = (getattr(row, "code", "") or "").strip()
        if db_major:
            profile, matched = match_profile(db_major)
        else:
            profile, matched = match_profile(db_course_name, db_code, subject)
        return CourseContext(
            course_name=db_course_name or course_name or subject,
            course_code=db_code or course_code,
            major_name=db_major,
            profile=profile,
            matched=matched,
            source="db",
        )

    texts = [course_name, subject, course_code]
    profile, matched = match_profile(*texts)
    # 没有课程名时，把非编码形态的 subject 当作课程名（如「电子商务基础」）
    resolved_name = course_name or (subject if subject and not _looks_like_course_code(subject) else "")
    resolved_code = course_code or (subject if subject and _looks_like_course_code(subject) else "")
    return CourseContext(
        course_name=resolved_name,
        course_code=resolved_code,
        major_name="",
        profile=profile,
        matched=matched,
        source="payload" if (subject or course_code or course_name) else "fallback",
    )


def course_context_for_request(req, *, org_id: int | None = None) -> CourseContext:
    """从 `AIRequest` 的脱敏载荷里提取课程线索并解析专业档案。

    线索键（按优先级）：`payload.subject`、`course_code`、`course_name`、
    `subject`、`major_name`。这些键都是非 PII 的教学元信息，不会因脱敏丢失。
    """
    payload = getattr(req, "payload", None)
    data = getattr(payload, "data", None) or {}
    if not isinstance(data, Mapping):
        data = {}
    subject = getattr(payload, "subject", None) or ""
    return resolve_course_context(
        org_id=org_id,
        subject=str(subject or data.get("course_code") or data.get("subject") or ""),
        course_code=str(data.get("course_code") or ""),
        course_name=str(data.get("course_name") or ""),
        major_name=str(data.get("major_name") or ""),
    )


def course_context_for_payload(
    payload_data: Mapping[str, Any] | None, *,
    subject: str = "",
    org_id: int | None = None,
) -> CourseContext:
    """给「只有 payload dict」的预览/体检路径用（如 ingest 训练页）。"""
    data = payload_data or {}
    return resolve_course_context(
        org_id=org_id,
        subject=str(subject or data.get("course_code") or data.get("subject") or ""),
        course_code=str(data.get("course_code") or ""),
        course_name=str(data.get("course_name") or ""),
        major_name=str(data.get("major_name") or ""),
    )
