"""题目、选项、配图、题目关系 · 输入校验与输出序列化。

★ 职责边界（01 文档）：**只做形状校验与格式化**。
  业务规则（题型与选项数匹配、答案落在选项内、查重、状态流转）
  全在 `services.py`——放两份必然分叉。

★★ 两个刻意的取舍：

  1. **`answer` 的形状不在这里校验**。它随题型变化
     （单选是字符串、多选是列表、判断题是布尔、填空题是 `blanks` 数组），
     这套规则由 `QuestionService._validate_answer` 单点维护。
     在这里再写一遍，将来加题型时必然漏改一处。

  2. **写接口不收派生字段**（`stem_hash` / `difficulty_effective` /
     `status`）。它们由服务层算；收进来会让调用方以为可以绕过派生逻辑，
     而绕过的后果是「题目能被搜到但查重失效」这类隐性问题。
"""

from __future__ import annotations

from rest_framework import serializers

from apps.common.constants import SUB_QUESTION_MAX
from apps.common.mathtext import truncate_keep_math
from apps.common.serializers import ContentPermissionMixin
from apps.questionbank.models import (
    Question,
    QuestionImage,
    QuestionKnowledge,
    QuestionOption,
)

#: 挂图允许的挂载点。★ 单一事实源是 `FigureAttachPoint`（模型枚举），
#: 这里的白名单只是它在 DRF `ChoiceField` 里的投影 —— 手写一遍是为了
#: 「加挂点忘了改这里」时能一眼看出来（枚举加成员、校验不认，表现是
#: 「导入能挂 SUB_3、题库里审不了」）。
FIGURE_ATTACH_CHOICES: list[str] = [
    "STEM", "MATERIAL",
    *[f"OPTION_{c}" for c in "ABCDEFGH"],
    *[f"SUB_{i}" for i in range(1, SUB_QUESTION_MAX + 1)],
]


# ══════════════════════════════════════════════════════════════
#  输出
# ══════════════════════════════════════════════════════════════


class QuestionOptionSerializer(serializers.ModelSerializer):
    """选项输出。"""

    class Meta:
        model = QuestionOption
        fields = ["id", "label", "content_html", "content_text",
                  "sort_order", "is_correct", "image_asset_id"]


class QuestionKnowledgeSerializer(serializers.ModelSerializer):
    """题 → 知识点标注输出。"""

    node_name = serializers.CharField(
        source="knowledge_node.name", read_only=True, default="")
    node_code = serializers.CharField(
        source="knowledge_node.code", read_only=True, default="")

    class Meta:
        model = QuestionKnowledge
        fields = ["knowledge_node_id", "node_name", "node_code",
                  "weight", "is_primary", "source"]


class QuestionFigureSerializer(serializers.ModelSerializer):
    """配图输出。

    ★ 给的是 `asset_id` 而不是签名后的 URL：
      在序列化器里签名会让「一份 25 题的卷子」为每张图各签一次，
      既慢又容易把过期时间算错。前端拿 `asset_id` 去
      `/media/{id}/url/` 换即可（那里可以批量签）。

    ═════════ `content_url` 为什么由后端给，而不是前端拼 ═════════

    `asset_id` **只在机构内唯一**：A 校自己的 12 号图，和平台公共题引用的
    12 号图，是两个完全不同的文件。而前端 `figureImage.ts` 的缓存键就是
    请求 URL —— 前端自己拼 `assets/12/content/` 的话，先看本校题再打开
    公共题，第二张图会**命中第一张的缓存**，表现是「图显示了，但不是这张」。

    所以出图端点由后端决定：
      · 不在公共白名单 → `/media/assets/{id}/content/`（本机构口径）
      · 在公共白名单   → `/media/public-figures/{id}/content/`（跨机构口径）

    两个路径本身就是两个缓存键，串不了。前端只管照着取。

    ★ 白名单结果由 `QuestionDetailSerializer.to_representation()` **批量**
      算好后放进 `context["public_figure_ids"]`。这里绝不能单张去查库 ——
      一道 4 图的题配一个 20 题的详情列表，就是 80 条 SQL。
    """

    content_url = serializers.SerializerMethodField()

    class Meta:
        model = QuestionImage
        fields = ["id", "asset_id", "content_url", "attach_point",
                  "seq_in_question",
                  "caption", "figure_category", "description",
                  "review_status", "binding_confidence", "binding_method",
                  "quality_score", "quality_flags"]

    def get_content_url(self, obj: QuestionImage) -> str:
        public_ids = self.context.get("public_figure_ids") or set()
        if obj.asset_id in public_ids:
            return f"/api/v1/media/public-figures/{obj.asset_id}/content/"
        return f"/api/v1/media/assets/{obj.asset_id}/content/"


