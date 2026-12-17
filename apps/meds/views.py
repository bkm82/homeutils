import hmac
from datetime import datetime

from django.conf import settings
from django.contrib.auth.decorators import login_not_required, login_required
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import selectors
from .forms import MedicationForm
from .models import DoseLog, Medication


def _card_context(medication: Medication) -> dict:
    today = timezone.localdate()
    return {
        "medication": medication,
        "today": today,
        "streak": selectors.current_streak(medication, today),
        "completion": selectors.completion_rate(medication, today=today),
        "heatmap": selectors.heatmap(medication, today=today),
        "taken_today": medication.logs.filter(date=today, taken=True).exists(),
    }


@login_required
def dashboard(request: HttpRequest) -> HttpResponse:
    medications = Medication.objects.filter(owner=request.user, is_active=True)
    cards = [_card_context(medication) for medication in medications]
    return render(request, "meds/dashboard.html", {"cards": cards})


@login_required
def add_medication(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = MedicationForm(request.POST)
        if form.is_valid():
            medication = form.save(commit=False)
            medication.owner = request.user
            medication.save()
            return redirect("meds:dashboard")
    else:
        form = MedicationForm()
    return render(request, "meds/medication_form.html", {"form": form})


@login_required
def edit_medication(request: HttpRequest, pk: int) -> HttpResponse:
    medication = get_object_or_404(Medication, pk=pk, owner=request.user)
    if request.method == "POST":
        form = MedicationForm(request.POST, instance=medication)
        if form.is_valid():
            form.save()
            return redirect("meds:dashboard")
    else:
        form = MedicationForm(instance=medication)
    return render(request, "meds/medication_form.html", {"form": form, "medication": medication})


@login_required
@require_POST
def archive_medication(request: HttpRequest, pk: int) -> HttpResponse:
    medication = get_object_or_404(Medication, pk=pk, owner=request.user)
    medication.is_active = False
    medication.save(update_fields=["is_active"])
    return redirect("meds:dashboard")


@login_required
@require_POST
def toggle_dose(request: HttpRequest, pk: int) -> HttpResponse:
    medication = get_object_or_404(Medication, pk=pk, owner=request.user)
    today = timezone.localdate()

    date_str = request.POST.get("date")
    if date_str:
        try:
            day = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            return HttpResponseBadRequest("Invalid date")
        if day > today:
            return HttpResponseBadRequest("Cannot log a future date")
    else:
        day = today

    log, created = DoseLog.objects.get_or_create(medication=medication, date=day)
    if not created:
        log.taken = not log.taken
        log.save(update_fields=["taken"])

    if request.htmx:
        return render(request, "meds/partials/medication_card.html", _card_context(medication))
    return redirect("meds:dashboard")


def _device_token_ok(request: HttpRequest) -> bool:
    expected = settings.MEDS_DEVICE_TOKEN
    if not expected:
        return False
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(token.encode(), expected.encode())


@login_not_required
@csrf_exempt
@require_POST
def device_mark_taken(request: HttpRequest, pk: int) -> HttpResponse:
    """Marks today's dose taken for a device with no login, such as a pill
    bottle whose cap sensor fires when it's opened. Authenticated by the
    shared MEDS_DEVICE_TOKEN instead of a session, so no CSRF either.

    Unlike toggle_dose this only ever sets taken, so opening the bottle a
    second time the same day changes nothing.
    """
    if not _device_token_ok(request):
        return JsonResponse({"error": "unauthorized"}, status=401)

    medication = get_object_or_404(Medication, pk=pk, is_active=True)
    today = timezone.localdate()
    log, created = DoseLog.objects.get_or_create(
        medication=medication, date=today, defaults={"taken": True}
    )
    if not log.taken:
        log.taken = True
        log.save(update_fields=["taken"])
    return JsonResponse(
        {
            "medication": medication.name,
            "date": today.isoformat(),
            "taken": True,
            "created": created,
        }
    )
