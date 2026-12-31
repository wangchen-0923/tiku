"""课程、章、任务、知识点树、知识库 · 路由。

★ 路由顺序有两处必须小心（都会被 `<int:pk>` 抢走）：

    `nodes/cycles/`      必须在 `nodes/<int:pk>/` 之前
    `nodes/lacking-kb/`  同上
    `entries/adopt/`     必须在 `entries/<int:pk>/...` 之前
"""

from __future__ import annotations

from django.urls import path

from apps.knowledge.views import (
    AliasListCreateView,
    CourseMountView,
    CourseReviewView,
    CourseSubmitPublicView,
    PublicCourseListView,
    PublicCourseTreeView,
    PublicReviewQueueView,
    AliasResolveView,
    BulkTagsView,
    ChapterDetailView,
    ChapterListCreateView,
    CourseDetailView,
    CourseHealthView,
    CourseListView,
    CourseNodesView,
    CourseTreeView,
    CoverageView,
    EntryAdoptView,
    EntryArchiveView,
    EntryAutoMatchView,
    EntryMatchView,
    EntryDetailView,
    EntryListCreateView,
    EntryReferencesView,
    EntryVersionsView,
    KnowledgeImportCommitView,
    KnowledgeImportExtractView,
    KnowledgeImportParseView,
    MergeHistoryView,
    NodeCycleCheckView,
    NodeDetailView,
    NodeLackingKbView,
    NodeListCreateView,
    NodeMergeRollbackView,
    NodeMergeView,
    NodePrerequisiteView,
    NodeTagsView,
    SelectableTagsView,
    SyllabusCopyView,
    SyllabusDetailView,
    SyllabusListView,
    SyllabusMembersView,
    TagDetailView,
    TagListCreateView,
    TagReviewQueueView,
    TagReviewView,
    TaskDetailView,
    TaskListCreateView,
)
from apps.knowledge.pack_views import (
    PackImportCommitView,
    PackImportDocsView,
    PackImportPreviewView,
)
from apps.knowledge.card_views import (
    EntryMasteryView,
    EntryPublishView,
    EntryRewritesView,
    EntrySpansView,
    QuestionCardScopeView,
    QuestionEntryRefsView,
    KnowledgeEntrySearchView,
    ReviewBatchAcceptView,
    ReviewQueueView,
    RewriteAcceptView,
    RewriteRejectView,
)
from apps.knowledge.graph_views import (
    CourseGraphAutoBuildView,
    CourseGraphView,
    KnowledgeEdgeBulkCreateView,
    KnowledgeEdgeCreateView,
    KnowledgeEdgeDetailView,
    NodeTraceWeakView,
)
from apps.knowledge.library_views import (
    KnowledgeBlockQualityView,
    KnowledgeDocumentApplyView,
    KnowledgeDocumentSegmentsView,
    KnowledgeSegmentActionView,
    KnowledgeDocumentCommitView,
    KnowledgeDocumentDetailView,
    KnowledgeDocumentExtractView,
    KnowledgeDocumentListCreateView,
    KnowledgeDocumentNodesView,
    KnowledgeDocumentParseView,
    KnowledgeDocumentParseAsyncView,
    KnowledgeDocumentParseJobView,
    KnowledgeDocumentReextractView,
    KnowledgeDocumentVisibilityView,
    KnowledgeEvidenceCollectView,
    KnowledgeEvidenceTraceView,
    KnowledgeNodeDocumentsView,
    KnowledgeQuestionEvidencesView,
)

app_name = "knowledge"

