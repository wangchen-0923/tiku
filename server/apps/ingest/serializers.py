"""导入流水线 · 输入校验与输出序列化。

★ 只做形状校验；业务规则（能不能入库、重复怎么算）在 `pipeline.py`。
"""

from __future__ import annotations

from rest_framework import serializers

from apps.common.constants import QuestionType


class IngestUploadSerializer(serializers.Serializer):
    """上传入参。

    ★ 只校验「有没有文件」；文件类型与内容由 `extract.detect_source_type`
      与各解析器判断 —— 在这里再抄一份白名单必然与解析层分叉。

    `ai_scope`：AI 介入范围（2026-10-17 需求方口径）：
      · 默认只勾 `assist`（辅助识别）
      · 其余 explain/answer/node/difficulty 可选，产物一律标「AI 建议」
    """

    file = serializers.FileField()
    #: 参考答案文件（2026-11-09）。可选；**不传就没有这个键**。
    #: ★ 这里不校验扩展名：答案册的白名单（docx/pdf/txt 且不含扫描版）
    #:   在 `answerkey.preflight()` 里，两处各写一份必然分叉。
    #: ★ `allow_empty_file=False`：空文件是「传错了」，不是「没传」。
    answer_file = serializers.FileField(
        required=False, allow_null=True, allow_empty_file=False,
    )
    ai_scope = serializers.ListField(
        child=serializers.ChoiceField(
            choices=["assist", "explain", "answer", "node", "difficulty"]),
        required=False, default=list,
    )
    #: 用途。`MANUAL` = 框选录入真题（不切题，只备页表与行坐标）。
    purpose = serializers.ChoiceField(
        choices=["BANK", "MANUAL"], required=False, default="BANK",
    )
    #: 上传时选的那门课（第七轮）。
    #: ★ 它决定 AI 推荐知识点的**候选范围** —— 不带就退回「全校节点」，
    #:   那会把别的课的节点推荐给这道题，而界面上看不出错。
    #: ★ 不给（旧前端 / 存量调用）仍照常工作，只是推荐范围退化为全校。
    #: ★★ **新前端不要再用它**：多选走 `course_ids`。保留它只为让旧调用
    #:   和平共处，两者都给时由 `validate()` 保证不自相矛盾。
    course_id = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=1,
    )
    #: 上传时选的**科目范围**（多选）。`[]` = 全部科目。
    #:
    #: ★★ 为什么必须有这个字段（而不是让前端循环传 course_id）：一次上传
    #:   只能有一个批次，批次又只有一个课程范围 —— 循环传只能表达「最后一次」。
    #:   一份跨科目综合卷（机械基础 + 零件测量）本来就是常见场景。
    #:
    #: ★ 逐项校验而不是「取第一个」：多选里混进一门别的机构的课，静默丢掉
    #:   这一门等于「老师选了三门、实际只筛了两门」，而 AI 照常给结果。
    course_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False, default=list,
        help_text="AI 推荐知识点的候选科目 id 列表；空 = 全部科目",
    )
    engine = serializers.ChoiceField(
        choices=["LOCAL", "VISION"], required=False, default="LOCAL",
    )
    target_collection_id = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=1,
    )
    default_tags = serializers.ListField(
        child=serializers.CharField(max_length=32),
        required=False, default=list,
    )
    auto_approve = serializers.BooleanField(required=False, default=True)
    page_roles = serializers.JSONField(required=False, default=None)

    def validate_page_roles(self, value):  # noqa: ANN001
        from apps.ingest import page_classifier

        try:
            return page_classifier.normalize_page_roles_override(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc

    def validate_course_id(self, value):  # noqa: ANN001
        if value in (None, ""):
            return None
        from apps.knowledge.models import Course

        row = Course.objects.filter(pk=value).values("org_id").first()
        if row is None:
            raise serializers.ValidationError(f"课程 {value} 不存在")
        org = self.context.get("org_id")
        if org is not None and int(row["org_id"]) != int(org):
            # ★ 不静默置空：静默置空会让推荐悄悄退回全校范围，
            #   而老师以为「我选的就是这门课」。
            raise serializers.ValidationError("这门课不属于当前机构")
        return value

    def validate_course_ids(self, value):  # noqa: ANN001
        return _check_course_ids_in_org(value, self.context.get("org_id"))

    def validate(self, attrs):  # noqa: ANN001
        ids = list(attrs.get("course_ids") or [])
        single = attrs.get("course_id")
        if single and ids and int(single) not in ids:
            # ★ 两者都给只可能来自手写调用。矛盾时不猜哪个对：猜错的后果是
            #   「AI 在一门老师没选的课里找知识点」，而结果看着完全正常。
            raise serializers.ValidationError(
                {"course_id": "与 course_ids 矛盾：单值课程不在多选范围里"})
        return attrs


def _check_course_ids_in_org(ids: list[int], org_id: int | None) -> list[int]:
    """科目 id 列表的**唯一**校验实现（上传 / 改范围共用）。

    ★ 为什么要抽出来：上传时校验一套、校对页改范围时再写一套，两套的
      「跨机构怎么办」迟早给出不同答案 —— 一边拒绝、一边静默剔除，
      而后者会让「AI 候选少了一门课」这件事没有任何痕迹。
    """
    out: list[int] = []
    for raw in ids or []:
        # 去重保序：重复 id 只会让分桶配额算错，不会让语义更准。
        if int(raw) not in out:
            out.append(int(raw))
    if not out:
        return []
    from apps.knowledge.models import Course

    rows = dict(Course.objects.filter(pk__in=out).values_list("id", "org_id"))
    missing = [i for i in out if i not in rows]
    if missing:
        raise serializers.ValidationError(f"课程 {missing} 不存在")
    if org_id is not None:
        bad = [i for i in out if int(rows[i]) != int(org_id)]
        if bad:
            # ★ 不静默剔除：剔掉的后果是「AI 候选少了一门课」，
            #   而界面仍显示老师选了三门。
            raise serializers.ValidationError(f"课程 {bad} 不属于当前机构")
    return out


class IngestBatchScopeSerializer(serializers.Serializer):
    """改批次科目范围（校对页「科目」可改，2026-11-16）。

    ★★ `course_ids` **必填**（可以是空数组）：缺失与「清空成全部科目」
      是两件不同的事。把「没传」当 `[]` 处理，等于悄悄把范围放大到全校 ——
      老师会发现 AI 又开始推荐别门课的节点，却找不到是谁改的。
    """

    course_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=True,
        help_text="新的科目范围；空数组 = 全部科目",
    )
    #: 越界知识点是否允许**清空**。默认 `False` → 400 并列出题号，
    #: 前端据此弹一次确认（这是个内容变更，不能靠「反正能再选」糊过去）。
    clear_out_of_scope = serializers.BooleanField(required=False, default=False)

    def validate_course_ids(self, value):  # noqa: ANN001
        return _check_course_ids_in_org(value, self.context.get("org_id"))


