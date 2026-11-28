from datetime import time, timedelta
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from stp import reports, services
from stp.models import CompletionReason, Room, Session, SiteSettings, User

from .helpers import FakeBBB, configure_site, local, make_instructor, make_room, make_user


def held_class(test, start, minutes=60):
    """Run a normal class through the services: both join at `start`, the class is finalised after `minutes`."""
    ins_uid, stu_uid = f"ins-{test.ins.pk}", f"stu-{test.room.pk}"
    services.request_join(test.room, "MODERATOR", "I", ins_uid, now=start, client=test.bbb, site=test.site)
    services.request_join(test.room, "VIEWER", "S", stu_uid, now=start, client=test.bbb, site=test.site)
    session = Session.objects.get(room=test.room, scheduled_start=start)
    return services.finalize_session(session, start + timedelta(minutes=minutes), test.site)


class BuiltinStatusTests(TestCase):
    def test_three_builtin_statuses_exist_with_expected_behaviour(self):
        held = CompletionReason.objects.get(code="held")
        absent = CompletionReason.objects.get(code="student_absent")
        notice = CompletionReason.objects.get(code="prior_notice")
        self.assertEqual((held.color, held.counts_as_held, held.instructor_selectable), ("green", True, True))
        self.assertEqual((absent.color, absent.counts_as_held, absent.instructor_selectable), ("orange", False, True))
        self.assertEqual((notice.color, notice.is_skip, notice.instructor_selectable), ("red", True, False))
        cancelled = CompletionReason.objects.get(code="cancelled")
        self.assertEqual((cancelled.color, cancelled.is_skip, cancelled.instructor_selectable), ("gray", True, False))

    def test_outcome_follows_the_status(self):
        o = services.outcome_for_reason
        self.assertEqual(o(CompletionReason.builtin("held")), "held")
        self.assertEqual(o(CompletionReason.builtin("student_absent")), "no_show_student")
        self.assertEqual(o(CompletionReason.builtin("prior_notice")), "skipped")
        self.assertEqual(o(CompletionReason.objects.create(name="Technical problem")), "not_held")
        self.assertEqual(o(CompletionReason.objects.create(name="Short class counted", counts_as_held=True)), "held")