urlpatterns: list = [
    # ── 静态路径（最先）──
    path("health/", CourseHealthView.as_view(), name="health"),
    path("nodes/cycles/", NodeCycleCheckView.as_view(), name="node-cycles"),
    path("nodes/lacking-kb/", NodeLackingKbView.as_view(),
         name="nodes-lacking-kb"),
    path("nodes/prerequisite/", NodePrerequisiteView.as_view(),
         name="node-prerequisite"),
    path("entries/adopt/", EntryAdoptView.as_view(), name="entries-adopt"),
    # ★ 个性标签（批次 C）。`tags/` 是静态段，放在 `nodes/<int:pk>/` 之前
    #   虽然 `<int:pk>` 不会误抢，但保持模块头「静态路径在前」的约定。
    path("tags/", TagListCreateView.as_view(), name="tags"),
    # ★ `tags/selectable/` 必须放在 `tags/<int:pk>/` 之前（虽然 int 不误抢）
    path("tags/selectable/", SelectableTagsView.as_view(), name="tags-selectable"),
    path("tags/<int:pk>/", TagDetailView.as_view(), name="tag-detail"),
    # ★ 批量打标：静态段，放在 `nodes/<int:pk>/` 之前
    path("nodes/tags/bulk/", BulkTagsView.as_view(), name="nodes-tags-bulk"),
    # ★ 考纲设置（一个考纲 = 一个标签）
    path("syllabus/", SyllabusListView.as_view(), name="syllabus"),
    path("syllabus/<int:pk>/", SyllabusDetailView.as_view(), name="syllabus-detail"),
    path("syllabus/<int:pk>/copy/", SyllabusCopyView.as_view(), name="syllabus-copy"),
    path("syllabus/<int:pk>/members/", SyllabusMembersView.as_view(),
         name="syllabus-members"),
    # ★ 知识点标签升级（21 文档任务五）
    #   `aliases/resolve/` 在 `aliases/` 之前；`merges/` 为静态段在前。
    path("aliases/resolve/", AliasResolveView.as_view(),
         name="alias-resolve"),
    path("aliases/", AliasListCreateView.as_view(), name="aliases"),
    path("merges/", MergeHistoryView.as_view(), name="merges"),
    path("merges/<int:pk>/rollback/", NodeMergeRollbackView.as_view(),
         name="merge-rollback"),
    path("coverage/", CoverageView.as_view(), name="coverage"),
    path("tag-review/", TagReviewQueueView.as_view(), name="tag-review-queue"),
    path("tag-review/<int:pk>/", TagReviewView.as_view(), name="tag-review"),
    # ★ 文档导入 · 文本抽取（P1-18b）。静态段，**必须**排在
    #   `entries/<int:pk>/` 之类之前：`<int:pk>` 只吃整数虽不会误抢
    #   `import/...`，但保持「静态路径在前」的一致写法（见模块 docstring）。
    path("import/extract/", KnowledgeImportExtractView.as_view(),
         name="import-extract"),
    # ★ 文档导入 · AI 拆条归类（P1-18c）。同样静态段在前。
    #   三步链：extract（免费、抽文本）→ parse（花钱、**不落库**）
    #   → commit（老师确认之后才入库）。
    path("import/parse/", KnowledgeImportParseView.as_view(),
         name="import-parse"),
    path("import/commit/", KnowledgeImportCommitView.as_view(),
         name="import-commit"),
    # ── 独立知识库 · 资料域（P1 HTTP 闭环）──
    # ★ 静态段在前：`evidence/collect/` 与 `blocks/<int:pk>/`、
    #   `evidence/<int:pk>/trace/` 分属不同前缀，且 collect 无 pk，
    #   放在 trace 之前避免任何歧义。
    # ★ P3 静态段在前：`questions/<id>/evidences/` 与 questionbank 的题目详情
    #   分属不同 app 前缀，这里只在本 app 内保持静态/动态段顺序一致。
    # ── 卡级端点（方案 51）──
    path("reviews/", ReviewQueueView.as_view(), name="reviews"),
    path("reviews/accept-batch/", ReviewBatchAcceptView.as_view(),
         name="reviews-accept-batch"),
    path("questions/<int:qid>/entry-refs/", QuestionEntryRefsView.as_view(),
         name="question-entry-refs"),
    path("questions/<int:qid>/entry-refs/<int:ref_id>/",
         QuestionEntryRefsView.as_view(), name="question-entry-ref"),
    path("questions/<int:qid>/card-scope/", QuestionCardScopeView.as_view(),
         name="question-card-scope"),
    path("entries/search/", KnowledgeEntrySearchView.as_view(),
         name="knowledge-entry-search"),
    path("questions/<int:question_id>/evidences/",
         KnowledgeQuestionEvidencesView.as_view(), name="question-evidences"),
    path("evidence/collect/", KnowledgeEvidenceCollectView.as_view(),
         name="evidence-collect"),
    path("evidence/<int:pk>/trace/", KnowledgeEvidenceTraceView.as_view(),
         name="evidence-trace"),
    path("documents/", KnowledgeDocumentListCreateView.as_view(),
         name="documents"),
    path("documents/<int:pk>/", KnowledgeDocumentDetailView.as_view(),
         name="document-detail"),
    path("documents/<int:pk>/extract/", KnowledgeDocumentExtractView.as_view(),
         name="document-extract"),
    path("documents/<int:pk>/parse/", KnowledgeDocumentParseView.as_view(),
         name="document-parse"),
    path("documents/<int:pk>/parse-async/",
         KnowledgeDocumentParseAsyncView.as_view(),
         name="document-parse-async"),
    path("documents/<int:pk>/parse-job/",
         KnowledgeDocumentParseJobView.as_view(),
         name="document-parse-job"),
    path("documents/<int:pk>/commit/", KnowledgeDocumentCommitView.as_view(),
         name="document-commit"),
    path("documents/<int:pk>/nodes/", KnowledgeDocumentNodesView.as_view(),
         name="document-nodes"),
    path("documents/<int:pk>/visibility/", KnowledgeDocumentVisibilityView.as_view(),
         name="document-visibility"),
    path("documents/<int:pk>/reextract/", KnowledgeDocumentReextractView.as_view(),
         name="document-reextract"),
    # ★ 2026-12-06（方案 49 §B3）：块质量治理三个入口。
    #   ★ 不加这三条，后端能力就不可达 —— 本仓库已有反例：
    #     配图确认后端支持 4 个动作、前端零调用，导致 question_image 长期 0 行。
    path("documents/<int:pk>/quality/", KnowledgeBlockQualityView.as_view(),
         name="document-quality"),
    path("documents/<int:pk>/segments/", KnowledgeDocumentSegmentsView.as_view(),
         name="document-segments"),
    path("documents/<int:pk>/apply/", KnowledgeDocumentApplyView.as_view(),
         name="document-apply"),
    path("segments/<int:pk>/", KnowledgeSegmentActionView.as_view(),
         name="segment-action"),
    path("nodes/<int:pk>/documents/", KnowledgeNodeDocumentsView.as_view(),
         name="node-documents"),
    # ── 知识卡：出处 / 重构候选 / 发布 ──
    path("entries/<int:pk>/spans/", EntrySpansView.as_view(),
         name="entry-spans"),
    path("entries/<int:pk>/rewrites/", EntryRewritesView.as_view(),
         name="entry-rewrites"),
    path("entries/<int:pk>/rewrites/<int:rid>/accept/",
         RewriteAcceptView.as_view(), name="entry-rewrite-accept"),
    path("entries/<int:pk>/rewrites/<int:rid>/reject/",
         RewriteRejectView.as_view(), name="entry-rewrite-reject"),
    path("entries/<int:pk>/mastery/", EntryMasteryView.as_view(),
         name="entry-mastery"),
    path("entries/<int:pk>/publish/", EntryPublishView.as_view(),
         name="entry-publish"),
    # ── 课程 ──
    # ── 公共课程库（批次 B）──
    # ★ 静态段 `public-courses/` 与 `public-review/` 都排在
    #   `courses/<int:pk>/` 之前。虽然 `<int:pk>` 只吃整数、不会误抢，
    #   但保持模块头约定的「静态路径在前」，下次加路由时不容易犯错。
    path("public-courses/", PublicCourseListView.as_view(),
         name="public-courses"),
    path("public-courses/<int:pk>/tree/", PublicCourseTreeView.as_view(),
         name="public-course-tree"),
    path("public-courses/<int:pk>/mount/", CourseMountView.as_view(),
         name="public-course-mount"),
    path("public-review/", PublicReviewQueueView.as_view(),
         name="public-review-queue"),
    path("public-review/<int:pk>/", CourseReviewView.as_view(),
         name="course-review"),
    # ── 分章 JSON 建课（Web 导入向导）：静态段必须在 `courses/<int:pk>/` 之前 ──
    path("courses/import-pack/preview/", PackImportPreviewView.as_view(),
         name="course-import-pack-preview"),
    path("courses/import-pack/commit/", PackImportCommitView.as_view(),
         name="course-import-pack-commit"),
    path("courses/import-pack/docs/", PackImportDocsView.as_view(),
         name="course-import-pack-docs"),
    path("courses/", CourseListView.as_view(), name="courses"),
    path("courses/<int:pk>/", CourseDetailView.as_view(), name="course-detail"),
    path("courses/<int:pk>/tree/", CourseTreeView.as_view(), name="course-tree"),
    path("courses/<int:pk>/graph/", CourseGraphView.as_view(), name="course-graph"),
    path("courses/<int:pk>/graph/auto-build/", CourseGraphAutoBuildView.as_view(),
         name="course-graph-auto-build"),
    path("edges/bulk/", KnowledgeEdgeBulkCreateView.as_view(), name="edges-bulk"),
    path("edges/", KnowledgeEdgeCreateView.as_view(), name="edges"),
    path("edges/<int:pk>/", KnowledgeEdgeDetailView.as_view(), name="edge-detail"),
    path("nodes/<int:pk>/trace-weak/", NodeTraceWeakView.as_view(), name="node-trace-weak"),
    path("courses/<int:pk>/nodes/", CourseNodesView.as_view(),
         name="course-nodes"),
    path("courses/<int:pk>/submit-to-public/",
         CourseSubmitPublicView.as_view(), name="course-submit-public"),
    # ── 章 / 任务 ──
    path("chapters/", ChapterListCreateView.as_view(), name="chapters"),
    path("chapters/<int:pk>/", ChapterDetailView.as_view(), name="chapter-detail"),
    path("tasks/", TaskListCreateView.as_view(), name="tasks"),
    path("tasks/<int:pk>/", TaskDetailView.as_view(), name="task-detail"),
    # ── 知识点 ──
    path("nodes/", NodeListCreateView.as_view(), name="nodes"),
    path("nodes/<int:pk>/", NodeDetailView.as_view(), name="node-detail"),
    # ★ 合并（`{id}` = 目标节点），写可回滚日志
    path("nodes/<int:pk>/merge/", NodeMergeView.as_view(), name="node-merge"),
    # ★ 个性标签：覆盖式提交（批次 C）
    path("nodes/<int:pk>/tags/", NodeTagsView.as_view(), name="node-tags"),
    # ── 知识库条目 ──
    path("entries/", EntryListCreateView.as_view(), name="entries"),
    # ★ 2026-12-01 待匹配：自动匹配必须排在 `entries/<int:pk>/` 之前
    #   （静态段优先，避免 `auto-match` 被当成 pk 解析失败）。
    path("entries/auto-match/", EntryAutoMatchView.as_view(),
         name="entries-auto-match"),
    path("entries/<int:pk>/match/", EntryMatchView.as_view(),
         name="entry-match"),
    path("entries/<int:pk>/archive/", EntryArchiveView.as_view(),
         name="entry-archive"),
    path("entries/<int:pk>/versions/", EntryVersionsView.as_view(),
         name="entry-versions"),
    path("entries/<int:pk>/references/", EntryReferencesView.as_view(),
         name="entry-references"),
    # ★ 单条详情/改/删。放在 `entries/adopt/` 与 `.../archive/` **之后**：
    #   两者都是静态段，而 `<int:pk>` 只匹配整数，顺序上其实不会互抢，
    #   但保持「静态路径在前」的一致写法（见模块 docstring）。
    path("entries/<int:pk>/", EntryDetailView.as_view(), name="entry-detail"),
]
