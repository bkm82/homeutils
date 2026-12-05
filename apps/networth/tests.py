import io
import json
import os
import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import selectors
from .chart import build_chart, compact_money
from .forms import parse_money
from .models import Account, Balance, Category, Snapshot

User = get_user_model()


def _checkin(owner, day, amounts: dict[Account, str]) -> Snapshot:
    snapshot = Snapshot.objects.create(owner=owner, date=day)
    for account, amount in amounts.items():
        Balance.objects.create(snapshot=snapshot, account=account, amount=Decimal(amount))
    return snapshot


class NetworthFixture(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")
        self.today = timezone.localdate()
        start = self.today - timedelta(days=800)
        self.k401 = Account.objects.create(
            owner=self.user, name="401k", category=Category.RETIREMENT, opened_on=start
        )
        self.checking = Account.objects.create(
            owner=self.user, name="Checking", category=Category.CASH, opened_on=start
        )
        self.card = Account.objects.create(
            owner=self.user, name="Visa", category=Category.CREDIT_CARD, opened_on=start
        )
        self.d1 = self.today - timedelta(days=400)
        self.d2 = self.today - timedelta(days=30)
        self.s1 = _checkin(
            self.user, self.d1, {self.k401: "1000", self.checking: "500", self.card: "200"}
        )
        self.s2 = _checkin(
            self.user, self.d2, {self.k401: "2000", self.checking: "300", self.card: "100"}
        )


class SelectorTests(NetworthFixture):
    def test_totals_subtract_liabilities(self):
        totals = selectors.snapshot_totals(self.user)
        self.assertEqual([t.date for t in totals], [self.d1, self.d2])
        self.assertEqual(totals[0].net_worth, Decimal("1300"))
        self.assertEqual(totals[1].assets, Decimal("2300"))
        self.assertEqual(totals[1].liabilities, Decimal("100"))
        self.assertEqual(totals[1].net_worth, Decimal("2200"))

    def test_totals_are_per_owner(self):
        other = User.objects.create_user("bob", password="pw")
        account = Account.objects.create(owner=other, name="401k", category=Category.RETIREMENT)
        _checkin(other, self.d2, {account: "99999"})
        self.assertEqual(selectors.snapshot_totals(self.user)[1].net_worth, Decimal("2200"))

    def test_empty_snapshot_counts_as_zero(self):
        Snapshot.objects.create(owner=self.user, date=self.today)
        self.assertEqual(selectors.snapshot_totals(self.user)[-1].net_worth, 0)

    def test_baseline_before(self):
        totals = selectors.snapshot_totals(self.user)
        self.assertEqual(selectors.baseline_before(totals, 365).date, self.d1)
        self.assertIsNone(selectors.baseline_before(totals, 1000))

    def test_category_breakdown(self):
        shares = {s.category: s for s in selectors.category_breakdown(self.s2.pk)}
        self.assertEqual(shares["retirement"].percent, 87)  # 2000 / 2300
        self.assertEqual(shares["cash"].percent, 13)
        self.assertEqual(shares["credit_card"].percent, 100)
        self.assertTrue(shares["credit_card"].is_liability)

    def test_account_rows_change_and_effect(self):
        rows = {
            str(r.account.name): r
            for r in selectors.account_rows(self.user, selectors.snapshot_totals(self.user))
        }
        self.assertEqual(rows["401k"].change, Decimal("1000"))
        self.assertEqual(rows["Visa"].change, Decimal("-100"))
        # Paying down a card raises net worth.
        self.assertEqual(rows["Visa"].effect, Decimal("100"))

    def test_account_rows_hide_closed_zero_accounts(self):
        loan = Account.objects.create(
            owner=self.user,
            name="Car loan",
            category=Category.LOAN,
            opened_on=self.d1,
            closed_on=self.d1,
        )
        Balance.objects.create(snapshot=self.s2, account=loan, amount=0)
        names = [
            r.account.name
            for r in selectors.account_rows(self.user, selectors.snapshot_totals(self.user))
        ]
        self.assertNotIn("Car loan", names)

    def test_last_known_balances_uses_most_recent(self):
        known = selectors.last_known_balances(self.user, self.today)
        self.assertEqual(known[self.k401.pk], Decimal("2000"))
        known = selectors.last_known_balances(self.user, self.d1)
        self.assertEqual(known[self.k401.pk], Decimal("1000"))

    def test_checkin_accounts_respects_open_and_closed_dates(self):
        self.checking.closed_on = self.d1
        self.checking.save()
        names = [a.name for a in selectors.checkin_accounts(self.user, self.today)]
        self.assertEqual(names, ["401k", "Visa"])  # assets first, then liabilities
        # ...but editing a check-in that recorded it still shows it.
        names = [a.name for a in selectors.checkin_accounts(self.user, self.d2, self.s2)]
        self.assertIn("Checking", names)


class ChartTests(NetworthFixture):
    def test_builds_paths_for_two_points(self):
        chart = build_chart(selectors.snapshot_totals(self.user), "all")
        self.assertEqual(len(chart.points), 2)
        self.assertTrue(chart.net_worth_path.startswith("M"))
        self.assertLess(chart.points[0].x, chart.points[1].x)
        # Higher net worth sits higher on screen (smaller y).
        self.assertGreater(chart.points[0].y, chart.points[1].y)

    def test_range_too_short_returns_none(self):
        self.assertIsNone(build_chart(selectors.snapshot_totals(self.user), "1y"))

    def test_negative_values_get_zero_line(self):
        self.card.balances.filter(snapshot=self.s1).update(amount=Decimal("5000"))
        chart = build_chart(selectors.snapshot_totals(self.user), "all")
        self.assertIsNotNone(chart.zero_y)

    def test_compact_money(self):
        self.assertEqual(compact_money(250000), "$250k")
        self.assertEqual(compact_money(-27500), "-$27.5k")
        self.assertEqual(compact_money(1_250_000), "$1.25M")


class ParseMoneyTests(TestCase):
    def test_accepts_statement_formats(self):
        self.assertEqual(parse_money("$1,234.5"), Decimal("1234.50"))
        self.assertEqual(parse_money(" -20 "), Decimal("-20.00"))
        self.assertIsNone(parse_money(""))

    def test_rejects_garbage(self):
        with self.assertRaises(ValueError):
            parse_money("abc")
        with self.assertRaises(ValueError):
            parse_money("NaN")


class ViewTests(NetworthFixture):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_pages_require_login(self):
        self.client.logout()
        response = self.client.get(reverse("networth:dashboard"))
        self.assertEqual(response.status_code, 302)

    def test_dashboard_shows_latest_net_worth(self):
        response = self.client.get(reverse("networth:dashboard"))
        self.assertContains(response, "$2,200")
        self.assertContains(response, "nw-chart")

    def test_dashboard_empty_state(self):
        Snapshot.objects.all().delete()
        response = self.client.get(reverse("networth:dashboard"))
        self.assertContains(response, "First check-in")

    def test_chart_partial(self):
        response = self.client.get(reverse("networth:chart") + "?range=1y")
        self.assertContains(response, "Not enough check-ins")
        response = self.client.get(reverse("networth:chart") + "?range=bogus")
        self.assertContains(response, "nw-line")

    def test_new_checkin_is_prefilled_with_last_balances(self):
        response = self.client.get(reverse("networth:checkin"))
        self.assertContains(response, 'value="2000.00"')

    def test_create_checkin(self):
        response = self.client.post(
            reverse("networth:checkin"),
            {
                "date": self.today.isoformat(),
                f"balance_{self.k401.pk}": "$2,500.00",
                f"balance_{self.checking.pk}": "",
                f"balance_{self.card.pk}": "50",
            },
        )
        self.assertRedirects(response, reverse("networth:dashboard"))
        snapshot = Snapshot.objects.get(owner=self.user, date=self.today)
        self.assertEqual(snapshot.balances.count(), 2)  # blank = not recorded
        self.assertEqual(selectors.snapshot_totals(self.user)[-1].net_worth, Decimal("2450"))

    def test_checkin_rejects_duplicate_date_and_future(self):
        response = self.client.post(
            reverse("networth:checkin"),
            {"date": self.d2.isoformat(), f"balance_{self.k401.pk}": "1"},
        )
        self.assertContains(response, "already a check-in")
        response = self.client.post(
            reverse("networth:checkin"),
            {"date": (self.today + timedelta(days=1)).isoformat(), f"balance_{self.k401.pk}": "1"},
        )
        self.assertContains(response, "future")

    def test_checkin_requires_a_balance(self):
        response = self.client.post(reverse("networth:checkin"), {"date": self.today.isoformat()})
        self.assertContains(response, "at least one balance")

    def test_edit_checkin_updates_and_removes_cleared(self):
        response = self.client.post(
            reverse("networth:checkin_edit", args=[self.s2.pk]),
            {
                "date": self.d2.isoformat(),
                f"balance_{self.k401.pk}": "3000",
                f"balance_{self.checking.pk}": "",
                f"balance_{self.card.pk}": "100",
            },
        )
        self.assertRedirects(response, reverse("networth:dashboard"))
        amounts = dict(self.s2.balances.values_list("account__name", "amount"))
        self.assertEqual(amounts, {"401k": Decimal("3000"), "Visa": Decimal("100")})

    def test_preview_totals(self):
        response = self.client.post(
            reverse("networth:checkin_preview"),
            {
                "date": self.today.isoformat(),
                f"balance_{self.k401.pk}": "5,000",
                f"balance_{self.card.pk}": "1000",
                f"balance_{self.checking.pk}": "oops",
            },
        )
        self.assertContains(response, "$4,000")
        self.assertContains(response, "+$1,800")  # vs 2,200 last time

    def test_delete_checkin(self):
        self.client.post(reverse("networth:checkin_delete", args=[self.s2.pk]))
        self.assertFalse(Snapshot.objects.filter(pk=self.s2.pk).exists())

    def test_cannot_touch_other_users_data(self):
        other = User.objects.create_user("bob", password="pw")
        self.client.force_login(other)
        self.assertEqual(
            self.client.get(reverse("networth:checkin_edit", args=[self.s2.pk])).status_code, 404
        )
        self.assertEqual(
            self.client.get(reverse("networth:account_edit", args=[self.k401.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("networth:snapshot_detail", args=[self.s2.pk])).status_code,
            404,
        )

    def test_history_and_detail(self):
        response = self.client.get(reverse("networth:history"))
        self.assertContains(response, "+$900")
        response = self.client.get(reverse("networth:snapshot_detail", args=[self.s2.pk]))
        self.assertContains(response, "Visa")

    def test_account_crud(self):
        response = self.client.post(
            reverse("networth:account_new"),
            {"name": "Mortgage", "category": "loan", "opened_on": "2024-01-01"},
        )
        self.assertRedirects(response, reverse("networth:accounts"))
        mortgage = Account.objects.get(owner=self.user, name="Mortgage")
        self.assertTrue(mortgage.is_liability)

        response = self.client.post(
            reverse("networth:account_new"),
            {"name": "mortgage", "category": "loan", "opened_on": "2024-01-01"},
        )
        self.assertContains(response, "already have an account")

        self.client.post(reverse("networth:account_delete", args=[mortgage.pk]))
        self.assertFalse(Account.objects.filter(pk=mortgage.pk).exists())

    def test_account_with_history_cannot_be_deleted(self):
        self.client.post(reverse("networth:account_delete", args=[self.k401.pk]))
        self.assertTrue(Account.objects.filter(pk=self.k401.pk).exists())

    def test_close_before_open_rejected(self):
        response = self.client.post(
            reverse("networth:account_edit", args=[self.k401.pk]),
            {
                "name": "401k",
                "category": "retirement",
                "opened_on": "2024-01-01",
                "closed_on": "2023-01-01",
            },
        )
        self.assertContains(response, "close before")


EXPORT = {
    "accounts": [
        {
            "account_id": 4,
            "account_name": "401K",
            "account_type": "Asset",
            "created_at": "2020-01-01",
        },
        {
            "account_id": 6,
            "account_name": "Car Loan",
            "account_type": "Liability",
            "created_at": "2021-01-01",
        },
        {
            "account_id": 9,
            "account_name": "Checking",
            "account_type": "Asset",
            "created_at": "2020-01-01",
        },
    ],
    "account_balances": [
        {"account_id": 4, "balance_amount": "100.00", "date": "2020-03-01"},
        {"account_id": 6, "balance_amount": "500.00", "date": "2020-03-01"},
        {"account_id": 4, "balance_amount": "200.00", "date": "2021-03-01"},
        {"account_id": 6, "balance_amount": "0.00", "date": "2021-03-01"},
        {"account_id": 9, "balance_amount": "50.00", "date": "2021-03-01"},
        {"account_id": 4, "balance_amount": "300.00", "date": "2022-03-01"},
        {"account_id": 6, "balance_amount": "0.00", "date": "2022-03-01"},
    ],
}


class ImportCommandTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")

    def _import(self, payload, *args):
        path = self._write(payload)
        out = io.StringIO()
        call_command("import_nwtracker", path, *args, stdout=out)
        return out.getvalue()

    def _write(self, payload):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(payload, handle)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_imports_accounts_and_history(self):
        self._import(EXPORT, "--user", "alice")
        accounts = {a.name: a for a in Account.objects.filter(owner=self.user)}
        self.assertEqual(accounts["401K"].category, Category.RETIREMENT)
        self.assertEqual(accounts["Checking"].category, Category.CASH)
        self.assertEqual(accounts["Car Loan"].category, Category.LOAN)
        self.assertEqual(accounts["401K"].opened_on, date(2020, 3, 1))
        self.assertEqual(accounts["Checking"].opened_on, date(2021, 3, 1))
        self.assertEqual(accounts["Car Loan"].closed_on, date(2021, 3, 1))
        self.assertIsNone(accounts["401K"].closed_on)

        totals = selectors.snapshot_totals(self.user)
        self.assertEqual(
            [t.net_worth for t in totals], [Decimal("-400"), Decimal("250"), Decimal("300")]
        )

    def test_refuses_to_double_import(self):
        self._import(EXPORT, "--user", "alice")
        with self.assertRaises(CommandError):
            self._import(EXPORT, "--user", "alice")
        self._import(EXPORT, "--user", "alice", "--replace")
        self.assertEqual(Snapshot.objects.filter(owner=self.user).count(), 3)

    def test_dry_run_writes_nothing(self):
        out = self._import(EXPORT, "--user", "alice", "--dry-run")
        self.assertIn("Would import 3 accounts, 3 check-ins", out)
        self.assertFalse(Account.objects.exists())

    def test_unknown_user(self):
        with self.assertRaises(CommandError):
            self._import(EXPORT, "--user", "nobody")
        self._import(EXPORT, "--user", "newbie", "--create-user")
        self.assertTrue(Account.objects.filter(owner__username="newbie").exists())

    def test_rejects_bad_export(self):
        with self.assertRaises(CommandError):
            self._import({"accounts": []}, "--user", "alice")
        bad = {
            **EXPORT,
            "account_balances": [{"account_id": 99, "balance_amount": "1", "date": "2020-01-01"}],
        }
        with self.assertRaises(CommandError):
            self._import(bad, "--user", "alice")
