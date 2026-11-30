"""扫描并关闭过期练习。

用法：:

    python manage.py expire_practice_sets              # 全部机构
    python manage.py expire_practice_sets --org-id 1   # 指定机构

将状态为 PUBLISHED、创建时间超过有效期的练习置为 EXPIRED，
避免学生端「待完成」列表长期堆积已失效任务。
"""
from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.practice.services import PracticeService


class Command(BaseCommand):
    help = "将超过有效期的已发布练习置为 EXPIRED"

    def add_arguments(self, parser):
        parser.add_argument(
            "--org-id", type=int, default=None,
            help="只扫描指定机构；不传则扫描全部",
        )

    def handle(self, *args, **options):
        org_id = options.get("org_id")
        n = PracticeService.expire_due(org_id=org_id)
        self.stdout.write(self.style.SUCCESS(
            f"expire_practice_sets: 关闭过期练习 {n} 份"
            + (f"（org_id={org_id}）" if org_id else "")
        ))
