"""题库升级（极速快贴 · 原地编辑 · 个人题夹 · 专题题包共享与克隆 · Word 导出）单测与 API 测试。"""

from __future__ import annotations

import io
import zipfile

import docx
import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.common.constants import QuestionStatus, QuestionType
from apps.knowledge.models import Course
from apps.media.models import Asset, AssetKind
from apps.media.storage import MemoryStorage, build_key, set_backend
from apps.org.models import Org, OrgType
from apps.questionbank.models import (
    CollectionVisibility,
    Question,
    QuestionImage,
)

pytestmark = pytest.mark.django_db

# 1x1 合法 PNG 字节
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _setup_school_and_teachers():
    org = Org.objects.create(name="测试职教中心", type=OrgType.SCHOOL)
    t1 = User.objects.create_user(
        username="t_qb_1", password="x", role=Role.TEACHER, org=org,
    )
    t2 = User.objects.create_user(
        username="t_qb_2", password="x", role=Role.TEACHER, org=org,
    )
    course = Course.objects.create(
        org=org, code="JXZT_TEST", name="机械制图", created_by=t1,
    )
    return org, t1, t2, course


def _authed_client(user: User) -> APIClient:
    c = APIClient()
    c.force_authenticate(user=user)
    return c


def _data(res):
    payload = res.json()
    return payload["data"] if isinstance(payload, dict) and "data" in payload else payload


def test_auto_approve_and_in_place_edit_preserve_legacy_defaults():
    """auto_approve=True 直接为 APPROVED；in_place=True 原地保存不退回草稿；不传保持兼容。"""
    _, t1, _, course = _setup_school_and_teachers()
    cli = _authed_client(t1)

    # 1. 默认新建 -> 仍为 DRAFT
    r_draft = cli.post(
        "/api/v1/questions/",
        {
            "course_id": course.id,
            "question_type": QuestionType.TRUE_FALSE,
            "stem_text": "默认新建应为草稿。",
            "answer": {"value": True},
        },
        format="json",
    )
    assert r_draft.status_code == 201, r_draft.content
    assert _data(r_draft)["status"] == QuestionStatus.DRAFT

    # 2. auto_approve=True + tags + is_starred -> 直接 APPROVED
    r_auto = cli.post(
        "/api/v1/questions/",
        {
            "course_id": course.id,
            "question_type": QuestionType.SINGLE_CHOICE,
            "stem_text": "H7/f6 属于什么配合？",
            "options": [
                {"label": "A", "content_text": "间隙配合"},
                {"label": "B", "content_text": "过盈配合"},
                {"label": "C", "content_text": "过渡配合"},
                {"label": "D", "content_text": "不确定"},
            ],
            "answer": {"value": "A"},
            "tags": ["期末", "配合"],
            "is_starred": True,
            "auto_approve": True,
        },
        format="json",
    )
    assert r_auto.status_code == 201, r_auto.content
    d_auto = _data(r_auto)
    qid = d_auto["id"]
    assert d_auto["status"] == QuestionStatus.APPROVED
    assert d_auto["tags"] == ["期末", "配合"]
    assert d_auto["is_starred"] is True

    # 3. 不传 in_place 改已通过题 -> 仍返回 409
    r_409 = cli.patch(
        f"/api/v1/questions/{qid}/",
        {"stem_text": "尝试无 in_place 修改"},
        format="json",
    )
    assert r_409.status_code == 409

    # 4. 传 in_place=True 原地修改 -> 200 且保持 APPROVED
    r_ok = cli.patch(
        f"/api/v1/questions/{qid}/",
        {
            "stem_text": "H7/f6 属于基孔制什么配合？",
            "tags": ["期末", "必考"],
            "is_starred": False,
            "in_place": True,
        },
        format="json",
    )
    assert r_ok.status_code == 200, r_ok.content
    d_ok = _data(r_ok)
    assert d_ok["status"] == QuestionStatus.APPROVED
    assert d_ok["stem_text"] == "H7/f6 属于基孔制什么配合？"
    assert d_ok["tags"] == ["期末", "必考"]
    assert d_ok["is_starred"] is False


