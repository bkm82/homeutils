from django.urls import path

from . import views

app_name = "networth"

urlpatterns = [
    path("networth/", views.dashboard, name="dashboard"),
    path("networth/chart/", views.chart, name="chart"),
    path("networth/history/", views.history, name="history"),
    path("networth/history/<int:pk>/", views.snapshot_detail, name="snapshot_detail"),
    path("networth/check-in/", views.checkin_new, name="checkin"),
    path("networth/check-in/preview/", views.checkin_preview, name="checkin_preview"),
    path("networth/check-in/<int:pk>/", views.checkin_edit, name="checkin_edit"),
    path("networth/check-in/<int:pk>/delete/", views.checkin_delete, name="checkin_delete"),
    path("networth/accounts/", views.accounts, name="accounts"),
    path("networth/accounts/new/", views.account_new, name="account_new"),
    path("networth/accounts/<int:pk>/", views.account_edit, name="account_edit"),
    path("networth/accounts/<int:pk>/delete/", views.account_delete, name="account_delete"),
]
