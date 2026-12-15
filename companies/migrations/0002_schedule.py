import companies.models
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("companies", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="company",
            name="monitoring_interval",
            field=models.CharField(
                max_length=3,
                choices=[
                    ("1h", "1 hour"),
                    ("6h", "6 hours"),
                    ("12h", "12 hours"),
                    ("24h", "24 hours"),
                    ("48h", "48 hours"),
                    ("1w", "1 week"),
                    ("15d", "15 days"),
                    ("1mo", "1 calendar month"),
                ],
                blank=True,
            ),
        ),
        migrations.AddField(
            model_name="company",
            name="time_zone",
            field=models.CharField(
                max_length=255, choices=companies.models.iana_time_zone_choices, blank=True
            ),
        ),
    ]
