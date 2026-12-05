from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import selectors
from .chart import DEFAULT_RANGE, RANGES, build_chart
from .forms import AccountForm, CheckInForm, balance_field_name, parse_money
from .models import Account, Balance, Snapshot


def _chart_context(totals, range_key: str) -> dict:
    if range_key not in RANGES:
        range_key = DEFAULT_RANGE
    return {
        "chart": build_chart(totals, range_key),
        "range_key": range_key,
        "ranges": [(key, label) for key, (label, _) in RANGES.items()],
    }


@login_required
def dashboard(request: HttpRequest) -> HttpResponse:
    totals = selectors.snapshot_totals(request.user)
    if not totals:
        has_accounts = Account.objects.filter(owner=request.user).exists()
        return render(request, "networth/empty.html", {"has_accounts": has_accounts})

    latest = totals[-1]
    previous = totals[-2] if len(totals) > 1 else None
    year_ago = selectors.baseline_before(totals, 365)
    context = {
        "latest": latest,
        "previous": previous,
        "since_previous": latest.net_worth - previous.net_worth if previous else None,
        "year_ago": year_ago,
        "since_year_ago": latest.net_worth - year_ago.net_worth if year_ago else None,
        "since_year_ago_pct": (
            round(100 * (latest.net_worth - year_ago.net_worth) / abs(year_ago.net_worth))
            if year_ago and year_ago.net_worth
            else None
        ),
        "days_since_checkin": (timezone.localdate() - latest.date).days,
        "breakdown": selectors.category_breakdown(latest.snapshot_id),
        "account_rows": selectors.account_rows(request.user, totals),
        **_chart_context(totals, request.GET.get("range", DEFAULT_RANGE)),
    }
    return render(request, "networth/dashboard.html", context)


@login_required
@require_GET
def chart(request: HttpRequest) -> HttpResponse:
    totals = selectors.snapshot_totals(request.user)
    return render(
        request,
        "networth/partials/chart.html",
        _chart_context(totals, request.GET.get("range", DEFAULT_RANGE)),
    )


@login_required
def history(request: HttpRequest) -> HttpResponse:
    totals = selectors.snapshot_totals(request.user)
    rows = []
    for index, entry in enumerate(totals):
        before = totals[index - 1] if index else None
        change = entry.net_worth - before.net_worth if before else None
        rows.append({"totals": entry, "change": change})
    rows.reverse()
    return render(request, "networth/history.html", {"rows": rows})


@login_required
@require_GET
def snapshot_detail(request: HttpRequest, pk: int) -> HttpResponse:
    snapshot = get_object_or_404(Snapshot, pk=pk, owner=request.user)
    balances = sorted(
        snapshot.balances.select_related("account"),
        key=lambda b: selectors.account_sort_key(b.account),
    )
    return render(
        request,
        "networth/partials/snapshot_detail.html",
        {"snapshot": snapshot, "balances": balances},
    )


def _parse_day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _posted_accounts(request: HttpRequest, day: date, snapshot: Snapshot | None) -> list:
    """Accounts for a submitted check-in: those due on its date, plus any the
    form actually posted a field for. The form's rows were chosen for the
    date it loaded with, so a changed date mustn't drop a typed balance."""
    accounts = selectors.checkin_accounts(request.user, day, snapshot)
    posted_ids = {
        int(key.removeprefix("balance_"))
        for key in request.POST
        if key.startswith("balance_") and key.removeprefix("balance_").isdigit()
    }
    extra = Account.objects.filter(owner=request.user, pk__in=posted_ids).exclude(
        pk__in=[a.pk for a in accounts]
    )
    return sorted([*accounts, *extra], key=selectors.account_sort_key)


def _checkin(request: HttpRequest, snapshot: Snapshot | None) -> HttpResponse:
    today = timezone.localdate()
    day: date
    if snapshot is not None:
        day = snapshot.date
    else:
        day = _parse_day(request.POST.get("date") or request.GET.get("date")) or today
    if request.method == "POST":
        accounts = _posted_accounts(request, day, snapshot)
    else:
        accounts = selectors.checkin_accounts(request.user, day, snapshot)

    if request.method == "POST":
        form = CheckInForm(request.POST, owner=request.user, accounts=accounts, snapshot=snapshot)
        if form.is_valid():
            with transaction.atomic():
                if snapshot is None:
                    snapshot = Snapshot(owner=request.user)
                snapshot.date = form.cleaned_data["date"]
                snapshot.note = form.cleaned_data["note"]
                snapshot.save()
                entered = form.balances()
                snapshot.balances.exclude(account__in=list(entered)).delete()
                for account, amount in entered.items():
                    Balance.objects.update_or_create(
                        snapshot=snapshot, account=account, defaults={"amount": amount}
                    )
            messages.success(request, f"Saved check-in for {snapshot.date:%b %-d, %Y}.")
            return redirect("networth:dashboard")
    else:
        if snapshot is not None:
            initial_balances = dict(snapshot.balances.values_list("account_id", "amount"))
            initial: dict[str, object] = {"date": snapshot.date, "note": snapshot.note}
        else:
            initial_balances = selectors.last_known_balances(request.user, day)
            initial = {"date": day}
        for account in accounts:
            amount = initial_balances.get(account.pk)
            if amount is not None:
                initial[balance_field_name(account)] = f"{amount:.2f}"
        form = CheckInForm(
            initial=initial, owner=request.user, accounts=accounts, snapshot=snapshot
        )

    last_known = selectors.last_known_balances(request.user, day)
    rows = [
        {"account": account, "field": field, "last": last_known.get(account.pk)}
        for account, field in form.account_fields()
    ]
    return render(
        request,
        "networth/checkin_form.html",
        {
            "form": form,
            "snapshot": snapshot,
            "asset_rows": [r for r in rows if not r["account"].is_liability],
            "liability_rows": [r for r in rows if r["account"].is_liability],
            "preview": _preview(request.user, form.data or None, accounts, day, form),
        },
    )