def test_quick_paste_preview_and_commit_into_collection():
    """极速快贴应支持预览拆题并批量入库至指定题夹。"""
    _, t1, _, course = _setup_school_and_teachers()
    cli = _authed_client(t1)

    col_res = cli.post(
        "/api/v1/questions/collections/",
        {"name": "快贴测试题夹", "course_id": course.id},
        format="json",
    )
    assert col_res.status_code == 201, col_res.content
    col_id = _data(col_res)["id"]

    raw = (
        "1. 表面粗糙度 Ra 单位是（ ）。\n"
        "A. mm\nB. μm\nC. nm\nD. cm\n"
        "答案：B\n解析：粗糙度常用微米。\n\n"
        "2. 国标规定优先选用基孔制。（判断）\n"
        "答案：正确\n"
    )
    prev = cli.post(
        "/api/v1/questions/quick-paste/preview/",
        {"raw_text": raw, "course_id": course.id},
        format="json",
    )
    assert prev.status_code == 200, prev.content
    d_prev = _data(prev)
    assert d_prev["total"] == 2
    assert d_prev["items"][0]["question_type"] == QuestionType.SINGLE_CHOICE
    assert d_prev["items"][1]["question_type"] == QuestionType.TRUE_FALSE

    commit = cli.post(
        "/api/v1/questions/quick-paste/commit/",
        {
            "course_id": course.id,
            "items": d_prev["items"],
            "auto_approve": True,
            "collection_id": col_id,
            "tags": ["快贴"],
            "difficulty": 2,
        },
        format="json",
    )
    assert commit.status_code == 201, commit.content
    d_commit = _data(commit)
    assert d_commit["created_count"] == 2, d_commit
    assert len(d_commit["question_ids"]) == 2

    # 按题夹与 #ID 检索均应命中
    lst = cli.get(f"/api/v1/questions/?collection_id={col_id}")
    assert lst.status_code == 200
    assert _data(lst)["total"] == 2

    qid0 = d_commit["question_ids"][0]
    by_id = cli.get(f"/api/v1/questions/?keyword=%23{qid0}")
    assert by_id.status_code == 200
    assert any(x["id"] == qid0 for x in _data(by_id)["items"])


def test_collection_permissions_tags_and_batch_update():
    """个人题夹跨用户隔离（403）及批量打标签/设难度/统计常用标签。"""
    _, t1, t2, course = _setup_school_and_teachers()
    c1 = _authed_client(t1)
    c2 = _authed_client(t2)

    q_res = c1.post(
        "/api/v1/questions/",
        {
            "course_id": course.id,
            "question_type": QuestionType.TRUE_FALSE,
            "stem_text": "批量整理测试题。",
            "answer": {"value": False},
            "auto_approve": True,
        },
        format="json",
    )
    assert q_res.status_code == 201, q_res.content
    qid = _data(q_res)["id"]

    col_res = c1.post(
        "/api/v1/questions/collections/",
        {"name": "私有题夹", "visibility": CollectionVisibility.PRIVATE},
        format="json",
    )
    assert col_res.status_code == 201, col_res.content
    col_id = _data(col_res)["id"]

    # 他人访问私有题夹应 403/404
    r_forbidden = c2.get(f"/api/v1/questions/collections/{col_id}/")
    assert r_forbidden.status_code in (403, 404)

    # 批量更新标签与星标
    bu = c1.post(
        "/api/v1/questions/batch-update/",
        {
            "question_ids": [qid],
            "add_tags": ["易错", "高频"],
            "difficulty": 4,
            "is_starred": True,
        },
        format="json",
    )
    assert bu.status_code == 200, bu.content
    assert _data(bu)["updated"] == 1

    tags_res = c1.get("/api/v1/questions/my-tags/")
    assert tags_res.status_code == 200
    tag_names = {t["tag"] for t in _data(tags_res)["items"]}
    assert {"易错", "高频"} <= tag_names


