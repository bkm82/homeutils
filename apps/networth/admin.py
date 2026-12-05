from django.contrib import admin

from .models import Account, Balance, Snapshot


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ["name", "owner", "category", "opened_on", "closed_on"]
    list_filter = ["category"]


class BalanceInline(admin.TabularInline):
    model = Balance
    extra = 0


@admin.register(Snapshot)
class SnapshotAdmin(admin.ModelAdmin):
    list_display = ["date", "owner", "note"]
    inlines = [BalanceInline]
