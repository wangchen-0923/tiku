"""框选切题的地基（P0-1）：坐标换算、页表摊平、源文件留档。

★★ 这个文件守的是三件**不会报错**的事：

| 守什么 | 错了会怎样 |
|---|---|
| `pts_to_px` 换算 | PDF 点当 px 用 → 框整体偏到左上角，看着像"页图渲染错了" |
| `lines_per_page` 的页号对齐 | 页号取错行 → 第 3 页的框吸附到第 1 页的字上 |
| `start_batch` 写 `file_keys` | 源文件读完就丢 → 框选重裁图只能拿 200dpi 页图凑，虚实线糊成一片 |

★ 前两条是纯函数，不碰库；第三条要真跑一次导入（自建 PDF，不依赖任何存量文件）。
"""

from __future__ import annotations

import pytest

from apps.accounts.models import Role, User
from apps.ingest.extract import OCR_DPI
from apps.ingest.models import IngestBatch, IngestPage
from apps.ingest.pages import lines_per_page, px_per_pt, pts_to_px
from apps.ingest.pipeline import start_batch
from apps.org.models import Org, OrgType

pytestmark = pytest.mark.django_db


# ══════════════════════════════════════════════════════════════
#  一、坐标换算
# ══════════════════════════════════════════════════════════════


def test_pts_to_px_uses_200dpi_ratio():
    """A4 高 842 点，200dpi 下应是 2339 px 左右（842 × 200/72）。

    ★ 用"点"当"px"直接用，842 会变成 842px —— 一页纸只占屏幕三分之一，
      而代码不会报任何错。
    """
    assert px_per_pt(OCR_DPI) == pytest.approx(200 / 72)
    assert pts_to_px(842) == pytest.approx(2338.89, abs=0.01)
    assert pts_to_px(72) == pytest.approx(200.0)


def test_pts_to_px_is_dpi_parametric():
    """换 DPI 时换算跟着变：300dpi 下同样 72 点 = 300px。

    ★ 配图裁剪要 300dpi（虚实线在 200dpi 下糊），
      若换算写死 200/72，裁出来的图会整体缩小 1/3。
    """
    assert pts_to_px(72, dpi=300) == pytest.approx(300.0)


# ══════════════════════════════════════════════════════════════
#  二、页表摊平
# ══════════════════════════════════════════════════════════════


def test_lines_per_page_prefers_px_over_pts():
    """两个都给时只认 px —— 点换 px 再走一遍会在非 200dpi 批次上错位。"""
    rows = lines_per_page(
        lines=["第一行", "第二行"],
        page_of=[1, 2],
        bboxes_px=[[10, 20, 30, 40], [50, 60, 70, 80]],
        bboxes_pts=[[999, 999, 999, 999], [999, 999, 999, 999]],
    )
    assert rows[1][0]["bbox"] == [10.0, 20.0, 30.0, 40.0]
    assert rows[2][0]["bbox"] == [50.0, 60.0, 70.0, 80.0]


def test_lines_per_page_converts_pts_to_px():
    """只有点坐标（文本层 PDF）时必须换算，不能原样入库。"""
    rows = lines_per_page(
        lines=["题面"],
        page_of=[1],
        bboxes_px=None,
        bboxes_pts=[[72, 144, 360, 180]],
    )
    assert rows[1][0]["bbox"] == [200.0, 400.0, 1000.0, 500.0]
    assert rows[1][0]["y"] == 400.0


def test_lines_per_page_returns_empty_on_length_mismatch():
    """坐标条数与行数对不上时**返回空**，不按最短的那份硬配。

    ★ 硬配的后果是"第 1 行拿到第 5 行的框"，框选时看着有反应、位置全错。
      宁可没有页表（框选退化为整页识别），也不要错位的页表。
    """
    assert lines_per_page(
        lines=["a", "b", "c"], page_of=[1, 1, 1],
        bboxes_px=[[1, 1, 2, 2]], bboxes_pts=None,
    ) == {}


def test_lines_per_page_returns_empty_without_coords():
    """Word/Excel 没有坐标 → 空表（框选对它们本来就不适用）。"""
    assert lines_per_page(
        lines=["a"], page_of=[1], bboxes_px=None, bboxes_pts=None
    ) == {}


