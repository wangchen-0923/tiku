"""把批次 D/E 的截图整理成相册（index.html + 全流程长图）。

用法：

    python scripts/build_de_album.py
"""

from __future__ import annotations

import html
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

SRC = Path(r"D:\tiku\artifacts\de_screens")
OUT = Path(r"D:\tiku\artifacts\de_album")

#: (文件名, 标题, 说明)
ROWS: list[tuple[str, str, str]] = [
    (
        "01-admin-review-queue",
        "① 学校平台账户进得了审核台，看到的是本校的队列",
        "放开前这一页只有系统管理员能进 —— 而学校账户在界面上就叫「平台管理员」，"
        "他看不到队列，学校提交的题就没有本校的人能审。现在能进了，"
        "但范围收窄到本校：最后一格统计写「本校提交总数 3」而不是「公共库总题数」，"
        "表格也没有「来源」列（全是自己学校，一列重复的校名纯占地方）。",
    ),
    (
        "02-admin-review-detail",
        "② 详情抽屉：看全文 + 提交信息 + 直接审",
        "状态原来渲染成枚举码 <code>PENDING_REVIEW</code>，现在是「待审」；"
        "抽屉里补了提交备注、知识点数、配图数 —— 这些原只在列表行上有，"
        "点进详情就看不到，审核员得关抽屉回去再看一遍。"
        "底部「通过 / 驳回」是这次加的：审核动作不必再退回列表找那一行。",
    ),
    (
        "03-admin-review-after-approve",
        "③ 通过之后：数字与列表同时变（同源）",
        "待审 1→0、已通过 1→2，列表变成「没有符合条件的题目」。"
        "统计和列表用的是同一个 <code>submitting_org_id</code> —— "
        "两者分开算就会出现「待审 3、列表 0 条」那种自相矛盾的画面。",
    ),
    (
        "04-admin-teacher-accounts-credit",
        "④ 教师账号页多了「积分」列（改之前）",
        "上面一个数是<b>余额</b>，下面一行是<b>本月已用 / 本月配额</b>。"
        "两个数字必须同屏：只看余额分不清「够用」还是「早就补过」。"
        "「未发放」是「这个账号还没有积分账户」，与「余额 0」不是一回事。",
    ),
    (
        "05-admin-quota-dialog-inherit",
        "⑤ 积分弹窗：跟随积分规则（默认态）",
        "「每月按角色默认发放 <b>500</b> 分。以后在「积分」页改规则，这个账号也跟着变。」"
        "—— 这一态存的是 <code>monthly_quota = null</code>，"
        "与「设成 0」在数据库里是两件事。",
    ),
    (
        "06-admin-quota-dialog-fixed",
        "⑥ 关掉开关 → 固定额度（填 200）",
        "三态在这里分开：跟随默认（null）/ 不发放（0）/ 固定额度（正数）。"
        "黄色那条是后果说明，不是装饰：<b>这里只决定下次发放多少，"
        "已经到账的分不会因为调低配额被收回</b> —— 想收回要走「调账」，那条会留流水。",
    ),
    (
        "07-admin-quota-saved",
        "⑦ 保存后：该行变成「本月 0 / 200」",
        "200 显示为主色（手动设过），500 那种按角色默认的显示为灰色 —— "
        "「这个人是特例」一眼能看出来。PATCH 返回的是<b>新</b>值，列表不用再拉一次。",
    ),
    (
        "08-admin-quota-bulk",
        "⑧ 批量设积分：同一个弹窗，先告诉你改多少人",
        "「将应用到本机构<b>全部在岗教师</b>」—— 批量入口进来时没有那一行复选框，"
        "不说清影响面的话，「保存」按下去改的是全机构而弹窗上没有任何提示。"
        "后端只动 TEACHER，管理员的配额不变（验收脚本钉死了这条）。",
    ),
    (
        "09-teacher-my-shares",
        "⑨ 教师端「我的共享」：终于知道自己那道题在哪",
        "提交成功原来只有一个 toast，之后状态只能问管理员。现在四个状态页签带数字："
        "待审核 0 / 已通过 1 / 已驳回 1 / 已下架 0。"
        "状态数字由后端按<b>全量</b>算，筛「已驳回」时「待审核」不会变成 0。",
    ),
    (
        "10-teacher-my-shares-rejected",
        "⑩ 已驳回：理由就在视野内",
        "驳回理由是教师收到的<b>唯一</b>反馈（存在 <code>source_ref.reject_reason</code> 里）。"
        "它不能藏在展开行或详情页：老师点进来只看到「已驳回」三个字，"
        "等于不告诉他为什么。",
    ),
    (
        "11-teacher-public-bank-has-new",
        "⑪ 闭环：通过后另一教师能在公共库看到并下载",
        "教师提交 → 学校管理员审核通过 → 公共题库搜得到（#19883，状态「已通过」，"
        "操作有「详情 / 下载到本校」）。下载时仍然要手动绑定知识点（批次 B 的 D6）。",
    ),
]

