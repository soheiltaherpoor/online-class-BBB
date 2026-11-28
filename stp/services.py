"""Business logic: access windows, joining, session lifecycle, recordings sync and retention."""
import logging
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from . import bbb
from .formatting import fmt_time
from .models import AuditLog, CompletionReason, Instructor, Recording, Room, Session, SessionAdjustment, SiteSettings
from .schedule import next_occurrences, occurrence_starts, window

log = logging.getLogger(__name__)

MEETING_PREFIX = "stp-r"
MANUAL_NOTE = "manual-start"  # marks sessions a coordinator started by hand (shown as a badge, never translated)


class JoinError(Exception):
    """A user-facing reason why joining is not possible right now."""


class WaitingForInstructor(JoinError):
    """The student is early: the class is open but the instructor has not joined yet."""


class CompletionError(Exception):
    """A user-facing reason why a final class status cannot be recorded."""


# --------------------------------------------------------------------------- helpers
def meeting_id_for(room_id: int, start: datetime) -> str:
    return f"{MEETING_PREFIX}{room_id}-{start.astimezone(dt_timezone.utc):%Y%m%d%H%M}"


def audit(user, action: str, target: str = "", detail: str = "") -> None:
    AuditLog.objects.create(
        user=user if getattr(user, "is_authenticated", False) else None,
        username=getattr(user, "username", "") if getattr(user, "is_authenticated", False) else "",
        action=action[:60],
        target=target[:200],
        detail=detail[:300],
    )


def _skipped_starts(room, lo, hi) -> set:
    return set(
        Session.objects.filter(room=room, status=Session.Status.SKIPPED, scheduled_start__range=(lo, hi)).values_list(
            "scheduled_start", flat=True
        )
    )


def _remaining(room: Room) -> int:
    value = getattr(room, "remaining", None)
    return value if isinstance(value, int) else remaining_sessions(room)


def _last_ended(room: Room) -> datetime | None:
    return Session.objects.filter(room=room, status=Session.Status.ENDED).aggregate(m=Max("scheduled_start"))["m"]


def _tail_slot_ok(room: Room, site: SiteSettings, slot: datetime, last: datetime) -> bool:
    """Final-sessions rule: a slot is used only in every other week (counted from the week of the last class)."""
    def monday(dt):
        d = dt.astimezone(site.tz).date()
        return d - timedelta(days=d.weekday())

    weeks = (monday(slot) - monday(last)).days // 7
    step = 2 * max(1, room.interval or 1)
    return weeks >= step and weeks % step == 0


def _tail_enabled(room: Room, site: SiteSettings) -> bool:
    return bool(site.biweekly_final_sessions) and room.frequency == Room.Frequency.WEEKLY


def scheduled_starts(room: Room, site: SiteSettings, lo: datetime, hi: datetime) -> list[datetime]:
    """Regular scheduled starts in [lo, hi]. Once only the final sessions are left (Settings), weeks alternate."""
    starts = occurrence_starts(room, site.tz, lo, hi)
    if not starts or not _tail_enabled(room, site) or _remaining(room) > site.biweekly_final_sessions:
        return starts
    last = _last_ended(room)
    if last is None:
        return starts
    return [s for s in starts if s <= last or _tail_slot_ok(room, site, s, last)]


def _project(room: Room, site: SiteSettings, after: datetime, remaining: int, limit: int) -> list[datetime]:
    """The next regular sessions in order, following the final-sessions rule. Used for the schedule shown to people."""
    skipped = _skipped_starts(room, after - timedelta(days=1), after + timedelta(days=1500))
    steps = 2 * max(1, room.interval or 1)
    pool = next_occurrences(room, site.tz, after, (remaining + 2) * steps * max(1, len(room.weekday_list)) + 4)
    last, left, out = _last_ended(room), remaining, []
    for s in pool:
        if s in skipped or (last is not None and s <= last):
            continue
        if last is not None and left <= site.biweekly_final_sessions and not _tail_slot_ok(room, site, s, last):
            continue
        out.append(s)
        last, left = s, left - 1
        if left <= 0 or len(out) >= limit:
            break
    return out