class QuestionListSerializer(ContentPermissionMixin, serializers.ModelSerializer):
    """列表用（**不含题干全文**）。

    ★ 题库列表可能有几千条，题干全文（每条约 100–500 字）
      会让响应体膨胀到几 MB。列表只给摘要，
      详情由 `QuestionDetailSerializer` 提供。
    """

    stem_preview = serializers.SerializerMethodField()
    #: ★ 完整题干。列表页要给**卡片视图**用（一道题在列表里就该是它考试时的样子）。
    #: 与 `stem_preview`（80 字摘要）并存不是重复：列表视图读 preview，
    #: 卡片视图读 stem，各有明确消费方。实测 20 条最长 142 字 ≈ 8.5 KB。
    stem = serializers.CharField(source="stem_text", read_only=True, default="")
    options = QuestionOptionSerializer(many=True, read_only=True)
    answer = serializers.CharField(
        source="answer_text", read_only=True, default="")
    knowledge = serializers.SerializerMethodField()
    #: 组过几份卷 / 考过几场 / 失分率。★ 由视图批量算好放进 context；
    #: 没传时返回 null（前端显示「—」），**不返回 0** —— 0 会被读成「没出过」。
    usage = serializers.SerializerMethodField()
    #: 题干提到图但一张配图都没有（会阻断定稿、进不了组卷池）
    missing_figure = serializers.SerializerMethodField()
    task_name = serializers.CharField(
        source="task.name", read_only=True, default="")
    #: 双轨（v2.0）：这张卡属于哪个库 / 是不是下载来的副本 / 来源题是否已更新
    bank_id = serializers.IntegerField(read_only=True, allow_null=True)
    bank_kind = serializers.CharField(
        source="bank.kind", read_only=True, default="")
    source_question_id = serializers.IntegerField(read_only=True, allow_null=True)
    source_drift = serializers.SerializerMethodField()

    tags = serializers.ListField(child=serializers.CharField(), read_only=True)
    is_starred = serializers.BooleanField(read_only=True)
    figures = serializers.SerializerMethodField()
    collections = serializers.SerializerMethodField()

    class Meta:
        model = Question
        fields = [
            "id", "uuid", "type", "subject", "grade_band",
            "stem_preview", "status", "source_type",
            # ★ A5 题卡：完整题干 / 选项 / 答案 / 知识点（卡片视图用）
            "stem", "options", "answer", "knowledge",
            # ★ A1 使用记录 + A4 缺图（视图批量算，见 `_usage_map`）
            "usage", "missing_figure",
            "difficulty_effective", "difficulty_band", "difficulty_source",
            "cognitive_level",
            "has_figure", "figure_count", "figures",
            "tags", "is_starred", "collections",
            # ★ 列表只给小问**数量**（一列，无 N+1）；小问内容在详情里。
            #   没有它，列表上「整题」与「独立题」长得完全一样。
            "sub_count",
            "answer_count", "correct_rate",
            "task_id", "task_name", "created_at",
            "bank_id", "bank_kind", "source_question_id", "source_drift",
            "option_layout",
            "figure_layout",
            # ★ 列表就要给：卡片上的「编辑」按钮据此显示/隐藏
            "can_edit",
        ]

    def get_figures(self, obj) -> list[dict]:
        """列表卡片缩略图：非选项图取前 4 张，并保留全部 OPTION_* 选项图。"""
        public_ids = self.context.get("public_figure_ids") or set()
        imgs = [
            img for img in obj.images.all()
            if getattr(img, "deleted_at", None) is None
        ]
        imgs.sort(key=lambda x: (x.seq_in_question, x.id))
        non_opt = [
            img for img in imgs
            if not str(img.attach_point or "").upper().startswith("OPTION_")
        ][:4]
        opt_imgs = [
            img for img in imgs
            if str(img.attach_point or "").upper().startswith("OPTION_")
        ]
        out = []
        for img in [*non_opt, *opt_imgs]:
            url = (
                f"/api/v1/media/public-figures/{img.asset_id}/content/"
                if img.asset_id in public_ids
                else f"/api/v1/media/assets/{img.asset_id}/content/"
            )
            out.append({
                "id": img.id,
                "asset_id": img.asset_id,
                "content_url": url,
                "attach_point": img.attach_point,
                "review_status": img.review_status,
            })
        return out

    def get_collections(self, obj) -> list[dict]:
        """该题所属题夹（由视图 prefetch）。"""
        col_map = self.context.get("collection_map")
        if col_map is not None:
            return col_map.get(obj.id, [])
        items = getattr(obj, "collection_items", None)
        if items is None:
            return []
        return [
            {"id": it.collection_id, "name": it.collection.name}
            for it in items.all()
            if getattr(it.collection, "deleted_at", None) is None
        ]

    def get_knowledge(self, obj) -> list[dict]:
        """最多 3 个知识点，主知识点在前。

        ★ 必须 `prefetch_related("knowledge_links__knowledge_node")`，
          否则每行一次查询（20 行 = 40 次）。视图已经 prefetch。
        """
        links = list(obj.knowledge_links.all())
        links.sort(key=lambda lk: (not lk.is_primary, -float(lk.weight or 0)))
        return [
            {"name": lk.knowledge_node.name, "is_primary": lk.is_primary}
            for lk in links[:3]
        ]

    def get_usage(self, obj) -> dict | None:
        """使用情况。

        ★ 三种情况不能混：
            有记录    → {"used_papers": 3, "exam_count": 2, "lost_rate": 0.62}
            组过没考  → {"used_papers": 2, "exam_count": 0, "lost_rate": None}
            **没算**  → None（视图没传 usage_map）
          最后一种返回 0 会让前端显示「没出过」，那是撒谎。
        """
        m = self.context.get("usage_map")
        if m is None:
            return None
        return m.get(obj.id) or {
            "used_papers": 0, "exam_count": 0, "lost_rate": None,
        }

    def get_missing_figure(self, obj) -> bool:
        """题干提到图但无配图。

        ★ 视图 annotate 了 `_has_img` 就用它（一次 SQL 覆盖整页）；
          没有注解（详情、单条）才退回实时查询 `referenced_figure_missing`。
        """
        from apps.questionbank.models import mentions_figure

        has_img = getattr(obj, "_has_img", None)
        if has_img is None:
            return obj.referenced_figure_missing
        return (not has_img) and mentions_figure(obj.stem_text)

    def get_source_drift(self, obj) -> bool:
        """来源公共题是否已更新（漂移角标的数据源）。

        ★ 只**提示**不自动同步：老师可能已经改过这道副本。
        ★ 判据是「来源题的 `updated_at` 与下载时记下的 `source_version` 不同」。
          解析失败（老数据/格式变了）时返回 False —— 宁可漏提示，
          也不要给一堆根本没动过的题打上「已更新」角标（那样角标会被无视）。
        """
        from datetime import datetime

        if not obj.source_question_id or not obj.source_version:
            return False
        src = getattr(obj, "source_question", None)
        if src is None:
            return False
        try:
            stamp = datetime.fromisoformat(obj.source_version)
        except (TypeError, ValueError):
            return False
        return bool(src.updated_at and src.updated_at != stamp)

    def get_stem_preview(self, obj) -> str:
        """题干摘要（80 字）。

        ★ 在 Python 里截而不是数据库 `Substr`：
          中文按字符截断才安全，SQL 的 `substr` 在某些后端按字节算，
          会把多字节字符切坏。
        ★ 公式同理：切在 `$\frac{1}{2}$` 中间会让前端拿到不配对的
          定界符，整段退化成字面文本。`truncate_keep_math` 会扩到公式末尾。
        """
        s = (obj.stem_text or "").strip()
        return truncate_keep_math(s, 80)


