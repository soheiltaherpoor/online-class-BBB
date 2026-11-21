from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from stp import services
from stp.models import Recording, Room, Session, SessionAdjustment

from .helpers import FakeBBB, configure_site, local, make_instructor, make_room


class WindowTests(TestCase):
    def setUp(self):
        self.site = configure_site()
        self.ins, _ = make_instructor()
        self.room = make_room(self.ins)  # Saturdays 10:00 Tehran, 60 min

    def test_window_edges_use_ten_minute_buffers(self):
        occ = services.current_occurrence
        self.assertIsNone(occ(self.room, local(2026, 11, 21, 9, 49), self.site))
        self.assertEqual(occ(self.room, local(2026, 11, 21, 9, 50), self.site), local(2026, 11, 21, 10, 0))
        self.assertEqual(occ(self.room, local(2026, 11, 21, 11, 10), self.site), local(2026, 11, 21, 10, 0))
        self.assertIsNone(occ(self.room, local(2026, 11, 21, 11, 11), self.site))

    def test_buffer_is_configurable(self):
        self.site.join_buffer_before = 5
        self.site.join_buffer_after = 5
        self.site.save()
        self.assertIsNone(services.current_occurrence(self.room, local(2026, 11, 21, 9, 54), self.site))
        self.assertIsNotNone(services.current_occurrence(self.room, local(2026, 11, 21, 9, 55), self.site))
        self.assertIsNone(services.current_occurrence(self.room, local(2026, 11, 21, 11, 6), self.site))

    def test_other_weekday_is_closed_and_next_opening_is_next_saturday(self):
        now = local(2026, 11, 23, 10, 0)  # Monday
        self.assertIsNone(services.current_occurrence(self.room, now, self.site))
        self.assertEqual(services.next_opening(self.room, now, self.site), local(2026, 11, 28, 10, 0))

    def test_skipped_occurrence_is_not_open(self):
        services.skip_occurrence(self.room, local(2026, 11, 21, 10, 0))
        self.assertIsNone(services.current_occurrence(self.room, local(2026, 11, 21, 10, 5), self.site))
        self.assertEqual(services.next_opening(self.room, local(2026, 11, 21, 10, 5), self.site), local(2026, 11, 28, 10, 0))

    def test_extra_session_opens(self):
        services.add_extra_session(self.room, local(2026, 11, 24, 18, 0))
        self.assertEqual(services.current_occurrence(self.room, local(2026, 11, 24, 17, 55), self.site), local(2026, 11, 24, 18, 0))

    def test_multiple_weekdays_and_biweekly(self):
        room = make_room(self.ins, student_name="B", weekday_list=[5, 2], interval=2)
        starts = services.occurrence_starts(room, self.site.tz, local(2026, 11, 20, 0, 0), local(2026, 12, 20, 0, 0))
        self.assertEqual([s.strftime("%a %m-%d") for s in starts], ["Sat 11-21", "Wed 12-02", "Sat 12-05", "Wed 12-16", "Sat 12-19"])  # every 2nd Mon-based week; the Wed before the start date is not generated

    def test_monthly_and_daily(self):
        monthly = make_room(self.ins, student_name="M", frequency="monthly")
        starts = services.occurrence_starts(monthly, self.site.tz, local(2026, 11, 1, 0, 0), local(2027, 2, 1, 0, 0))
        self.assertEqual([s.day for s in starts], [21, 21, 21])
        daily = make_room(self.ins, student_name="D", frequency="daily")
        self.assertEqual(len(services.occurrence_starts(daily, self.site.tz, local(2026, 11, 21, 0, 0), local(2026, 11, 25, 23, 0))), 5)


