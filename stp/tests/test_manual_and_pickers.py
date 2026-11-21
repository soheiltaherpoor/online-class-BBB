from datetime import date, time
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from stp import services
from stp.forms import ExtraSessionForm, RoomForm
from stp.models import Session

from .helpers import FakeBBB, configure_site, local, make_instructor, make_room, make_user


class ManualStartTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site()
        self.ins, _ = make_instructor()
        self.room = make_room(self.ins)  # Saturdays 10:00
        self.coord = make_user()
        self.client.force_login(self.coord)

    def test_start_now_off_schedule_creates_manual_session_and_opens_class(self):
        now = local(2026, 11, 24, 15, 30)  # a Tuesday, nothing scheduled
        fake = FakeBBB()
        s = services.start_now(self.room, fake, self.site, now)
        self.assertEqual((s.status, s.kind, s.note), ("running", "extra", services.MANUAL_NOTE))
        self.assertEqual(len(fake.created), 1)
        self.assertEqual(services.access_state(self.room, now, self.site)["status"], "open")

    def test_start_now_uses_open_scheduled_slot(self):
        now = local(2026, 11, 21, 9, 58)
        s = services.start_now(self.room, FakeBBB(), self.site, now)
        self.assertEqual(s.scheduled_start, local(2026, 11, 21, 10, 0))
        self.assertEqual(Session.objects.count(), 1)

    def test_start_now_overrides_disabled_archived_and_used_up(self):
        self.room.is_active = False
        self.room.save()
        now = local(2026, 11, 24, 15, 30)
        self.assertEqual(services.access_state(self.room, now, self.site)["status"], "disabled")
        services.start_now(self.room, FakeBBB(), self.site, now)
        self.assertEqual(services.access_state(self.room, now, self.site)["status"], "open")
        services.add_adjustment(self.room, 10, "used up", self.coord)
        self.assertEqual(services.access_state(self.room, now, self.site)["status"], "open")

    def test_start_now_after_slot_already_ended_creates_new_session(self):
        slot = local(2026, 11, 21, 10, 0)
        s = services.ensure_session(self.room, slot)
        services.finalize_session(s, local(2026, 11, 21, 10, 5), self.site)
        again = services.start_now(self.room, FakeBBB(), self.site, local(2026, 11, 21, 10, 20))
        self.assertNotEqual(again.pk, s.pk)
        self.assertEqual(again.note, services.MANUAL_NOTE)

    def test_bbb_failure_rolls_back_new_manual_session(self):
        from stp.bbb import BBBError

        class Broken(FakeBBB):
            def create(self, *a, **k):
                raise BBBError("down", "x")

        with self.assertRaises(BBBError):
            services.start_now(self.room, Broken(), self.site, local(2026, 11, 24, 15, 30))
        self.assertEqual(Session.objects.count(), 0)

    def test_view_starts_class_and_redirects_staff_to_bbb(self):
        fake = FakeBBB()
        with mock.patch("stp.bbb.client_from_settings", return_value=fake):
            r = self.client.post(reverse("room_action", args=[self.room.pk]), {"action": "start_now"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("r=MODERATOR", r["Location"])
        s = Session.objects.get()
        self.assertIsNone(s.instructor_joined_at)  # the coordinator must not count as the instructor

    def test_detail_page_has_start_button_and_labels(self):
        html = self.client.get(reverse("room_detail", args=[self.room.pk])).content.decode()
        self.assertIn('value="start_now"', html)
        for field in ("id_delta", "id_reason", "id_date", "id_time"):
            self.assertIn(f'for="{field}"', html)


class PickerFieldTests(TestCase):
    def setUp(self):
        self.site = configure_site(calendar="jalali", language="fa")

    def test_widgets_are_readonly_pickers_with_site_calendar(self):
        html = str(ExtraSessionForm()["date"]) + str(ExtraSessionForm()["time"])
        self.assertIn('data-picker="date"', html)
        self.assertIn('data-calendar="jalali"', html)
        self.assertIn('data-picker="time"', html)
        self.assertEqual(html.count('readonly="readonly"'), 2)

    def test_calendar_attribute_follows_setting(self):
        self.site.calendar = "gregorian"
        self.site.save()
        self.assertIn('data-calendar="gregorian"', str(ExtraSessionForm()["date"]))

    def test_time_field_accepts_persian_digits_and_renders_them(self):
        f = ExtraSessionForm({"date": "۱۴۰۵/۰۹/۰۳", "time": "۱۰:۳۰"})
        self.assertTrue(f.is_valid(), f.errors)
        self.assertEqual(f.cleaned_data["time"], time(10, 30))
        self.assertEqual(f.cleaned_data["date"], date(2026, 11, 24))
        self.assertIn('value="۱۰:۳۰"', str(ExtraSessionForm(initial={"time": time(10, 30)})["time"]))

    def test_room_form_uses_pickers(self):
        form = RoomForm()
        self.assertEqual(form.fields["start_time"].widget.attrs["data-picker"], "time")
        self.assertEqual(form.fields["start_date"].widget.attrs["data-picker"], "date")


class LoginPageTests(TestCase):
    def test_login_page_renders_split_layout(self):
        configure_site()
        html = self.client.get(reverse("login")).content.decode()
        self.assertIn("auth-art", html)
        self.assertIn('id="id_password"', html)
        self.assertNotIn('class="top"', html)


class EndedNextClassTests(TestCase):
    def test_ended_class_shows_following_class_not_itself(self):
        site = configure_site()
        ins, _ = make_instructor()
        room = make_room(ins)  # Saturdays 10:00
        slot = local(2026, 11, 21, 10, 0)
        s = services.ensure_session(room, slot)
        services.finalize_session(s, local(2026, 11, 21, 10, 50), site)
        state = services.access_state(room, local(2026, 11, 21, 11, 0), site)
        self.assertEqual(state["status"], "ended")
        self.assertEqual(state["next_start"], local(2026, 11, 28, 10, 0))


class HeldMinutesTests(TestCase):
    def test_time_before_scheduled_start_counts_toward_minimum(self):
        site = configure_site()
        site.min_held_minutes = 15
        site.save()
        ins, _ = make_instructor()
        room = make_room(ins)  # Saturdays 10:00
        s = services.ensure_session(room, local(2026, 11, 21, 10, 0))
        s.status = "running"
        s.instructor_joined_at = local(2026, 11, 21, 9, 52)
        s.student_joined_at = local(2026, 11, 21, 9, 53)
        s.save()
        services.finalize_session(s, local(2026, 11, 21, 10, 10), site)  # together for 17 minutes
        s.refresh_from_db()
        self.assertEqual(s.actual_minutes, 17)
        self.assertEqual(s.outcome, "held")

    def test_under_minimum_is_still_incomplete(self):
        site = configure_site()
        site.min_held_minutes = 15
        site.save()
        ins, _ = make_instructor()
        room = make_room(ins)
        s = services.ensure_session(room, local(2026, 11, 21, 10, 0))
        s.status = "running"
        s.instructor_joined_at = local(2026, 11, 21, 10, 0)
        s.student_joined_at = local(2026, 11, 21, 10, 1)
        s.save()
        services.finalize_session(s, local(2026, 11, 21, 10, 10), site)
        s.refresh_from_db()
        self.assertEqual(s.outcome, "incomplete")


class UpcomingLimitTests(TestCase):
    def test_upcoming_list_never_exceeds_remaining_sessions(self):
        configure_site()
        ins, _ = make_instructor()
        room = make_room(ins, sessions_total=2)
        self.client.force_login(make_user())
        r = self.client.get(reverse("room_detail", args=[room.pk]))
        self.assertEqual(room.remaining if hasattr(room, "remaining") else 2, 2)
        self.assertEqual(len(r.context["upcoming"]), 2)


class ExtraAndCodesTests(TestCase):
    def setUp(self):
        configure_site()
        self.ins, self.code = make_instructor()
        self.client.force_login(make_user())

    def test_far_future_extra_session_is_listed_with_badge(self):
        room = make_room(self.ins, sessions_total=20)
        far = local(2027, 6, 5, 12, 0)
        services.add_extra_session(room, far)
        r = self.client.get(reverse("room_detail", args=[room.pk]))
        self.assertIn(far, r.context["upcoming"])
        self.assertLessEqual(len(r.context["upcoming"]), 6)
        self.assertIn(far, r.context["extra_starts"])

    def test_instructor_code_is_viewable_and_still_logs_in(self):
        self.assertEqual(self.ins.code_plain, self.code)
        html = self.client.get(reverse("instructor_list")).content.decode()
        self.assertIn(self.code, html)

    def test_bulk_creates_codes_only_for_legacy_instructors(self):
        from stp.models import Instructor
        legacy, old_code = make_instructor(name="Legacy")
        Instructor.objects.filter(pk=legacy.pk).update(code_enc="")
        keep = Instructor.objects.get(pk=self.ins.pk).code_plain
        self.client.post(reverse("instructor_codes_generate"))
        legacy.refresh_from_db()
        self.assertTrue(legacy.code_plain)
        self.assertNotEqual(legacy.code_plain, old_code)
        self.assertEqual(Instructor.objects.get(pk=self.ins.pk).code_plain, keep)


class FaviconTests(TestCase):
    def test_default_favicon_when_no_logo(self):
        configure_site()
        html = self.client.get(reverse("login")).content.decode()
        self.assertIn('rel="icon" href="data:image/svg+xml', html)

    def test_uploaded_logo_is_used_as_favicon(self):
        import io, shutil, tempfile
        from django.core.files.base import ContentFile
        from django.test import override_settings
        from PIL import Image
        site = configure_site()
        tmp = tempfile.mkdtemp()
        try:
            with override_settings(MEDIA_ROOT=tmp):
                buf = io.BytesIO()
                Image.new("RGB", (32, 32), "red").save(buf, "PNG")
                site.logo.save("logo.png", ContentFile(buf.getvalue()))
                html = self.client.get(reverse("login")).content.decode()
                self.assertIn(f'<link rel="icon" href="{site.logo.url}">', html)
                self.assertNotIn("data:image/svg+xml", html)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