def test_shared_pack_clone_with_figure_and_docx_export():
    """校内专题题包立即可见且一键克隆（含配图物理复制），并可导出 3 种模式 Word。"""
    store = MemoryStorage()
    set_backend(store)
    try:
        org, t1, t2, course = _setup_school_and_teachers()
        c1 = _authed_client(t1)
        c2 = _authed_client(t2)

        q_res = c1.post(
            "/api/v1/questions/",
            {
                "course_id": course.id,
                "question_type": QuestionType.SINGLE_CHOICE,
                "stem_text": "下列公差带代号中精度最高的是？",
                "options": [
                    {"label": "A", "content_text": "IT5"},
                    {"label": "B", "content_text": "IT7"},
                    {"label": "C", "content_text": "IT8"},
                    {"label": "D", "content_text": "IT9"},
                ],
                "answer": {"value": "A"},
                "explanation": "公差等级数字越小精度越高。",
                "auto_approve": True,
            },
            format="json",
        )
        assert q_res.status_code == 201, q_res.content
        qid = _data(q_res)["id"]

        # 给原题挂一张合法图片
        oss_key = build_key(org_id=org.id, kind=AssetKind.QUESTION_FIGURE, ext="png")
        store.put(oss_key, _TINY_PNG)
        asset = Asset.objects.create(
            org=org,
            kind=AssetKind.QUESTION_FIGURE,
            mime="image/png",
            byte_size=len(_TINY_PNG),
            sha256="a" * 64,
            oss_key=oss_key,
            ref_count=1,
        )
        QuestionImage.objects.create(
            org=org,
            question_id=qid,
            asset=asset,
            attach_point="STEM",
            seq_in_question=1,
            review_status="CONFIRMED",
        )

        # 建 SCHOOL 共享专题包
        pack_res = c1.post(
            "/api/v1/questions/collections/",
            {
                "name": "公差配合专题包",
                "visibility": CollectionVisibility.SCHOOL,
                "question_ids": [qid],
            },
            format="json",
        )
        assert pack_res.status_code == 201, pack_res.content
        pack_id = _data(pack_res)["id"]

        # 同校教师 t2 立即可见且无需审核
        shared_res = c2.get("/api/v1/questions/collections/shared/?scope=school")
        assert shared_res.status_code == 200
        assert any(p["id"] == pack_id for p in _data(shared_res)["items"])

        # t2 一键克隆
        clone_res = c2.post(
            f"/api/v1/questions/collections/{pack_id}/clone/",
            {"course_id": course.id},
            format="json",
        )
        assert clone_res.status_code == 201, clone_res.content
        d_clone = _data(clone_res)
        assert d_clone["cloned_count"] == 1
        cloned_qid = d_clone["question_ids"][0]
        cloned_q = Question.objects.get(id=cloned_qid)
        assert cloned_q.created_by_id == t2.id
        assert cloned_q.status == QuestionStatus.APPROVED
        assert cloned_q.source_question_id is None
        assert cloned_q.images.count() == 1

        # Word 三种模式导出验证
        for mode in ("student", "teacher", "answer_end"):
            ex = c2.post(
                "/api/v1/questions/export-docx/",
                {
                    "title": f"导出测试-{mode}",
                    "mode": mode,
                    "question_ids": [cloned_qid],
                },
                format="json",
            )
            assert ex.status_code == 200
            raw_bytes = ex.content
            assert raw_bytes[:2] == b"PK"
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                assert "word/document.xml" in zf.namelist()
            doc = docx.Document(io.BytesIO(raw_bytes))
            full_text = "\n".join(p.text for p in doc.paragraphs)
            assert "公差带" in full_text
    finally:
        set_backend(None)