class CompletionServiceTests(TestCase):
    """The optional strict rules (20-minute wait, status checked against the facts) switched on."""

    def setUp(self):
        self.site = configure_site(absence_wait_minutes=20, strict_status_rules=True)
        self.ins, _code = make_instructor()
        self.room = make_room(self.ins)  # Saturdays 10:00 Tehran
        self.bbb = FakeBBB()
        self.held = CompletionReason.builtin("held")
        self.absent = CompletionReason.builtin("student_absent")

    def join_instructor(self, when=local(2026, 11, 21, 10, 0)):
        services.request_join(self.room, "MODERATOR", "I", f"ins-{self.ins.pk}", now=when, client=self.bbb, site=self.site)
        return Session.objects.get()

    def join_student(self, when=local(2026, 11, 21, 10, 1)):
        services.request_join(self.room, "VIEWER", "S", f"stu-{self.room.pk}", now=when, client=self.bbb, site=self.site)
        return Session.objects.get()

    # -- orange status after the waiting time --------------------------------------------------------
    def test_absent_student_is_recorded_orange_automatically_after_the_wait(self):
        s = self.join_instructor()
        services.finalize_session(s, local(2026, 11, 21, 10, 21), self.site)
        s.refresh_from_db()
        self.assertEqual((s.completion.code, s.completion_by, s.outcome), ("student_absent", "system", "no_show_student"))
        self.assertEqual(s.completion_tone, "orange")
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 0)

    def test_early_end_stays_pending_until_the_wait_has_passed(self):
        s = self.join_instructor()
        services.finalize_session(s, local(2026, 11, 21, 10, 10), self.site)
        s.refresh_from_db()
        self.assertIsNone(s.completion_id)
        self.assertTrue(s.awaiting_completion)
        self.assertEqual(services.autocomplete_pending(self.site, local(2026, 11, 21, 10, 19)), 0)
        self.assertEqual(services.autocomplete_pending(self.site, local(2026, 11, 21, 10, 20)), 1)
        s.refresh_from_db()
        self.assertEqual(s.completion.code, "student_absent")

    def test_automatic_time_is_configurable(self):
        self.site.auto_absence_minutes = 5
        self.site.save()
        s = self.join_instructor()
        services.finalize_session(s, local(2026, 11, 21, 10, 6), self.site)
        s.refresh_from_db()
        self.assertEqual(s.completion.code, "student_absent")

    # -- the instructor ends the class -----------------------------------------------------------------
    def test_instructor_ends_class_as_held(self):
        self.join_instructor()
        s = self.join_student()
        services.instructor_complete(s, self.held, "Ms Rahimi", self.site, local(2026, 11, 21, 11, 0), client=self.bbb)
        s.refresh_from_db()
        self.assertEqual((s.status, s.outcome, s.completion.code, s.completion_by), ("ended", "held", "held", "Ms Rahimi"))
        self.assertEqual(self.bbb.ended, [s.meeting_id])
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 1)

    def test_student_absence_cannot_be_recorded_before_the_wait_is_over(self):
        s = self.join_instructor()
        with self.assertRaises(services.CompletionError):
            services.instructor_complete(s, self.absent, "Ms Rahimi", self.site, local(2026, 11, 21, 10, 19), client=self.bbb)
        s.refresh_from_db()
        self.assertEqual(s.status, "running")  # nothing happened
        services.instructor_complete(s, self.absent, "Ms Rahimi", self.site, local(2026, 11, 21, 10, 20), client=self.bbb)
        s.refresh_from_db()
        self.assertEqual((s.status, s.outcome, s.completion_by), ("ended", "no_show_student", "Ms Rahimi"))

    def test_absence_is_refused_when_the_student_did_join(self):
        self.join_instructor()
        s = self.join_student()
        with self.assertRaises(services.CompletionError):
            services.instructor_complete(s, self.absent, "I", self.site, local(2026, 11, 21, 10, 30), client=self.bbb)

    def test_held_is_refused_when_student_never_came_or_class_was_too_short(self):
        s = self.join_instructor()
        with self.assertRaises(services.CompletionError):
            services.instructor_complete(s, self.held, "I", self.site, local(2026, 11, 21, 10, 30), client=self.bbb)
        self.join_student(local(2026, 11, 21, 10, 0))
        s.refresh_from_db()
        with self.assertRaises(services.CompletionError):  # only 5 minutes together
            services.instructor_complete(s, self.held, "I", self.site, local(2026, 11, 21, 10, 5), client=self.bbb)

    def test_status_cannot_be_chosen_twice_by_the_instructor(self):
        self.join_instructor()
        s = self.join_student()
        services.instructor_complete(s, self.held, "I", self.site, local(2026, 11, 21, 11, 0), client=self.bbb)
        s.refresh_from_db()
        with self.assertRaises(services.CompletionError):
            services.instructor_complete(s, self.absent, "I", self.site, local(2026, 11, 21, 11, 1), client=self.bbb)

    def test_instructor_cannot_use_coordinator_only_or_inactive_statuses(self):
        s = self.join_instructor()
        self.join_student(local(2026, 11, 21, 10, 0))
        s.refresh_from_db()
        for reason in (CompletionReason.builtin("prior_notice"), CompletionReason.objects.create(name="Hidden", instructor_selectable=False),
                       CompletionReason.objects.create(name="Off", is_active=False)):
            with self.assertRaises(services.CompletionError):
                services.instructor_complete(s, reason, "I", self.site, local(2026, 11, 21, 10, 30), client=self.bbb)

    def test_custom_status_chosen_by_instructor(self):
        reason = CompletionReason.objects.create(name="Technical problem", color="gray")
        self.join_instructor()
        s = self.join_student()
        services.instructor_complete(s, reason, "I", self.site, local(2026, 11, 21, 10, 30), client=self.bbb)
        s.refresh_from_db()
        self.assertEqual((s.outcome, s.completion_label), ("not_held", "Technical problem"))
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 0)

    def test_pending_list_only_has_classes_the_instructor_attended(self):
        s = self.join_instructor()
        services.finalize_session(s, local(2026, 11, 21, 10, 10), self.site)
        now = local(2026, 11, 21, 12, 0)
        self.assertEqual(list(services.pending_completion(room=self.room, now=now)), [s])
        self.assertEqual(list(services.pending_completion(instructor=self.ins, now=now + timedelta(days=30))), [])  # too old
        other = Session.objects.create(room=self.room, scheduled_start=local(2026, 11, 14, 10, 0), meeting_id="x", status="ended",
                                       outcome="no_show_both")
        self.assertNotIn(other, services.pending_completion(room=self.room, now=now))

    # -- the coordinator ---------------------------------------------------------------------------------
    def test_coordinator_change_updates_outcome_and_quota(self):
        s = held_class(self, local(2026, 11, 21, 10, 0))
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 1)
        services.apply_completion(s, self.absent, "coord", local(2026, 11, 21, 12, 0), note="student left at once")
        s.refresh_from_db()
        self.assertEqual((s.outcome, s.completion_by, s.completion_note), ("no_show_student", "coord", "student left at once"))
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 0)
        services.apply_completion(s, self.held, "coord", local(2026, 11, 21, 12, 5))
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 1)

    def test_running_class_cannot_be_given_a_status(self):
        s = self.join_instructor()
        with self.assertRaises(ValueError):
            services.apply_completion(s, self.held, "coord")

    # -- red: absent with prior notice -------------------------------------------------------------------
    def test_skip_with_prior_notice_is_red_skipped_and_free(self):
        slot = local(2026, 11, 21, 10, 0)
        s = services.skip_occurrence(self.room, slot, by="coord", now=local(2026, 11, 20, 9, 0))
        self.assertEqual((s.status, s.outcome, s.completion.code, s.completion_tone, s.completion_by), ("skipped", "skipped", "prior_notice", "red", "coord"))
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 0)
        self.assertEqual(services.access_state(self.room, local(2026, 11, 21, 10, 5), self.site)["status"], "waiting")
        with self.assertRaises(services.JoinError):
            services.request_join(self.room, "VIEWER", "S", "stu-1", now=local(2026, 11, 21, 10, 5), client=self.bbb, site=self.site)

    def test_skip_needs_a_skip_status(self):
        with self.assertRaises(ValueError):
            services.skip_occurrence(self.room, local(2026, 11, 21, 10, 0), reason=self.held)

    def test_coordinator_can_turn_an_ended_class_red_and_back(self):
        s = held_class(self, local(2026, 11, 21, 10, 0))
        services.apply_completion(s, CompletionReason.builtin("prior_notice"), "coord")
        s.refresh_from_db()
        self.assertEqual((s.status, s.outcome), ("skipped", "skipped"))
        services.apply_completion(s, self.held, "coord")
        s.refresh_from_db()
        self.assertEqual((s.status, s.outcome), ("ended", "held"))


