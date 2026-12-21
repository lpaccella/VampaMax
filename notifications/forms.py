from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import urlencode

from django import forms

from .models import DeliveryResolution, DeliveryStatus, EventKind, NotificationPreferences


def _has_repeated_fields(data):
    return hasattr(data, "getlist") and any(len(data.getlist(key)) != 1 for key in data)


class NotificationPreferencesForm(forms.ModelForm):
    class Meta:
        model = NotificationPreferences
        fields = [
            "enabled", "summary_time", "time_zone", "alert_policy", "initial_batch_policy",
            "permission_policy", "error_policy", "budget_policy",
        ]
        labels = {
            "enabled": "Enable notification preferences",
            "summary_time": "Daily summary time (local)",
            "time_zone": "Time zone (IANA)",
            "alert_policy": "Immediate alerts",
            "initial_batch_policy": "Initial batch",
            "permission_policy": "Permission requests",
            "error_policy": "Operational errors",
            "budget_policy": "Budget notices",
        }
        widgets = {
            "summary_time": forms.TimeInput(format="%H:%M:%S", attrs={"type": "time", "step": "1"}),
        }
        error_messages = {
            "summary_time": {"required": "Enter a local summary time."},
            "time_zone": {"required": "Choose an IANA time zone."},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field, forms.ChoiceField):
                # Never include the rejected value in an error message.
                field.error_messages["invalid_choice"] = f"Choose a valid option for {field.label}."

    def clean_enabled(self):
        # A checkbox normally treats any nonempty string as consent.
        if str(self.data.get("enabled", "")).lower() not in ("", "on", "true", "false"):
            raise forms.ValidationError("Use the checkbox to enable notifications.")
        return self.cleaned_data["enabled"]

    def clean(self):
        data = super().clean()
        if self.data.keys() - self.fields.keys() - {"csrfmiddlewaretoken"}:
            raise forms.ValidationError("Submit only notification preferences.")
        if _has_repeated_fields(self.data):
            raise forms.ValidationError("Submit each field only once.")
        return data


class HistoryFilterForm(forms.Form):
    kind = forms.ChoiceField(label="Type", required=False, choices=[("", "All types"), *EventKind.choices])
    status = forms.ChoiceField(
        label="Delivery status", required=False, choices=[("", "All statuses"), *DeliveryStatus.choices],
    )
    date_from = forms.DateField(
        label="Created from (UTC)", required=False, input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    date_to = forms.DateField(
        label="Created through (UTC)", required=False, input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )

    def clean(self):
        data = super().clean()
        if self.data.keys() - self.fields.keys() - {"page"} or _has_repeated_fields(self.data):
            raise forms.ValidationError("Use each history filter only once.")
        page = str(self.data.get("page", "1"))
        if not page.isdecimal():
            raise forms.ValidationError("Enter a positive page number.")
        data["page"] = forms.IntegerField(min_value=1).clean(page)
        start, end = data.get("date_from"), data.get("date_to")
        if end == date.max or (start and end and start > end):
            raise forms.ValidationError("Choose a valid date range.")
        return data

    def filter_events(self, events):
        data = self.cleaned_data
        if data["kind"]:
            events = events.filter(kind=data["kind"])
        if data["status"]:
            events = events.filter(status=data["status"])
        if data["date_from"]:
            events = events.filter(created_at__gte=datetime.combine(data["date_from"], time.min, UTC))
        if data["date_to"]:
            stop = data["date_to"] + timedelta(days=1)
            events = events.filter(created_at__lt=datetime.combine(stop, time.min, UTC))
        return events

    def query(self, page=None):
        params = {name: self.cleaned_data[name] for name in self.fields if self.cleaned_data[name]}
        if page is not None or self.cleaned_data["page"] != 1:
            params["page"] = page if page is not None else self.cleaned_data["page"]
        return "?" + urlencode(params) if params else ""


class DeliveryResolutionForm(forms.Form):
    attempt_id = forms.IntegerField(min_value=1, max_value=2**63 - 1, widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for closing", max_length=DeliveryResolution._meta.get_field("reason").max_length,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
    )
    verification = forms.CharField(
        label="What did you check?", max_length=DeliveryResolution._meta.get_field("verification").max_length,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
    )

    def clean(self):
        data = super().clean()
        if self.data.keys() - self.fields.keys() - {"csrfmiddlewaretoken"} or _has_repeated_fields(self.data):
            raise forms.ValidationError("Submit only the displayed review fields, once each.")
        return data
