"""导入流水线 · 输入校验与输出序列化。

★ 只做形状校验；业务规则（能不能入库、重复怎么算）在 `pipeline.py`。
"""

from __future__ import annotations

from rest_framework import serializers


class IngestUploadSerializer(serializers.Serializer):
    """上传入参。

    ★ 只校验「有没有文件」；文件类型与内容由 `extract.detect_source_type`
      与各解析器判断 —— 在这里再抄一份白名单必然与解析层分叉。

    `ai_scope`：AI 介入范围（2026-10-17 需求方口径）：
      · 默认只勾 `assist`（辅助识别）
      · 其余 explain/answer/node/difficulty 可选，产物一律标「AI 建议」
    """

    file = serializers.FileField()
    ai_scope = serializers.ListField(
        child=serializers.ChoiceField(
            choices=["assist", "explain", "answer", "node", "difficulty"]),
        required=False, default=list,
    )
    #: 用途。`MANUAL` = 框选录入真题（不切题，只备页表与行坐标）。
    purpose = serializers.ChoiceField(
        choices=["BANK", "MANUAL"], required=False, default="BANK",
    )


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
    answer = serializers.JSONField(required=False, allow_null=True)
    answer_raw = serializers.CharField(required=False, allow_blank=True)
    explanation = serializers.CharField(required=False, allow_blank=True)
    node_id = serializers.IntegerField(required=False, allow_null=True,
                                       min_value=1)
    #: 难度（1–5）。★ 2026-10-17 需求方口径：难度在**逐题审核**时确认，
    #:  不再「先留空后补」——留空会让练习题池继续选不出题。
    difficulty = serializers.IntegerField(
        required=False, allow_null=True, min_value=1, max_value=5)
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


class IngestApplySerializer(serializers.Serializer):
    """入库入参。

    ★★ 不再要 `task_id`（2026-10-17 需求方口径）：
      任务是**每道题选的知识点反推**出来的 —— 选了知识点就等于确定了任务。
      让老师先猜一个任务、再逐题挂点，反而容易出现「点挂对了、任务不一致」。

    ★ 每道题必须已确认**知识点**与**难度**，否则入库时会被 `failed` 逐条列出。
    """

    explain_missing = serializers.BooleanField(required=False, default=True)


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
