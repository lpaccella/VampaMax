import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("companies", "0002_schedule")]

    operations = [
        migrations.CreateModel(
            name="CompanySource",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "source",
                    models.CharField(
                        choices=[
                            ("google", "Google Dorks"),
                            ("github", "GitHub"),
                            ("gitlab", "GitLab"),
                            ("postman", "Postman"),
                            ("shodan", "Shodan"),
                            ("grayhatwarfare", "GrayHatWarfare"),
                            ("urlscan", "urlscan.io"),
                            ("wayback", "Wayback Machine"),
                        ],
                        max_length=14,
                    ),
                ),
                ("enabled", models.BooleanField(default=False)),
                (
                    "company",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="sources",
                        to="companies.company",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("company", "source"), name="unique_company_source"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            source__in=[
                                "google",
                                "github",
                                "gitlab",
                                "postman",
                                "shodan",
                                "grayhatwarfare",
                                "urlscan",
                                "wayback",
                            ]
                        ),
                        name="known_source_id",
                    ),
                ],
            },
        ),
    ]
