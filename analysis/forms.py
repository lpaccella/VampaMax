from decimal import Decimal

from django import forms


class BudgetIncreaseForm(forms.Form):
    mode = forms.ChoiceField(choices=(("finite", "Finite"), ("unlimited", "Unlimited")))
    limit_usd = forms.DecimalField(
        label="New total limit (USD)", required=False, min_value=Decimal(0),
        max_digits=20, decimal_places=6,
    )

    def clean(self):
        data = super().clean()
        if data.get("mode") == "finite" and data.get("limit_usd") is None:
            self.add_error("limit_usd", "Enter a finite total limit.")
        if data.get("mode") == "unlimited" and data.get("limit_usd") is not None:
            self.add_error("limit_usd", "Leave the amount empty to select unlimited.")
        return data
