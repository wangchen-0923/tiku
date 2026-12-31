"""分章 JSON 建课 · Web 导入端点（预览 / 提交 / 文档下载）。

★★ 单一事实源：清洗、合并、自动编码、26 项质检、幂等入库全部调用
   `apps.knowledge.pack_import_service`（与 `scripts/import_course_pack.py`
   同一份代码），这里**只做**参数解析、权限判定与响应组装。

端点（均挂在 `/api/v1/knowledge/`）：

    POST courses/import-pack/preview/   上传 .json → 内存合并 + 26 项质检，**不写库**
    POST courses/import-pack/commit/    同一组文件 + major_id/kind/sync_edges → 事务内幂等入库
    GET  courses/import-pack/docs/      提示词模板与操作指南正文（Markdown 文本）

权限：
  · 均要求 `IsAuthenticated` + `IsTeacherAccount` + 能力 `knowledge.node.manage`
    （与前端 `web/src/constants/permissions.ts:RULES` 同名；
     后端断言见 `apps.common.permissions.has_capability`）
  · `commit` 建 **PUBLIC**（公共课程库）课程额外要求 `is_school_admin`
    —— 公共库是全校共享资产，只有学校平台账户能直接发布。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ZfError
from apps.common.permissions import (
    IsTeacherAccount,
    has_capability,
    is_school_admin,
)
from apps.common.responses import ok
from apps.knowledge.pack_import_service import (
    MAX_PACK_BYTES,
    MAX_PACK_FILES,
    PackFormatError,
    import_pack_to_db,
    pack_stats,
    prepare_pack,
    preview_payload,
)

#: 能力名：课程与知识树管理（与前端 `knowledge.node.manage` 同名）
CAP_NODE_MANAGE = "knowledge.node.manage"

#: 随代码部署的两份 Markdown 文档（与仓库 `docs/教研填报模板/` 同文，由回归脚本比对）
PACK_DOCS_DIR = Path(__file__).resolve().parent / "pack_docs"
TEMPLATE_FILENAME = "AI整理知识库-分章JSON提示词模板.md"
GUIDE_FILENAME = "教研组课程知识库建课操作指南.md"


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="当前账号未绑定机构")
    return int(org_id)


def _require_node_manage(request: Request) -> None:
    if not has_capability(request.user, CAP_NODE_MANAGE):
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="需要知识体系管理权限")


def _read_uploaded_docs(request: Request) -> dict[str, str]:
    """把 multipart 里的多个 `.json` 文件读成 `{文件名: 文本}`。

    ★ 文件名只取 basename，不去重后缀；同名文件直接 400（否则后者静默覆盖前者）。
    """
    uploads = list(request.FILES.getlist("files")) or list(request.FILES.getlist("file"))
    if not uploads:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="请上传至少一个 .json 文件（字段名 files）")
    if len(uploads) > MAX_PACK_FILES:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=f"一次最多上传 {MAX_PACK_FILES} 个文件（收到 {len(uploads)} 个）",
        )
    docs: dict[str, str] = {}
    for upload in uploads:
        name = Path(str(upload.name or "")).name
        if not name:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="上传了没有文件名的文件")
        if not name.lower().endswith(".json"):
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"{name} 不是 .json 文件（只接受 course.json 与分章 JSON）",
            )
        if name in docs:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"上传了同名文件 {name}，请只保留一份",
            )
        raw = upload.read()
        if len(raw) > MAX_PACK_BYTES:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"{name} 超过单文件上限 {MAX_PACK_BYTES // 1024 // 1024}MB",
            )
        try:
            docs[name] = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"{name} 不是 UTF-8 编码的文本：{exc}",
            ) from exc
    return docs


def _parse_bool(value: Any, *, field: str, default: bool) -> bool:
    """解析 multipart / JSON 里的布尔值。不认识的取值抛 400，不静默按默认值走。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ZfError(
        ErrorCode.COMMON_VALIDATION_ERROR,
        detail=f"{field} 只能是 true 或 false，实际 {value!r}",
    )


def _error_preview(exc: PackFormatError, docs: dict[str, str]) -> dict[str, Any]:
    """把解析/合并失败转成与 preview 同构的响应体（供 400 的 data 携带）。"""
    return preview_payload({"pack": None, "files": [], "report": None, "error": exc, "_docs": docs})