class IngestItemPatchSerializer(serializers.Serializer):
    """校对页可改的字段。

    `status` 单独传：`CONFIRMED`（原样确认）/ `DISCARDED`（丢弃，要理由）。
    ★ 改字段本身**不等于确认** —— 这是「必须逐题确认」这条规则的落点。
    """

    stem_text = serializers.CharField(required=False, allow_blank=True)
    qtype = serializers.ChoiceField(
        required=False,
        choices=["SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE",
                 "FILL_BLANK", "SHORT_ANSWER", "ANALYSIS",
                 "CALCULATION", "DRAWING", "ESSAY"],
    )
    options = serializers.ListField(
        child=serializers.DictField(), required=False)
    #: 整题的小问（`kind=multi`）。形状由 `pipeline._renumber_sub_questions`
    #: 归一（序号服务端重排），这里只做「是不是数组」的形状校验。
    sub_questions = serializers.ListField(
        child=serializers.DictField(), required=False)
    answer = serializers.JSONField(required=False, allow_null=True)
    answer_raw = serializers.CharField(required=False, allow_blank=True)
    explanation = serializers.CharField(required=False, allow_blank=True)
    node_id = serializers.IntegerField(required=False, allow_null=True,
                                       min_value=1)
    #: 难度（1–5）。★ 2026-10-17 需求方口径：难度在**逐题审核**时确认，
    #:  不再「先留空后补」——留空会让练习题池继续选不出题。
    difficulty = serializers.IntegerField(
        required=False, allow_null=True, min_value=1, max_value=5)
    option_layout = serializers.ChoiceField(
        required=False, choices=["", "1x4", "2x2", "1x1"], allow_blank=True)
    figure_layout = serializers.ChoiceField(
        required=False, choices=["", "below", "right", "grid2"], allow_blank=True)
    review_note = serializers.CharField(required=False, allow_blank=True)
    status = serializers.ChoiceField(
        required=False, choices=["CONFIRMED", "DISCARDED"])
    discard_reason = serializers.CharField(required=False, allow_blank=True)


