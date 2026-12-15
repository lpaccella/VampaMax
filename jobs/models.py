from django.db import models

from companies.models import Company


class Job(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="jobs")
    result = models.CharField(max_length=255, blank=True)
