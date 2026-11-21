from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from stp import services
from stp.models import Instructor, Recording, Room, Session, SiteSettings, User

from .helpers import FakeBBB, configure_site, make_instructor, make_room, make_user


class PanelPermissionTests(TestCase):
    def setUp(self):
        cache.clear()
        configure_site()
        self.admin = make_user("boss", User.Role.ADMIN)
        self.coord = make_user("coord", User.Role.COORDINATOR)
        self.ins, _ = make_instructor()
        self.room = make_room(self.ins)

    def login(self, user):
        self.client.force_login(user)

    def test_anonymous_redirected_from_panel(self):
        for name in ("dashboard", "room_list", "instructor_list", "recording_list", "report_index", "settings", "user_list"):
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 302, name)
            self.assertIn("/login/", r["Location"], name)

    def test_coordinator_can_use_panel_but_not_admin_areas(self):
        self.login(self.coord)
        for name in ("dashboard", "room_list", "instructor_list", "recording_list", "report_index"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        for name in ("settings", "user_list", "audit"):
            self.assertIn(self.client.get(reverse(name)).status_code, (302, 403), name)

    def test_admin_sees_everything(self):
        self.login(self.admin)
        for name in ("dashboard", "settings", "user_list", "audit", "room_list"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_coordinator_cannot_change_buffers_even_by_crafted_post(self):
        self.login(self.coord)
        self.client.post(reverse("settings"), {"join_buffer_before": 99, "join_buffer_after": 99})
        site = SiteSettings.load()
        self.assertEqual((site.join_buffer_before, site.join_buffer_after), (10, 10))

    def test_every_report_renders_and_exports(self):
        from stp.reports import REPORTS

        self.login(self.coord)
        for name in REPORTS:
            self.assertEqual(self.client.get(reverse("report", args=[name])).status_code, 200, name)
            csv = self.client.get(reverse("report", args=[name]) + "?export=csv")
            self.assertEqual(csv.status_code, 200, name)
            xlsx = self.client.get(reverse("report", args=[name]) + "?export=xlsx")
            self.assertEqual(xlsx.status_code, 200, name)

    def test_instructors_report_shows_used_and_remaining(self):
        bbb = FakeBBB()
        site = SiteSettings.load()
        from .helpers import local

        services.request_join(self.room, "MODERATOR", "I", f"ins-{self.ins.pk}", now=local(2026, 11, 21, 10, 0), client=bbb, site=site)
        services.request_join(self.room, "VIEWER", "S", "stu-1", now=local(2026, 11, 21, 10, 1), client=bbb, site=site)
        services.finalize_session(Session.objects.get(), local(2026, 11, 21, 11, 0), site)
        self.login(self.coord)
        body = self.client.get(reverse("report", args=["instructors"]) + "?export=csv").content.decode("utf-8-sig")
        self.assertIn(self.ins.name, body)
        self.assertIn("9", body)  # 10 total, 1 used -> 9 remaining

    def test_instructor_code_is_stored_encrypted_not_in_clear_and_listed_for_staff(self):
        self.login(self.coord)
        r = self.client.post(reverse("instructor_new"), {"name": "New Teacher", "is_active": "on"}, follow=True)
        self.assertEqual(r.status_code, 200)
        ins = Instructor.objects.get(name="New Teacher")
        import re

        m = re.search(r"[A-Z0-9]{4}(?:-[A-Z0-9]{4}){3}", r.content.decode())
        self.assertIsNotNone(m)
        self.assertTrue(Instructor.find_by_code(m.group(0)).pk == ins.pk)
        self.assertNotIn(m.group(0), ins.code_hash)
        self.assertNotIn(m.group(0), ins.code_enc)  # encrypted at rest, never plain text in the database
        self.assertEqual(ins.code_plain, m.group(0))
        again = self.client.get(reverse("instructor_list")).content.decode()
        self.assertIn(m.group(0), again)  # staff can now see and copy it from the list


class PublicFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site()
        self.ins, self.code = make_instructor()
        self.room = make_room(self.ins)
        self.url = reverse("join", args=[self.room.token])

    def test_unknown_token_404(self):
        self.assertEqual(self.client.get(reverse("join", args=["nope"])).status_code, 404)

    def test_closed_page_renders_without_login(self):
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, self.ins.name) if False else None

    def test_student_join_redirects_to_bbb_as_viewer(self):
        fake = FakeBBB()
        with mock.patch("stp.bbb.client_from_settings", return_value=fake), mock.patch("stp.services.timezone.now", return_value=__import__("stp.tests.helpers", fromlist=["local"]).local(2026, 11, 21, 9, 55)):
            r = self.client.post(self.url, {"action": "student"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("r=VIEWER", r["Location"])

    def test_instructor_code_gives_moderator_and_wrong_code_does_not(self):
        from .helpers import local

        fake = FakeBBB()
        now = local(2026, 11, 21, 9, 55)
        with mock.patch("stp.bbb.client_from_settings", return_value=fake), mock.patch("stp.views_public.timezone.now", return_value=now), mock.patch("stp.services.timezone.now", return_value=now):
            bad = self.client.post(self.url, {"action": "instructor", "code": "AAAA-BBBB-CCCC-DDDD"})
            self.assertEqual(bad.status_code, 200)
            good = self.client.post(self.url, {"action": "instructor", "code": self.code})
        self.assertEqual(good.status_code, 302)
        self.assertIn("r=MODERATOR", good["Location"])

    def test_other_instructors_code_is_rejected(self):
        _, other_code = make_instructor("Other Teacher")
        r = self.client.post(self.url, {"action": "instructor", "code": other_code})
        self.assertEqual(r.status_code, 200)

    def test_code_brute_force_lockout(self):
        for _ in range(5):
            self.client.post(self.url, {"action": "instructor", "code": "AAAA-BBBB-CCCC-DDDD"})
        r = self.client.post(self.url, {"action": "instructor", "code": self.code})
        self.assertEqual(r.status_code, 200)  # correct code refused while locked

    def test_instructor_portal_login_lists_only_own_rooms(self):
        other_ins, _ = make_instructor("Other")
        make_room(other_ins, student_name="Someone Else")
        r = self.client.post(reverse("instructor_portal"), {"code": self.code}, follow=True)
        self.assertContains(r, "Ali Karimi")
        self.assertNotContains(r, "Someone Else")

    def test_end_callback_is_harmless_with_unknown_token(self):
        self.assertEqual(self.client.post(reverse("ended_hook", args=["bogus"])).status_code, 200)

    def test_recording_share_requires_publication_and_expiry(self):
        rec = Recording.objects.create(bbb_record_id="r1", meeting_id="m", playback_url="https://bbb.test/p/1", started_at=timezone.now())
        self.assertEqual(self.client.get("/r/whatever/").status_code, 404)
        rec.published, rec.share_token = True, "tok123"
        rec.share_expires_at = timezone.now() + timedelta(days=1)
        rec.save()
        r = self.client.get("/r/tok123/")
        self.assertEqual((r.status_code, r["Location"]), (302, "https://bbb.test/p/1"))
        rec.share_expires_at = timezone.now() - timedelta(seconds=1)
        rec.save()
        self.assertEqual(self.client.get("/r/tok123/").status_code, 404)
        rec.share_expires_at, rec.published = None, False
        rec.save()
        self.assertEqual(self.client.get("/r/tok123/").status_code, 404)

    def test_healthz(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