class IngestFigureMoveSerializer(serializers.Serializer):
    """人工调整配图归属。

    ★ 目标题二选一：`target_item_id`（校对项 id）或 `target_seq`（批次内序号）。
      `attach_point` 可选：STEM / MATERIAL / OPTION_A..H；缺省按目标题类型给
      （题组 → MATERIAL，其余 → STEM）。
    """

    target_item_id = serializers.IntegerField(required=False, min_value=1)
    target_seq = serializers.IntegerField(required=False, min_value=1)
    attach_point = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):  # noqa: ANN001
        if not attrs.get("target_item_id") and not attrs.get("target_seq"):
            raise serializers.ValidationError(
                "target_item_id 与 target_seq 至少给一个")
        return attrs


class IngestFigureScaleSerializer(serializers.Serializer):
    """调一张配图在卷面上的大小（2026-11-10 · 需求 1）。

    ★ 只收 `scale` 一个数：语义是**相对原尺寸**（1.0 = 按自身 dpi 的物理
      尺寸），合法区间由 `pipeline.set_figure_scale` 守 —— 这里不写死上下限，
      免得两处口径不一致（一处改了另一处还是老值，而界面只报「参数错误」）。
    """

    scale = serializers.FloatField()


class IngestExamMetaSerializer(serializers.Serializer):
    """导题批次的真题备份标记。"""

    enabled = serializers.BooleanField(required=False, default=True)
    year = serializers.IntegerField(required=False, allow_null=True, default=None, min_value=1980, max_value=2100)
    exam_type = serializers.ChoiceField(
        choices=["GAOKAO", "PROVINCE", "CITY", "SCHOOL", "OTHER"], required=False, default="GAOKAO",
    )
    region = serializers.CharField(required=False, allow_blank=True, default="", max_length=64)
    title = serializers.CharField(required=False, allow_blank=True, default="", max_length=200)
    course_id = serializers.IntegerField(required=False, allow_null=True, default=None, min_value=1)
    mode = serializers.ChoiceField(
        choices=["BOTH", "EXAM_ONLY"], required=False, default="BOTH",
    )


class IngestApplySerializer(serializers.Serializer):
    """入库入参。"""

    explain_missing = serializers.BooleanField(required=False, default=True)
    target_collection_id = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=1,
    )
    auto_create_collection_name = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=80,
    )
    default_tags = serializers.ListField(
        child=serializers.CharField(max_length=32),
        required=False, default=None, allow_null=True,
    )
    auto_approve = serializers.BooleanField(
        required=False, default=None, allow_null=True,
    )
    partial = serializers.BooleanField(required=False, default=False)
    exam_meta = IngestExamMetaSerializer(required=False, allow_null=True, default=None)


