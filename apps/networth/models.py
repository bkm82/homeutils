from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone


class Category(models.TextChoices):
    CASH = "cash", "Cash"
    INVESTMENT = "investment", "Investment"
    RETIREMENT = "retirement", "Retirement"
    PROPERTY = "property", "Property"
    OTHER_ASSET = "other_asset", "Other asset"
    LOAN = "loan", "Loan"
    CREDIT_CARD = "credit_card", "Credit card"
    OTHER_LIABILITY = "other_liability", "Other liability"


LIABILITY_CATEGORIES = frozenset({Category.LOAN, Category.CREDIT_CARD, Category.OTHER_LIABILITY})
ASSET_CATEGORIES = frozenset(c for c in Category if c not in LIABILITY_CATEGORIES)


class Account(models.Model):
    """Something with a balance that counts toward net worth. Whether it adds
    or subtracts is decided by its category - liabilities are entered as
    positive amounts owed, the same way a statement shows them."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="finance_accounts"
    )
    name = models.CharField(max_length=80)
    category = models.CharField(max_length=20, choices=Category.choices)
    note = models.CharField(max_length=200, blank=True)
    opened_on = models.DateField(default=timezone.localdate)
    # A closed account keeps its history but no longer appears on new
    # check-ins dated after it was closed.
    closed_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "name"], name="unique_account_name_per_owner")
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def is_liability(self) -> bool:
        return self.category in LIABILITY_CATEGORIES

    def is_open_on(self, day) -> bool:
        return self.opened_on <= day and (self.closed_on is None or self.closed_on >= day)


class Snapshot(models.Model):
    """A check-in: every account's balance as of one date. Totals are always
    computed from the balances, never stored, so they can't drift."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="networth_snapshots"
    )
    date = models.DateField(default=timezone.localdate)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "date"], name="unique_snapshot_per_day")
        ]

    def __str__(self) -> str:
        return f"{self.owner} @ {self.date}"


class Balance(models.Model):
    snapshot = models.ForeignKey(Snapshot, on_delete=models.CASCADE, related_name="balances")
    # PROTECT: deleting an account would silently rewrite past net worth.
    # The UI closes accounts instead, and only deletes ones with no history.
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="balances")
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))

    class Meta:
        ordering = ["account__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "account"], name="unique_balance_per_account_per_snapshot"
            )
        ]

    def __str__(self) -> str:
        return f"{self.account} = {self.amount} @ {self.snapshot.date}"

    @property
    def signed_amount(self) -> Decimal:
        return -self.amount if self.account.is_liability else self.amount