def _preview(owner, data, accounts, day: date, form=None) -> dict:
    """Running totals for the check-in form, from raw (possibly invalid)
    input - unparseable amounts are just skipped until they're fixed."""
    assets = liabilities = Decimal("0")
    for account in accounts:
        key = balance_field_name(account)
        raw = data.get(key) if data is not None else (form.initial.get(key) if form else None)
        try:
            amount = parse_money(raw)
        except ValueError:
            continue
        if amount is None:
            continue
        if account.is_liability:
            liabilities += amount
        else:
            assets += amount
    net_worth = assets - liabilities
    previous = selectors.previous_snapshot_totals(owner, day)
    return {
        "assets": assets,
        "liabilities": liabilities,
        "net_worth": net_worth,
        "previous": previous,
        "change": net_worth - previous.net_worth if previous else None,
    }


@login_required
def checkin_new(request: HttpRequest) -> HttpResponse:
    return _checkin(request, None)


@login_required
def checkin_edit(request: HttpRequest, pk: int) -> HttpResponse:
    snapshot = get_object_or_404(Snapshot, pk=pk, owner=request.user)
    return _checkin(request, snapshot)


@login_required
@require_POST
def checkin_preview(request: HttpRequest) -> HttpResponse:
    snapshot = None
    if request.POST.get("snapshot"):
        snapshot = Snapshot.objects.filter(pk=request.POST["snapshot"], owner=request.user).first()
    day = _parse_day(request.POST.get("date")) or timezone.localdate()
    accounts = _posted_accounts(request, day, snapshot)
    preview = _preview(request.user, request.POST, accounts, day)
    return render(request, "networth/partials/checkin_totals.html", {"preview": preview})


@login_required
@require_POST
def checkin_delete(request: HttpRequest, pk: int) -> HttpResponse:
    snapshot = get_object_or_404(Snapshot, pk=pk, owner=request.user)
    label = f"{snapshot.date:%b %-d, %Y}"
    snapshot.delete()
    messages.success(request, f"Deleted check-in for {label}.")
    return redirect("networth:history")


@login_required
def accounts(request: HttpRequest) -> HttpResponse:
    rows = selectors.account_rows(request.user, selectors.snapshot_totals(request.user))
    shown = {row.account.pk for row in rows}
    closed = sorted(
        (a for a in Account.objects.filter(owner=request.user) if a.pk not in shown),
        key=selectors.account_sort_key,
    )
    last_known = selectors.last_known_balances(request.user, timezone.localdate())
    return render(
        request,
        "networth/accounts.html",
        {
            "assets": [r for r in rows if not r.account.is_liability],
            "liabilities": [r for r in rows if r.account.is_liability],
            "closed": [(a, last_known.get(a.pk)) for a in closed],
        },
    )


@login_required
def account_new(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = AccountForm(request.POST, owner=request.user)
        if form.is_valid():
            account = form.save(commit=False)
            account.owner = request.user
            account.save()
            messages.success(request, f"Added {account.name}.")
            return redirect("networth:accounts")
    else:
        form = AccountForm(owner=request.user)
    return render(request, "networth/account_form.html", {"form": form})


@login_required
def account_edit(request: HttpRequest, pk: int) -> HttpResponse:
    account = get_object_or_404(Account, pk=pk, owner=request.user)
    if request.method == "POST":
        form = AccountForm(request.POST, instance=account, owner=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, f"Saved {account.name}.")
            return redirect("networth:accounts")
    else:
        form = AccountForm(instance=account, owner=request.user)
    return render(
        request,
        "networth/account_form.html",
        {"form": form, "account": account, "has_history": account.balances.exists()},
    )


@login_required
@require_POST
def account_delete(request: HttpRequest, pk: int) -> HttpResponse:
    account = get_object_or_404(Account, pk=pk, owner=request.user)
    if account.balances.exists():
        messages.error(
            request,
            f"{account.name} has recorded balances - close it instead so history stays intact.",
        )
        return redirect("networth:account_edit", pk=account.pk)
    name = account.name
    account.delete()
    messages.success(request, f"Deleted {name}.")
    return redirect("networth:accounts")