def _candidate_starts(room, site, lo, hi) -> list[datetime]:
    starts = set(scheduled_starts(room, site, lo, hi))
    starts |= set(
        Session.objects.filter(room=room, kind=Session.Kind.EXTRA, scheduled_start__range=(lo, hi)).exclude(
            status__in=[Session.Status.SKIPPED, Session.Status.CANCELLED]
        ).values_list("scheduled_start", flat=True)
    )
    starts -= _skipped_starts(room, lo, hi)
    return sorted(starts)


def current_occurrence(room: Room, now: datetime, site: SiteSettings) -> datetime | None:
    """The scheduled start whose access window contains `now`, if any."""
    margin = timedelta(minutes=room.duration_minutes + site.join_buffer_after + site.join_buffer_before + 5)
    hits = []
    for start in _candidate_starts(room, site, now - margin, now + margin):
        opens, closes = window(start, room.duration_minutes, site.join_buffer_before, site.join_buffer_after)
        if opens <= now <= closes:
            hits.append(start)
    if not hits:
        return None
    past = [s for s in hits if s <= now]
    return max(past) if past else min(hits)


def next_opening(room: Room, now: datetime, site: SiteSettings, after: datetime | None = None) -> datetime | None:
    """First upcoming scheduled start (not skipped) whose window has not closed yet.

    Sessions that already ended are never "next", and neither is `after` or anything before it
    (the class that just finished still has an open access window because of the join buffer).
    """
    horizon = min(now + timedelta(days=400), now + timedelta(days=120))
    lo = now - timedelta(days=1)
    done = set(Session.objects.filter(room=room, status=Session.Status.ENDED, scheduled_start__range=(lo, horizon)).values_list("scheduled_start", flat=True))
    for start in _candidate_starts(room, site, lo, horizon):
        if start in done or (after is not None and start <= after):
            continue
        _opens, closes = window(start, room.duration_minutes, site.join_buffer_before, site.join_buffer_after)
        if closes > now:
            return start
    return None


def remaining_sessions(room: Room) -> int:
    annotated = Room.objects.with_usage().values_list("remaining", flat=True).get(pk=room.pk)
    return annotated


def future_extra_starts(room: Room, now: datetime) -> set[datetime]:
    """Start times of upcoming extra sessions (make-up classes and manual starts), for labelling."""
    return set(
        Session.objects.filter(room=room, kind=Session.Kind.EXTRA, scheduled_start__gte=now - timedelta(hours=1))
        .exclude(status__in=[Session.Status.SKIPPED, Session.Status.CANCELLED]).values_list("scheduled_start", flat=True)
    )


def upcoming_for_display(room: Room, site: SiteSettings, now: datetime, count: int = 6) -> list[datetime]:
    """Next `count` sessions. Extra sessions are always listed (however far away), regular dates fill the rest."""
    if _tail_enabled(room, site):
        extra = sorted(e for e in future_extra_starts(room, now) if e + timedelta(minutes=room.duration_minutes) >= now)[:count]
        regular = _project(room, site, now - timedelta(hours=1), _remaining(room), max(0, count - len(extra)))
        regular = [s for s in regular if s + timedelta(minutes=room.duration_minutes) >= now and s not in extra]
        return sorted(extra + regular)
    horizon = now + timedelta(days=400)
    starts = _candidate_starts(room, site, now - timedelta(hours=1), horizon if room.frequency != "daily" else now + timedelta(days=60))
    starts = [s for s in starts if s + timedelta(minutes=room.duration_minutes) >= now]
    extra = future_extra_starts(room, now)
    extras = [s for s in starts if s in extra][:count]
    regular = [s for s in starts if s not in extra][: max(0, count - len(extras))]
    return sorted(extras + regular)