class IngestRecognizeSerializer(serializers.Serializer):
    """框选识别入参（P0-3）。

    `rect` 是**图 px** 的 `[x0, y0, x1, y1]`（200dpi），不是 PDF 点。
    ★ 只校验形状，不做坐标换算 —— 换算只允许发生在 `pages.pts_to_px()` 一处。
    """

    page = serializers.IntegerField(min_value=1, default=1)
    rect = serializers.ListField(
        child=serializers.FloatField(), min_length=4, max_length=4,
    )
    field = serializers.ChoiceField(choices=[
        "ITEM", "STEM", "OPTIONS", "ANSWER", "ANALYSIS", "SCORE",
        "OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D",
        "OPTION_E", "OPTION_F", "OPTION_G", "OPTION_H",
    ], default="ITEM")
    #: 题型只影响前端填哪个格子，识别层不据此改写内容
    qtype = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_rect(self, value):  # noqa: ANN001
        x0, y0, x1, y1 = value
        if x1 <= x0 or y1 <= y0:
            raise serializers.ValidationError(
                "框的右下角必须大于左上角（收到 "
                f"{value}）"
            )
        return value


class IngestResegmentSerializer(serializers.Serializer):
    """单题重切入参（第六轮第 7 项）。

    `rect` 与 `ingest/recognize` 同口径：**图 px**（200dpi）的 `[x0,y0,x1,y1]`。

    ★ 只有 `use_ai` 一个开关，没有 `field`：
      重切的对象就是「整道题」，逐项框选走既有的 `recognize`。
      多给一个 `field` 会让两条路在语义上重叠，迟早有人传错。
    """

    page = serializers.IntegerField(min_value=1)
    rect = serializers.ListField(
        child=serializers.FloatField(), min_length=4, max_length=4,
    )
    #: 是否调大模型重新分析（老师界面上的「AI 辅助」开关）
    use_ai = serializers.BooleanField(default=False)
    #: 课程名 —— 只用于提示词里的上下文，不影响判据
    course_name = serializers.CharField(
        required=False, allow_blank=True, default="")

    def validate_rect(self, value):  # noqa: ANN001
        x0, y0, x1, y1 = value
        if x1 <= x0 or y1 <= y0:
            raise serializers.ValidationError(
                "框的右下角必须大于左上角（收到 "
                f"{value}）"
            )
        return value


class IngestFigureCropBatchSerializer(serializers.Serializer):
    """批量裁图入参：一次框 N 个框（V-100）。

    `rects` 是**图 px** 的 `[[x0,y0,x1,y1], …]`（200dpi）。
    ★ 上限 8：对应 OPTION_A~H，单选四选一最多用 4 个。
      放开上限只会让老师误框出一堆图，还得逐个删。
    """

    page = serializers.IntegerField(min_value=1, default=1)
    rects = serializers.ListField(
        child=serializers.ListField(
            child=serializers.FloatField(), min_length=4, max_length=4),
        min_length=1, max_length=8,
    )

    def validate_rects(self, value):  # noqa: ANN001
        for i, rect in enumerate(value, 1):
            x0, y0, x1, y1 = rect
            if x1 <= x0 or y1 <= y0:
                raise serializers.ValidationError(
                    f"第 {i} 个框的右下角必须大于左上角（收到 {rect}）")
        return value


