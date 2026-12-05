from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Sum

from .models import LIABILITY_CATEGORIES, Account, Balance, Category, Snapshot

ZERO = Decimal("0")
CATEGORY_ORDER = {value: index for index, value in enumerate(Category.values)}


@dataclass(frozen=True)
class SnapshotTotals:
    snapshot_id: int
    date: date
    assets: Decimal
    liabilities: Decimal

    @property
    def net_worth(self) -> Decimal:
        return self.assets - self.liabilities


@dataclass(frozen=True)
class CategoryShare:
    category: str
    label: str
    is_liability: bool
    total: Decimal
    percent: int  # of total assets (or total liabilities, for a liability)


@dataclass(frozen=True)
class AccountRow:
    account: Account
    balance: Decimal | None  # None: not recorded in the latest check-in
    change: Decimal | None  # vs the previous check-in, None if either side is missing

    @property
    def effect(self) -> Decimal | None:
        """The change's effect on net worth - a growing liability is negative."""
        if self.change is None:
            return None
        return -self.change if self.account.is_liability else self.change


def account_sort_key(account: Account) -> tuple:
    return (account.is_liability, CATEGORY_ORDER.get(account.category, 99), account.name.lower())


def snapshot_totals(owner) -> list[SnapshotTotals]:
    """Assets/liabilities per check-in, oldest first. Check-ins with no
    balances still appear, at zero."""
    dates = dict(Snapshot.objects.filter(owner=owner).values_list("id", "date"))
    sums: dict[int, list[Decimal]] = {snapshot_id: [ZERO, ZERO] for snapshot_id in dates}
    rows = (
        Balance.objects.filter(snapshot__owner=owner)
        .values("snapshot_id", "account__category")
        .annotate(total=Sum("amount"))
        .order_by()
    )
    for row in rows:
        side = 1 if row["account__category"] in LIABILITY_CATEGORIES else 0
        sums[row["snapshot_id"]][side] += row["total"]

    totals = [
        SnapshotTotals(snapshot_id=sid, date=dates[sid], assets=a, liabilities=liab)
        for sid, (a, liab) in sums.items()
    ]
    return sorted(totals, key=lambda t: t.date)


def baseline_before(totals: list[SnapshotTotals], days: int) -> SnapshotTotals | None:
    """The most recent check-in at least `days` before the latest one."""
    if not totals:
        return None
    cutoff = totals[-1].date - timedelta(days=days)
    earlier = [t for t in totals if t.date <= cutoff]
    return earlier[-1] if earlier else None


def category_breakdown(snapshot_id: int) -> list[CategoryShare]:
    rows = (
        Balance.objects.filter(snapshot_id=snapshot_id)
        .values("account__category")
        .annotate(total=Sum("amount"))
        .order_by()
    )
    by_category = {row["account__category"]: row["total"] for row in rows if row["total"]}
    asset_total = sum(
        (v for k, v in by_category.items() if k not in LIABILITY_CATEGORIES), start=ZERO
    )
    liability_total = sum(
        (v for k, v in by_category.items() if k in LIABILITY_CATEGORIES), start=ZERO
    )

    shares = []
    for category in Category:
        total = by_category.get(category.value)
        if not total:
            continue
        is_liability = category in LIABILITY_CATEGORIES
        denominator = liability_total if is_liability else asset_total
        percent = round(100 * total / denominator) if denominator else 0
        shares.append(
            CategoryShare(
                category=category.value,
                label=str(category.label),
                is_liability=is_liability,
                total=total,
                percent=percent,
            )
        )
    return shares


def _balances_by_account(snapshot_id: int | None) -> dict[int, Decimal]:
    if snapshot_id is None:
        return {}
    return dict(
        Balance.objects.filter(snapshot_id=snapshot_id).values_list("account_id", "amount")
    )


def account_rows(owner, totals: list[SnapshotTotals]) -> list[AccountRow]:
    """Every account open as of the latest check-in (or closed but still
    holding a balance in it), with its latest balance and change since the
    check-in before."""
    latest = _balances_by_account(totals[-1].snapshot_id if totals else None)
    previous = _balances_by_account(totals[-2].snapshot_id if len(totals) > 1 else None)
    latest_date = totals[-1].date if totals else date.today()

    accounts = [
        account
        for account in Account.objects.filter(owner=owner)
        if account.is_open_on(latest_date) or latest.get(account.id)
    ]
    rows = []
    for account in sorted(accounts, key=account_sort_key):
        balance = latest.get(account.id)
        before = previous.get(account.id)
        change = balance - before if balance is not None and before is not None else None
        rows.append(AccountRow(account=account, balance=balance, change=change))
    return rows


def last_known_balances(owner, on_or_before: date) -> dict[int, Decimal]:
    """Each account's most recent recorded balance as of a date - what a new
    check-in is prefilled with, so only changed balances need typing."""
    rows = (
        Balance.objects.filter(snapshot__owner=owner, snapshot__date__lte=on_or_before)
        .order_by("account_id", "-snapshot__date")
        .distinct("account_id")
        .values_list("account_id", "amount")
    )
    return dict(rows)


def checkin_accounts(owner, day: date, snapshot: Snapshot | None = None) -> list[Account]:
    """Accounts a check-in on `day` should ask about: those open that day,
    plus any already recorded on the snapshot being edited."""
    recorded = set(snapshot.balances.values_list("account_id", flat=True)) if snapshot else set()
    accounts = [
        account
        for account in Account.objects.filter(owner=owner)
        if account.id in recorded or account.is_open_on(day)
    ]
    return sorted(accounts, key=account_sort_key)


def previous_snapshot_totals(owner, before: date) -> SnapshotTotals | None:
    earlier = [t for t in snapshot_totals(owner) if t.date < before]
    return earlier[-1] if earlier else None