# ══════════════════════════════════════════════════════════════
#  三、导入时落页表 + 源文件留档
# ══════════════════════════════════════════════════════════════


@pytest.fixture
def world():
    org = Org.objects.create(name="柳市职校", type=OrgType.SCHOOL)
    user = User.objects.create_user(
        username="t_ingest_pages", password="x", org=org,
        role=Role.TEACHER, real_name="导入老师",
    )
    return {"org": org, "user": user}


@pytest.fixture
def memory_storage():
    """用内存存储，避免测试依赖本地磁盘与真实 OSS。"""
    from apps.media.storage import MemoryStorage, set_backend

    set_backend(MemoryStorage())
    yield
    set_backend(None)


def _tiny_pdf() -> bytes:
    """造一份两题、有文本层的最小 PDF（自建，不读任何存量文件）。"""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    lines = [
        "1. 带传动的传动比等于主动轮转速与从动轮转速之比。",
        "A. 正确  B. 错误",
        "2. 渐开线齿轮的标准压力角为 20 度。",
        "A. 正确  B. 错误",
    ]
    y = 90.0
    for text in lines:
        page.insert_text((72, y), text, fontsize=11, fontname="china-s")
        y += 22.0
    return doc.tobytes()


def test_start_batch_archives_source_and_page_rows(world, memory_storage):
    """导入后：源文件有 asset、`file_keys` 有值、页表有行且 bbox 是 px。"""
    data = _tiny_pdf()
    result = start_batch(
        org_id=world["org"].id, user=world["user"],
        filename="真题样例.pdf", data=data,
    )
    batch = IngestBatch.objects.get(pk=result["batch_id"])

    # ① 源文件留档（以前 `file_keys` 全项目零写入点，源文件读完就丢）
    assert batch.file_keys, "源文件没有留档：框选将无法按 300dpi 重裁配图"
    from apps.media.models import Asset

    # ★ 2026-11-09：`file_keys` 现在是 `[{asset_id, role}]`（试卷 + 答案文件）。
    #   这里断言的是**源文件**角色，不是「数组第一个元素」。
    from apps.ingest import filekeys

    src = Asset.objects.get(pk=filekeys.paper_asset_ids(batch.file_keys)[0])
    assert src.kind == "UPLOAD_SOURCE"
    assert src.org_id == world["org"].id

    # ② 页表落库，且坐标是**图 px**（不是 PDF 点）
    pages = list(IngestPage.objects.filter(batch=batch).order_by("page_no"))
    assert pages, "没有页表：框选没有可吸附的行"
    assert pages[0].page_no == 1
    assert pages[0].dpi == OCR_DPI
    rows = pages[0].lines
    assert rows and rows[0]["text"].startswith("1.")
    # 72pt 起的行，200dpi 下 x0 应 ≈ 200px；若没换算会是 72
    assert rows[0]["bbox"][0] == pytest.approx(200.0, abs=2.0)
    assert rows[0]["y"] == rows[0]["bbox"][1]


def test_page_rows_unique_per_batch(world):
    """同一批次同一页只能有一行 —— 否则前端拿到两份行表，框吸附会抖。"""
    from django.db import IntegrityError, transaction

    batch = IngestBatch.objects.create(
        org=world["org"], created_by=world["user"], source_type="PDF",
    )
    IngestPage.objects.create(batch=batch, page_no=1, lines=[])
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            IngestPage.objects.create(batch=batch, page_no=1, lines=[])


# ══════════════════════════════════════════════════════════════
#  四、页接口（P0-2）
# ══════════════════════════════════════════════════════════════


def _client_of(user):
    from rest_framework.test import APIClient

    c = APIClient()
    c.force_authenticate(user=user)
    return c


@pytest.fixture
def batch_with_pages(world, memory_storage):
    """真导入一份 PDF，拿到带页表的批次。"""
    result = start_batch(
        org_id=world["org"].id, user=world["user"],
        filename="真题样例.pdf", data=_tiny_pdf(),
    )
    return IngestBatch.objects.get(pk=result["batch_id"])


