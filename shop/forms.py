from decimal import Decimal

from django import forms

from .models import EstimateLaborLine, EstimatePartLine, LaborLine, PartLine


class LineForm(forms.ModelForm):
    """A labor or part line. A number field left empty gets its default."""

    empty_values = {}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.empty_values:
            self.fields[name].required = False

    def clean(self):
        data = super().clean()
        for name, value in self.empty_values.items():
            if name in data and data[name] is None:
                data[name] = value
        return data

    def error_text(self):
        """All errors in one sentence, for a page that shows messages instead of the form."""
        return " ".join(
            f"{self.fields[name].label}: {' '.join(errors)}" if name in self.fields else " ".join(errors)
            for name, errors in self.errors.items()
        )


class LaborLineForm(LineForm):
    empty_values = {"hours": Decimal("0"), "rate": Decimal("0")}

    class Meta:
        model = LaborLine
        fields = ["description", "hours", "rate"]
        labels = {"rate": "Rate ($/hr)"}


class EstimateLaborLineForm(LaborLineForm):
    class Meta(LaborLineForm.Meta):
        model = EstimateLaborLine


class PartLineForm(LineForm):
    empty_values = {"quantity": Decimal("1"), "unit_price": Decimal("0")}

    class Meta:
        model = PartLine
        fields = ["part_number", "description", "quantity", "unit_price"]
        labels = {"part_number": "Part #", "quantity": "Qty"}


def check_stock_quantity(form):
    """The stock is counted in whole parts."""
    quantity = form.cleaned_data.get("quantity")
    if quantity is not None and quantity % 1:
        form.add_error("quantity", "A part from the inventory needs a whole number.")


class EstimatePartLineForm(PartLineForm):
    class Meta(PartLineForm.Meta):
        model = EstimatePartLine


class EditPartLineForm(PartLineForm):
    """Changes a part line on a work order. Which stocked part it came from stays the same."""

    def clean(self):
        # An old line can still have a fraction; its other fields must stay editable.
        if self.instance.inventory_part_id and "quantity" in self.changed_data:
            check_stock_quantity(self)
        return super().clean()


class NewPartLineForm(PartLineForm):
    """Adds a part to a work order, typed by hand or taken from the inventory."""

    class Meta(PartLineForm.Meta):
        fields = ["inventory_part", *PartLineForm.Meta.fields]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["description"].required = False

    def clean(self):
        stocked = self.cleaned_data.get("inventory_part")
        if stocked:
            check_stock_quantity(self)
            self.cleaned_data["part_number"] = self.cleaned_data.get("part_number") or stocked.part_number
            self.cleaned_data["description"] = self.cleaned_data.get("description") or stocked.description
            if "unit_price" in self.cleaned_data and self.cleaned_data["unit_price"] is None:
                self.cleaned_data["unit_price"] = stocked.default_price
        elif not self.cleaned_data.get("description") and "description" not in self.errors:
            self.add_error("description", "This field is required.")
        return super().clean()