class PackImportPreviewView(APIView):
    """`POST /api/v1/knowledge/courses/import-pack/preview/`

    接收上传的多个 `.json`（`course.json` + 分章 JSON，或单个已合并知识体系包），
    内存清洗合并并执行 26 项质检，**不写库**。

    响应 `data`：
      `can_commit`     质检 0 FAIL 才为 true
      `course`         课程摘要（name/code/grade_band/level/textbook/style_config）
      `counts`         按实际结构统计：parts/chapters/tasks/knowledge_nodes/knowledge_entries/edges
      `files`          每个文件的角色与解析状态（失败时带 error/line 供高亮）
      `checks`         `{items:[{code,state,detail,file?,line?}], total, pass, warn, fail}`
      `outline`        前 3 章目录树（章 → 任务 → 知识点）
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        _require_node_manage(request)
        _org_id(request)
        docs = _read_uploaded_docs(request)
        prep = prepare_pack(docs)
        prep["_docs"] = docs
        return ok(preview_payload(prep))


class PackImportCommitView(APIView):
    """`POST /api/v1/knowledge/courses/import-pack/commit/`

    表单字段（multipart）：`files`（可多个）、`major_id`、`kind`（PUBLIC | PERSONAL）、
    `sync_edges`（可选，默认 true）。

    只有 26 项质检 **0 FAIL** 才放行；在**单个事务**内幂等写入
    课程 / 章 / 任务 / 知识点 / 知识卡（含 v1 版本快照）与无环图谱边。
    质检不过时返回 400，`data` 与 preview 同构（前端直接回显质检表）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        _require_node_manage(request)
        org_id = _org_id(request)

        kind = str(request.data.get("kind") or "").strip().upper()
        if kind not in ("PUBLIC", "PERSONAL"):
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"kind 只能是 PUBLIC 或 PERSONAL，实际 {request.data.get('kind')!r}",
            )
        if kind == "PUBLIC" and not is_school_admin(request.user):
            raise ZfError(
                ErrorCode.AUTH_FORBIDDEN,
                detail="公共课程库（PUBLIC）只有学校平台账户可以导入",
            )

        major_raw = request.data.get("major_id")
        try:
            major_id = int(major_raw)
        except (TypeError, ValueError):
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="请选择所属专业（major_id 为必填整数）",
            ) from None
        from apps.org.models import Major

        if not Major.objects.filter(pk=major_id, org_id=org_id).exists():
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"专业 id={major_id} 不存在或不属于当前机构",
            )

        sync_edges = _parse_bool(request.data.get("sync_edges"), field="sync_edges", default=True)
        docs = _read_uploaded_docs(request)
        prep = prepare_pack(docs)
        prep["_docs"] = docs
        payload = preview_payload(prep)

        if prep.get("error") is not None:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=str(prep["error"]),
                extra=payload,
            )
        fail_count = payload["checks"]["fail"]
        if fail_count:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"质检未通过（{fail_count} 项 FAIL），已阻断入库",
                extra=payload,
            )

        try:
            stats = import_pack_to_db(
                prep["pack"],
                org_id=org_id,
                major_id=major_id,
                owner_id=request.user.id,
                kind=kind,
                sync_edges=sync_edges,
            )
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail=str(exc)) from exc

        course_info = payload["course"]
        return ok(
            {
                "course_id": stats["course_id"],
                "course": {
                    "id": stats["course_id"],
                    "code": course_info["code"],
                    "name": course_info["name"],
                    "kind": kind,
                    "major_id": major_id,
                },
                "counts": pack_stats(prep["pack"]),
                "checks": payload["checks"],
                "stats": stats,
                "sync_edges": sync_edges,
            },
            message=f"已导入课程《{course_info['name']}》",
        )


class PackImportDocsView(APIView):
    """`GET /api/v1/knowledge/courses/import-pack/docs/` 返回提示词模板与操作指南正文。

    文本随服务端代码部署（`pack_docs/`），前端点「下载提示词模板 / 操作指南」
    时取回并另存为 `.md`，避免前端再抄一份正文导致漂移。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        _require_node_manage(request)
        template_path = PACK_DOCS_DIR / "prompt_template.md"
        guide_path = PACK_DOCS_DIR / "operator_guide.md"
        for p in (template_path, guide_path):
            if not p.exists():
                raise ZfError(
                    ErrorCode.COMMON_INTERNAL_ERROR,
                    detail=f"服务端缺少文档文件 {p.name}",
                )
        return ok(
            {
                "template": template_path.read_text(encoding="utf-8"),
                "guide": guide_path.read_text(encoding="utf-8"),
                "template_filename": TEMPLATE_FILENAME,
                "guide_filename": GUIDE_FILENAME,
            }
        )
