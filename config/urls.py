from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("apps.accounts.urls")),
    path("", include("apps.meds.urls")),
    path("", include("apps.networth.urls")),
    path("", include("apps.notifications.urls")),
    path("", include("apps.adventures.urls")),
    path("", include("apps.core.urls")),
]