class JoinTests(TestCase):
    def setUp(self):
        self.site = configure_site()
        self.ins, _ = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()

    def join(self, role, when=local(2026, 11, 21, 9, 55), **kw):
        uid = f"ins-{self.ins.pk}" if role == "MODERATOR" else f"stu-{self.room.pk}"
        return services.request_join(self.room, role, "Name", uid, now=when, client=self.bbb, site=self.site, **kw)

    def test_too_early_rejected(self):
        with self.assertRaises(services.JoinError):
            self.join("VIEWER", when=local(2026, 11, 21, 9, 49))
        self.assertEqual(self.bbb.created, [])

    def test_first_join_creates_meeting_with_expected_parameters(self):
        url = self.join("VIEWER")
        self.assertIn("r=VIEWER", url)
        (meeting_id, _name, kw), = self.bbb.created
        self.assertEqual(meeting_id, "stp-r%d-202611210630" % self.room.pk)  # 10:00 Tehran = 06:30 UTC
        self.assertTrue(kw["record"])
        # closes at 11:10 local; created 09:55 -> 75 minutes (+1 rounding)
        self.assertIn(kw["duration"], (75, 76))
        self.assertEqual(kw["max_participants"], 3)
        self.assertTrue(kw["end_callback_url"].endswith("/"))
        s = Session.objects.get()
        self.assertEqual(s.status, Session.Status.RUNNING)
        self.assertIsNotNone(s.student_joined_at)
        self.assertIsNone(s.instructor_joined_at)

    def test_second_join_does_not_create_again_and_instructor_role_recorded(self):
        self.join("VIEWER")
        self.join("MODERATOR", when=local(2026, 11, 21, 10, 1))
        self.assertEqual(len(self.bbb.created), 1)
        s = Session.objects.get()
        self.assertIsNotNone(s.instructor_joined_at)

    def test_instructor_can_rejoin_after_disconnect(self):
        self.join("MODERATOR")
        url = self.join("MODERATOR", when=local(2026, 11, 21, 10, 20))
        self.assertIn("r=MODERATOR", url)
        self.assertEqual(len(self.bbb.created), 1)

    def test_quota_blocks_new_session_but_not_running_one(self):
        for i in range(10):
            SessionAdjustment.objects.create(room=self.room, delta=1, reason="x")
        with self.assertRaises(services.JoinError):
            self.join("VIEWER")
        # the same session already running when the last held session was counted stays joinable
        SessionAdjustment.objects.all().delete()
        self.join("VIEWER")
        SessionAdjustment.objects.create(room=self.room, delta=10, reason="x")
        self.assertIn("r=VIEWER", self.join("VIEWER", when=local(2026, 11, 21, 10, 5)))

    def test_disabled_room_and_ended_session(self):
        self.room.is_active = False
        self.room.save()
        with self.assertRaises(services.JoinError):
            self.join("VIEWER")
        self.room.is_active = True
        self.room.save()
        self.join("VIEWER")
        s = Session.objects.get()
        services.finalize_session(s, local(2026, 11, 21, 10, 30), self.site)
        with self.assertRaises(services.JoinError):
            self.join("VIEWER", when=local(2026, 11, 21, 10, 31))

    def test_observer_needs_running_class(self):
        with self.assertRaises(services.JoinError):
            self.join("MODERATOR", as_observer=True)
        self.join("VIEWER")
        self.assertIn("r=MODERATOR", services.request_join(self.room, "MODERATOR", "Coord", "staff-1", client=self.bbb, site=self.site, as_observer=True, now=local(2026, 11, 21, 10, 5)))


