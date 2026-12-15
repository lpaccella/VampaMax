import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [("companies", "0005_credentials")]

    operations = [
        migrations.CreateModel(
            name="SearchRun",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("queued", "Queued"),
                            ("running", "Running"),
                            ("waiting_retry", "Waiting for retry"),
                            ("paused", "Paused"),
                            ("completed", "Completed"),
                            ("failed", "Failed"),
                        ],
                        default="queued",
                        max_length=13,
                    ),
                ),
                (
                    "coverage",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("partial", "Partial"),
                            ("complete", "Complete"),
                            ("empty", "Empty"),
                            ("restricted", "Restricted"),
                            ("failed", "Failed"),
                        ],
                        default="pending",
                        max_length=10,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("reason_code", models.CharField(blank=True, max_length=32)),
                ("reason_detail", models.TextField(blank=True)),
                ("request_count", models.PositiveIntegerField(default=0)),
                (
                    "company_source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="search_runs",
                        to="companies.companysource",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="SearchRunQuery",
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
                ("effective_query", models.TextField()),
                ("position", models.JSONField(blank=True, null=True)),
                (
                    "coverage",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("partial", "Partial"),
                            ("complete", "Complete"),
                            ("empty", "Empty"),
                            ("restricted", "Restricted"),
                            ("failed", "Failed"),
                        ],
                        default="pending",
                        max_length=10,
                    ),
                ),
                ("pages_processed", models.PositiveIntegerField(default=0)),
                ("reference_count", models.PositiveIntegerField(default=0)),
                ("retry_count", models.PositiveIntegerField(default=0)),
                ("next_retry_at", models.DateTimeField(blank=True, null=True)),
                ("reason_code", models.CharField(blank=True, max_length=32)),
                ("reason_detail", models.TextField(blank=True)),
                (
                    "company_query",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="search_run_queries",
                        to="companies.companyquery",
                    ),
                ),
                (
                    "search_run",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="queries",
                        to="inventory.searchrun",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="searchrun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    status__in=["queued", "running", "waiting_retry", "paused", "completed", "failed"]
                ),
                name="known_search_run_status",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchrun",
            constraint=models.UniqueConstraint(
                condition=models.Q(status__in=("queued", "running", "waiting_retry", "paused")),
                fields=("company_source",),
                name="unique_active_search_run_per_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchrunquery",
            constraint=models.UniqueConstraint(
                fields=("search_run", "company_query"), name="unique_query_per_search_run"
            ),
        ),
    ]
