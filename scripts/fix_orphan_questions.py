"""批次 A3 第 1 条：把 `bank_id` 为空的题挂回默认私有库。

用法：

    python scripts/fix_orphan_questions.py            # 预演（只打印）
    python scripts/fix_orphan_questions.py --apply    # 执行

★ 为什么这是缺陷而不是「历史数据的正常状态」：

  题库页按 `bank__kind=PRIVATE` 过滤（双轨 Tab 的数据源），
  `bank_id IS NULL` 的题 join 不上任何库 —— 于是它**在任何一个 Tab 里
  都不存在**，但按 id 打开详情又一切正常。

  这类题最典型的后果：组卷时「我明明有这道题，怎么抽不到」，
  而按题干搜也搜不出来（搜索走的是同一个 private_only 列表）。

★ 为什么不放进迁移：

  它是**脏数据清理**，不是结构变更。放迁移里会在每次新环境部署时
  自动执行一遍，而新环境本来就没有这些题；做成脚本能预演、能重复跑、
  能在服务器上单独执行（批次 A 当时就是这么要求的）。

★ 挂到哪个库：该机构的**默认私有库**（`QuestionBankService.require_private_bank`
  的同一口径）。没有私有库时直接报错退出，不静默跳过 ——
  「跳过」会让脚本说成功、题还是不在。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, "/app")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings")

import django  # noqa: E402

django.setup()

from apps.questionbank.models import Question, QuestionBank  # noqa: E402
from apps.questionbank.services import QuestionBankService  # noqa: E402


def main() -> int:
    apply = "--apply" in sys.argv

    orphans = list(
        Question.objects.all_orgs()
        .filter(bank__isnull=True)
        .values_list("id", "org_id", "created_by_id", "status")
    )
    if not orphans:
        print("没有 bank 为空的题，无需处理。")
        return 0

    print(f"发现 {len(orphans)} 道无库题：")
    for qid, org_id, owner, status in orphans:
        print(f"  #{qid} 机构={org_id} 创建人={owner} 状态={status}")

    if not apply:
        print("\n这是预演。确认无误后加 --apply 执行。")
        return 0

    fixed = 0
    for org_id in sorted({o[1] for o in orphans}):
        bank = QuestionBankService.require_private_bank(org_id)
        ids = [o[0] for o in orphans if o[1] == org_id]
        n = Question.objects.all_orgs().filter(
            pk__in=ids, bank__isnull=True).update(bank_id=bank.id)
        print(f"机构 {org_id} → 私有库 #{bank.id}（{bank.name}）：挂上 {n} 道")
        fixed += n

    left = Question.objects.all_orgs().filter(bank__isnull=True).count()
    print(f"\n完成：挂上 {fixed} 道，剩余无库题 {left} 道。")
    return 0 if left == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