def test_pages_list_returns_page_rows(world, batch_with_pages):
    c = _client_of(world["user"])
    r = c.get(f"/api/v1/ingest/batches/{batch_with_pages.id}/pages/")
    assert r.status_code == 200, r.content
    body = r.json()["data"]
    assert body["rebuildable"] is True
    assert [p["page_no"] for p in body["pages"]] == [1]
    assert body["pages"][0]["line_count"] > 0
    # 页图是懒渲染，此刻还没有
    assert body["pages"][0]["has_image"] is False


def test_page_detail_returns_lines_with_bbox(world, batch_with_pages):
    """行表必须**带 bbox**：前端靠它把框吸附到最近的整行。"""
    c = _client_of(world["user"])
    r = c.get(f"/api/v1/ingest/batches/{batch_with_pages.id}/pages/1/")
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["lines"], "页表为空，前端无法吸附"
    first = data["lines"][0]
    assert set(first) >= {"text", "bbox", "y"}
    assert len(first["bbox"]) == 4
    assert data["dpi"] == OCR_DPI


def test_page_image_renders_lazily_and_caches(world, batch_with_pages):
    """页图第一次要时渲染，第二次不再渲染（asset 复用）。

    ★ 守的是"每次打开都重渲染"这个性能坑：20 页扫描件一页 6 秒，
      不缓存的话打开一次框选页要两分钟。
    """
    c = _client_of(world["user"])
    url = f"/api/v1/ingest/batches/{batch_with_pages.id}/pages/1/image/"
    r1 = c.get(url)
    assert r1.status_code == 200, r1.content
    assert r1["Content-Type"] == "image/png"
    assert len(r1.content) > 1000

    page = IngestPage.objects.get(batch=batch_with_pages, page_no=1)
    assert page.asset_id
    assert page.width > 0 and page.height > 0
    first_asset = page.asset_id

    r2 = c.get(url)
    assert r2.status_code == 200
    page.refresh_from_db()
    assert page.asset_id == first_asset, "第二次访问又渲染了一张新页图"


def test_page_detail_404_for_unknown_page(world, batch_with_pages):
    c = _client_of(world["user"])
    r = c.get(f"/api/v1/ingest/batches/{batch_with_pages.id}/pages/9/")
    assert r.status_code == 404


def test_pages_of_other_org_is_invisible(world, batch_with_pages):
    """别校老师看不到本校批次的页表（越权不能只靠前端不点）。"""
    other_org = Org.objects.create(name="别校", type=OrgType.SCHOOL)
    other = User.objects.create_user(
        username="t_ingest_pages_2", password="x", org=other_org,
        role=Role.TEACHER, real_name="别校老师",
    )
    c = _client_of(other)
    r = c.get(f"/api/v1/ingest/batches/{batch_with_pages.id}/pages/")
    assert r.status_code == 404


# ══════════════════════════════════════════════════════════════
#  五、配图裁剪（P0-4）
# ══════════════════════════════════════════════════════════════


def test_px_to_pts_is_inverse_of_pts_to_px():
    """px→点→px 必须回到原值；否则裁图会缩到 36%（72/200）且不报错。"""
    from apps.ingest.pages import px_to_pts

    assert px_to_pts(pts_to_px(500)) == pytest.approx(500.0)
    assert px_to_pts(200) == pytest.approx(72.0)


def test_crop_figure_renders_at_300dpi(world, batch_with_pages):
    """裁 200px 的框（=72 点），300dpi 下应得约 300px —— 不是 200px。

    ★ 若把 200dpi 的框当"点"直接传，会裁出 200/2.78 ≈ 72px 的一块，
      老师看到的是"一小块糊图"，而接口 200。
    """
    from apps.ingest.pages import crop_figure
    from apps.media.models import Asset

    asset, width, height = crop_figure(batch_with_pages, 1, [200, 200, 400, 400])
    assert asset.kind == "QUESTION_FIGURE"
    assert asset.dpi == 300
    assert 290 <= width <= 310, f"宽 {width}px，不是 300dpi 的换算结果"
    assert 290 <= height <= 310
    assert Asset.objects.filter(pk=asset.id).exists()


