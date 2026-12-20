from uuid import uuid4

from django import forms

from .models import PageDecision, PermissionEvent


class ContentRequestForm(forms.Form):
    reason = forms.CharField(label="Reason for requesting content", widget=forms.Textarea(attrs={"rows": 3}))


class PermissionDecisionForm(forms.Form):
    decision_id = forms.UUIDField(initial=uuid4, widget=forms.HiddenInput)
    action = forms.ChoiceField(choices=[
        (action.value, action.label) for action in (
            PermissionEvent.Action.ONCE, PermissionEvent.Action.STANDING, PermissionEvent.Action.REJECT
        )
    ])


class PageDecisionForm(forms.Form):
    action = forms.ChoiceField(choices=[
        (action.value, action.label) for action in PageDecision.Action if action != PageDecision.Action.PENDING
    ], widget=forms.RadioSelect)
    selection = forms.CharField(required=False, label="Selected pages",
                                help_text="For example, 2, 4 or 2-4, 8.")
    ocr_if_needed = forms.BooleanField(required=False, initial=True,
                                       label="Include local OCR on approved pages if needed")
