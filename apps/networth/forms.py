from decimal import Decimal, InvalidOperation

from django import forms
from django.utils import timezone

from .models import ASSET_CATEGORIES, LIABILITY_CATEGORIES, Account, Category, Snapshot

GROUPED_CATEGORIES = [
    ("Assets", [(c.value, c.label) for c in Category if c in ASSET_CATEGORIES]),
    ("Liabilities", [(c.value, c.label) for c in Category if c in LIABILITY_CATEGORIES]),
]


def parse_money(value) -> Decimal | None:
    """Lenient amount parsing - accepts what you'd copy off a statement,
    like "$1,234.56". Blank means "not recorded". Raises ValueError."""
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace("$", "").replace(" ", "")
    if not text:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{value!r} isn't an amount") from exc
    if not amount.is_finite():
        raise ValueError(f"{value!r} isn't an amount")
    return amount.quantize(Decimal("0.01"))


class MoneyField(forms.CharField):
    def __init__(self, **kwargs):
        kwargs.setdefault(
            "widget",
            forms.TextInput(attrs={"inputmode": "decimal", "autocomplete": "off"}),
        )
        super().__init__(**kwargs)

    def to_python(self, value):
        try:
            return parse_money(value)
        except ValueError as exc:
            raise forms.ValidationError("Enter an amount, like 1234.56.") from exc

    def validate(self, value):
        if value is None and self.required:
            raise forms.ValidationError(self.error_messages["required"], code="required")
        if value is not None and abs(value) >= Decimal("1e12"):
            raise forms.ValidationError("That amount is too large.")


class AccountForm(forms.ModelForm):
    category = forms.ChoiceField(choices=GROUPED_CATEGORIES)

    class Meta:
        model = Account
        fields = ["name", "category", "opened_on", "closed_on", "note"]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "e.g. 401(k), Checking, Mortgage"}),
            "note": forms.TextInput(
                attrs={"placeholder": "Institution, last 4 digits… (optional)"}
            ),
            "opened_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "closed_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, owner, **kwargs):
        super().__init__(*args, **kwargs)
        self.owner = owner

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        clash = Account.objects.filter(owner=self.owner, name__iexact=name)
        if self.instance.pk:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("You already have an account with that name.")
        return name

    def clean(self):
        cleaned = super().clean()
        opened, closed = cleaned.get("opened_on"), cleaned.get("closed_on")
        if opened and closed and closed < opened:
            self.add_error("closed_on", "Can't close before it was opened.")
        return cleaned


def balance_field_name(account: Account) -> str:
    return f"balance_{account.pk}"


class CheckInForm(forms.Form):
    """A date plus one optional amount per account. Leaving an amount blank
    means that account isn't part of this check-in."""

    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    note = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Note (optional)"}),
    )

    def __init__(self, *args, owner, accounts, snapshot: Snapshot | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.owner = owner
        self.accounts = accounts
        self.snapshot = snapshot
        for account in accounts:
            self.fields[balance_field_name(account)] = MoneyField(required=False)

    def account_fields(self):
        """(account, bound field) pairs, in display order."""
        return [(account, self[balance_field_name(account)]) for account in self.accounts]

    def clean_date(self):
        day = self.cleaned_data["date"]
        if day > timezone.localdate():
            raise forms.ValidationError("Check-ins can't be in the future.")
        clash = Snapshot.objects.filter(owner=self.owner, date=day)
        if self.snapshot is not None:
            clash = clash.exclude(pk=self.snapshot.pk)
        if clash.exists():
            raise forms.ValidationError("There's already a check-in on this date.")
        return day

    def clean(self):
        cleaned = super().clean()
        if not self.errors and not self.balances():
            raise forms.ValidationError("Enter at least one balance.")
        return cleaned

    def balances(self) -> dict[Account, Decimal]:
        return {
            account: self.cleaned_data[balance_field_name(account)]
            for account in self.accounts
            if self.cleaned_data.get(balance_field_name(account)) is not None
        }