def estimated_end(room: Room, site: SiteSettings, remaining: int, now: datetime) -> datetime | None:
    """Rough date of the last session, assuming no holidays or reschedules."""
    if remaining <= 0:
        return None
    if _tail_enabled(room, site):
        out = _project(room, site, now, remaining, remaining)
        return out[-1] if len(out) == remaining else None
    pool = next_occurrences(room, site.tz, now, remaining + 2)
    skipped = _skipped_starts(room, now - timedelta(days=1), now + timedelta(days=800))
    pool = [p for p in pool if p not in skipped]
    return pool[remaining - 1] if len(pool) >= remaining else None


def manual_session(room: Room, now: datetime, site: SiteSettings) -> Session | None:
    """A coordinator-started session whose access window contains `now` and that has not ended."""
    lo = now - timedelta(minutes=room.duration_minutes + site.join_buffer_after + 1)
    hi = now + timedelta(minutes=site.join_buffer_before + 1)
    for s in Session.objects.filter(room=room, note=MANUAL_NOTE, scheduled_start__range=(lo, hi)).exclude(
        status__in=[Session.Status.ENDED, Session.Status.SKIPPED, Session.Status.CANCELLED]
    ):
        opens, closes = window(s.scheduled_start, s.duration_minutes, site.join_buffer_before, site.join_buffer_after)
        if opens <= now <= closes:
            return s
    return None


def access_state(room: Room, now: datetime, site: SiteSettings) -> dict:
    """Describe what the public class page should show right now."""
    manual = manual_session(room, now, site)  # a manual start overrides disabled / archived / used-up
    if (room.archived_at or not room.is_active) and manual is None:
        return {"status": "disabled"}
    occ = current_occurrence(room, now, site)
    remaining = remaining_sessions(room)
    if occ is not None:
        session = Session.objects.filter(room=room, scheduled_start=occ).first()
        if session and session.status in (Session.Status.ENDED, Session.Status.CANCELLED, Session.Status.SKIPPED):
            return {"status": "ended", "next_start": next_opening(room, now, site, after=occ), "occurrence": occ}
        running = bool(session and session.status == Session.Status.RUNNING)
        if remaining <= 0 and not running and manual is None:
            return {"status": "exhausted"}
        _o, closes = window(occ, room.duration_minutes, site.join_buffer_before, site.join_buffer_after)
        return {
            "status": "open",
            "occurrence": occ,
            "closes_at": closes,
            "class_end": occ + timedelta(minutes=room.duration_minutes),
            "class_started": occ <= now,
        }
    if remaining <= 0:
        return {"status": "exhausted"}
    nxt = next_opening(room, now, site)
    if nxt is None:
        return {"status": "finished"}
    opens, _c = window(nxt, room.duration_minutes, site.join_buffer_before, site.join_buffer_after)
    return {"status": "waiting", "next_start": nxt, "opens_at": opens}


# --------------------------------------------------------------------------- joining
def instructor_present(room: Room, occurrence: datetime) -> bool:
    """True once the instructor has joined this occurrence (the class is running)."""
    return Session.objects.filter(
        room=room, scheduled_start=occurrence, status=Session.Status.RUNNING, instructor_joined_at__isnull=False
    ).exists()


def _welcome(site: SiteSettings) -> str:
    return site.welcome_message or _("Welcome to %(title)s!") % {"title": site.title}


def ensure_session(room: Room, start: datetime) -> Session:
    defaults = {
        "instructor": room.instructor,
        "room_name": str(room)[:160],
        "student_name": room.student_name,
        "instructor_name": room.instructor.name,
        "duration_minutes": room.duration_minutes,
        "record": room.record,
        "meeting_id": meeting_id_for(room.id, start),
    }
    try:
        with transaction.atomic():
            session, _created = Session.objects.get_or_create(room=room, scheduled_start=start, defaults=defaults)
    except IntegrityError:  # two people opened the class at the very same moment
        session = Session.objects.get(room=room, scheduled_start=start)
    return session


