from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from stp.models import AuditLog, Recording, Room, Session, User

from .helpers import FakeBBB, configure_site, make_instructor, make_room, make_user


class ViewerRoleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site()
        self.viewer = make_user("viewer1", User.Role.VIEWER)
        self.ins, self.code = make_instructor()
        self.room = make_room(self.ins)
        self.client.force_login(self.viewer)
        self.action = reverse("room_action", args=[self.room.pk])

    def test_role_flags(self):
        self.assertTrue(self.viewer.is_viewer)
        self.assertFalse(self.viewer.is_superuser)
        self.assertFalse(self.viewer.is_admin_role)
        self.assertFalse(make_user("c", User.Role.COORDINATOR).is_viewer)
        self.assertFalse(make_user("a", User.Role.ADMIN).is_viewer)

    def test_viewer_can_open_every_read_page(self):
        for name, args in [("dashboard", []), ("room_list", []), ("room_detail", [self.room.pk]), ("instructor_list", []),
                           ("recording_list", []), ("report_index", [])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200, name)
        for name in ("instructors", "attendance"):
            self.assertEqual(self.client.get(reverse("report", args=[name])).status_code, 200, name)

    def test_viewer_cannot_open_admin_pages(self):
        for name in ("user_list", "settings", "reason_list", "audit"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)

    def test_viewer_blocked_from_edit_and_delete_pages(self):
        for name, args in [("room_new", []), ("room_edit", [self.room.pk]), ("room_delete", [self.room.pk]),
                           ("instructor_new", []), ("instructor_edit", [self.ins.pk]), ("instructor_delete", [self.ins.pk])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 403, name)
            self.assertEqual(self.client.post(reverse(name, args=args), {"name": "x"}).status_code, 403, name)
        self.assertEqual(self.client.post(reverse("instructor_code", args=[self.ins.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("instructor_codes_generate")).status_code, 403)
        self.assertTrue(Room.objects.filter(pk=self.room.pk).exists())

    def test_viewer_blocked_from_every_room_action_except_start_now(self):
        for act in ("toggle", "archive", "regenerate_link", "adjust", "extra", "skip", "cancel", "set_completion",
                    "progress_link", "end_now", "observe", ""):
            r = self.client.post(self.action, {"action": act, "delta": 1, "reason": 1})
            self.assertEqual(r.status_code, 403, act)
        self.room.refresh_from_db()
        self.assertTrue(self.room.is_active)
        self.assertIsNone(self.room.archived_at)

    def test_viewer_can_only_open_recordings(self):
        rec = Recording.objects.create(bbb_record_id="r1", meeting_id="m1", room_name="x", playback_url="https://bbb.test/play/1")
        for act in ("publish", "unpublish", "delete"):
            self.assertEqual(self.client.post(reverse("recording_action", args=[rec.pk, act])).status_code, 403, act)
        r = self.client.post(reverse("recording_action", args=[rec.pk, "open"]))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "https://bbb.test/play/1")

    def test_viewer_can_start_class_manually(self):
        fake = FakeBBB()
        with mock.patch("stp.bbb.client_from_settings", return_value=fake):
            r = self.client.post(self.action, {"action": "start_now"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith("https://bbb.test/join"))
        self.assertTrue(Session.objects.filter(room=self.room).exists())
        self.assertTrue(AuditLog.objects.filter(action="room.start_now", username="viewer1").exists())

    def test_write_controls_hidden_from_viewer_but_start_button_stays(self):
        page = self.client.get(reverse("room_detail", args=[self.room.pk])).content.decode()
        self.assertIn('value="start_now"', page)
        for hidden in ('value="toggle"', 'value="archive"', 'value="adjust"', 'value="extra"', 'value="regenerate_link"',
                       'value="set_completion"', reverse("room_edit", args=[self.room.pk]), reverse("room_delete", args=[self.room.pk])):
            self.assertNotIn(hidden, page, hidden)
        lst = self.client.get(reverse("room_list")).content.decode()
        self.assertNotIn(reverse("room_new"), lst)
        self.assertIn('value="start_now"', lst)
        ins = self.client.get(reverse("instructor_list")).content.decode()
        self.assertNotIn(reverse("instructor_new"), ins)
        self.assertNotIn(reverse("instructor_delete", args=[self.ins.pk]), ins)

    def test_viewer_does_not_see_instructor_access_codes(self):
        page = self.client.get(reverse("instructor_list")).content.decode()
        self.assertNotIn(self.code, page)
        self.client.force_login(make_user("coord2", User.Role.COORDINATOR))
        self.assertIn(self.code, self.client.get(reverse("instructor_list")).content.decode())

    def test_coordinator_still_has_write_access(self):
        self.client.force_login(make_user("coord3", User.Role.COORDINATOR))
        self.assertEqual(self.client.get(reverse("room_new")).status_code, 200)
        self.assertEqual(self.client.get(reverse("room_edit", args=[self.room.pk])).status_code, 200)

    def test_admin_can_create_a_viewer_and_demotion_keeps_superuser_off(self):
        admin = make_user("boss", User.Role.ADMIN)
        self.client.force_login(admin)
        r = self.client.post(reverse("user_new"), {"username": "newviewer", "first_name": "N", "last_name": "V", "email": "v@x.io",
                                                  "role": "viewer", "password": "Tr1cky-Passw0rd-xyz", "is_active": "on"})
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        u = User.objects.get(username="newviewer")
        self.assertEqual((u.role, u.is_superuser, u.is_staff, u.is_viewer), ("viewer", False, True, True))