class QuestionDetailSerializer(ContentPermissionMixin, serializers.ModelSerializer):
    """详情（含题干、选项、知识点、配图）。"""

    options = QuestionOptionSerializer(many=True, read_only=True)
    knowledge_links = QuestionKnowledgeSerializer(many=True, read_only=True)
    figures = QuestionFigureSerializer(
        source="images", many=True, read_only=True)
    task_name = serializers.CharField(
        source="task.name", read_only=True, default="")
    quality_warnings = serializers.SerializerMethodField()
    # ★★ B 组（2026-11-04）：题组小题要带**材料**。
    #   以前详情只回 `stem_text`，而分析题的小题题干是「(1) 该传动机构
    #   是由带传动、___ 传动…」—— 老师点开这道题看不到材料，
    #   等于把一题多问拆成了没有上下文的碎句。
    #   ★ 只在**详情**里给：列表页只显示题干片段，逐行查组会 N+1。
    group = serializers.SerializerMethodField()
    figure_spec = serializers.SerializerMethodField()

    class Meta:
        model = Question
        fields = [
            "id", "uuid", "type", "subject", "grade_band",
            "course_id", "task_id", "task_name", "chapter_raw",
            "stem_html", "stem_text", "stem_hash",
            "options", "answer", "answer_text", "answer_count",
            # ★★ 整题（2026-11-07）：一道分析/计算/作图题 = 题干 + N 个小问。
            #   不加这两个字段，老师在题库里点开一道整题只能看到材料，
            #   看不到下挂的任何小问 —— 而这道题**确实**有小问，
            #   接口却一声不响地不返回（`verify_ingest_import.py` I9 实测）。
            "sub_questions", "sub_count",
            "explanation_html", "explanation_text",
            "difficulty_manual", "difficulty_ai", "difficulty_stat",
            "difficulty_effective", "difficulty_source", "difficulty_band",
            "cognitive_level",
            "has_figure", "figure_count", "figures",
            "quality_warnings",
            "knowledge_links",
            "correct_rate", "source_type", "source_ref", "figure_spec",
            "status", "ai_evidence",
            "group",
            "reviewed_at", "created_at", "updated_at",
            "tags", "is_starred", "option_layout", "figure_layout",
            # ★ 详情页的「编辑 / 撤回 / 删除」按钮都认这个字段
            "can_edit",
        ]

    def to_representation(self, instance):
        """先把「公共白名单」批量算好，再交给字段渲染。

        ★ 为什么在这里而不是 `__init__`：`__init__` 时 `instance`
          还没绑定（`many=True` 时更是拿不到每个对象）。
          `to_representation` 是父级先把结果算出来、再逐字段渲染的入口，
          此刻放 context 正好能让 nested 的 `figures` 读到。

        ★ 为什么不 try/except：白名单查询错了就是数据/代码有问题，
          吞掉会让**所有公共题的图静默退回老端点**（全校都看不到图，
          日志里一条错误都没有）。宁可 500。
        """
        from apps.media.services import MediaService

        asset_ids = [img.asset_id for img in instance.images.all()]
        self.context["public_figure_ids"] = (
            MediaService.public_figure_asset_ids(asset_ids)
        )
        return super().to_representation(instance)

    def get_figure_spec(self, obj) -> dict | None:
        """AI 声明或题干提及的配图需求（无需求返回 None）。"""
        ref = obj.source_ref or {}
        if not isinstance(ref, dict):
            return None
        spec = ref.get("figure_spec")
        return spec if isinstance(spec, dict) else None

    def get_group(self, obj) -> dict | None:
        """小题所属题组（材料 + 组内序号）。不是小题时返回 null。

        ★ 材料只读、**不拼进 `stem_text`**：前端要按「材料印一次 + 小问各一次」
          渲染；拼进去会让同一段材料在卷面上重复 N 遍，而且
          `stem_hash`（查重键）会跟着材料变，同一道小题换个组就被当成新题。
        """
        g = getattr(obj, "group", None)
        if g is None:
            return None
        return {
            "id": g.id,
            "kind": g.kind,
            "stem_text": g.stem_text,
            "stem_html": g.stem_html,
            "figure_asset_ids": list(g.figure_asset_ids or []),
            "seq": obj.group_seq or 0,
        }

    def get_quality_warnings(self, obj) -> list[dict]:
        """干扰项质量提示（D5）。空数组 = 没问题。

        ★ **不阻断**任何流程：这四条规则命中的是「可疑」而不是「错误」。
          数学题的「以上都不对」有时是唯一正确表述；正确项长一点常常
          是因为它要给出完整条件。阻断会逼老师去改本来正确的题。

        ★ 只在**详情**里算，列表不算：
          1945 道题每题跑一遍规则，列表接口会明显变慢，
          而列表页也没有地方显示它。
        """
        from apps.questionbank.distractor import check_distractors

        return check_distractors(
            question_type=obj.type,
            stem_text=obj.stem_text,
            options=[
                {
                    "label": o.label,
                    "content_text": o.content_text,
                    "is_correct": o.is_correct,
                }
                for o in obj.options.all()
            ],
        )


