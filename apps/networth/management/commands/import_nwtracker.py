"""Import data from the old standalone nw_tracker app (FastAPI + Postgres).

Reads that app's `accounts` and `account_balances` tables as JSON, either
from a file or from stdin ("-") so the data never has to be written inside
a container:

    {"accounts": [{"account_id": 4, "account_name": "401K",
                   "account_type": "Asset", "created_at": "2020-01-01"}, ...],
     "account_balances": [{"account_id": 4, "balance_amount": "1234.56",
                           "date": "2024-01-01"}, ...]}

Its other tables aren't needed: `net_worth_snapshots` was a cached sum of
`account_balances` (recomputed here on the fly), `net_worth` is the
pre-accounts legacy table, and `transactions` was never used.

    docker exec -i homeutils python manage.py import_nwtracker - --user alice < dump.json
"""

import json
import re
import sys
from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.networth.models import Account, Balance, Category, Snapshot

ASSET_RULES = [
    (r"401|403|457|\bira\b|roth|hsa|pension|tsp|retire", Category.RETIREMENT),
    (r"check|saving|emergency|cash|money market", Category.CASH),
    (r"asop|esop|espp|brokerage|stock|invest|crypto", Category.INVESTMENT),
    (r"house|home|property|real estate|vehicle|car\b", Category.PROPERTY),
]
LIABILITY_RULES = [
    (r"credit|card", Category.CREDIT_CARD),
    (r"loan|mortgage|heloc|student", Category.LOAN),
]


def guess_category(name: str, is_liability: bool) -> Category:
    rules = LIABILITY_RULES if is_liability else ASSET_RULES
    for pattern, category in rules:
        if re.search(pattern, name, re.IGNORECASE):
            return category
    return Category.OTHER_LIABILITY if is_liability else Category.OTHER_ASSET


def paid_off_on(history: list[tuple[date, Decimal]]) -> date | None:
    """For a liability: the date its balance hit zero and stayed there, if it
    had a non-zero balance before that - i.e. when it was paid off."""
    if not history or history[-1][1] != 0:
        return None
    index = len(history) - 1
    while index > 0 and history[index - 1][1] == 0:
        index -= 1
    return history[index][0] if index > 0 else None


class Command(BaseCommand):
    help = "Import accounts and balance history exported from the old nw_tracker app."

    def add_arguments(self, parser):
        parser.add_argument("path", help='JSON export, or "-" to read stdin')
        parser.add_argument("--user", required=True, help="Username to own the imported data")
        parser.add_argument(
            "--create-user",
            action="store_true",
            help="Create the user if it doesn't exist yet (e.g. before their first "
            "Authelia sign-in; remote-user login matches on username)",
        )
        parser.add_argument(
            "--replace",
            action="store_true",
            help="Delete the user's existing net worth accounts and check-ins first",
        )
        parser.add_argument("--dry-run", action="store_true", help="Report, don't write")

    def handle(self, *args, path, user, create_user, replace, dry_run, **options):
        data = self._load(path)
        owner = self._owner(user, create_user, dry_run)

        if owner is not None and not replace:
            existing = Account.objects.filter(owner=owner).exists() or (
                Snapshot.objects.filter(owner=owner).exists()
            )
            if existing:
                raise CommandError(
                    f"{user} already has net worth data. Re-run with --replace to overwrite it."
                )

        accounts, histories = self._parse(data)

        with transaction.atomic():
            if owner is None:  # dry run for a not-yet-created user
                owner = get_user_model()(username=user)
            elif replace:
                Balance.objects.filter(snapshot__owner=owner).delete()
                Snapshot.objects.filter(owner=owner).delete()
                Account.objects.filter(owner=owner).delete()

            created_accounts: dict[str, Account] = {}
            for old_id, row in accounts.items():
                history = histories.get(old_id, [])
                is_liability = row["account_type"].strip().lower() == "liability"
                created_at = (
                    date.fromisoformat(row["created_at"]) if row.get("created_at") else None
                )
                opened_on = history[0][0] if history else (created_at or date.today())
                account = Account(
                    owner=owner,
                    name=row["account_name"].strip(),
                    category=guess_category(row["account_name"], is_liability),
                    opened_on=opened_on,
                    closed_on=paid_off_on(history) if is_liability else None,
                )
                created_accounts[old_id] = account
                closed = f", closed {account.closed_on}" if account.closed_on else ""
                self.stdout.write(
                    f"  {account.name:<20} {account.get_category_display():<12} "
                    f"{len(history):>3} balances, opened {account.opened_on}{closed}"
                )

            by_date: dict[date, list[tuple[str, Decimal]]] = defaultdict(list)
            for old_id, history in histories.items():
                for day, amount in history:
                    by_date[day].append((old_id, amount))

            if not dry_run:
                for account in created_accounts.values():
                    account.save()
                for day in sorted(by_date):
                    snapshot = Snapshot.objects.create(owner=owner, date=day)
                    Balance.objects.bulk_create(
                        Balance(snapshot=snapshot, account=created_accounts[old_id], amount=amount)
                        for old_id, amount in by_date[day]
                    )

            balance_count = sum(len(h) for h in histories.values())
            verb = "Would import" if dry_run else "Imported"
            self.stdout.write(
                self.style.SUCCESS(
                    f"{verb} {len(created_accounts)} accounts, {len(by_date)} check-ins, "
                    f"{balance_count} balances for {user}."
                )
            )
            if dry_run:
                transaction.set_rollback(True)

    def _load(self, path: str) -> dict:
        try:
            if path == "-":
                return json.load(sys.stdin)
            with open(path) as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise CommandError(f"Couldn't read {path}: {exc}") from exc

    def _owner(self, username: str, create: bool, dry_run: bool):
        User = get_user_model()
        try:
            return User.objects.get(username=username)
        except User.DoesNotExist:
            if not create:
                raise CommandError(
                    f"No user {username!r}. Sign in once first, or pass --create-user."
                ) from None
            if dry_run:
                return None
            user = User(username=username)
            user.set_unusable_password()
            user.save()
            self.stdout.write(f"Created user {username}.")
            return user

    def _parse(self, data: dict):
        try:
            accounts = {str(row["account_id"]): row for row in data["accounts"]}
            histories: dict[str, list[tuple[date, Decimal]]] = defaultdict(list)
            seen: set[tuple[str, date]] = set()
            for row in data["account_balances"]:
                old_id = str(row["account_id"])
                if old_id not in accounts:
                    raise CommandError(f"Balance references unknown account {old_id}.")
                day = date.fromisoformat(str(row["date"]))
                if (old_id, day) in seen:
                    raise CommandError(f"Duplicate balance for account {old_id} on {day}.")
                seen.add((old_id, day))
                histories[old_id].append((day, Decimal(str(row["balance_amount"]))))
        except (KeyError, TypeError, ValueError) as exc:
            raise CommandError(f"Unexpected export format: {exc!r}") from exc
        for history in histories.values():
            history.sort()
        return accounts, dict(histories)