class IngestFigureAttachSerializer(serializers.Serializer):
    """把裁好的图绑到题干 / OPTION_A~H；给了 `family` 就顺带建图族。

    ★ `family` 是可选的整体对象（不是逐图字段）：一个族的
      「视图种类 / 图形类型 / 共同形体」是全族共享的，
      放在每张图上会出现「同一族四张属性各不相同」，然后 `add_member` 全崩。
    """

    figures = serializers.ListField(
        child=serializers.DictField(), min_length=1, max_length=8,
    )
    family = serializers.DictField(required=False, allow_null=True, default=None)
    # ★ A4（2026-11-04）「调整」与「添加」是两个动作，靠这个字段区分：
    #   · 给了 `replace_index` → **替换**该位置那张素材（默认行为，老师点「调整」
    #     的语义就是「改这张」，不是「再加一张」）；
    #   · 不给 / 显式 null → 追加（「添加」与「另存为新素材」勾选）。
    #   ★ 不许把它做成「有时替换有时追加」的模糊语义：替换后素材数不变、
    #     追加后 +1，两者在界面上长得一样，只有这个字段能区分。
    replace_index = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=0,
    )
    replace_by_attach_point = serializers.BooleanField(required=False, default=False)

    def validate_figures(self, value):  # noqa: ANN001
        allowed = {"STEM", "MATERIAL"} | {f"OPTION_{c}" for c in "ABCDEFGH"}
        seen: set[str] = set()
        for i, f in enumerate(value, 1):
            if not f.get("asset_id"):
                raise serializers.ValidationError(f"第 {i} 项缺 asset_id")
            point = str(f.get("attach_point") or "").upper()
            if point not in allowed:
                raise serializers.ValidationError(
                    f"第 {i} 项的挂载点不合法：{f.get('attach_point')!r}")
            if point in seen:
                raise serializers.ValidationError(
                    f"挂载点 {point} 出现了两次 —— 一个位置只能挂一张图")
            seen.add(point)
        return value

    def validate_family(self, value):  # noqa: ANN001
        if not value:
            return None
        for key in ("view_kind", "figure_type", "subject_shape", "correct_label"):
            if not str(value.get(key) or "").strip():
                raise serializers.ValidationError(
                    f"建族参数缺 {key}（族的四项必填：视图种类 / 图形类型 / "
                    "共同形体 / 正确选项）")
        return value


class IngestManualItemSerializer(serializers.Serializer):
    """手动框选切一道题（V-101）。

    `rect` 是**图 px** 的 `[x0, y0, x1, y1]`（200dpi），与「框选识别」同一口径 ——
    老师拖出来的框会先交给 `recognize/` 看一眼，看着对了再提交，
    所以两处坐标必须是同一套，否则「看的是 A 区、存的是 B 区」。
    """

    page = serializers.IntegerField(min_value=1, default=1)
    rect = serializers.ListField(
        child=serializers.FloatField(), min_length=4, max_length=4,
    )
    #: 老师明确选的题型；留空表示让后端推断。
    #: ★ 选项直接取自 `QuestionType`，不再手抄一份 —— 抄的那份必然与
    #:   题库分叉（新增题型后这里静默收不到），且收不到时的表现是
    #:   「老师选了、也被接受了、结果题型还是推断的值」。
    qtype = serializers.ChoiceField(
        choices=[c[0] for c in QuestionType.choices],
        required=False, allow_blank=True, default="",
    )

    def validate_rect(self, value):  # noqa: ANN001
        x0, y0, x1, y1 = value
        if x1 <= x0 or y1 <= y0:
            raise serializers.ValidationError(
                f"框的右下角必须大于左上角（收到 {value}）")
        # ★ 太小的框一定是误拖（1px 手抖）：放过去会落一条空题，
        #   而空题在列表里和「题干很短的主观题」长得一样。
        if (x1 - x0) < 8 or (y1 - y0) < 8:
            raise serializers.ValidationError(
                "框太小了（宽高都要大于 8 像素），请重新框一次")
        return value


class IngestFigureSuggestSerializer(serializers.Serializer):
    """拼图自动拆分建议的入参（C4）。

    `rect` 是**页图 px**，与 `figures/batch/` 的裁剪框同一口径；
    留空表示整页（老师通常先整页框一次再逐块微调）。
    """

    page = serializers.IntegerField(min_value=1)
    rect = serializers.ListField(
        child=serializers.FloatField(), min_length=4, max_length=4,
        required=False, allow_null=True, default=None,
    )

    def validate_rect(self, value):  # noqa: ANN001
        if value in (None, []):
            return None
        x0, y0, x1, y1 = value
        if x1 <= x0 or y1 <= y0:
            raise serializers.ValidationError(
                f"区域右下角必须大于左上角（收到 {value}）")
        return value