class OutcomeTests(TestCase):
    def setUp(self):
        self.site = configure_site()
        self.ins, _ = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()

    def run_class(self, student=True, instructor=True, end=local(2026, 11, 21, 11, 0)):
        if student:
            services.request_join(self.room, "VIEWER", "S", "stu-1", now=local(2026, 11, 21, 9, 58), client=self.bbb, site=self.site)
        if instructor:
            services.request_join(self.room, "MODERATOR", "I", "ins-1", now=local(2026, 11, 21, 10, 0), client=self.bbb, site=self.site)
        s = Session.objects.get()
        return services.finalize_session(s, end, self.site)

    def test_held(self):
        s = self.run_class()
        self.assertEqual(s.outcome, "held")
        self.assertEqual(s.actual_minutes, 60)
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).used, 1)

    def test_incomplete_if_shorter_than_threshold(self):
        s = self.run_class(end=local(2026, 11, 21, 10, 6))
        self.assertEqual(s.outcome, "incomplete")

    def test_no_shows_do_not_use_quota(self):
        self.assertEqual(self.run_class(student=False).outcome, "no_show_student")

    def test_instructor_absent(self):
        self.assertEqual(self.run_class(instructor=False).outcome, "no_show_instructor")
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).remaining, 10)

    def test_adjustments_change_remaining(self):
        self.run_class()
        SessionAdjustment.objects.create(room=self.room, delta=2, reason="counted no-shows")
        self.assertEqual(Room.objects.with_usage().get(pk=self.room.pk).remaining, 7)

    def test_end_callback_closes_only_when_meeting_gone(self):
        services.request_join(self.room, "VIEWER", "S", "stu-1", now=local(2026, 11, 21, 10, 0), client=self.bbb, site=self.site)
        s = Session.objects.get()
        self.assertFalse(services.finalize_if_ended(s, client=self.bbb, site=self.site))  # BBB still reports it running
        self.bbb.meetings.clear()
        self.assertTrue(services.finalize_if_ended(s, client=self.bbb, site=self.site))
        s.refresh_from_db()
        self.assertEqual(s.status, "ended")


class SchedulerTests(TestCase):
    def setUp(self):
        self.site = configure_site()
        self.ins, _ = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()
        services.request_join(self.room, "MODERATOR", "I", "ins-1", now=local(2026, 11, 21, 9, 55), client=self.bbb, site=self.site)
        self.session = Session.objects.get()

    def test_poll_records_presence_by_user_id(self):
        self.bbb.meetings[self.session.meeting_id]["attendees"] = [{"user_id": "stu-%d" % self.room.pk, "role": "VIEWER", "name": "x"}]
        services.poll_running_sessions(self.bbb, self.site, local(2026, 11, 21, 10, 2))
        self.session.refresh_from_db()
        self.assertEqual(self.session.student_joined_at, local(2026, 11, 21, 10, 2))

    def test_timeup_notice_sent_once_at_class_end_with_close_time(self):
        services.poll_running_sessions(self.bbb, self.site, local(2026, 11, 21, 10, 59))
        self.assertEqual(self.bbb.chat, [])
        services.poll_running_sessions(self.bbb, self.site, local(2026, 11, 21, 11, 0))
        services.poll_running_sessions(self.bbb, self.site, local(2026, 11, 21, 11, 1))
        self.assertEqual(len(self.bbb.chat), 1)
        self.assertIn("11:10", self.bbb.chat[0][1])

    def test_timeup_failure_does_not_break_polling(self):
        self.bbb.fail_chat = True
        services.poll_running_sessions(self.bbb, self.site, local(2026, 11, 21, 11, 0))
        self.session.refresh_from_db()
        self.assertTrue(self.session.timeup_sent)

    def test_session_finalised_when_bbb_forgot_meeting(self):
        self.bbb.meetings.clear()
        services.poll_running_sessions(self.bbb, self.site, local(2026, 11, 21, 11, 12))
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, "ended")

    def test_safety_net_ends_overdue_meeting(self):
        services.poll_running_sessions(self.bbb, self.site, local(2026, 11, 21, 11, 13))
        self.assertEqual(self.bbb.ended, [self.session.meeting_id])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, "ended")
        self.assertLessEqual(self.session.ended_at, local(2026, 11, 21, 11, 15))

    def test_missed_slots_are_recorded_once(self):
        other = make_room(self.ins, student_name="Absent One")
        now = local(2026, 11, 21, 12, 0)
        Room.objects.filter(pk=other.pk).update(created_at=local(2026, 11, 21, 11, 30))
        n = services.materialize_missed(self.site, now)
        self.assertEqual(n, 0)  # room created after the slot: nothing to backfill
        Room.objects.filter(pk=other.pk).update(created_at=local(2026, 11, 1, 0, 0))
        self.assertEqual(services.materialize_missed(self.site, now), 1)
        self.assertEqual(services.materialize_missed(self.site, now), 0)
        s = Session.objects.get(room=other)
        self.assertEqual(s.outcome, "no_show_both")