# ══════════════════════════════════════════════════════════════
#  输入
# ══════════════════════════════════════════════════════════════


class OptionInputSerializer(serializers.Serializer):
    """选项输入。"""

    label = serializers.CharField(max_length=4)
    content_text = serializers.CharField(
        allow_blank=True, required=False, default="")
    content_html = serializers.CharField(
        allow_blank=True, required=False, default="")
    image_asset_id = serializers.IntegerField(
        required=False, allow_null=True)


class QuestionCreateSerializer(serializers.Serializer):
    """创建题目输入。

    ★ 只做**形状**校验；题型与选项数的匹配、答案合法性、
      题干查重全在服务层。
    """

    course_id = serializers.IntegerField()
    question_type = serializers.CharField(max_length=30)
    stem_text = serializers.CharField()
    # ★ 整题化（2026-11-07）：带小问时父题答案由小问**派生**，不再传 `answer`。
    #   所以这里不能再用「必填」把它挡住 —— 那会让整题根本进不来。
    #   「两样都没给」的判据放在服务层（与「传了小问又传 answer 必须报错」
    #   成对），形状校验不放业务规则。
    answer = serializers.JSONField(required=False, default=dict)
    task_id = serializers.IntegerField(required=False, allow_null=True)
    options = OptionInputSerializer(many=True, required=False, default=list)
    #: 整题的小问（`[{no, qtype, stem_text, score, options, answer}]`）。
    #: ★ 只收形状，序号连续 / 题型白名单 / 答案合法性全在
    #:   `QuestionService._validate_sub_questions()` 一处。
    sub_questions = serializers.ListField(
        child=serializers.DictField(), required=False, default=list,
        help_text="整题的小问；给了它就不要传 answer（父题答案由小问派生）")
    #: ★ 2026-12-01 一题多知识点：`node_ids` 是这道题涉及的**全部**知识点
    #: （主 1 个 + 次 N 个）。四个选项分别考四个点时，四个都要挂上，
    #: 否则另外三个考点在学情里永远「0 题」。
    node_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list)
    #: 主知识点（决定这道题归哪一章）。不传取 `node_ids[0]`。
    primary_node_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1)
    explanation = serializers.CharField(
        allow_blank=True, required=False, default="")
    difficulty = serializers.FloatField(
        required=False, allow_null=True, min_value=1.0, max_value=5.0)
    cognitive_level = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=20,
        help_text="识记/理解/应用/分析；不传=未标注（NULL，不是默认档）")
    source_type = serializers.CharField(
        required=False, default="TEACHER_INPUT", max_length=30)
    source_ref = serializers.JSONField(required=False, default=dict)
    check_duplicate = serializers.BooleanField(required=False, default=True)
    tags = serializers.ListField(
        child=serializers.CharField(max_length=24), required=False, default=list)
    is_starred = serializers.BooleanField(required=False, default=False)
    option_layout = serializers.ChoiceField(
        choices=["", "1x4", "2x2", "1x1"], required=False, allow_blank=True, default="",
    )
    figure_layout = serializers.ChoiceField(
        choices=["", "below", "right", "grid2"], required=False, allow_blank=True, default="",
    )
    auto_approve = serializers.BooleanField(required=False, default=False)
    collection_id = serializers.IntegerField(required=False, allow_null=True)

    def validate_question_type(self, v: str) -> str:
        """只校验「是不是已知题型」。

        ★ 不校验「该题型需要几个选项」——那是业务规则。
          但「未知题型」是明显的调用方错误，早报比晚报好，
          而且报错信息能列出可选值。
        """
        from apps.common.constants import QuestionType

        if v not in {m.value for m in QuestionType}:
            raise serializers.ValidationError(
                f"未知题型 {v!r}，可选 "
                f"{sorted(m.value for m in QuestionType)}"
            )
        return v


