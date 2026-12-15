import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("companies", "0003_sources")]

    operations = [
        migrations.CreateModel(
            name="CompanyQuery",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[("literal", "Literal"), ("template", "Template")], max_length=8
                    ),
                ),
                ("original_text", models.TextField()),
                ("enabled", models.BooleanField(default=False)),
                (
                    "company_source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="queries",
                        to="companies.companysource",
                    ),
                ),
            ],
        ),
    ]
