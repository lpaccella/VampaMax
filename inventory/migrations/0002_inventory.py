import django.db.models.deletion
from django.contrib.postgres.operations import CryptoExtension
from django.db import migrations, models
from django.db.models.functions import SHA256


class Migration(migrations.Migration):
    dependencies = [
        ("companies", "0005_credentials"),
        ("inventory", "0001_search_runs"),
    ]

    operations = [
        CryptoExtension(),
        migrations.CreateModel(
            name="Resource",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("storage_type", models.TextField(db_collation="C")),
                ("bucket", models.TextField(db_collation="C")),
                ("path", models.TextField(db_collation="C")),
                ("first_detected_at", models.DateTimeField()),
                ("last_observed_at", models.DateTimeField()),
                (
                    "company_source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="resources",
                        to="companies.companysource",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        "company_source",
                        "storage_type",
                        "bucket",
                        SHA256("path"),
                        name="unique_storage_resource_per_company_source",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(last_observed_at__gte=models.F("first_detected_at")),
                        name="resource_observation_dates_in_order",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="Observation",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("observed_at", models.DateTimeField()),
                ("name", models.TextField()),
                ("size_bytes", models.PositiveBigIntegerField(blank=True, null=True)),
                ("published_at", models.DateTimeField(blank=True, null=True)),
                ("modified_at", models.DateTimeField(blank=True, null=True)),
                ("captured_at", models.DateTimeField(blank=True, null=True)),
                ("publisher", models.TextField(blank=True, null=True)),
                ("attribution_evidence", models.JSONField(blank=True, default=list)),
                (
                    "attribution_confidence",
                    models.CharField(
                        choices=[("unconfirmed", "Unconfirmed"), ("confirmed", "Confirmed")],
                        default="unconfirmed",
                        max_length=11,
                    ),
                ),
                (
                    "resource",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="observations",
                        to="inventory.resource",
                    ),
                ),
                (
                    "search_run_query",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="observations",
                        to="inventory.searchrunquery",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=["resource", "search_run_query"], name="unique_resource_per_run_query"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(attribution_confidence__in=["unconfirmed", "confirmed"]),
                        name="known_attribution_confidence",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="Provenance",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("url", models.TextField(blank=True, null=True)),
                ("provider_id", models.TextField(blank=True, null=True)),
                ("provider_bucket_id", models.TextField(blank=True, null=True)),
                (
                    "observation",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="provenance",
                        to="inventory.observation",
                    ),
                ),
            ],
        ),
    ]
