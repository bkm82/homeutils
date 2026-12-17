import hmac
import json
from datetime import datetime

from django.conf import settings
from django.contrib.auth.decorators import login_not_required, login_required
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import battery, selectors
from .forms import MedicationForm
from .models import DeviceReport, DoseLog, Medication


def _card_context(medication: Medication) -> dict:
    today = timezone.localdate()
    return {
        "medication": medication,
        "today": today,
        "streak": selectors.current_streak(medication, today),
        "completion": selectors.completion_rate(medication, today=today),
        "heatmap": selectors.heatmap(medication, today=today),
        "taken_today": medication.logs.filter(date=today, taken=True).exists(),
        "device": battery.device_status(medication),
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


def _battery_from_body(request: HttpRequest) -> tuple[float | None, str | None]:
    """The optional {"battery_v": <volts>} a device sends as JSON; (volts,
    error). A request that isn't JSON (or has no body) carries no reading."""
    if request.content_type != "application/json" or not request.body:
        return None, None
    try:
        data = json.loads(request.body)
    except ValueError:
        return None, "Body isn't JSON"
    if not isinstance(data, dict):
        return None, "Body must be a JSON object"
    volts = data.get("battery_v")
    if volts is None:
        return None, None
    if isinstance(volts, bool) or not isinstance(volts, int | float) or not 0 < volts < 6:
        return None, "battery_v must be a voltage between 0 and 6"
    return float(volts), None


@login_not_required
@csrf_exempt
@require_POST
def device_mark_taken(request: HttpRequest, pk: int) -> HttpResponse:
    """Marks today's dose taken for a device with no login, such as a pill
    bottle whose cap sensor fires when it's opened. Authenticated by the
    shared MEDS_DEVICE_TOKEN instead of a session, so no CSRF either.

    Unlike toggle_dose this only ever sets taken, so opening the bottle a
    second time the same day changes nothing; the report it records says
    whether it was a duplicate. An optional JSON body {"battery_v": 3.9}
    adds the device's battery voltage to its history.
    """
    if not _device_token_ok(request):
        return JsonResponse({"error": "unauthorized"}, status=401)
    volts, error = _battery_from_body(request)
    if error:
        return JsonResponse({"error": error}, status=400)

    medication = get_object_or_404(Medication, pk=pk, is_active=True)
    today = timezone.localdate()
    log, created = DoseLog.objects.get_or_create(
        medication=medication, date=today, defaults={"taken": True}
    )
    duplicate = not created and log.taken
    if not log.taken:
        log.taken = True
        log.save(update_fields=["taken"])
    DeviceReport.objects.create(
        medication=medication,
        kind=DeviceReport.Kind.OPENED,
        battery_v=volts,
        duplicate=duplicate,
    )
    return JsonResponse(
        {
            "medication": medication.name,
            "date": today.isoformat(),
            "taken": True,
            "created": created,
            "duplicate": duplicate,
        }
    )


@login_not_required
@csrf_exempt
@require_POST
def device_checkin(request: HttpRequest, pk: int) -> HttpResponse:
    """A device's daily "still alive" report, with its battery voltage: lets
    homeutils tell a flat battery from a missed dose. Never touches doses.
    Same token as device_mark_taken."""
    if not _device_token_ok(request):
        return JsonResponse({"error": "unauthorized"}, status=401)
    volts, error = _battery_from_body(request)
    if error:
        return JsonResponse({"error": error}, status=400)

    medication = get_object_or_404(Medication, pk=pk, is_active=True)
    DeviceReport.objects.create(
        medication=medication, kind=DeviceReport.Kind.CHECKIN, battery_v=volts
    )
    return JsonResponse({"medication": medication.name, "battery_v": volts})


@login_required
def device_history(request: HttpRequest, pk: int) -> HttpResponse:
    medication = get_object_or_404(Medication, pk=pk, owner=request.user)
    context = {"medication": medication, **battery.history(medication)}
    return render(request, "meds/device.html", context)