class InstructorDecidesTests(TestCase):
    """Default settings: no waiting time, no automatic status, the instructor's choice is final."""

    def setUp(self):
        self.site = configure_site()
        self.ins, _code = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()
        self.held = CompletionReason.builtin("held")
        self.absent = CompletionReason.builtin("student_absent")
        services.request_join(self.room, "MODERATOR", "I", f"ins-{self.ins.pk}", now=local(2026, 11, 21, 10, 0), client=self.bbb, site=self.site)
        self.session = Session.objects.get()

    def test_defaults_have_no_waiting_time(self):
        self.assertEqual((self.site.absence_wait_minutes, self.site.strict_status_rules), (0, False))
        self.assertIsNone(services.absence_earliest(self.session, self.site))

    def test_instructor_can_record_absence_one_minute_after_start(self):
        services.instructor_complete(self.session, self.absent, "I", self.site, local(2026, 11, 21, 10, 1), client=self.bbb)
        self.session.refresh_from_db()
        self.assertEqual((self.session.status, self.session.outcome, self.session.completion_by), ("ended", "no_show_student", "I"))

    def test_instructor_can_close_early_as_held_whatever_the_minutes(self):
        services.request_join(self.room, "VIEWER", "S", "stu", now=local(2026, 11, 21, 10, 2), client=self.bbb, site=self.site)
        self.session.refresh_from_db()
        services.instructor_complete(self.session, self.held, "I", self.site, local(2026, 11, 21, 10, 4), client=self.bbb)
        self.session.refresh_from_db()
        self.assertEqual((self.session.outcome, self.session.completion.code), ("held", "held"))
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 1)

    def test_instructor_can_choose_held_or_absent_even_if_facts_disagree(self):
        # nobody else joined, yet the instructor says it was held (e.g. the student used another link / phone call)
        services.instructor_complete(self.session, self.held, "I", self.site, local(2026, 11, 21, 10, 5), client=self.bbb)
        self.session.refresh_from_db()
        self.assertEqual(self.session.outcome, "held")

    def test_unclosed_student_no_show_becomes_orange_by_default_after_20_minutes(self):
        self.assertEqual(self.site.auto_absence_minutes, 20)
        services.finalize_session(self.session, local(2026, 11, 21, 10, 10), self.site)  # instructor left early, no status chosen
        self.session.refresh_from_db()
        self.assertIsNone(self.session.completion_id)
        self.assertEqual(services.autocomplete_pending(self.site, local(2026, 11, 21, 10, 19)), 0)
        self.assertEqual(services.autocomplete_pending(self.site, local(2026, 11, 21, 10, 20)), 1)
        self.session.refresh_from_db()
        self.assertEqual((self.session.completion.code, self.session.completion_by, self.session.completion_tone), ("student_absent", "system", "orange"))
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 0)

    def test_leaving_after_the_20_minutes_records_orange_at_once(self):
        services.finalize_session(self.session, local(2026, 11, 21, 10, 30), self.site)
        self.session.refresh_from_db()
        self.assertEqual((self.session.completion.code, self.session.completion_by), ("student_absent", "system"))

    def test_the_automatic_default_never_blocks_the_instructor(self):
        # even though 20 minutes have not passed, the instructor can still record the final status herself
        services.instructor_complete(self.session, self.held, "I", self.site, local(2026, 11, 21, 10, 5), client=self.bbb)
        self.session.refresh_from_db()
        self.assertEqual((self.session.completion.code, self.session.completion_by), ("held", "I"))

    def test_automatic_default_can_be_switched_off(self):
        self.site.auto_absence_minutes = 0
        self.site.save()
        services.finalize_session(self.session, local(2026, 11, 21, 11, 0), self.site)
        self.session.refresh_from_db()
        self.assertIsNone(self.session.completion_id)
        self.assertTrue(self.session.awaiting_completion)
        self.assertEqual(services.autocomplete_pending(self.site, local(2026, 11, 22, 12, 0)), 0)
        self.assertEqual(list(services.pending_completion(room=self.room, now=local(2026, 11, 21, 12, 0))), [self.session])

    def test_a_student_who_did_join_is_never_made_orange(self):
        services.request_join(self.room, "VIEWER", "S", "stu", now=local(2026, 11, 21, 10, 2), client=self.bbb, site=self.site)
        self.session.refresh_from_db()
        services.finalize_session(self.session, local(2026, 11, 21, 11, 0), self.site)
        self.session.refresh_from_db()
        self.assertEqual(self.session.outcome, "held")
        self.assertTrue(self.session.completion_label == "" and self.session.awaiting_completion)


class CancelTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site()
        self.coord = make_user()
        self.ins, _code = make_instructor()
        self.room = make_room(self.ins)
        self.action = reverse("room_action", args=[self.room.pk])
        self.client.force_login(self.coord)

    def test_cancel_is_gray_skipped_and_free(self):
        start = local(2026, 11, 28, 10, 0)
        self.client.post(self.action, {"action": "cancel", "start": start.isoformat()})
        s = Session.objects.get(room=self.room, scheduled_start=start)
        self.assertEqual((s.status, s.outcome, s.completion.code, s.completion_tone), ("skipped", "skipped", "cancelled", "gray"))
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 0)
        from stp.models import AuditLog

        self.assertTrue(AuditLog.objects.filter(action="room.cancel").exists())

    def test_absent_form_cannot_be_used_to_cancel_and_the_two_are_counted_separately(self):
        cancelled = CompletionReason.builtin("cancelled")
        a, b = local(2026, 11, 28, 10, 0), local(2026, 12, 5, 10, 0)
        self.client.post(self.action, {"action": "skip", "start": a.isoformat(), "reason": cancelled.pk})  # falls back to "absent with notice"
        self.client.post(self.action, {"action": "cancel", "start": b.isoformat()})
        self.assertEqual(Session.objects.get(scheduled_start=a).completion.code, "prior_notice")
        self.assertEqual(Session.objects.get(scheduled_start=b).completion.code, "cancelled")
        data = reports.instructor_summary(self.site)
        row = dict(zip([str(h) for h in data["headers"]], data["rows"][0]))
        self.assertEqual((row["Absent with notice (skipped)"], row["Class cancelled"]), (1, 1))
        prog = reports.room_progress(self.site, now=local(2026, 11, 22, 0, 0))["rows"][0]
        self.assertEqual(prog[6:9], [0, 1, 1])

    def test_room_page_has_both_buttons_and_new_settings(self):
        page = self.client.get(reverse("room_detail", args=[self.room.pk]))
        self.assertContains(page, "Absent with notice (skip)")
        self.assertContains(page, "Cancel class")
        self.client.force_login(make_user("boss", User.Role.ADMIN))
        self.assertContains(self.client.get(reverse("settings")), "Check the instructor")


class WaitingRoomTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site(students_wait_for_instructor=True)
        self.ins, self.code = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()
        self.when = local(2026, 11, 21, 9, 55)

    def student(self, when=None):
        return services.request_join(self.room, "VIEWER", "S", f"stu-{self.room.pk}", now=when or self.when, client=self.bbb, site=self.site)

    def instructor(self, when=None):
        return services.request_join(self.room, "MODERATOR", "I", f"ins-{self.ins.pk}", now=when or self.when, client=self.bbb, site=self.site)

    def test_student_waits_until_the_instructor_has_joined(self):
        with self.assertRaises(services.WaitingForInstructor):
            self.student()
        self.assertEqual(self.bbb.created, [])  # nothing was started on the BBB server
        self.assertEqual(Session.objects.count(), 0)
        self.instructor(self.when + timedelta(minutes=1))
        self.assertIn("r=VIEWER", self.student(self.when + timedelta(minutes=2)))

    def test_rule_only_looks_at_whether_the_instructor_joined_this_class(self):
        self.assertFalse(services.instructor_present(self.room, local(2026, 11, 21, 10, 0)))
        self.instructor()
        self.assertTrue(services.instructor_present(self.room, local(2026, 11, 21, 10, 0)))

    def test_setting_can_switch_the_rule_off(self):
        self.site.students_wait_for_instructor = False
        self.site.save()
        self.assertIn("r=VIEWER", self.student())

    def test_waiting_page_and_status_endpoint(self):
        url = reverse("join", args=[self.room.token])
        status_url = reverse("join_status", args=[self.room.token])
        with mock.patch("stp.views_public.timezone.now", return_value=self.when):
            page = self.client.get(url)
            self.assertContains(page, "Waiting for your teacher")
            self.assertEqual(self.client.get(status_url).json(), {"status": "open", "ready": False})
            denied = self.client.post(url, {"action": "student"})
            self.assertEqual(denied.status_code, 200)  # stays on the page with a message, no redirect to BBB
            self.assertContains(denied, "has not joined yet")
            self.instructor(self.when + timedelta(minutes=1))
            self.assertEqual(self.client.get(status_url).json(), {"status": "open", "ready": True})
            self.assertNotContains(self.client.get(url), "Waiting for your teacher")

    def test_status_endpoint_for_closed_class(self):
        with mock.patch("stp.views_public.timezone.now", return_value=local(2026, 11, 23, 12, 0)):
            data = self.client.get(reverse("join_status", args=[self.room.token])).json()
        self.assertEqual((data["status"], data["ready"]), ("waiting", False))


class CompletionViewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site(absence_wait_minutes=20, strict_status_rules=True)
        self.ins, self.code = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()
        self.url = reverse("join", args=[self.room.token])
        services.request_join(self.room, "MODERATOR", "I", f"ins-{self.ins.pk}", now=local(2026, 11, 21, 10, 0), client=self.bbb, site=self.site)
        services.request_join(self.room, "VIEWER", "S", f"stu-{self.room.pk}", now=local(2026, 11, 21, 10, 1), client=self.bbb, site=self.site)
        self.session = Session.objects.get()
        self.now = local(2026, 11, 21, 11, 0)
        self.held = CompletionReason.builtin("held")

    def sign_in(self):
        self.client.post(reverse("instructor_portal"), {"code": self.code})

    def patches(self):
        return (mock.patch("stp.bbb.client_from_settings", return_value=self.bbb), mock.patch("stp.views_public.timezone.now", return_value=self.now),
                mock.patch("stp.services.timezone.now", return_value=self.now))

    def test_instructor_ends_class_from_the_class_page(self):
        self.sign_in()
        p1, p2, p3 = self.patches()
        with p1, p2, p3:
            page = self.client.get(self.url)
            self.assertContains(page, "End class")
            self.assertContains(page, "Class held")
            r = self.client.post(self.url, {"action": "complete", "session": self.session.pk, "reason": self.held.pk})
            self.assertEqual(r.status_code, 302)
            again = self.client.get(self.url)
        self.session.refresh_from_db()
        self.assertEqual((self.session.status, self.session.outcome, self.session.completion_by), ("ended", "held", self.ins.name))
        self.assertNotContains(again, "How did the class end?")

    def test_page_asks_for_the_status_after_the_class_ended_elsewhere(self):
        self.sign_in()
        services.finalize_session(self.session, self.now, self.site)  # e.g. the instructor used BBB's own end button
        p1, p2, p3 = self.patches()
        with p1, p2, p3:
            self.assertContains(self.client.get(self.url), "How did the class end?")
            r = self.client.post(self.url, {"action": "complete", "session": self.session.pk, "reason": self.held.pk})
        self.assertEqual(r.status_code, 302)
        self.session.refresh_from_db()
        self.assertEqual(self.session.completion.code, "held")

    def test_portal_lists_classes_waiting_for_a_status(self):
        services.finalize_session(self.session, self.now, self.site)
        with mock.patch("stp.views_public.timezone.now", return_value=self.now):
            self.sign_in()
            page = self.client.get(reverse("instructor_portal"))
        self.assertContains(page, "Classes waiting for a final status")
        self.assertContains(page, "Ali Karimi")

    def test_non_instructor_cannot_complete(self):
        p1, p2, p3 = self.patches()
        with p1, p2, p3:
            r = self.client.post(self.url, {"action": "complete", "session": self.session.pk, "reason": self.held.pk})
        self.assertEqual(r.status_code, 200)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, "running")

    def test_instructor_of_another_room_cannot_complete(self):
        other, other_code = make_instructor("Other Teacher")
        self.client.post(reverse("instructor_portal"), {"code": other_code})
        p1, p2, p3 = self.patches()
        with p1, p2, p3:
            self.client.post(self.url, {"action": "complete", "session": self.session.pk, "reason": self.held.pk})
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, "running")

    def test_early_absence_shows_an_error_and_keeps_the_class_running(self):
        absent = CompletionReason.builtin("student_absent")
        self.session.student_joined_at = None
        self.session.save()
        self.sign_in()
        self.now = local(2026, 11, 21, 10, 5)
        p1, p2, p3 = self.patches()
        with p1, p2, p3:
            r = self.client.post(self.url, {"action": "complete", "session": self.session.pk, "reason": absent.pk})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Please wait for the student until")
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, "running")


class PanelStatusTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site()
        self.admin = make_user("boss", User.Role.ADMIN)
        self.coord = make_user("coord", User.Role.COORDINATOR)
        self.ins, _code = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()
        self.session = held_class(self, local(2026, 11, 21, 10, 0))
        self.action = reverse("room_action", args=[self.room.pk])

    def test_coordinator_edits_status_and_it_is_audited(self):
        self.client.force_login(self.coord)
        absent = CompletionReason.builtin("student_absent")
        r = self.client.post(self.action, {"action": "set_completion", "session": self.session.pk, "reason": absent.pk, "note": "called in sick"})
        self.assertEqual(r.status_code, 302)
        self.session.refresh_from_db()
        self.assertEqual((self.session.outcome, self.session.completion_by, self.session.completion_note), ("no_show_student", "coord", "called in sick"))
        from stp.models import AuditLog

        self.assertTrue(AuditLog.objects.filter(action="session.completion", username="coord").exists())

    def test_anonymous_cannot_edit_status(self):
        absent = CompletionReason.builtin("student_absent")
        r = self.client.post(self.action, {"action": "set_completion", "session": self.session.pk, "reason": absent.pk})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])
        self.session.refresh_from_db()
        self.assertEqual(self.session.outcome, "held")

    def test_cannot_edit_a_running_class(self):
        self.client.force_login(self.coord)
        self.session.status = "running"
        self.session.save()
        absent = CompletionReason.builtin("student_absent")
        self.client.post(self.action, {"action": "set_completion", "session": self.session.pk, "reason": absent.pk})
        self.session.refresh_from_db()
        self.assertEqual(self.session.outcome, "held")

    def test_skip_from_panel_marks_red_and_room_page_renders_everything(self):
        self.client.force_login(self.coord)
        start = local(2026, 11, 28, 10, 0)
        self.client.post(self.action, {"action": "skip", "start": start.isoformat()})
        s = Session.objects.get(room=self.room, scheduled_start=start)
        self.assertEqual((s.status, s.completion.code, s.completion_by), ("skipped", "prior_notice", "coord"))
        self.client.post(self.action, {"action": "progress_link", "mode": "on"})
        page = self.client.get(reverse("room_detail", args=[self.room.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Absent with prior notice")
        self.assertContains(page, "/p/")

    def test_dashboard_renders_with_skipped_class(self):
        self.client.force_login(self.coord)
        services.skip_occurrence(self.room, local(2026, 11, 28, 10, 0), by="coord")
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_status_settings_are_admin_only(self):
        self.client.force_login(self.coord)
        for name in ("reason_list", "reason_new"):
            self.assertIn(self.client.get(reverse(name)).status_code, (302, 403))
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("reason_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("settings")).status_code, 200)

    def test_admin_adds_edits_and_deletes_statuses(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse("reason_new"), {"name": "Teacher sick", "name_fa": "", "color": "gray", "instructor_selectable": "on",
                                                      "is_active": "on", "position": 50})
        self.assertEqual(r.status_code, 302)
        reason = CompletionReason.objects.get(name="Teacher sick")
        self.assertIn(reason, services.instructor_reasons())
        # built-in: behaviour is locked, only the look can change
        absent = CompletionReason.builtin("student_absent")
        self.client.post(reverse("reason_edit", args=[absent.pk]), {"name": "Student absent", "name_fa": "", "color": "orange", "position": 20,
                                                                    "counts_as_held": "on"})
        absent.refresh_from_db()
        self.assertEqual((absent.name, absent.counts_as_held), ("Student absent", False))
        self.assertEqual(self.client.post(reverse("reason_delete", args=[absent.pk])).status_code, 302)
        self.assertTrue(CompletionReason.objects.filter(pk=absent.pk).exists())
        self.client.post(reverse("reason_delete", args=[reason.pk]))
        self.assertFalse(CompletionReason.objects.filter(pk=reason.pk).exists())

    def test_deleting_a_status_keeps_its_name_in_the_history(self):
        reason = CompletionReason.objects.create(name="Power cut", color="red")
        services.apply_completion(self.session, reason, "coord")
        reason.delete()
        self.session.refresh_from_db()
        self.assertEqual((self.session.completion_label, self.session.completion_tone), ("Power cut", "red"))

    def test_skip_and_held_cannot_be_combined(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse("reason_new"), {"name": "Odd", "color": "red", "is_skip": "on", "counts_as_held": "on", "position": 1})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(CompletionReason.objects.filter(name="Odd").exists())

    def test_settings_page_shows_new_options(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("settings"))
        self.assertContains(page, "Earliest minute to record a student absence")
        self.assertContains(page, "Students wait until the instructor has joined")


class ReportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site()
        self.ins, _code = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()
        self.coord = make_user()

    def test_paid_minutes_is_capped_at_the_planned_duration(self):
        self.assertEqual(reports.paid_minutes(SimpleNamespace(actual_minutes=75, duration_minutes=60)), 60)
        self.assertEqual(reports.paid_minutes(SimpleNamespace(actual_minutes=45, duration_minutes=60)), 45)
        self.assertEqual(reports.paid_minutes(SimpleNamespace(actual_minutes=None, duration_minutes=60)), 60)

    def test_month_range_follows_the_calendar(self):
        lo, hi = reports.current_month_range(self.site, local(2026, 11, 28, 12, 0))
        self.assertEqual((lo, hi), (local(2026, 11, 1, 0, 0), local(2026, 12, 1, 0, 0)))
        lo, hi = reports.current_month_range(self.site, local(2026, 12, 15, 12, 0))
        self.assertEqual((lo, hi), (local(2026, 12, 1, 0, 0), local(2027, 1, 1, 0, 0)))

    def test_payout_report_sums_held_hours_per_month_and_instructor(self):
        held_class(self, local(2026, 11, 21, 10, 0))
        held_class(self, local(2026, 11, 28, 10, 0))
        held_class(self, local(2026, 12, 5, 10, 0), minutes=30)
        data = reports.instructor_payout(self.site)
        self.assertEqual(data["rows"][0][:5], ["2026-12", self.ins.name, 1, 30, 0.5])
        self.assertEqual(data["rows"][1][:5], ["2026-11", self.ins.name, 2, 120, 2.0])
        self.assertEqual(data["rows"][-1][2:], [3, 150, 2.5])  # total

    def test_payout_ignores_classes_that_were_not_held_and_respects_filters(self):
        s = held_class(self, local(2026, 11, 21, 10, 0))
        services.apply_completion(s, CompletionReason.builtin("student_absent"), "coord")
        self.assertEqual(reports.instructor_payout(self.site)["rows"], [])
        held_class(self, local(2026, 11, 28, 10, 0))
        other, _c = make_instructor("Someone Else")
        self.assertEqual(reports.instructor_payout(self.site, instructor=other)["rows"], [])

    def test_payout_report_page_and_exports(self):
        held_class(self, local(2026, 11, 21, 10, 0))
        self.client.force_login(self.coord)
        url = reverse("report", args=["payout"])
        self.assertContains(self.client.get(url), self.ins.name)
        csv = self.client.get(url + "?export=csv").content.decode("utf-8-sig")
        self.assertIn("2026-11", csv)
        self.assertEqual(self.client.get(url + "?export=xlsx").status_code, 200)

    def test_summary_and_attendance_show_colours_and_counts(self):
        s = held_class(self, local(2026, 11, 21, 10, 0))
        services.apply_completion(s, CompletionReason.builtin("held"), "coord")
        absent_room = make_room(self.ins, student_name="Absent One", weekday_list=[6])
        services.skip_occurrence(absent_room, local(2026, 11, 22, 10, 0), by="coord")
        data = reports.instructor_summary(self.site)
        headers = [str(h) for h in data["headers"]]
        row = dict(zip(headers, data["rows"][0]))
        self.assertEqual(row["Held in period"], 1)
        self.assertEqual(row["Absent with notice (skipped)"], 1)
        self.assertEqual([getattr(h, "tone", "") for h in data["headers"]][2], "green")
        att = reports.attendance(self.site)
        statuses = {str(r[2]): (str(r[3]), r[3].tone) for r in att["rows"]}
        self.assertEqual(statuses["Ali Karimi"], ("Class held", "green"))
        self.assertEqual(statuses["Absent One"][1], "red")
        self.client.force_login(self.coord)
        for name in ("instructors", "rooms"):
            self.assertContains(self.client.get(reverse("report", args=[name])), 'class="dot')
        self.assertContains(self.client.get(reverse("report", args=["attendance"])), 'class="badge')

    def test_room_progress_report_counts_absences(self):
        s = held_class(self, local(2026, 11, 21, 10, 0))
        services.apply_completion(s, CompletionReason.builtin("student_absent"), "coord")
        row = reports.room_progress(self.site, now=local(2026, 11, 22, 0, 0))["rows"][0]
        self.assertEqual(row[6:8], [1, 0])


class ProgressPageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site()
        self.ins, _code = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()

    def test_not_found_until_enabled(self):
        self.assertEqual(self.client.get("/p/anything/").status_code, 404)
        self.assertEqual(self.client.get("/p//").status_code, 404)

    def test_shows_progress_without_private_details(self):
        s = held_class(self, local(2026, 11, 21, 10, 0))
        services.apply_completion(s, CompletionReason.builtin("held"), "coord")
        self.room.progress_token = "tok-progress"
        self.room.description = "private note for staff"
        self.room.save()
        page = self.client.get("/p/tok-progress/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Ali Karimi")
        self.assertContains(page, "Class held")
        self.assertNotContains(page, "09120000000")
        self.assertNotContains(page, "private note")
        self.assertEqual(page["X-Robots-Tag"], "noindex, nofollow")

    def test_switching_the_link_off_closes_the_page(self):
        self.room.progress_token = "tok-progress"
        self.room.save()
        self.assertEqual(self.client.get("/p/tok-progress/").status_code, 200)
        self.room.progress_token = None
        self.room.save()
        self.assertEqual(self.client.get("/p/tok-progress/").status_code, 404)


class DeploymentFixTests(TestCase):
    @override_settings(ALLOWED_HOSTS=["class.example.com"])
    def test_healthz_answers_for_the_container_healthcheck_host(self):
        self.assertEqual(self.client.get("/healthz", HTTP_HOST="127.0.0.1:8000").status_code, 200)
        self.assertEqual(self.client.get("/login/", HTTP_HOST="127.0.0.1:8000").status_code, 400)  # other pages still check the host

    @override_settings(SECURE_HSTS_SECONDS=3600)
    def test_hsts_header_is_sent_over_https(self):
        configure_site()
        resp = self.client.get(reverse("login"), secure=True)
        self.assertEqual(resp["Strict-Transport-Security"], "max-age=3600")

    def test_archived_rooms_are_purged_after_the_retention_period_and_others_stay(self):
        site = configure_site(auto_delete_rooms=True, room_retention_days=60)
        ins, _code = make_instructor()
        old = make_room(ins, student_name="Archived long ago")
        recent = make_room(ins, student_name="Archived last week")
        active = make_room(ins, student_name="Still learning")
        Room.objects.filter(pk=old.pk).update(archived_at=local(2026, 9, 1, 10, 0))
        Room.objects.filter(pk=recent.pk).update(archived_at=local(2026, 11, 15, 10, 0))
        stats = services.purge_expired(FakeBBB(), site, local(2026, 11, 22, 0, 0))
        self.assertEqual(stats["rooms"], 1)
        self.assertEqual(set(Room.objects.values_list("student_name", flat=True)), {"Archived last week", "Still learning"})
        self.assertTrue(Room.objects.filter(pk=active.pk).exists())


class FinalSessionsBiweeklyTests(TestCase):
    """Settings: the last N sessions of a course are scheduled every other week."""

    def setUp(self):
        cache.clear()
        self.site = configure_site(biweekly_final_sessions=2)
        self.ins, _code = make_instructor()
        self.room = make_room(self.ins, sessions_total=5)  # Saturdays 10:00, first class 21 Nov 2026
        self.bbb = FakeBBB()
        self.before = local(2026, 11, 20, 12, 0)

    def hold(self, *starts):
        for start in starts:
            held_class(self, start)

    def test_off_by_default_keeps_everything_weekly(self):
        self.site.biweekly_final_sessions = 0
        self.site.save()
        got = services.upcoming_for_display(self.room, self.site, self.before, count=5)
        self.assertEqual(got, [local(2026, 11, 21, 10, 0) + timedelta(weeks=i) for i in range(5)])

    def test_course_schedule_is_weekly_then_every_other_week(self):
        got = services.upcoming_for_display(self.room, self.site, self.before, count=5)
        self.assertEqual(got, [local(2026, 11, 21, 10, 0), local(2026, 11, 28, 10, 0), local(2026, 12, 5, 10, 0),
                               local(2026, 12, 19, 10, 0), local(2027, 1, 2, 10, 0)])
        self.assertEqual(services.estimated_end(self.room, self.site, 5, self.before), local(2027, 1, 2, 10, 0))

    def test_twenty_session_example_from_the_settings_help(self):
        room = make_room(self.ins, student_name="Twenty", sessions_total=20)
        self.site.biweekly_final_sessions = 3
        self.site.save()
        got = services.upcoming_for_display(room, self.site, self.before, count=20)
        first = local(2026, 11, 21, 10, 0)
        self.assertEqual(got[:17], [first + timedelta(weeks=i) for i in range(17)])
        self.assertEqual(got[17:], [first + timedelta(weeks=16 + 2 * j) for j in (1, 2, 3)])  # sessions 18, 19, 20

    def test_live_schedule_skips_the_off_weeks_once_the_tail_has_started(self):
        self.hold(local(2026, 11, 21, 10, 0), local(2026, 11, 28, 10, 0))
        week_before_tail = services.scheduled_starts(self.room, self.site, local(2026, 11, 29, 0, 0), local(2026, 12, 12, 23, 0))
        self.assertEqual(week_before_tail, [local(2026, 12, 5, 10, 0), local(2026, 12, 12, 10, 0)])  # 3 left, still weekly
        self.hold(local(2026, 12, 5, 10, 0))
        tail = services.scheduled_starts(self.room, self.site, local(2026, 12, 6, 0, 0), local(2027, 1, 10, 23, 0))
        self.assertEqual(tail, [local(2026, 12, 19, 10, 0), local(2027, 1, 2, 10, 0)])

    def test_class_links_follow_the_tail(self):
        self.hold(local(2026, 11, 21, 10, 0), local(2026, 11, 28, 10, 0), local(2026, 12, 5, 10, 0))
        self.assertIsNone(services.current_occurrence(self.room, local(2026, 12, 12, 10, 0), self.site))
        self.assertEqual(services.current_occurrence(self.room, local(2026, 12, 19, 10, 0), self.site), local(2026, 12, 19, 10, 0))
        self.assertEqual(services.next_opening(self.room, local(2026, 12, 6, 0, 0), self.site), local(2026, 12, 19, 10, 0))

    def test_off_weeks_are_not_recorded_as_missed_classes(self):
        self.hold(local(2026, 11, 21, 10, 0), local(2026, 11, 28, 10, 0), local(2026, 12, 5, 10, 0))
        created = services.materialize_missed(self.site, local(2026, 12, 13, 0, 0), lookback=timedelta(days=10))
        self.assertEqual(created, 0)
        self.assertEqual(Session.objects.count(), 3)

    def test_a_cancelled_tail_class_moves_to_the_next_allowed_week(self):
        self.hold(local(2026, 11, 21, 10, 0), local(2026, 11, 28, 10, 0), local(2026, 12, 5, 10, 0))
        services.skip_occurrence(self.room, local(2026, 12, 19, 10, 0), reason=CompletionReason.builtin("cancelled"), by="coord")
        got = services.upcoming_for_display(self.room, self.site, local(2026, 12, 6, 0, 0), count=2)
        self.assertEqual(got, [local(2027, 1, 2, 10, 0), local(2027, 1, 16, 10, 0)])

    def test_weekly_rooms_with_other_intervals_and_other_frequencies(self):
        daily = make_room(self.ins, student_name="Daily", frequency="daily", sessions_total=5)
        got = services.upcoming_for_display(daily, self.site, self.before, count=3)
        self.assertEqual(got, [local(2026, 11, 21, 10, 0) + timedelta(days=i) for i in range(3)])  # untouched

    def test_setting_is_in_the_admin_settings_page(self):
        self.client.force_login(make_user("boss", User.Role.ADMIN))
        page = self.client.get(reverse("settings"))
        self.assertContains(page, "Final sessions scheduled every other week")
        self.site.biweekly_final_sessions = 3
        self.site.save()
        self.assertEqual(SiteSettings.load().biweekly_final_sessions, 3)


class UnclosedAbsenceColourTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site(auto_absence_minutes=0)  # without the automatic default the colour comes from the outcome
        self.coord = make_user()
        self.ins, _code = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()

    def test_student_no_show_left_unclosed_is_orange_not_red(self):
        services.request_join(self.room, "MODERATOR", "I", f"ins-{self.ins.pk}", now=local(2026, 11, 21, 10, 0), client=self.bbb, site=self.site)
        s = Session.objects.get()
        services.finalize_session(s, local(2026, 11, 21, 10, 25), self.site)  # the instructor left after waiting, did not close the class
        s.refresh_from_db()
        self.assertEqual((s.outcome, s.completion_id), ("no_show_student", None))
        self.assertEqual(s.status_badge, "orange")
        self.client.force_login(self.coord)
        page = self.client.get(reverse("room_detail", args=[self.room.pk]))
        self.assertContains(page, 'class="badge orange"')

    def test_other_outcomes_keep_their_colours(self):
        s = Session(status="ended", outcome="held")
        self.assertEqual(s.status_badge, "ok")
        self.assertEqual(Session(status="ended", outcome="no_show_both").status_badge, "bad")
        self.assertEqual(Session(status="running").status_badge, "run")
        self.assertEqual(Session(status="skipped", outcome="skipped", completion_label="x", completion_color="red").status_badge, "red")


class DeletedItemsNotInReportsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site()
        self.coord = make_user()
        self.bbb = FakeBBB()
        self.ins, _code = make_instructor("Active Teacher")
        self.room = make_room(self.ins, student_name="Kept Student")
        held_class(self, local(2026, 11, 21, 10, 0))

    def names(self, data, col=0):
        return [str(r[col]) for r in data["rows"]]

    def test_deleted_class_disappears_from_every_report(self):
        gone = make_room(self.ins, student_name="Deleted Student", weekday_list=[6])
        s = Session.objects.create(room=gone, instructor=self.ins, instructor_name=self.ins.name, room_name=str(gone),
                                   scheduled_start=local(2026, 11, 22, 10, 0), meeting_id="g1", status="ended", outcome="held", actual_minutes=60)
        services.apply_completion(s, CompletionReason.builtin("held"), "coord")
        self.assertEqual(reports.instructor_summary(self.site)["rows"][0][2], 2)
        services.delete_room(gone, client=self.bbb)
        self.assertEqual(reports.instructor_summary(self.site)["rows"][0][2], 1)
        self.assertNotIn("Deleted Student", " ".join(str(c) for r in reports.attendance(self.site)["rows"] for c in r))
        payout = reports.instructor_payout(self.site)["rows"]
        self.assertEqual(payout[0][2], 1)

    def test_deleted_instructor_has_no_row_and_no_history(self):
        other, _c = make_instructor("Leaving Teacher")
        room = make_room(other, student_name="Leaving Student", weekday_list=[6])
        Session.objects.create(room=room, instructor=other, instructor_name=other.name, room_name=str(room),
                               scheduled_start=local(2026, 11, 22, 10, 0), meeting_id="l1", status="ended", outcome="no_show_student")
        self.assertIn("Leaving Teacher", self.names(reports.instructor_summary(self.site)))
        services.delete_room(room, client=self.bbb)
        other.delete()
        data = reports.instructor_summary(self.site)
        self.assertEqual(self.names(data), ["Active Teacher"])
        self.assertFalse(any("deleted" in str(c) for r in data["rows"] for c in r))
        self.assertEqual(len(reports.attendance(self.site)["rows"]), 1)
        self.client.force_login(self.coord)
        self.assertNotContains(self.client.get(reverse("report", args=["instructors"])), "Leaving Teacher")


class InstructorPortalTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = configure_site()
        self.ins, self.code = make_instructor("Ms Rahimi")
        self.bbb = FakeBBB()
        self.url = reverse("instructor_portal")
        self.now = local(2026, 11, 21, 6, 0)
        self.client.post(self.url, {"code": self.code})

    def get(self, **params):
        with mock.patch("stp.views_public.timezone.now", return_value=self.now), mock.patch("stp.services.timezone.now", return_value=self.now):
            return self.client.get(self.url, params)

    def test_classes_are_sorted_by_next_start_time_not_by_name(self):
        make_room(self.ins, student_name="Zeta Late", start_time=time(10, 0))
        make_room(self.ins, student_name="Alpha Later", start_time=time(11, 0))
        make_room(self.ins, student_name="Mid Early", start_time=time(9, 0))
        html = self.get().content.decode()
        order = [html.index(n) for n in ("Mid Early", "Zeta Late", "Alpha Later")]
        self.assertEqual(order, sorted(order))

    def test_search_filters_the_list_and_ignores_arabic_letter_variants(self):
        make_room(self.ins, student_name="Zeta Late")
        make_room(self.ins, student_name="مریم احمدی", weekday_list=[6])
        page = self.get(q="zeta")
        self.assertContains(page, "Zeta Late")
        self.assertNotContains(page, "احمدی")
        page = self.get(q="مريم")  # Arabic yeh typed on an Arabic keyboard
        self.assertContains(page, "احمدی")
        self.assertNotContains(page, "Zeta Late")
        self.assertContains(self.get(q="nobody here"), "No classes match your search.")
        self.assertContains(self.get(), 'type="search"')

    def test_deleted_class_is_not_in_the_pending_list_or_the_month_figures(self):
        room = make_room(self.ins, student_name="Soon Deleted")
        keep = make_room(self.ins, student_name="Still Here", weekday_list=[6])
        for r, day in ((room, 21), (keep, 22)):
            Session.objects.create(room=r, instructor=self.ins, instructor_name=self.ins.name, room_name=str(r), student_name=r.student_name,
                                   scheduled_start=local(2026, 11, day, 10, 0), meeting_id=f"m{day}", status="ended", outcome="held",
                                   actual_minutes=60, instructor_joined_at=local(2026, 11, day, 10, 0), student_joined_at=local(2026, 11, day, 10, 0))
        self.now = local(2026, 11, 23, 12, 0)
        page = self.get()
        self.assertContains(page, "Soon Deleted")  # still waiting for a final status
        self.assertEqual(page.context["month"]["held"], 2)
        services.delete_room(room, client=self.bbb)
        page = self.get()
        self.assertEqual([s.student_name for s in page.context["pending"]], ["Still Here"])
        self.assertEqual(page.context["month"]["held"], 1)
        self.assertNotContains(page, "Soon Deleted")
        self.assertEqual(services.autocomplete_pending(self.site, self.now), 0)

    def test_archived_class_is_not_offered_for_a_final_status(self):
        room = make_room(self.ins, student_name="Archived One")
        Session.objects.create(room=room, instructor=self.ins, instructor_name=self.ins.name, room_name=str(room), student_name="Archived One",
                               scheduled_start=local(2026, 11, 21, 10, 0), meeting_id="a1", status="ended", outcome="held",
                               actual_minutes=60, instructor_joined_at=local(2026, 11, 21, 10, 0))
        self.now = local(2026, 11, 22, 12, 0)
        self.assertContains(self.get(), "Archived One")
        Room.objects.filter(pk=room.pk).update(archived_at=self.now)
        self.assertNotContains(self.get(), "Archived One")
