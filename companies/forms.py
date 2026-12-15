from datetime import datetime, timezone as datetime_timezone
from zoneinfo import ZoneInfo

from django import forms
from django.core.validators import validate_domain_name
from django.utils.timezone import now

from .models import Company, CompanyQuery, CompanySource, Source


class CompanyCreateForm(forms.ModelForm):
    domain = forms.CharField(
        label="Initial domain",
        max_length=255,
        validators=[validate_domain_name],
    )

    class Meta:
        model = Company
        fields = ["name", "domain"]


class CompanyScheduleForm(forms.ModelForm):
    first_due_at = forms.CharField(
        label="First due date and time",
        required=False,
        widget=forms.TextInput(attrs={"type": "datetime-local", "step": "1"}),
        help_text="Use the selected time zone. Required to activate or change an operational schedule.",
    )

    class Meta:
        model = Company
        fields = ["monitoring_interval", "time_zone"]

    def __init__(self, *args, activate=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.activate = activate
        self.original_interval = self.instance.monitoring_interval
        self.original_zone = self.instance.time_zone
        self.fields["monitoring_interval"].required = True
        self.fields["time_zone"].required = True

    def clean(self):
        data = super().clean()
        changed = (
            data.get("monitoring_interval") != self.original_interval
            or data.get("time_zone") != self.original_zone
        )
        needs_date = (
            self.activate and self.instance.monitor_next_due_at is None
        ) or (changed and self.instance.monitor_next_due_at is not None)
        value = data.get("first_due_at")
        if not value:
            if needs_date:
                self.add_error("first_due_at", "Choose a future first due date and time.")
            return data
        try:
            local = datetime.fromisoformat(value)
            if local.tzinfo is not None or "T" not in value:
                raise ValueError
        except ValueError:
            self.add_error("first_due_at", "Enter a local date and time.")
            return data
        if "time_zone" not in data:
            return data
        due_at = local.replace(tzinfo=ZoneInfo(data["time_zone"]), fold=0).astimezone(
            datetime_timezone.utc
        )
        if due_at <= now():
            self.add_error("first_due_at", "The first due date must be in the future.")
        else:
            data["due_at"] = due_at
            data["anchor_day"] = local.day
            data["anchor_time"] = local.time()
        return data

    def save(self, commit=True):
        company = super().save(commit=False)
        if "due_at" in self.cleaned_data:
            company.monitor_next_due_at = self.cleaned_data["due_at"]
            company.monitor_anchor_day = self.cleaned_data["anchor_day"]
            company.monitor_anchor_time = self.cleaned_data["anchor_time"]
        if self.activate:
            company.monitor_active = True
        if commit:
            company.save(update_fields=[
                "monitoring_interval", "time_zone", "monitor_active",
                "monitor_next_due_at", "monitor_anchor_day", "monitor_anchor_time",
            ])
        return company


class CompanySourcesForm(forms.Form):
    sources = forms.MultipleChoiceField(
        label="Enabled sources",
        choices=Source.choices,
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )


class CompanySourceChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, source):
        label = source.get_source_display()
        return label if source.enabled else f"{label} (disabled)"


class CompanyQueryForm(forms.ModelForm):
    company_source = CompanySourceChoiceField(queryset=CompanySource.objects.none(), label="Source")
    original_text = forms.CharField(strip=False, widget=forms.Textarea)

    class Meta:
        model = CompanyQuery
        fields = ["company_source", "kind", "original_text", "enabled"]
        labels = {"kind": "Query type"}

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["company_source"].queryset = company.sources.order_by("source")


class CompanyCredentialForm(forms.Form):
    company_source = CompanySourceChoiceField(queryset=CompanySource.objects.none(), label="Source")
    token = forms.CharField(
        label="New token",
        required=False,
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["company_source"].queryset = company.sources.order_by("source")
