import uuid

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.common.constants import QuestionType
from apps.exam.models import ExamFolder, ExamItem, ExamPaper, ExamType
from apps.knowledge.models import Course
from apps.org.models import Org, OrgType


@pytest.mark.django_db
def test_exam_folder_tree_crud_move_and_safe_delete():
    org = Org.objects.create(name="文件夹测试机构", type=OrgType.SCHOOL)
    user = User.objects.create_user(
        username=f"ef_teacher_{uuid.uuid4().hex[:6]}",
        password="pw",
        org=org,
        role=Role.ORG_ADMIN,
    )
    course = Course.objects.create(org=org, name="机械制造", code=f"C-{uuid.uuid4().hex[:4]}")
    client = APIClient()
    client.force_authenticate(user=user)

    # 1. 创建根文件夹与子文件夹
    r_root = client.post("/api/v1/exams/folders/", {"name": "浙江省联考"}, format="json")
    assert r_root.status_code == 201
    root_id = r_root.data["data"]["id"]

    # 同级重名拦截
    r_dup = client.post("/api/v1/exams/folders/", {"name": "浙江省联考"}, format="json")
    assert r_dup.status_code == 400

    r_sub = client.post(
        "/api/v1/exams/folders/",
        {"name": "2025年", "parent_id": root_id},
        format="json",
    )
    assert r_sub.status_code == 201
    sub_id = r_sub.data["data"]["id"]

    # 禁止把父文件夹移动到自身或子文件夹下
    r_cycle = client.patch(
        f"/api/v1/exams/folders/{root_id}/",
        {"parent_id": sub_id},
        format="json",
    )
    assert r_cycle.status_code == 400

    # 2. 创建归类到子文件夹的真题卷与未归类真题卷
    p1 = ExamPaper.objects.create(
        org=org, course=course, folder_id=sub_id,
        title="2025省联考真题卷", exam_type=ExamType.PROVINCE, year=2025,
    )
    ExamItem.objects.create(
        paper=p1, seq=1, question_type=QuestionType.SINGLE_CHOICE,
        stem_text="测试题干1", options=[{"label": "A", "text": "1"}], answer_text="A",
    )
    p2 = ExamPaper.objects.create(
        org=org, course=course, folder_id=None,
        title="未归类校考卷", exam_type=ExamType.SCHOOL, year=2024,
    )

    # 3. 查询树计数
    r_tree = client.get("/api/v1/exams/folders/")
    assert r_tree.status_code == 200
    assert r_tree.data["data"]["all_count"] == 2
    assert r_tree.data["data"]["unfiled_count"] == 1
    assert r_tree.data["data"]["tree"][0]["total_paper_count"] == 1

    # 4. 父文件夹筛选自动包含子文件夹卷子；folder_id=0 仅查未归类
    r_by_root = client.get(f"/api/v1/exams/papers/?folder_id={root_id}")
    assert r_by_root.status_code == 200
    assert [x["id"] for x in r_by_root.json()["data"]["items"]] == [p1.id]

    r_unfiled = client.get("/api/v1/exams/papers/?folder_id=0")
    assert r_unfiled.status_code == 200
    assert [x["id"] for x in r_unfiled.json()["data"]["items"]] == [p2.id]

    # 5. 重命名真题卷 & 移动真题卷
    r_ren = client.patch(
        f"/api/v1/exams/papers/{p2.id}/",
        {"title": "2024校考真题卷（重命名）", "folder_id": root_id},
        format="json",
    )
    assert r_ren.status_code == 200
    assert r_ren.data["data"]["title"] == "2024校考真题卷（重命名）"
    assert r_ren.data["data"]["folder_id"] == root_id

    # 6. 安全删除子文件夹：卷子 p1 不被删除，自动上移至 root_id
    r_del_sub = client.delete(f"/api/v1/exams/folders/{sub_id}/")
    assert r_del_sub.status_code == 200
    assert r_del_sub.data["data"]["moved_papers"] == 1
    p1.refresh_from_db()
    assert p1.folder_id == root_id
    assert ExamFolder.objects.for_org(org.id).filter(pk=sub_id).count() == 0

    # 7. 删除真题卷 p2
    r_del_p2 = client.delete(f"/api/v1/exams/papers/{p2.id}/")
    assert r_del_p2.status_code == 200
    assert ExamPaper.objects.for_org(org.id).filter(pk=p2.id).count() == 0
