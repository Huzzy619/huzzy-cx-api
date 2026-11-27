"""Delete the zero-score drafts the old placeholder grading stage wrote."""

from django.db import migrations


def delete_placeholder_reviews(apps, schema_editor):
    review = apps.get_model("interactions", "QualityEvaluation")
    review.objects.filter(rubric_key="stub", status="draft", total_score=0).delete()


class Migration(migrations.Migration):
    dependencies = [("interactions", "0009_quality_review_rubric_required")]

    operations = [
        migrations.RunPython(delete_placeholder_reviews, migrations.RunPython.noop)
    ]