class QuestionUpdateSerializer(serializers.Serializer):
    """更新题目输入（全字段可选，只传要改的）。"""

    stem_text = serializers.CharField(required=False)
    answer = serializers.JSONField(required=False)
    options = OptionInputSerializer(many=True, required=False)
    explanation = serializers.CharField(
        allow_blank=True, required=False)
    difficulty = serializers.FloatField(
        required=False, allow_null=True, min_value=1.0, max_value=5.0)
    cognitive_level = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=20)
    task_id = serializers.IntegerField(required=False, allow_null=True)
    #: ★ 全量替换：不在列表里的旧关联会被删除（取消勾选才真的生效）。
    node_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False)
    #: 主知识点；不传「保留原主」（不会被列表顺序悄悄改掉）。
    primary_node_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1)
    tags = serializers.ListField(
        child=serializers.CharField(max_length=24), required=False)
    sub_questions = serializers.ListField(
        child=serializers.DictField(), required=False)
    figure_order = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False)
    is_starred = serializers.BooleanField(required=False)
    option_layout = serializers.ChoiceField(
        choices=["", "1x4", "2x2", "1x1"], required=False, allow_blank=True,
    )
    figure_layout = serializers.ChoiceField(
        choices=["", "below", "right", "grid2"], required=False, allow_blank=True,
    )
    in_place = serializers.BooleanField(required=False, default=False)


class QuestionApproveSerializer(serializers.Serializer):
    """审核输入。"""

    action = serializers.ChoiceField(choices=["APPROVE", "REJECT"])
    reason = serializers.CharField(
        allow_blank=True, required=False, default="", max_length=500)


class QuestionDiscardSerializer(serializers.Serializer):
    """删除输入。"""

    reason = serializers.CharField(
        allow_blank=True, required=False, default="", max_length=500)


class QuestionReviseSerializer(serializers.Serializer):
    """撤回为草稿的输入。

    ★ 单独一个而不是复用 `QuestionDiscardSerializer`：两者语义不同
      （撤回是「我要改」，删除是「我不要了」），将来任一方的字段
      变化不该牵动另一方。
    """

    reason = serializers.CharField(
        allow_blank=True, required=False, default="", max_length=500)


class QuestionSubmitPublicSerializer(serializers.Serializer):
    """提交到公共库的输入（U13）。

    ★ 配图默认**一起带过去**（B4·方案三：后端把每张图的字节复制成
      平台机构自己的一份 asset）。所以这里不再有「提交就掉图」的路径。

    ★ `drop_figures` 现在是**逃生门**：只有老师明确「这题的图不方便共享」
      时才传 true。「静默丢图」仍然是最坏的处理方式，默认值必须保持 False。
    """

    note = serializers.CharField(
        allow_blank=True, required=False, default="", max_length=500,
        help_text="给平台审核员的说明",
    )
    drop_figures = serializers.BooleanField(
        required=False, default=False,
        help_text="明确不带配图提交（默认会把配图一起复制过去）",
    )