def test_crop_figure_endpoint_returns_asset(world, batch_with_pages):
    c = _client_of(world["user"])
    r = c.post(
        f"/api/v1/ingest/batches/{batch_with_pages.id}/figures/",
        {"page": 1, "rect": [100, 100, 500, 400]}, format="json",
    )
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["asset_id"]
    assert data["width"] > 0 and data["height"] > 0
    assert data["dpi"] == 300


def test_crop_figure_without_source_file_is_explicit(world):
    """老批次（没有 source 留档）→ 400 且说清原因，不返回空图。"""
    batch = IngestBatch.objects.create(
        org=world["org"], created_by=world["user"], source_type="PDF",
    )
    IngestPage.objects.create(batch=batch, page_no=1, lines=[], width=1000)
    c = _client_of(world["user"])
    r = c.post(f"/api/v1/ingest/batches/{batch.id}/figures/",
               {"page": 1, "rect": [10, 10, 100, 100]}, format="json")
    assert r.status_code == 400, r.content
    assert "源文件" in str(r.json())


# ══════════════════════════════════════════════════════════════
#  六、批次用途（P0-5）：框选录入不跑切题
# ══════════════════════════════════════════════════════════════


def test_manual_purpose_skips_segmentation(world):
    """`purpose=MANUAL` 只备页表，**不切题、不建 IngestItem**。

    ★ 守的是「导入批次列表里冒出一批假活」：MANUAL 若也跑切题，
      会生成 25 条永远不会 apply 的 PENDING 题，老师看到「25 题待确认」
      会以为昨天的活没干完。
    """
    from apps.ingest.models import PURPOSE_MANUAL, IngestItem

    res = start_batch(
        org_id=world["org"].id, user=world["user"],
        filename="真题卷.pdf", data=_tiny_pdf(), purpose=PURPOSE_MANUAL,
    )
    batch = IngestBatch.objects.get(pk=res["batch_id"])

    assert batch.purpose == PURPOSE_MANUAL
    assert res["detected"] == 0
    assert res["pages"] >= 1
    assert IngestItem.objects.filter(batch=batch).count() == 0, (
        "MANUAL 批次建了 IngestItem —— 切题没跳过"
    )
    # 页表照建（画布与吸附全靠它）
    assert IngestPage.objects.filter(batch=batch).exists()


def test_bank_list_hides_manual_batches(world):
    """默认列表只列题库批次；要看框选批次得显式 `?purpose=MANUAL`。"""
    from apps.ingest.models import PURPOSE_MANUAL

    bank = start_batch(org_id=world["org"].id, user=world["user"],
                       filename="题库卷.pdf", data=_tiny_pdf())
    manual = start_batch(org_id=world["org"].id, user=world["user"],
                         filename="真题卷.pdf", data=_tiny_pdf(),
                         purpose=PURPOSE_MANUAL)

    c = _client_of(world["user"])
    ids = [b["id"] for b in
           c.get("/api/v1/ingest/batches/").json()["data"]["items"]]
    assert bank["batch_id"] in ids
    assert manual["batch_id"] not in ids

    ids2 = [b["id"] for b in
            c.get("/api/v1/ingest/batches/?purpose=MANUAL")
            .json()["data"]["items"]]
    assert manual["batch_id"] in ids2
    assert bank["batch_id"] not in ids2


def test_manual_purpose_rejects_xlsx(world):
    """Excel 没有版面坐标 —— 明确拒绝，而不是给一个 0 页的空批次。

    ★ 用 openpyxl 造**真** xlsx：手工拼一个空 zip 会先崩在 Excel 解析
      （`FILE_UNREADABLE`），测到的就不是这条判据了。
    """
    import io

    from openpyxl import Workbook

    from apps.common.exceptions import ZfError

    wb = Workbook()
    ws = wb.active
    ws.append(["题号", "题干", "答案"])
    ws.append([1, "带传动的传动比", "A"])
    buf = io.BytesIO()
    wb.save(buf)

    with pytest.raises(ZfError) as ei:
        start_batch(org_id=world["org"].id, user=world["user"],
                    filename="题目表.xlsx", data=buf.getvalue(),
                    purpose="MANUAL")
    assert "PURPOSE_MISMATCH" in str(getattr(ei.value, "extra", "")) or (
        "框选" in str(ei.value))
