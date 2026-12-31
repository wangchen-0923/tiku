from django.db import migrations
from django.db.models import Q


def backfill_mentions_figure(apps, schema_editor):
    from apps.questionbank.models import FIGURE_MENTION_KEYWORDS

    Question = apps.get_model("questionbank", "Question")
    cond = Q()
    for kw in FIGURE_MENTION_KEYWORDS:
        cond |= Q(stem_text__contains=kw)
    Question._base_manager.filter(cond).update(mentions_figure=True)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("questionbank", "0017_question_mentions_figure_and_image_index"),
    ]

    operations = [
        migrations.RunPython(backfill_mentions_figure, noop_reverse),
    ]