class IngestAIRewriteSerializer(serializers.Serializer):
    """AI 改写请求（A3/A4）。

    `kind`：
      · `stem`         —— 按真题风格优化题干；
      · `explanation`  —— 解析生成或优化；
      · `answer`       —— **一次请求同时产出答案与解析的建议**（A1）。
        为什么合在一个 kind 里：两者问的是同一件事，模型一次调用一起给；
        拆两次除了成本翻倍，还会让两次结果**可能自相矛盾**而无法发现。

    `use_web`：是否允许联网检索，**默认关闭**；当前部署未接检索，
    打开会得到明确的 `AI_EXPLAIN_WEB_UNAVAILABLE`，不会静默降级。
    """

    kind = serializers.ChoiceField(choices=["stem", "explanation", "answer"])
    use_web = serializers.BooleanField(required=False, default=False)
    #: 整题的第几问（1 起）。不传 = 作用于题本身。
    #: ★ 只加「定位参数」，不另开一套小问 AI 接口 —— 保护性判据、
    #:   计费、审计、`ai_applied` 台账必须只有一份实现。
    sub_no = serializers.IntegerField(required=False, min_value=1)


class IngestAIOptimizeSerializer(serializers.Serializer):
    """「AI 优化」请求（5.3 · 一次编排三段建议）。

    ★ 没有 `kind`：三段是**一次调用定好的**（题干改写 / 答案 / 解析），
      让前端传 kind 就等于允许它自己挑，那和原来的三个按钮没有区别 ——
      而这一轮删掉那三个按钮的全部理由就是「老师不该自己判断该点哪个」。
    ★ `use_web` 只作用于解析那一段，默认关（当前部署未接检索）。
    """

    use_web = serializers.BooleanField(required=False, default=False)
    #: 整题的第几问（1 起）。不传 = 作用于题本身。
    sub_no = serializers.IntegerField(required=False, min_value=1)


class IngestAIApplySerializer(serializers.Serializer):
    """采纳 AI 建议（A3/A4 + 需求 2 的格式规范）。`text` 是老师确认后的**最终文本**。

    ★ 2026-11-10 需求 2 新增 `kind="options"`：选项是**结构化**字段，
      只给一段文本没法安全写回（多行选项、选项里的 A. 字样都会被拆错）。
      所以它多带一个 `options: [{label, text}]`，由
      `ai_rewrite.merge_option_texts()` 按字母逐条合并。
      `text` 在这一档只用于台账（记「老师看到的最终文本」）。
    """

    kind = serializers.ChoiceField(
        choices=["stem", "explanation", "answer", "options"])
    # ★ `allow_blank`：`options` 那一档的正文是空串（内容都在 `options` 里），
    #   而 `stem`/`answer` 这类必须非空 —— 由 `validate()` 分开管，
    #   不在这里一刀切（切严了 options 传不进来，切松了能写进空题干）。
    text = serializers.CharField(allow_blank=True, max_length=20000)
    source_ref = serializers.DictField(required=False, default=dict)
    sub_no = serializers.IntegerField(required=False, min_value=1)
    options = serializers.ListField(
        child=serializers.DictField(), required=False, default=list)

    def validate(self, attrs):  # noqa: ANN001
        if attrs["kind"] == "options":
            if not attrs.get("options"):
                raise serializers.ValidationError(
                    "采纳选项规范化结果时必须带 options")
            return attrs
        if not str(attrs.get("text") or "").strip():
            raise serializers.ValidationError("text 不能为空")
        return attrs


