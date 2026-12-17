from django.urls import path

from . import views

app_name = "meds"

urlpatterns = [
    path("meds/", views.dashboard, name="dashboard"),
    path("meds/new/", views.add_medication, name="add"),
    path("meds/<int:pk>/edit/", views.edit_medication, name="edit"),
    path("meds/<int:pk>/toggle/", views.toggle_dose, name="toggle"),
    path("meds/<int:pk>/archive/", views.archive_medication, name="archive"),
    path("meds/<int:pk>/device/", views.device_history, name="device"),
    path("api/meds/<int:pk>/taken/", views.device_mark_taken, name="device_taken"),
    path("api/meds/<int:pk>/checkin/", views.device_checkin, name="device_checkin"),
]