def _start_meeting(session: Session, room: Room, site: SiteSettings, client, now: datetime) -> None:
    _o, closes = window(session.scheduled_start, session.duration_minutes, site.join_buffer_before, site.join_buffer_after)
    minutes_left = max(1, int((closes - now).total_seconds() // 60) + 1)
    client.create(
        session.meeting_id,
        f"{session.student_name} - {session.instructor_name}",
        duration=minutes_left,
        record=session.record,
        mute_on_start=room.mute_on_join,
        max_participants=site.max_participants,
        logout_url=f"{site.base_url}{room.link_path()}?left=1",
        welcome=_welcome(site),
        end_callback_url=f"{site.base_url}/hooks/ended/{session.callback_token}/",
        presentation_url=site.default_presentation_url,
    )
    session.status = Session.Status.RUNNING
    session.started_at = session.started_at or now
    session.save(update_fields=["status", "started_at"])


def request_join(room: Room, role: str, display_name: str, user_id: str, *, now: datetime | None = None,
                 client=None, site: SiteSettings | None = None, as_observer: bool = False) -> str:
    """Create the BBB meeting if needed and return the signed join URL, or raise JoinError."""
    now = now or timezone.now()
    site = site or SiteSettings.load()
    try:
        client = client or bbb.client_from_settings(site)
    except bbb.BBBNotConfigured as exc:
        raise JoinError(_("The class server is not configured yet. Please contact your coordinator.")) from exc

    state = access_state(room, now, site)
    if as_observer:
        session = Session.objects.filter(room=room, status=Session.Status.RUNNING).order_by("-scheduled_start").first()
        if not session:
            raise JoinError(_("No class is running in this room right now."))
    else:
        if state["status"] != "open":
            raise JoinError(_("This class is not open for joining right now."))
        if role == "VIEWER" and site.students_wait_for_instructor and not instructor_present(room, state["occurrence"]):
            raise WaitingForInstructor(_("Your teacher has not joined yet. This page will open the class automatically."))
        session = ensure_session(room, state["occurrence"])

    try:
        if session.status == Session.Status.SCHEDULED:
            _start_meeting(session, room, site, client, now)
        elif session.status == Session.Status.RUNNING:
            # Idempotent on the BBB side; recreate silently if the meeting expired after a long gap.
            info = client.meeting_info(session.meeting_id)
            if info is None:
                raise JoinError(_("This class has already ended."))
        else:
            raise JoinError(_("This class has already ended."))
        url = client.join_url(session.meeting_id, display_name, role, user_id)
    except bbb.BBBError as exc:
        log.warning("BBB error while joining room %s: %s", room.pk, exc)
        raise JoinError(_("The class server is not reachable right now. Please try again in a minute.")) from exc

    if not as_observer:
        field = "instructor_joined_at" if role == "MODERATOR" else "student_joined_at"
        if getattr(session, field) is None:
            setattr(session, field, now)
            session.save(update_fields=[field])
    return url


# --------------------------------------------------------------------------- lifecycle
def compute_outcome(session: Session, site: SiteSettings) -> str:
    s, i = session.student_joined_at, session.instructor_joined_at
    if s and i:
        return Session.Outcome.HELD if (session.actual_minutes or 0) >= site.min_held_minutes else Session.Outcome.INCOMPLETE
    if i and not s:
        return Session.Outcome.NO_SHOW_STUDENT
    if s and not i:
        return Session.Outcome.NO_SHOW_INSTRUCTOR
    return Session.Outcome.NO_SHOW_BOTH


def finalize_session(session: Session, now: datetime | None = None, site: SiteSettings | None = None) -> Session:
    """Mark a running session as ended and derive its outcome from the recorded facts."""
    now = now or timezone.now()
    site = site or SiteSettings.load()
    if session.status in (Session.Status.ENDED, Session.Status.SKIPPED, Session.Status.CANCELLED):
        return session
    ended = min(now, session.scheduled_end + timedelta(minutes=site.join_buffer_after + 5))
    # Time actually spent together: from the moment the last of the two people arrived. It is NOT clamped to the
    # scheduled start, so a class that began early (manual start, or both joined in the early-access window) is
    # counted in full.
    joined = [t for t in (session.student_joined_at, session.instructor_joined_at) if t]
    present_from = max(joined) if joined else session.scheduled_start
    session.ended_at = ended
    session.actual_minutes = max(0, int((ended - present_from).total_seconds() // 60))
    session.status = Session.Status.ENDED
    session.outcome = compute_outcome(session, site)
    session.save()
    _auto_complete(session, site, now)
    return session


# --------------------------------------------------------------------------- final class status
def outcome_for_reason(reason: CompletionReason) -> str:
    if reason.is_skip:
        return Session.Outcome.SKIPPED
    if reason.counts_as_held:
        return Session.Outcome.HELD
    if reason.code == CompletionReason.STUDENT_ABSENT:
        return Session.Outcome.NO_SHOW_STUDENT
    return Session.Outcome.NOT_HELD


def apply_completion(session: Session, reason: CompletionReason, by: str, now: datetime | None = None, note: str = "") -> Session:
    """Record the final status of a class. The outcome (and so the quota and the reports) follows the status."""
    now = now or timezone.now()
    if session.status == Session.Status.RUNNING or (session.status == Session.Status.SCHEDULED and not reason.is_skip):
        raise ValueError("The class has not ended yet")
    session.completion = reason
    session.completion_label = reason.name[:120]
    session.completion_color = reason.color
    session.completion_by = (by or "")[:150]
    session.completed_at = now
    session.completion_note = (note or "")[:200]
    session.outcome = outcome_for_reason(reason)
    if reason.is_skip:
        session.status = Session.Status.SKIPPED
    elif session.status == Session.Status.SKIPPED:
        session.status = Session.Status.ENDED
    session.save()
    return session


def _auto_complete(session: Session, site: SiteSettings, now: datetime) -> bool:
    """Student never came and the instructor waited long enough: record the orange status automatically."""
    if site.auto_absence_minutes <= 0:  # automatic default switched off
        return False
    if session.completion_id or session.completion_label or session.outcome != Session.Outcome.NO_SHOW_STUDENT:
        return False
    if not session.instructor_joined_at:
        return False
    if now < session.scheduled_start + timedelta(minutes=site.auto_absence_minutes):
        return False
    apply_completion(session, CompletionReason.builtin(CompletionReason.STUDENT_ABSENT), "system", now)
    return True


def autocomplete_pending(site: SiteSettings, now: datetime | None = None) -> int:
    """Scheduler job: finish the status of absent-student classes whose waiting time has passed."""
    now = now or timezone.now()
    n = 0
    if site.auto_absence_minutes <= 0:
        return 0
    pending = Session.objects.filter(
        status=Session.Status.ENDED, outcome=Session.Outcome.NO_SHOW_STUDENT, completion__isnull=True,
        completion_label="", instructor_joined_at__isnull=False, room__isnull=False,
    )
    for session in pending:
        n += _auto_complete(session, site, now)
    return n


def pending_completion(room: Room | None = None, instructor: Instructor | None = None, now: datetime | None = None, days: int = 14):
    """Ended classes the instructor attended and has not given a final status yet (newest first)."""
    now = now or timezone.now()
    qs = Session.objects.filter(
        status=Session.Status.ENDED, completion__isnull=True, completion_label="", instructor_joined_at__isnull=False,
        room__isnull=False, room__archived_at__isnull=True,  # classes that were deleted or archived are not shown
        outcome__in=[Session.Outcome.HELD, Session.Outcome.INCOMPLETE, Session.Outcome.NO_SHOW_STUDENT],
        scheduled_start__gte=now - timedelta(days=days),
    ).select_related("room")
    if room is not None:
        qs = qs.filter(room=room)
    if instructor is not None:
        qs = qs.filter(instructor=instructor)
    return qs.order_by("-scheduled_start")


def instructor_reasons():
    return CompletionReason.objects.filter(is_active=True, instructor_selectable=True, is_skip=False)


def absence_earliest(session: Session, site: SiteSettings) -> datetime | None:
    """When the instructor may record a student absence for this class (None = any time)."""
    if site.absence_wait_minutes <= 0:
        return None
    return session.scheduled_start + timedelta(minutes=site.absence_wait_minutes)


def instructor_complete(session: Session, reason: CompletionReason, instructor_name: str, site: SiteSettings, now: datetime | None = None,
                        client=None) -> Session:
    """The instructor ends the class (if it is still running) and chooses its final status."""
    now = now or timezone.now()
    if session.completion_id or session.completion_label:
        raise CompletionError(_("The status of this class was already recorded. Ask a coordinator if it must be changed."))
    if session.status not in (Session.Status.RUNNING, Session.Status.ENDED):
        raise CompletionError(_("This class cannot be completed."))
    if not reason.is_active or not reason.instructor_selectable or reason.is_skip:
        raise CompletionError(_("This status cannot be chosen."))
    student_came = session.student_joined_at is not None
    if reason.code == CompletionReason.STUDENT_ABSENT:
        earliest = absence_earliest(session, site)  # only when the optional waiting time is switched on
        if earliest is not None and now < earliest:
            raise CompletionError(_("Please wait for the student until %(time)s before ending the class.") % {"time": fmt_time(earliest, site)})
        if site.strict_status_rules and student_came:
            raise CompletionError(_("The student joined this class, so it cannot be recorded as an absence."))
    if site.strict_status_rules and reason.counts_as_held:
        if not student_came or not session.instructor_joined_at:
            raise CompletionError(_("The student has not joined this class. After waiting, record it as a student absence."))
        if session.status == Session.Status.RUNNING:
            together = int((now - max(session.student_joined_at, session.instructor_joined_at)).total_seconds() // 60)
        else:
            together = session.actual_minutes or 0
        if together < site.min_held_minutes:
            raise CompletionError(_("A class counts as held after at least %(n)s minutes together.") % {"n": site.min_held_minutes})
    if session.status == Session.Status.RUNNING:
        client = client or bbb.client_from_settings(site)
        client.end(session.meeting_id)
        finalize_session(session, now, site)
    return apply_completion(session, reason, instructor_name, now)


def finalize_if_ended(session: Session, client=None, site: SiteSettings | None = None) -> bool:
    """Used by the BBB end-callback: confirm with BBB, then close the session."""
    site = site or SiteSettings.load()
    if session.status != Session.Status.RUNNING:
        return False
    try:
        client = client or bbb.client_from_settings(site)
        info = client.meeting_info(session.meeting_id)
        if info is not None and info["running"]:
            return False
    except bbb.BBBError:
        pass  # BBB called us, so the meeting did end; trust the callback
    finalize_session(session, site=site)
    return True


def end_session_now(session: Session, client=None, site: SiteSettings | None = None) -> None:
    site = site or SiteSettings.load()
    client = client or bbb.client_from_settings(site)
    client.end(session.meeting_id)
    finalize_session(session, site=site)


def start_now(room: Room, client, site: SiteSettings | None = None, now: datetime | None = None) -> Session:
    """Start a class immediately, whatever the schedule, quota or enabled/archived state says.

    If a scheduled slot is open right now it is used (so the quota and reports stay accurate); otherwise a
    manual session is created at the current minute. The BBB meeting is created before returning, so the
    student and the instructor can join from the class link straight away.
    """
    now = now or timezone.now()
    site = site or SiteSettings.load()
    session, created = None, False
    occ = current_occurrence(room, now, site)
    if occ is not None:
        existing = Session.objects.filter(room=room, scheduled_start=occ).first()
        if existing is None or existing.status in (Session.Status.SCHEDULED, Session.Status.RUNNING):
            session = existing or ensure_session(room, occ)
    if session is None:
        start = now.astimezone(site.tz).replace(second=0, microsecond=0)
        for _i in range(30):  # the slot at this minute may already be taken (e.g. an ended session)
            if not Session.objects.filter(room=room, scheduled_start=start).exists():
                break
            start += timedelta(minutes=1)
        session = ensure_session(room, start)
        session.kind = Session.Kind.EXTRA
        session.note = MANUAL_NOTE
        session.save(update_fields=["kind", "note"])
        created = True
    if session.status == Session.Status.SCHEDULED:
        try:
            _start_meeting(session, room, site, client, now)
        except bbb.BBBError:
            if created:
                session.delete()
            raise
    return session


def skip_occurrence(room: Room, start: datetime, note: str = "", reason: CompletionReason | None = None, by: str = "",
                    now: datetime | None = None) -> Session:
    """Cancel an upcoming class (student gave notice). Shown in red; it does not use up the quota."""
    session = ensure_session(room, start)
    if session.status in (Session.Status.RUNNING, Session.Status.ENDED):
        raise ValueError("Session already took place")
    reason = reason or CompletionReason.builtin(CompletionReason.PRIOR_NOTICE)
    if not reason.is_skip:
        raise ValueError("Not a skip status")
    session.note = note[:200]
    return apply_completion(session, reason, by or "coordinator", now)


def add_extra_session(room: Room, start: datetime) -> Session:
    session = ensure_session(room, start)
    session.kind = Session.Kind.EXTRA
    session.save(update_fields=["kind"])
    return session


def add_adjustment(room: Room, delta: int, reason: str, user) -> SessionAdjustment:
    return SessionAdjustment.objects.create(room=room, delta=delta, reason=reason, user=user)


def poll_running_sessions(client, site: SiteSettings, now: datetime | None = None) -> None:
    """Refresh attendance, send time-up notices, close sessions BBB has already ended."""
    now = now or timezone.now()
    for session in Session.objects.filter(status=Session.Status.RUNNING).select_related("room"):
        try:
            info = client.meeting_info(session.meeting_id)
        except bbb.BBBError as exc:
            log.warning("poll %s failed: %s", session.meeting_id, exc)
            continue
        if info is None:
            finalize_session(session, now, site)
            continue
        changed = []
        for att in info["attendees"]:
            uid = att["user_id"]
            if uid.startswith("ins-") and session.instructor_joined_at is None:
                session.instructor_joined_at = now
                changed.append("instructor_joined_at")
            elif uid.startswith("stu-") and session.student_joined_at is None:
                session.student_joined_at = now
                changed.append("student_joined_at")
        _o, closes = window(session.scheduled_start, session.duration_minutes, site.join_buffer_before, site.join_buffer_after)
        if site.timeup_notice and not session.timeup_sent and now >= session.scheduled_end:
            with translation.override(site.language):
                local_close = closes.astimezone(site.tz)
                text = _("Class time is over. This room will close at %(time)s. Please wrap up.") % {
                    "time": local_close.strftime("%H:%M")
                }
            try:
                client.send_chat_message(session.meeting_id, text)
            except bbb.BBBError as exc:
                log.warning("time-up notice for %s not delivered: %s", session.meeting_id, exc)
            session.timeup_sent = True
            changed.append("timeup_sent")
        if changed:
            session.save(update_fields=changed)
        if now >= closes + timedelta(minutes=2):  # safety net if BBB did not enforce `duration`
            try:
                client.end(session.meeting_id)
            except bbb.BBBError as exc:
                log.warning("forced end of %s failed: %s", session.meeting_id, exc)
            finalize_session(session, now, site)


def materialize_missed(site: SiteSettings, now: datetime | None = None, lookback: timedelta = timedelta(days=2)) -> int:
    """Record 'nobody joined' for scheduled slots that passed without any session row (for attendance reports)."""
    now = now or timezone.now()
    created = 0
    rooms = Room.objects.with_usage().filter(is_active=True, archived_at__isnull=True, remaining__gt=0).select_related("instructor")
    for room in rooms:
        lo = max(now - lookback, room.created_at)
        for start in scheduled_starts(room, site, lo, now):
            _o, closes = window(start, room.duration_minutes, site.join_buffer_before, site.join_buffer_after)
            if closes >= now or start < room.created_at:
                continue
            if Session.objects.filter(room=room, scheduled_start=start).exists():
                continue
            session = ensure_session(room, start)
            session.status = Session.Status.ENDED
            session.outcome = Session.Outcome.NO_SHOW_BOTH
            session.ended_at = closes
            session.actual_minutes = 0
            session.save()
            created += 1
    return created


# --------------------------------------------------------------------------- recordings
def sync_recordings(client, now: datetime | None = None, days: int = 14) -> int:
    now = now or timezone.now()
    sessions = list(
        Session.objects.filter(started_at__isnull=False, record=True, scheduled_start__gte=now - timedelta(days=days))
        .select_related("room", "instructor")
    )
    by_meeting = {s.meeting_id: s for s in sessions}
    ids = list(by_meeting)
    touched = 0
    for i in range(0, len(ids), 25):
        for rec in client.get_recordings(ids[i : i + 25]):
            session = by_meeting.get(rec["meeting_id"])
            if session is None:
                continue
            started = datetime.fromtimestamp(rec["started_ms"] / 1000, tz=dt_timezone.utc) if rec["started_ms"] else session.scheduled_start
            Recording.objects.update_or_create(
                bbb_record_id=rec["record_id"],
                defaults={
                    "meeting_id": rec["meeting_id"],
                    "room": session.room,
                    "session": session,
                    "instructor": session.instructor,
                    "room_name": session.room_name,
                    "instructor_name": session.instructor_name,
                    "started_at": started,
                    "duration_minutes": rec["length"],
                    "size_bytes": rec["size"],
                    "playback_url": rec["playback_url"],
                },
            )
            touched += 1
    return touched


def delete_recording(recording: Recording, client) -> None:
    client.delete_recordings([recording.bbb_record_id])
    recording.delete()


def delete_room(room: Room, client=None, delete_recordings: bool = True, user=None) -> int:
    """Remove a room. Session history stays (it carries name snapshots); recordings are deleted from BBB first."""
    removed = 0
    if delete_recordings:
        recs = list(room.recordings.all())
        if recs and client is None:
            raise bbb.BBBNotConfigured("BBB connection required to delete recordings.")
        for rec in recs:
            delete_recording(rec, client)
            removed += 1
    audit(user, "room.delete", target=str(room), detail=f"recordings removed: {removed}")
    room.delete()
    return removed


def purge_expired(client, site: SiteSettings, now: datetime | None = None) -> dict:
    now = now or timezone.now()
    stats = {"recordings": 0, "rooms": 0}
    if site.auto_delete_recordings:
        cutoff = now - timedelta(days=site.recording_retention_days)
        for rec in Recording.objects.filter(started_at__lt=cutoff):
            try:
                delete_recording(rec, client)
                stats["recordings"] += 1
            except bbb.BBBError as exc:
                log.warning("could not delete recording %s: %s", rec.bbb_record_id, exc)
    if site.auto_delete_rooms:
        cutoff = now - timedelta(days=site.room_retention_days)
        for room in list(Room.objects.with_usage().filter(Q(remaining__lte=0) | Q(archived_at__isnull=False))):
            last_held = (
                room.sessions.filter(outcome=Session.Outcome.HELD).order_by("-ended_at").values_list("ended_at", flat=True).first()
            )
            concluded = room.archived_at or last_held
            if concluded and concluded < cutoff:
                try:
                    delete_room(room, client=client, delete_recordings=True)
                    stats["rooms"] += 1
                except bbb.BBBError as exc:
                    log.warning("could not delete room %s: %s", room.pk, exc)
    return stats