class RecordingTests(TestCase):
    def setUp(self):
        self.site = configure_site()
        self.ins, _ = make_instructor()
        self.room = make_room(self.ins)
        self.bbb = FakeBBB()
        services.request_join(self.room, "VIEWER", "S", "stu-1", now=local(2026, 11, 21, 10, 0), client=self.bbb, site=self.site)
        self.session = Session.objects.get()

    def add_rec(self, started_ms, rid="rec-1"):
        self.bbb.recordings.append({"record_id": rid, "meeting_id": self.session.meeting_id, "started_ms": started_ms, "size": 5_242_880, "length": 58, "playback_url": "https://bbb.test/playback/" + rid, "state": "published"})

    def test_sync_links_recording_to_session_and_snapshots_names(self):
        self.add_rec(int(local(2026, 11, 21, 10, 0).timestamp() * 1000))
        now = local(2026, 11, 21, 12, 0)
        services.sync_recordings(self.bbb, now)
        services.sync_recordings(self.bbb, now)  # idempotent
        rec = Recording.objects.get()
        self.assertEqual((rec.session_id, rec.room_id, rec.instructor_id), (self.session.pk, self.room.pk, self.ins.pk))
        self.assertEqual(rec.instructor_name, self.ins.name)
        self.assertFalse(rec.published)

    def test_retention_deletes_old_recordings_only(self):
        self.add_rec(int(local(2026, 9, 1, 10, 0).timestamp() * 1000), "old")
        self.add_rec(int(local(2026, 11, 20, 10, 0).timestamp() * 1000), "new")
        Recording.objects.create(bbb_record_id="old", meeting_id="m", started_at=local(2026, 9, 1, 10, 0))
        Recording.objects.create(bbb_record_id="new", meeting_id="m", started_at=local(2026, 11, 20, 10, 0))
        stats = services.purge_expired(self.bbb, self.site, local(2026, 11, 22, 0, 0))
        self.assertEqual(stats["recordings"], 1)
        self.assertEqual(self.bbb.deleted, ["old"])
        self.assertEqual(list(Recording.objects.values_list("bbb_record_id", flat=True)), ["new"])

    def test_retention_can_be_switched_off_and_days_are_adjustable(self):
        Recording.objects.create(bbb_record_id="r", meeting_id="m", started_at=local(2026, 11, 1, 10, 0))
        self.site.auto_delete_recordings = False
        self.assertEqual(services.purge_expired(self.bbb, self.site, local(2026, 12, 30, 0, 0))["recordings"], 0)
        self.site.auto_delete_recordings = True
        self.site.recording_retention_days = 90
        self.assertEqual(services.purge_expired(self.bbb, self.site, local(2026, 12, 30, 0, 0))["recordings"], 0)
        self.site.recording_retention_days = 30
        self.assertEqual(services.purge_expired(self.bbb, self.site, local(2026, 12, 30, 0, 0))["recordings"], 1)

    def test_finished_rooms_removed_after_retention_but_history_stays(self):
        self.site.auto_delete_rooms = True
        self.site.room_retention_days = 60
        self.room.sessions_total = 1
        self.room.save()
        services.request_join(self.room, "MODERATOR", "I", "ins-1", now=local(2026, 11, 21, 10, 1), client=self.bbb, site=self.site)
        self.session.refresh_from_db()
        services.finalize_session(self.session, local(2026, 11, 21, 11, 0), self.site)
        self.assertEqual(Session.objects.get().outcome, "held")
        self.assertEqual(services.purge_expired(self.bbb, self.site, local(2026, 12, 20, 0, 0))["rooms"], 0)  # 29 days
        self.assertEqual(services.purge_expired(self.bbb, self.site, local(2027, 1, 30, 0, 0))["rooms"], 1)
        self.assertFalse(Room.objects.exists())
        s = Session.objects.get()
        self.assertIsNone(s.room_id)
        self.assertEqual(s.student_name, "Ali Karimi")  # report history survives
