import json
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import battery, selectors
from .models import DeviceReport, DoseLog, Medication

User = get_user_model()


def _log(medication, day, taken=True):
    DoseLog.objects.create(medication=medication, date=day, taken=taken)


class SelectorTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")
        self.today = date(2026, 1, 15)
        self.medication = Medication.objects.create(
            owner=self.user, name="Vitamin D", start_date=self.today - timedelta(days=30)
        )

    def test_streak_counts_consecutive_days_including_pending_today(self):
        for n in range(1, 4):
            _log(self.medication, self.today - timedelta(days=n))
        self.assertEqual(selectors.current_streak(self.medication, self.today), 3)

    def test_streak_includes_today_once_logged(self):
        for n in range(0, 4):
            _log(self.medication, self.today - timedelta(days=n))
        self.assertEqual(selectors.current_streak(self.medication, self.today), 4)

    def test_streak_breaks_on_gap(self):
        _log(self.medication, self.today - timedelta(days=1))
        _log(self.medication, self.today - timedelta(days=3))
        self.assertEqual(selectors.current_streak(self.medication, self.today), 1)

    def test_streak_zero_when_nothing_logged(self):
        self.assertEqual(selectors.current_streak(self.medication, self.today), 0)

    def test_streak_stops_at_start_date(self):
        self.medication.start_date = self.today - timedelta(days=3)
        self.medication.save()
        for n in range(0, 10):
            _log(self.medication, self.today - timedelta(days=n))
        self.assertEqual(selectors.current_streak(self.medication, self.today), 4)

    def test_moving_start_date_earlier_extends_the_streak(self):
        # Editing start_date to reflect when you actually started taking the
        # medication (not just when the row was added) should immediately
        # extend the streak over already-backfilled days.
        for n in range(0, 10):
            _log(self.medication, self.today - timedelta(days=n))
        self.medication.start_date = self.today - timedelta(days=9)
        self.medication.save()
        self.assertEqual(selectors.current_streak(self.medication, self.today), 10)

    def test_completion_rate_over_window(self):
        for n in range(0, 30, 2):
            _log(self.medication, self.today - timedelta(days=n))
        self.assertEqual(selectors.completion_rate(self.medication, 30, self.today), 50)

    def test_completion_rate_clips_to_start_date(self):
        self.medication.start_date = self.today - timedelta(days=5)
        self.medication.save()
        for n in range(0, 6):
            _log(self.medication, self.today - timedelta(days=n))
        self.assertEqual(selectors.completion_rate(self.medication, 30, self.today), 100)

    def test_heatmap_marks_before_start_days(self):
        self.medication.start_date = self.today - timedelta(days=2)
        self.medication.save()
        cells = selectors.heatmap(self.medication, weeks=1, today=self.today)
        statuses = {cell.date: cell.status for cell in cells}
        self.assertEqual(statuses[self.today - timedelta(days=6)], "before-start")
        self.assertEqual(statuses[self.today], "today-pending")


class EditMedicationViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")
        self.client.force_login(self.user)
        self.medication = Medication.objects.create(
            owner=self.user, name="Vitamin D", start_date=date(2026, 1, 1)
        )

    def test_get_prefills_existing_start_date(self):
        response = self.client.get(reverse("meds:edit", args=[self.medication.pk]))
        self.assertContains(response, "2026-01-01")

    def test_can_change_start_date(self):
        response = self.client.post(
            reverse("meds:edit", args=[self.medication.pk]),
            {"name": "Vitamin D", "note": "", "start_date": "2025-06-01"},
        )
        self.assertEqual(response.status_code, 302)
        self.medication.refresh_from_db()
        self.assertEqual(self.medication.start_date, date(2025, 6, 1))


class ToggleDoseViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")
        self.client.force_login(self.user)
        self.medication = Medication.objects.create(owner=self.user, name="Vitamin D")

    def test_toggle_without_date_logs_today(self):
        self.client.post(reverse("meds:toggle", args=[self.medication.pk]))
        log = DoseLog.objects.get(medication=self.medication)
        self.assertEqual(log.date, timezone.localdate())
        self.assertTrue(log.taken)

    def test_toggling_same_day_twice_flips_it_back_off(self):
        url = reverse("meds:toggle", args=[self.medication.pk])
        self.client.post(url)
        self.client.post(url)
        log = DoseLog.objects.get(medication=self.medication)
        self.assertFalse(log.taken)

    def test_can_backfill_a_past_date(self):
        yesterday = timezone.localdate() - timedelta(days=1)
        self.client.post(
            reverse("meds:toggle", args=[self.medication.pk]),
            {"date": yesterday.isoformat()},
        )
        log = DoseLog.objects.get(medication=self.medication, date=yesterday)
        self.assertTrue(log.taken)

    def test_rejects_a_future_date(self):
        tomorrow = timezone.localdate() + timedelta(days=1)
        response = self.client.post(
            reverse("meds:toggle", args=[self.medication.pk]),
            {"date": tomorrow.isoformat()},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(DoseLog.objects.filter(medication=self.medication).exists())

    def test_rejects_a_malformed_date(self):
        response = self.client.post(
            reverse("meds:toggle", args=[self.medication.pk]),
            {"date": "not-a-date"},
        )
        self.assertEqual(response.status_code, 400)


class CrossUserIsolationTests(TestCase):
    """Users must never be able to view or mutate another user's medications."""

    def setUp(self):
        self.alice = User.objects.create_user("alice", password="pw")
        self.bob = User.objects.create_user("bob", password="pw")
        self.alice_med = Medication.objects.create(owner=self.alice, name="Alice Pill")
        self.bob_med = Medication.objects.create(owner=self.bob, name="Bob Pill")

    def test_dashboard_only_shows_own_medications(self):
        self.client.force_login(self.bob)
        response = self.client.get(reverse("meds:dashboard"))
        self.assertNotContains(response, "Alice Pill")
        self.assertContains(response, "Bob Pill")

    def test_cannot_toggle_another_users_medication(self):
        self.client.force_login(self.bob)
        response = self.client.post(reverse("meds:toggle", args=[self.alice_med.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertFalse(DoseLog.objects.filter(medication=self.alice_med).exists())

    def test_cannot_edit_another_users_medication(self):
        self.client.force_login(self.bob)
        response = self.client.get(reverse("meds:edit", args=[self.alice_med.pk]))
        self.assertEqual(response.status_code, 404)

    def test_cannot_archive_another_users_medication(self):
        self.client.force_login(self.bob)
        response = self.client.post(reverse("meds:archive", args=[self.alice_med.pk]))
        self.assertEqual(response.status_code, 404)
        self.alice_med.refresh_from_db()
        self.assertTrue(self.alice_med.is_active)

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(reverse("meds:dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response.url)


@override_settings(MEDS_DEVICE_TOKEN="s3cret")
class DeviceMarkTakenViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")
        self.medication = Medication.objects.create(owner=self.user, name="Allopurinol")
        self.url = reverse("meds:device_taken", args=[self.medication.pk])

    def _post(self, token="s3cret", url=None):
        return self.client.post(url or self.url, HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_marks_today_taken_without_a_login(self):
        response = self._post()
        self.assertEqual(response.status_code, 200)
        log = DoseLog.objects.get(medication=self.medication)
        self.assertEqual(log.date, timezone.localdate())
        self.assertTrue(log.taken)

    def test_second_call_the_same_day_keeps_it_taken(self):
        self._post()
        response = self._post()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["created"])
        self.assertTrue(DoseLog.objects.get(medication=self.medication).taken)

    def test_sets_taken_on_a_day_unticked_in_the_ui(self):
        _log(self.medication, timezone.localdate(), taken=False)
        self._post()
        self.assertTrue(DoseLog.objects.get(medication=self.medication).taken)

    def test_rejects_a_wrong_token(self):
        response = self._post(token="nope")
        self.assertEqual(response.status_code, 401)
        self.assertFalse(DoseLog.objects.exists())

    def test_rejects_a_missing_token(self):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 401)

    @override_settings(MEDS_DEVICE_TOKEN="")
    def test_endpoint_is_off_when_no_token_is_configured(self):
        response = self.client.post(self.url, HTTP_AUTHORIZATION="Bearer ")
        self.assertEqual(response.status_code, 401)
        self.assertFalse(DoseLog.objects.exists())

    def test_get_is_not_allowed(self):
        response = self.client.get(self.url, HTTP_AUTHORIZATION="Bearer s3cret")
        self.assertEqual(response.status_code, 405)

    def test_unknown_or_archived_medication_is_404(self):
        self.assertEqual(self._post(url=reverse("meds:device_taken", args=[999])).status_code, 404)
        self.medication.is_active = False
        self.medication.save()
        self.assertEqual(self._post().status_code, 404)


@override_settings(MEDS_DEVICE_TOKEN="s3cret")
class DeviceBatteryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")
        self.medication = Medication.objects.create(owner=self.user, name="Allopurinol")

    def _post(self, name, body=None):
        return self.client.post(
            reverse(name, args=[self.medication.pk]),
            data=json.dumps(body) if body is not None else "",
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer s3cret",
        )

    def test_opening_records_a_report_with_the_battery(self):
        self._post("meds:device_taken", {"battery_v": 3.95})
        report = DeviceReport.objects.get()
        self.assertEqual(report.kind, DeviceReport.Kind.OPENED)
        self.assertEqual(report.battery_v, 3.95)
        self.assertFalse(report.duplicate)

    def test_second_opening_the_same_day_is_marked_duplicate(self):
        self._post("meds:device_taken")
        response = self._post("meds:device_taken")
        self.assertTrue(response.json()["duplicate"])
        self.assertEqual(
            list(DeviceReport.objects.order_by("received_at").values_list("duplicate", flat=True)),
            [False, True],
        )

    def test_opening_after_an_untick_is_not_a_duplicate(self):
        _log(self.medication, timezone.localdate(), taken=False)
        response = self._post("meds:device_taken")
        self.assertFalse(response.json()["duplicate"])
        self.assertTrue(DoseLog.objects.get(medication=self.medication).taken)

    def test_checkin_records_battery_without_touching_doses(self):
        response = self._post("meds:device_checkin", {"battery_v": 4.1})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(DoseLog.objects.exists())
        report = DeviceReport.objects.get()
        self.assertEqual(report.kind, DeviceReport.Kind.CHECKIN)
        self.assertEqual(report.battery_v, 4.1)

    def test_checkin_needs_the_token(self):
        response = self.client.post(reverse("meds:device_checkin", args=[self.medication.pk]))
        self.assertEqual(response.status_code, 401)
        self.assertFalse(DeviceReport.objects.exists())

    def test_rejects_a_bad_battery_value(self):
        for body in ({"battery_v": "high"}, {"battery_v": 12}, {"battery_v": True}, [1]):
            with self.subTest(body=body):
                self.assertEqual(self._post("meds:device_checkin", body).status_code, 400)
        self.assertFalse(DeviceReport.objects.exists())

    def test_rejects_malformed_json(self):
        response = self.client.post(
            reverse("meds:device_taken", args=[self.medication.pk]),
            data="{not json",
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer s3cret",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(DoseLog.objects.exists())

    def test_a_body_that_isnt_json_carries_no_reading(self):
        response = self.client.post(
            reverse("meds:device_taken", args=[self.medication.pk]),
            data="hello",
            content_type="text/plain",
            HTTP_AUTHORIZATION="Bearer s3cret",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(DeviceReport.objects.get().battery_v)


class BatteryStatusTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")
        self.medication = Medication.objects.create(owner=self.user, name="Allopurinol")
        self.now = timezone.now()

    def _report(self, hours_ago, volts, kind=DeviceReport.Kind.CHECKIN):
        return DeviceReport.objects.create(
            medication=self.medication,
            kind=kind,
            battery_v=volts,
            received_at=self.now - timedelta(hours=hours_ago),
        )

    def test_percent_is_clamped_between_empty_and_full(self):
        self.assertEqual(battery.battery_percent(4.3), 100)
        self.assertEqual(battery.battery_percent(3.8), 50)
        self.assertEqual(battery.battery_percent(3.0), 0)

    def test_no_status_before_any_report(self):
        self.assertIsNone(battery.device_status(self.medication, self.now))

    def test_status_uses_the_latest_reading(self):
        self._report(30, 4.1)
        self._report(2, 3.45)
        status = battery.device_status(self.medication, self.now)
        assert status is not None
        self.assertEqual(status.battery_v, 3.45)
        self.assertTrue(status.low)
        self.assertFalse(status.stale)

    def test_status_is_stale_after_a_day_and_a_half_of_silence(self):
        self._report(40, 4.0)
        status = battery.device_status(self.medication, self.now)
        assert status is not None
        self.assertTrue(status.stale)

    def test_a_report_without_a_reading_keeps_the_last_voltage(self):
        self._report(5, 3.9)
        self._report(1, None, kind=DeviceReport.Kind.OPENED)
        status = battery.device_status(self.medication, self.now)
        assert status is not None
        self.assertEqual(status.battery_v, 3.9)
        self.assertFalse(status.stale)

    def test_chart_plots_readings_oldest_first(self):
        reports = [self._report(48, 4.0), self._report(24, 3.9), self._report(0, None)]
        chart = battery.battery_chart(reports)
        assert chart is not None
        self.assertEqual(len(chart.points), 2)
        self.assertEqual(chart.points[0][0], chart.plot_left)
        self.assertEqual(chart.points[1][0], chart.plot_right)
        self.assertLess(chart.points[0][1], chart.points[1][1])  # higher voltage is higher up

    def test_chart_with_a_single_reading_is_centered(self):
        chart = battery.battery_chart([self._report(1, 3.8)])
        assert chart is not None
        self.assertEqual(chart.points[0][0], (chart.plot_left + chart.plot_right) / 2)

    def test_no_chart_without_readings(self):
        self.assertIsNone(battery.battery_chart([self._report(1, None)]))


class DeviceViewsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")
        self.client.force_login(self.user)
        self.medication = Medication.objects.create(owner=self.user, name="Allopurinol")

    def test_dashboard_shows_the_battery_once_a_device_reported(self):
        response = self.client.get(reverse("meds:dashboard"))
        self.assertNotContains(response, "device-line")
        DeviceReport.objects.create(
            medication=self.medication, kind=DeviceReport.Kind.CHECKIN, battery_v=3.8
        )
        response = self.client.get(reverse("meds:dashboard"))
        self.assertContains(response, "50% · 3.80 V")

    def test_device_page_shows_the_history(self):
        DeviceReport.objects.create(
            medication=self.medication, kind=DeviceReport.Kind.OPENED, battery_v=4.0
        )
        DeviceReport.objects.create(
            medication=self.medication,
            kind=DeviceReport.Kind.OPENED,
            battery_v=3.99,
            duplicate=True,
        )
        response = self.client.get(reverse("meds:device", args=[self.medication.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "battery-line")
        self.assertContains(response, "already taken")

    def test_device_page_before_any_report(self):
        response = self.client.get(reverse("meds:device", args=[self.medication.pk]))
        self.assertContains(response, "No device has reported")

    def test_cannot_see_another_users_device(self):
        bob = User.objects.create_user("bob", password="pw")
        theirs = Medication.objects.create(owner=bob, name="Theirs")
        response = self.client.get(reverse("meds:device", args=[theirs.pk]))
        self.assertEqual(response.status_code, 404)
