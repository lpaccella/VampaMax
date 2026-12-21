from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import urlencode

from django import forms

from analysis.models import AssessmentReview, ReviewState
from analysis.schema import PRIORITIES
from companies.forms import CompanySourceChoiceField
from companies.models import CompanySource

from .reviews import _TRANSITIONS


class AssessmentReviewForm(forms.Form):
    assessment_id = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    expected_review_id = forms.IntegerField(min_value=1, required=False, widget=forms.HiddenInput)
    state = forms.ChoiceField(
        label="Decision", choices=ReviewState.choices,
        error_messages={"invalid_choice": "Choose a valid decision."},
    )
    reason = forms.CharField(
        max_length=AssessmentReview._meta.get_field("reason").max_length,
        widget=forms.Textarea(attrs={"rows": 4, "autocomplete": "off"}),
        help_text="Explain what you checked. Leave out secrets and document contents.",
        error_messages={"required": "Give a reason for your decision."},
    )

    def __init__(self, data=None, *, assessment, latest=None):
        super().__init__(data, initial={
            "assessment_id": assessment.pk, "expected_review_id": latest.pk if latest else None,
        })
        if not self.is_bound:
            # Only offer allowed transitions. On POST the service checks for
            # stale forms under lock before validating the transition.
            current = latest.state if latest else ReviewState.PENDING
            self.fields["state"].choices = [
                ("", "Choose a decision"), *((state.value, state.label) for state in _TRANSITIONS[current]),
            ]
            if current == ReviewState.CONFIRMED:
                self.fields["reason"].help_text += " To mark this resolved, describe the evidence of remediation."

    def clean(self):
        data = super().clean()
        if hasattr(self.data, "getlist") and any(len(self.data.getlist(key)) > 1 for key in self.fields):
            raise forms.ValidationError("Submit each field only once.")
        if "expected_review_id" not in self.data or data.get("assessment_id") != self.initial["assessment_id"]:
            raise forms.ValidationError("Reload the assessment before submitting a decision.")
        return data


class InboxFilterForm(forms.Form):
    source = CompanySourceChoiceField(
        queryset=CompanySource.objects.none(), required=False, empty_label="All sources",
    )
    priority = forms.ChoiceField(
        required=False, choices=[("", "All priorities"), *((p, p.title()) for p in PRIORITIES)],
    )
    review_state = forms.ChoiceField(
        required=False, choices=[("", "All review states"), *ReviewState.choices],
    )
    pending_permission = forms.ChoiceField(
        required=False, choices=[("", "Any"), ("yes", "Yes"), ("no", "No")],
    )
    date_field = forms.ChoiceField(
        required=False, choices=[("observation", "Last observation"), ("assessment", "Current assessment")],
    )
    date_from = forms.DateField(
        required=False, label="From (UTC, inclusive)", input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    date_to = forms.DateField(
        required=False, label="Through (UTC, inclusive)", input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    order = forms.ChoiceField(
        required=False, label="Order by", choices=[
            ("-last_observed_at", "Last observation, newest first"),
            ("last_observed_at", "Last observation, oldest first"),
            ("-assessed_at", "Current assessment, newest first"),
            ("assessed_at", "Current assessment, oldest first"),
            ("-priority", "Highest priority first"),
        ],
    )

    def __init__(self, data=None, *, company):
        super().__init__(data)
        self.fields["source"].queryset = company.sources.order_by("source")

    def clean(self):
        data = super().clean()
        if self.data.keys() - self.fields.keys() - {"page"}:
            raise forms.ValidationError("Unknown inbox filter.")
        if hasattr(self.data, "getlist") and any(len(self.data.getlist(key)) != 1 for key in self.data):
            raise forms.ValidationError("Specify each inbox parameter only once.")

        # Keep page out of the filter controls so a new search starts on page one.
        page = str(self.data.get("page", 1))
        if not page.isdecimal():
            raise forms.ValidationError("Enter a positive page number.")
        data["page"] = forms.IntegerField(min_value=1).clean(page)
        start, end = data.get("date_from"), data.get("date_to")
        if start and end and start > end:
            self.add_error("date_to", "The end date must be on or after the start date.")
        elif end == date.max:
            self.add_error("date_to", "Choose an end date before 9999-12-31.")
        else:
            if start:
                data["start_utc"] = datetime.combine(start, time.min, UTC)
            if end:
                data["stop_utc"] = datetime.combine(end + timedelta(days=1), time.min, UTC)
        return data

    def page_query(self, number):
        """Only carry validated filter controls into navigation links."""
        if not self.is_valid():
            raise ValueError("Invalid filters cannot be paginated.")
        params = {
            name: field.prepare_value(self.cleaned_data[name])
            for name, field in self.fields.items() if self.cleaned_data[name]
        }
        return urlencode({**params, "page": number})