class IngestAIApplyAllSerializer(serializers.Serializer):
    """一次采纳**多段** AI 建议（`ai/apply-all/`）。

    ★ 与单段 `IngestAIApplySerializer` **同字段、同判据**，这里只多一层
      「一批」的容器：每段仍然逐段走 `ai_rewrite.apply_suggestion()`，
      没有任何新的写库判据（唯一写入口不变）。
    ★ 原子性由视图用 `transaction.atomic()` 保证：只要有一段被拦，
      整批回滚 —— 否则老师会看到「题干改了、答案没改」这种半截状态，
      而界面上没有任何地方能说明它停在哪。
    """

    segments = IngestAIApplySerializer(many=True)

    #: 整题的第几问（1 起）。不传 = 作用于题本身。
    #: ★ 只允许**顶层**给：段内再带 `sub_no` 会被拒绝（见 `validate`），
    #:   不静默忽略 —— 两处都能给时，写错的那一处不会报错，只会改错题。
    sub_no = serializers.IntegerField(required=False, min_value=1)

    def validate_segments(self, value):  # noqa: ANN001
        if not value:
            raise serializers.ValidationError("segments 不能为空")
        kinds = [str(s.get("kind")) for s in value]
        dup = sorted({k for k in kinds if kinds.count(k) > 1})
        if dup:
            # ★ 同一段采纳两次会写两条台账，且第二次的 `before` 已是第一次的
            #   结果 —— 出问题时无法从台账复原「老师当时看到的是什么」。
            raise serializers.ValidationError(f"同一段不能重复采纳：{dup}")
        return value

    def validate(self, attrs):  # noqa: ANN001
        for s in attrs.get("segments") or []:
            if "sub_no" in s:
                raise serializers.ValidationError(
                    "sub_no 只能放在顶层，不要放进每一段")
        return attrs


class IngestBulkAISerializer(serializers.Serializer):
    """批量 AI（B 组）。

    ★ `item_ids` **必填**：批量动作只对老师勾选的题生效。
      留空不是「全部」——那是最危险的一种默认值（勾了 5 道却改了 43 道）。
    """

    item_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        min_length=1, max_length=500,
    )
    actions = serializers.ListField(
        child=serializers.ChoiceField(
            choices=["answer", "node", "difficulty", "stem_style",
                     "explanation"]),
        min_length=1, max_length=5,
    )
    use_web = serializers.BooleanField(required=False, default=False)


class IngestSymbolAnnotateSerializer(serializers.Serializer):
    """符号标注入参（P5）。

    ★ `key` 是**位图字节的 sha1**，不是位置、也不是符号文本。前端从
      `symbols/` 的返回里原样带回，不许自己拼 —— 拼错的表现是「标注成功但
      一处都没套上」，接口 200。
    ★ `text` 限 32 字（与 `IngestSymbol.text` 同值）：符号就是一两个字符，
      长于一行的多半是老师把整段说明粘进来了。
    """

    key = serializers.CharField(min_length=8, max_length=64)
    text = serializers.CharField(min_length=1, max_length=32)

    def validate_text(self, value: str) -> str:
        clean = (value or "").strip()
        if not clean:
            raise serializers.ValidationError("符号文本不能为空")
        return clean


# ══════════════════════════════════════════════════════════════
#  切题训练（P6）
# ══════════════════════════════════════════════════════════════


class TrainJudgeRowSerializer(serializers.Serializer):
    """单题判定。

    ★ `reason` 的取值**不在前端写死**：合法值来自
      `GET /ingest/training/reasons/`（后端 `FeedbackReason` 的唯一定义）。
      这里只做长度校验，合法性由 `training.judge()` 统一裁决 ——
      两处都写一份判断，迟早在「前端允许 X、后端不认识 X」上分叉。
    ★ `note` 上限 200 与 `AIFeedback.reason_note` 对齐：超长直接 400，
      **不静默截断**（截断等于悄悄吞掉老师写的那半句）。
    """

    item_id = serializers.IntegerField(min_value=1)
    verdict = serializers.ChoiceField(choices=["OK", "FIX"])
    reason = serializers.CharField(
        required=False, allow_blank=True, max_length=20)
    note = serializers.CharField(
        required=False, allow_blank=True, max_length=200,
        trim_whitespace=True)
    line_range = serializers.ListField(
        child=serializers.IntegerField(min_value=0),
        required=False, min_length=2, max_length=2,
    )
    qtype = serializers.CharField(
        required=False, allow_blank=True, max_length=30)


class TrainJudgeSerializer(serializers.Serializer):
    """批量判定。★ 一次提交一整页（10 题），不是一题一个请求：
    逐题发请求时中间断开就会留下半批判定，而进度条不知道该显示多少。
    """

    rows = TrainJudgeRowSerializer(many=True, allow_empty=False)