class PublicBatchReviewSerializer(serializers.Serializer):
    """批量审核公共题（U14）。

    ★ `max_length=50` 与服务的上限一致：批量审核是减速带而不是加速器，
      「一键通过 500 道」等于没审。
    """

    question_ids = serializers.ListField(
        child=serializers.IntegerField(), min_length=1, max_length=50)
    action = serializers.ChoiceField(choices=["APPROVE", "REJECT"])
    reason = serializers.CharField(
        allow_blank=True, required=False, default="", max_length=500)


class PublicDownloadSerializer(serializers.Serializer):
    """下载公共题到私有库（U15）。

    ★ `course_id` 必填：公共题的课程属于来源机构，必须由下载方指定
      本校的接收课程，否则副本会挂在别的机构的课程上
      （详见 `QuestionBankService.download_public`）。
    """

    course_id = serializers.IntegerField()
    task_id = serializers.IntegerField(required=False, allow_null=True)
    bank_id = serializers.IntegerField(required=False, allow_null=True)
    #: ★ 手动绑定知识点（2026-11-22 批次 B）。
    #:   **可以不给** —— 不给就下载成「待绑定」状态：
    #:   题在题库里、可编辑，但**不进组卷池**，首页会提示去绑。
    #:   给的话必须是所选课程下的节点 id，否则整笔 400。
    node_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True,
    )


class FigureConfirmSerializer(serializers.Serializer):
    """配图确认输入。

    ★ 六个动作的区别（写在这里，因为它们是**同一批字段的六种解释**）：

      | `CONFIRM`        | 就这张图，确认 |
      | `REJECT`         | 判定它不是配图（也过门禁） |
      | `REBIND`         | 改**归属**（属于另一道题） |
      | `RECROP`         | 改**裁切框**（内容不变、框变了） |
      | `MANUAL_CAPTURE` | 手动截图：换上一张新截的图 + 记框（要 `asset_id` + `crop`） |
      | `REPLACE`        | 换图：换成另一张已有图（要 `asset_id`） |

    ★ 后两个**同时完成确认**（`confirm_method` 记 `MANUAL_CAPTURE` / `REPLACE`）。
      不设「换完再点一次确认」：多一步的结果是老师换完就关页面，
      图停在 PENDING，题从此不可组卷，而界面上看不出异常。
    """

    action = serializers.ChoiceField(
        choices=[
            "CONFIRM", "REJECT", "REBIND", "RECROP",
            "MANUAL_CAPTURE", "REPLACE",
        ])
    #: `REBIND` 时指定归属到哪道题（缺省为当前题）
    question_id = serializers.IntegerField(required=False, allow_null=True)
    #: `RECROP` / `MANUAL_CAPTURE` 时的新裁切框（相对比例 0–1）
    crop = serializers.ListField(
        child=serializers.FloatField(), required=False,
        min_length=4, max_length=4)
    #: `MANUAL_CAPTURE` / `REPLACE` 时要换上的资源
    asset_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1)
    reason = serializers.CharField(
        allow_blank=True, required=False, default="", max_length=500)

    def validate_crop(self, v):
        if any(x < 0 or x > 1 for x in v):
            raise serializers.ValidationError(
                "裁切框坐标必须是 0–1 的相对比例（禁用像素）"
            )
        return v

    def validate(self, attrs):
        """把「动作要求哪个参数」这件事在入口处就判掉。

        ★ 不在 `handle_action` 里判：那里抛出的是
          `FIGURE.BATCH_CONFIRM_REJECTED`（400），而这是**参数缺失**
          （DRF 的 400，带字段名），前端能直接标在输入框上。
          两者混用会让前端只能弹一句「批量确认条件不满足」——
          而用户根本没在做批量确认。
        """
        action = attrs.get("action")
        if action == "MANUAL_CAPTURE":
            if not attrs.get("asset_id"):
                raise serializers.ValidationError(
                    {"asset_id": "手动截图必须指定截出来的资源"})
            if not attrs.get("crop"):
                raise serializers.ValidationError(
                    {"crop": "手动截图必须给出从原卷哪一块截的（相对比例 0–1）"})
        if action == "REPLACE" and not attrs.get("asset_id"):
            raise serializers.ValidationError(
                {"asset_id": "换图必须指定换成哪一张"})
        return attrs


class FigureAttachSerializer(serializers.Serializer):
    """给**已有**的题挂一张配图。

    ★ 为什么另开一个端点而不是复用建题：建题时挂图是
      `create_question(figures=[...])`，而老师在实际流程里更常遇到的是
      「这道题已经建好了，补一张图」—— 尤其是从 Word 导入丢掉图之后。
      没有这个端点，唯一的办法是删了重建，而重建会换掉题目 id，
      已经引用它的卷面、作答、错题本全部断链。
    """

    asset_id = serializers.IntegerField(min_value=1)
    attach_point = serializers.ChoiceField(
        # ★★ 2026-11-16：原来只有 10 个（STEM/MATERIAL/OPTION_A~H），
        #   而 `pipeline.move_figure` 早已允许 `SUB_1..SUB_12`（整题的小问图）。
        #   两处不一致的表现是「导入阶段能把图挂到第 3 问，入库后在题库里
        #   既挂不了也改不了」—— 而且那句注释还写着「与 move_figure 保持一致」，
        #   读代码的人会以为已经对齐了。
        #   现在两边都读 `SUB_QUESTION_MAX`，且**小问数**的校验在
        #   `QuestionService.attach_figure()` 里做（那里才有 question）。
        choices=FIGURE_ATTACH_CHOICES,
        required=False, default="STEM",
    )
    seq_in_question = serializers.IntegerField(
        required=False, default=1, min_value=1)
    caption = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=200)
    figure_category = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=20)
    #: 跨题借用：指回原题的那张 `QuestionImage`
    origin_image_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1)