CSS = """
  :root { --line:#e6e8ec; --ink:#1f2430; --sub:#6b7280; --bg:#f6f7f9; }
  * { box-sizing:border-box; }
  body { margin:0; padding:36px 40px 64px; background:var(--bg); color:var(--ink);
         font:14px/1.7 "Microsoft YaHei",system-ui,sans-serif; }
  h1 { font-size:26px; margin:0 0 6px; }
  .lead { color:var(--sub); margin:0 0 22px; max-width:1000px; }
  .note { background:#fff; border:1px solid var(--line); border-left:4px solid #1f6feb;
           border-radius:10px; padding:14px 18px; margin-bottom:22px; }
  .note b { color:#1f6feb; }
  .note.warn { border-left-color:#e6a23c; }
  .note.warn b { color:#b45309; }
  .row { background:#fff; border:1px solid var(--line); border-radius:14px;
          padding:18px 20px 22px; margin-bottom:22px; }
  .row h2 { font-size:17px; margin:0 0 6px; }
  .row .desc { color:#4b5563; font-size:13px; margin:0 0 12px; }
  .row img { width:100%; border:1px solid var(--line); border-radius:10px; display:block; }
  code { background:#f3f4f6; padding:1px 6px; border-radius:4px; font-size:12px; }
"""


def build_html() -> None:
    parts = [
        "<!doctype html>",
        '<html lang="zh-CN"><head><meta charset="utf-8">',
        "<title>批次 D / E 验收 · 教师积分配置与公共题库体验</title>",
        f"<style>{CSS}</style></head><body>",
        "<h1>批次 D / E 验收 · 教师积分配置与公共题库体验</h1>",
        '<p class="lead">'
        "D：管理员能给<b>单个</b>教师设月配额（此前只有全机构统一的角色默认值）；"
        "E：审核权限从「只有系统管理员」放开到「学校平台账户审本校的」，"
        "并补上教师端的「我的共享」。"
        "</p>",
        '<div class="note">'
        "<b>后端断言：</b>"
        "<code>verify_batch_d_quota.py</code> 28/28 · "
        "<code>verify_batch_e_share.py</code> 30/30 · "
        "pytest 546 passed（排除 3 个依赖 redis 的健康检查）。"
        "<br><b>最关键的一条：</b>配额设 0 时，发放必须跳过 —— "
        "写成 <code>monthly_quota or quota_for_role(...)</code> 会让「0」被当成空，"
        "静默回落成角色默认值，而界面上那个 0 一直显示着。"
        "</div>",
        '<div class="note warn">'
        "<b>按 AGENTS.md 规则 1 删掉的文案与调整的布局：</b>"
        "<br>① 删掉审核台页头「教师提交的公共题库题目在这里审核。通过后全平台可见；"
        "驳回必须填理由」整段 —— 判据是「删掉后不影响完成当前动作」，"
        "理由的提示在驳回弹窗里（「老师只能看到这段话」），页头只是重复。"
        "<br>② 学校账户视角把「来源」列换成「课程」列（来源全是本校，纯占地方，"
        "还让人误以为在看别校的题）。"
        "<br>③ 「我的共享」课程列删掉任务名：150px 里折四行把行高撑开一倍，"
        "而课程名已足够定位。"
        "<br>④ 没删的是三条<b>后果说明</b>（不是装饰）：配额「0 = 不发放」、"
        "「已到账的分不会被收回」、批量「将应用到全部在岗教师」——"
        "删了会让人做错事。"
        "</div>",
    ]

    for stem, title, desc in ROWS:
        img = SRC / f"{stem}.png"
        if not img.exists():
            print(f"（缺图，跳过：{stem}）")
            continue
        parts.append(
            '<section class="row">'
            f"<h2>{html.escape(title)}</h2>"
            f'<p class="desc">{desc}</p>'
            f'<img src="../de_screens/{html.escape(stem)}.png" alt="{html.escape(title)}">'
            "</section>"
        )

    parts.append("</body></html>")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "index.html").write_text("\n".join(parts), encoding="utf-8")
    print(f"已写 {OUT / 'index.html'}")


def build_long_image() -> None:
    """全流程长图：每张截图上面压一条标题，竖向拼。"""
    from PIL import Image, ImageDraw, ImageFont

    items = [(s, t) for s, t, _ in ROWS if (SRC / f"{s}.png").exists()]
    if not items:
        print("（没有可拼的图）")
        return

    imgs = [Image.open(SRC / f"{s}.png").convert("RGB") for s, _ in items]
    width = max(im.width for im in imgs)
    bar_h = 56
    gap = 18

    font: ImageFont.ImageFont
    for candidate in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\msyhbd.ttc",
    ):
        try:
            font = ImageFont.truetype(candidate, 24)
            break
        except Exception:
            continue
    else:  # pragma: no cover
        font = ImageFont.load_default()

    total_h = sum(bar_h + im.height + gap for im in imgs) + gap
    canvas = Image.new("RGB", (width + gap * 2, total_h), (246, 247, 249))
    draw = ImageDraw.Draw(canvas)

    y = gap
    for (stem, title), im in zip(items, imgs):
        draw.rectangle(
            [gap, y, gap + width, y + bar_h - 10], fill=(255, 255, 255)
        )
        draw.text((gap + 16, y + 8), title, fill=(31, 36, 48), font=font)
        y += bar_h
        canvas.paste(im, (gap + (width - im.width) // 2, y))
        y += im.height + gap

    out = OUT / "de-flow.png"
    canvas.save(out, "PNG", optimize=True)
    print(f"已写 {out}（{canvas.width}×{canvas.height}）")


def main() -> int:
    build_html()
    build_long_image()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