class FigureBatchConfirmSerializer(serializers.Serializer):
    """批量确认输入。

    ★ `viewed_seconds` 允许缺省，且缺省时**不判**可疑速度。
      「没计时」与「看得很快」是两件事：写成 `False` 是静默降级，
      写成 `True` 是诬告。`confirm_evidence.viewed_seconds` 会留 `None`，
      让事后能看出「这一批没有计时依据」。
    """

    figure_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        min_length=1, max_length=50,
    )
    viewed_seconds = serializers.FloatField(
        required=False, allow_null=True, min_value=0.0, max_value=3600.0)
    reason = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=200)


# ══════════════════════════════════════════════════
#  难度快速打标（`P1-100b`）
# ══════════════════════════════════════════════════

# ══════════════════════════════════════════════════
#  知识点补标（15 文档 §六）
# ══════════════════════════════════════════════════

class SetPrimaryKnowledgeSerializer(serializers.Serializer):
    """补标输入：`{"knowledge_node_id": 12}`。

    ★ 只接受一个知识点 id —— 因为模型约束是「每题**有且仅有一个**
      主知识点」（`uq_question_primary_node`）。收一个列表会让
      「多选」这个动作在 API 层看起来合法，而库里存不下。
    """

    knowledge_node_id = serializers.IntegerField(min_value=1)
    #: 标注来源：`TEACHER`（人工）/ `AI`（预打标待确认）
    source = serializers.ChoiceField(
        choices=["TEACHER", "AI"], required=False, default="TEACHER",
    )
    #: AI 预打标的置信度（`source=AI` 时有意义）
    confidence = serializers.FloatField(
        required=False, allow_null=True, min_value=0.0, max_value=1.0,
    )


class GenerateExplanationSerializer(serializers.Serializer):
    """AI 生成解析的入参。

    ★ 默认 `apply=False`：先回给老师看，确认后再落库。
      解析是**要展示给学生看**的内容，让模型直接改进库风险太高
      （而且会覆盖掉老师可能已经改过的版本）。
    ★ `force=False`：已有解析时拒绝重新生成，避免白花 token。
    """

    apply = serializers.BooleanField(required=False, default=False)
    force = serializers.BooleanField(required=False, default=False)


class SetPrimaryKnowledgeBatchSerializer(serializers.Serializer):
    """批量补标输入：`{"knowledge_node_id": 12, "question_ids": [3, 4, 5]}`。

    ★★ 与单题版的区别只有一处：**一次给多道题**。
      知识点仍然只能是**一个** —— 模型约束是「每题有且仅有一个主知识点」，
      收一堆 `(题, 点)` 对会让「这批题挂到不同点」看起来合法，
      而那正是老师最容易标错的地方（批量场景下更该限制）。

    ★ 上限 200：老师一次勾几百道时，逐题写审计 + 逐题事务会明显变慢，
      而且**勾错了要回退也更疼**。超上限直接拒绝并告知数量，不静默截断。
    """

    knowledge_node_id = serializers.IntegerField(min_value=1)
    question_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False, max_length=200,
    )
    source = serializers.ChoiceField(
        choices=["TEACHER", "AI"], required=False, default="TEACHER",
    )


class QuestionKnowledgeQueueSerializer(serializers.ModelSerializer):
    """知识点补标队列项。

    ★★ 必须带**该题所在任务下的候选知识点**（`kp_options`）。
      老师要选的就是这几个 —— 让前端另外再请求一次
      「这个任务有哪些知识点」是每道题一次多余往返，
      而这一页的效率指标同样是「每题几次操作」。
    """

    stem_text = serializers.CharField(read_only=True)
    options = serializers.SerializerMethodField()
    task_name = serializers.CharField(
        source="task.name", read_only=True, default="")
    task_code = serializers.CharField(
        source="task.code", read_only=True, default="")
    kp_options = serializers.SerializerMethodField()
    current_primary = serializers.SerializerMethodField()

    class Meta:
        model = Question
        fields = [
            "id", "type", "subject", "status", "stem_text", "options",
            "task_id", "task_name", "task_code",
            "kp_options", "current_primary", "has_figure",
        ]

    def get_options(self, obj) -> list[dict]:
        out = []
        for o in obj.options.all():
            out.append({
                "label": o.label,
                "content_text": (o.content_text or "").strip(),
                "is_correct": bool(o.is_correct),
            })
        return out

    def _nodes_of_task(self, obj) -> list:
        """本题所在任务下的知识点（★ 按 `sort_order` —— 顺序稳定，
        老师的「按 1/2/3」才有固定含义）。"""
        from apps.knowledge.models import KnowledgeNode

        if not obj.task_id:
            return []
        return list(
            KnowledgeNode.objects.for_org(obj.org_id)
            .filter(task_id=obj.task_id).order_by("sort_order", "id")
        )

    def get_kp_options(self, obj) -> list[dict]:
        return [
            {"id": n.id, "code": n.code, "name": n.name}
            for n in self._nodes_of_task(obj)
        ]

    def get_current_primary(self, obj) -> dict | None:
        """当前主知识点（老师要看到「原来是哪个」）。"""
        for link in obj.knowledge_links.all():
            if link.is_primary:
                return {
                    "id": link.knowledge_node_id,
                    "code": getattr(link.knowledge_node, "code", ""),
                    "name": getattr(link.knowledge_node, "name", ""),
                    "source": link.source,
                }
        return None


class MarkDifficultySerializer(serializers.Serializer):
    """打标输入：`{"difficulty": 3}`。

    ★★ 只接受 **1–5 的整数**（设计文档 20 §二）。

      `difficulty_manual` 是整数列，而 `difficulty_effective` 是 `Decimal`
      —— 允许 2.5 会让「人工值」与「统计值」的精度语义混淆。

    ★ 上下界硬校验：难度是**等级**不是连续量，
      「3.7 分难」对教研没有意义。
    """

    difficulty = serializers.IntegerField(min_value=1, max_value=5)


class QuestionMarkSerializer(serializers.ModelSerializer):
    """打标页用（**含完整题干与选项**）。

    ★★ 为什么不复用 `QuestionListSerializer`：
      后者只有 `stem_preview`（80 字摘要）——
      而**打标必须看完整题干**才能判断难度，摘要会让老师标错。

    ★ 也不复用 `QuestionDetailSerializer`：它带配图、知识点、
      AI 证据等十几个关联查询，而打标页一屏只看一道题、
      键盘流下每 2 秒前进一题 —— 每题的关联查询都是浪费。
      → 这里只取「判断难度真正需要的东西」。
    """

    stem_text = serializers.CharField(read_only=True)
    answer = serializers.SerializerMethodField()
    options = serializers.SerializerMethodField()
    task_name = serializers.CharField(
        source="task.name", read_only=True, default="")
    chapter_name = serializers.SerializerMethodField()

    class Meta:
        model = Question
        fields = [
            "id", "type", "subject", "status", "stem_text",
            "answer", "options",
            "difficulty_manual", "difficulty_effective",
            "difficulty_band", "difficulty_source",
            "cognitive_level",
            "task_id", "task_name", "chapter_name",
            "has_figure",
        ]

    def get_answer(self, obj) -> str:
        """标准答案（**给老师看**，用于判断难度）。"""
        return (obj.answer_text or "").strip()

    def get_options(self, obj) -> list[dict]:
        """选项（选择题/判断题才有）。

        ★ 用 `content_text`（纯文本）而不是 `content_html`：
          打标页不需要富文本，而 HTML 里带标签时前端还得过滤一道。

        ★★ `obj.options` 是**反向关联管理器**（`QuestionOption` 表），
          不是 JSON 字段 —— 我第一版写成 `for o in (obj.options or [])`，
          运行时报 `TypeError: 'RelatedManager' object is not iterable`
          （`or []` 拦不住它，因为它**不是** falsy）。
          → 必须走 `.all()` 查一次。
        """
        out = []
        try:
            opt_rows = obj.options.all()
        except AttributeError:
            # ★ 有的调用方传的是 dict（测试替身）—— 兼容一下
            opt_rows = obj.options or []
        for o in opt_rows:
            if isinstance(o, dict):
                out.append({
                    "label": o.get("label", ""),
                    "content_text": (o.get("content_text") or "").strip(),
                    "is_correct": bool(o.get("is_correct")),
                })
            else:
                out.append({
                    "label": o.label,
                    "content_text": (o.content_text or "").strip(),
                    "is_correct": bool(o.is_correct),
                })
        return out

    def get_chapter_name(self, obj) -> str:
        """章节名（老师判断难度时的重要上下文）。

        ★ 取**知识点链的第一个节点名**，不查全链
          （那要 N+1 次查询，而打标页要的是速度）。
        """
        try:
            link = obj.knowledge_links.select_related(
                "knowledge_node").first()
            return getattr(link.knowledge_node, "name", "") if link else ""
        except Exception:  # noqa: BLE001
            # ★ 章节只是辅助信息 —— 取不到不该让整页报错
            return ""
