"""Report builders. Every figure is derived from recorded Session facts, never from a stored counter."""
from collections import defaultdict
from datetime import datetime, time, timedelta

import jdatetime
from django.db.models import Count, Q, Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from . import services
from .formatting import fmt_date, fmt_dt, fmt_time
from .models import WEEKDAYS, Instructor, Recording, Room, Session
from .utils import to_persian_digits

O = Session.Outcome

TONE_BY_OUTCOME = {
    O.HELD: "green", O.NO_SHOW_STUDENT: "orange", O.SKIPPED: "red", O.INCOMPLETE: "gray", O.NO_SHOW_INSTRUCTOR: "gray",
    O.NO_SHOW_BOTH: "gray", O.NOT_HELD: "gray",
}


class Tone(str):
    """A table cell (or header) that carries a colour for the HTML report; exports just see the text."""

    tone = ""

    def __new__(cls, text, tone=""):
        obj = super().__new__(cls, text)
        obj.tone = tone
        return obj


def paid_minutes(session) -> int:
    """Minutes of a held class that count for payment: the time together, never more than the planned duration."""
    actual = session.actual_minutes if session.actual_minutes is not None else session.duration_minutes
    return min(actual, session.duration_minutes)


def _month_key(day, site) -> tuple[str, str]:
    """(sort key, label) of the calendar month the site uses."""
    if site.calendar == "jalali":
        j = jdatetime.date.fromgregorian(date=day)
        key = f"{j.year:04d}/{j.month:02d}"
    else:
        key = f"{day.year:04d}-{day.month:02d}"
    return key, (to_persian_digits(key) if site.language == "fa" else key)


def current_month_range(site, now):
    """Start (inclusive) and end (exclusive) of the current month in the site calendar and time zone."""
    local = now.astimezone(site.tz)
    if site.calendar == "jalali":
        j = jdatetime.date.fromgregorian(date=local.date())
        first = jdatetime.date(j.year, j.month, 1).togregorian()
        nxt = jdatetime.date(j.year + 1, 1, 1) if j.month == 12 else jdatetime.date(j.year, j.month + 1, 1)
        nxt = nxt.togregorian()
    else:
        first = local.date().replace(day=1)
        nxt = first.replace(year=first.year + 1, month=1) if first.month == 12 else first.replace(month=first.month + 1)
    return datetime.combine(first, time.min, tzinfo=site.tz), datetime.combine(nxt, time.min, tzinfo=site.tz)


def _range(site, date_from, date_to):
    start = datetime.combine(date_from, time.min, tzinfo=site.tz) if date_from else None
    end = datetime.combine(date_to, time.max, tzinfo=site.tz) if date_to else None
    return start, end


def _session_qs(site, date_from, date_to, instructor):
    qs = Session.objects.exclude(status=Session.Status.SCHEDULED)
    start, end = _range(site, date_from, date_to)
    if start:
        qs = qs.filter(scheduled_start__gte=start)
    if end:
        qs = qs.filter(scheduled_start__lte=end)
    if instructor:
        qs = qs.filter(instructor=instructor)
    return qs


def instructor_summary(site, date_from=None, date_to=None, instructor=None):
    qs = _session_qs(site, date_from, date_to, instructor)
    stats = {
        row["instructor_name"]: row
        for row in qs.values("instructor_name").annotate(
            held=Count("pk", filter=Q(outcome=O.HELD)),
            incomplete=Count("pk", filter=Q(outcome=O.INCOMPLETE)),
            student_absent=Count("pk", filter=Q(outcome=O.NO_SHOW_STUDENT)),
            instructor_absent=Count("pk", filter=Q(outcome=O.NO_SHOW_INSTRUCTOR)),
            nobody=Count("pk", filter=Q(outcome=O.NO_SHOW_BOTH)),
            skipped=Count("pk", filter=Q(outcome=O.SKIPPED) & ~Q(completion__code="cancelled")),
            cancelled=Count("pk", filter=Q(outcome=O.SKIPPED, completion__code="cancelled")),
            other=Count("pk", filter=Q(outcome=O.NOT_HELD)),
            awaiting=Count(
                "pk",
                filter=Q(status=Session.Status.ENDED, completion__isnull=True, completion_label="", instructor_joined_at__isnull=False,
                         outcome__in=[O.HELD, O.INCOMPLETE, O.NO_SHOW_STUDENT]),
            ),
            minutes=Sum("actual_minutes", filter=Q(outcome=O.HELD)),
        )
    }
    live = Instructor.objects.all()
    if instructor:
        live = live.filter(pk=instructor.pk)
    rows, seen = [], set()
    for ins in live:
        rooms = list(Room.objects.with_usage().filter(instructor=ins, archived_at__isnull=True))
        active = [r for r in rooms if r.is_active]
        remaining = sum(max(0, r.remaining) for r in active)
        used = sum(r.used for r in active)
        s = stats.get(ins.name, {})
        seen.add(ins.name)
        rows.append([
            ins.name, len(active), s.get("held", 0), used, remaining, s.get("skipped", 0), s.get("cancelled", 0), s.get("student_absent", 0),
            s.get("instructor_absent", 0), s.get("nobody", 0), s.get("incomplete", 0), s.get("other", 0), s.get("awaiting", 0),
            round((s.get("minutes") or 0) / 60, 1),
        ])
    for name, s in stats.items():  # instructors that were deleted but still have history
        if name not in seen and not instructor:
            rows.append([f"{name} ({_('deleted')})", 0, s["held"], "", "", s["skipped"], s["cancelled"], s["student_absent"], s["instructor_absent"], s["nobody"], s["incomplete"], s["other"], s["awaiting"], round((s["minutes"] or 0) / 60, 1)])
    headers = [_("Instructor"), _("Active rooms"), Tone(_("Held in period"), "green"), _("Used (all time)"), _("Remaining (active rooms)"),
               Tone(_("Absent with notice (skipped)"), "red"), Tone(_("Class cancelled"), "gray"), Tone(_("Student absent"), "orange"), _("Instructor absent"), _("Nobody joined"),
               _("Ended too early"), _("Other not held"), _("Awaiting status"), _("Hours taught")]
    return {"title": _("Instructor summary"), "headers": headers, "rows": rows,
            "note": _("Period figures use the date range above; used and remaining are cumulative. Green = class held, orange = student absent, red = absent with prior notice, gray = class cancelled.")}


def room_progress(site, instructor=None, state=None, now=None):
    now = now or timezone.now()
    counts = {
        row["room_id"]: row
        for row in Session.objects.filter(room__isnull=False).values("room_id").annotate(
            absent=Count("pk", filter=Q(outcome=O.NO_SHOW_STUDENT)), notice=Count("pk", filter=Q(outcome=O.SKIPPED) & ~Q(completion__code="cancelled")),
            cancelled=Count("pk", filter=Q(outcome=O.SKIPPED, completion__code="cancelled")),
        )
    }
    qs = Room.objects.with_usage().select_related("instructor")
    if instructor:
        qs = qs.filter(instructor=instructor)
    rows = []
    for r in qs:
        st = r.state(r.remaining)
        if state and st != state:
            continue
        nxt = services.next_opening(r, now, site) if st == "active" else None
        end = services.estimated_end(r, site, r.remaining, now) if st == "active" else None
        rows.append([r.instructor.name, r.student_name, r.student_mobile, r.sessions_total, r.used, max(0, r.remaining),
                     counts.get(r.pk, {}).get("absent", 0), counts.get(r.pk, {}).get("notice", 0), counts.get(r.pk, {}).get("cancelled", 0), fmt_dt(nxt, site), fmt_date(end, site), dict(STATE_LABELS)[st]])
    headers = [_("Instructor"), _("Student"), _("Mobile"), _("Total"), _("Used"), _("Remaining"),
               Tone(_("Absent"), "orange"), Tone(_("Absent with notice"), "red"), Tone(_("Class cancelled"), "gray"), _("Next session"), _("Estimated last session"), _("Status")]
    return {"title": _("Room progress"), "headers": headers, "rows": rows,
            "note": _("The estimated last session assumes no holidays or reschedules.")}


def renewals_due(site, instructor=None, now=None):
    now = now or timezone.now()
    qs = Room.objects.with_usage().select_related("instructor").filter(archived_at__isnull=True, remaining__lte=site.renewal_threshold).order_by("remaining")
    if instructor:
        qs = qs.filter(instructor=instructor)
    rows = [[r.instructor.name, r.student_name, r.student_mobile, max(0, r.remaining), dict(STATE_LABELS)[r.state(r.remaining)]] for r in qs]
    headers = [_("Instructor"), _("Student"), _("Mobile"), _("Remaining"), _("Status")]
    return {"title": _("Renewals due"), "headers": headers, "rows": rows,
            "note": _("Rooms with %(n)s or fewer sessions left, including finished ones.") % {"n": site.renewal_threshold}}


def _status_cell(session) -> Tone:
    """Final status of a class: the chosen status (coloured), or the automatic outcome while none was chosen."""
    if session.completion_text:
        return Tone(session.completion_text, session.completion_tone)
    text = session.get_outcome_display() or session.get_status_display()
    if session.awaiting_completion:
        return Tone(f"{text} ({_('awaiting status')})", "gray")
    return Tone(text, TONE_BY_OUTCOME.get(session.outcome, ""))


def attendance(site, date_from=None, date_to=None, instructor=None):
    qs = _session_qs(site, date_from, date_to, instructor).select_related("completion").order_by("-scheduled_start")[:2000]
    rows = [[fmt_dt(s.scheduled_start, site), s.instructor_name, s.student_name, _status_cell(s),
             fmt_time(s.instructor_joined_at, site), fmt_time(s.student_joined_at, site), s.actual_minutes if s.actual_minutes is not None else "",
             s.duration_minutes, s.get_kind_display(), s.completion_by, s.completion_note] for s in qs]
    headers = [_("Scheduled"), _("Instructor"), _("Student"), _("Class status"), _("Instructor joined"), _("Student joined"), _("Minutes together"),
               _("Planned minutes"), _("Type"), _("Status set by"), _("Status note")]
    return {"title": _("Attendance"), "headers": headers, "rows": rows,
            "note": _("Join times are when the join link was issued or first seen in the meeting; they are close to, but not exactly, presence.")}


def weekly_timetable(site, instructor=None):
    qs = Room.objects.select_related("instructor").filter(is_active=True, archived_at__isnull=True)
    if instructor:
        qs = qs.filter(instructor=instructor)
    order = {d: i for i, (d, _l) in enumerate(WEEKDAYS)}
    entries = []
    for r in qs:
        if r.frequency == "weekly":
            for d in (r.weekday_list or [r.start_date.weekday()]):
                entries.append((order[d], r.start_time, dict(WEEKDAYS)[d], r))
        elif r.frequency == "daily":
            for d, label in WEEKDAYS:
                entries.append((order[d], r.start_time, label, r))
    entries.sort(key=lambda e: (e[0], e[1], e[3].instructor.name))
    rows = [[str(label), fmt_time(t, site), r.instructor.name, r.student_name, r.duration_minutes] for _o, t, label, r in entries]
    return {"title": _("Weekly timetable"), "headers": [_("Day"), _("Time"), _("Instructor"), _("Student"), _("Minutes")], "rows": rows,
            "note": _("Daily classes appear on every day; monthly classes are not listed.")}


def recordings_usage(site, instructor=None, now=None):
    now = now or timezone.now()
    qs = Recording.objects.all()
    if instructor:
        qs = qs.filter(instructor=instructor)
    cutoff = now - timedelta(days=site.recording_retention_days)
    agg = defaultdict(lambda: {"n": 0, "shared": 0, "bytes": 0, "due": 0, "minutes": 0})
    for rec in qs:
        a = agg[rec.instructor_name or "-"]
        a["n"] += 1
        a["shared"] += 1 if rec.published else 0
        a["bytes"] += rec.size_bytes
        a["minutes"] += rec.duration_minutes
        if rec.started_at and rec.started_at < cutoff:
            a["due"] += 1
    rows = [[name, a["n"], a["shared"], round(a["bytes"] / 1_048_576, 1), a["minutes"], a["due"]] for name, a in sorted(agg.items())]
    headers = [_("Instructor"), _("Recordings"), _("Shared"), _("Size (MB)"), _("Minutes"), _("Past retention")]
    return {"title": _("Recordings"), "headers": headers, "rows": rows,
            "note": _("'Past retention' counts recordings older than the retention period that are waiting for deletion.")}


def instructor_payout(site, date_from=None, date_to=None, instructor=None):
    qs = _session_qs(site, date_from, date_to, instructor).filter(outcome=O.HELD).order_by("scheduled_start")
    buckets = defaultdict(lambda: [0, 0, ""])
    for s in qs:
        key, label = _month_key(s.scheduled_start.astimezone(site.tz).date(), site)
        b = buckets[(key, s.instructor_name)]
        b[0] += 1
        b[1] += paid_minutes(s)
        b[2] = label
    ordered = sorted(buckets.items(), key=lambda kv: kv[0][1])  # instructor name
    ordered.sort(key=lambda kv: kv[0][0], reverse=True)  # then newest month first (stable)
    rows = [[b[2], name, b[0], b[1], round(b[1] / 60, 2)] for (_key, name), b in ordered]
    if rows:
        total_n = sum(r[2] for r in rows)
        total_min = sum(r[3] for r in rows)
        rows.append([_("Total"), "", total_n, total_min, round(total_min / 60, 2)])
    headers = [_("Month"), _("Instructor"), Tone(_("Classes held"), "green"), _("Minutes"), _("Hours")]
    return {"title": _("Instructor payout (monthly)"), "headers": headers, "rows": rows,
            "note": _("Only classes with the green status (held) are counted. Minutes are the time instructor and student were together, never more than the planned duration.")}


STATE_LABELS = [("active", _("Active")), ("disabled", _("Disabled")), ("exhausted", _("Sessions used up")), ("archived", _("Archived"))]

REPORTS = {
    "instructors": (_("Instructor summary"), instructor_summary, True),
    "rooms": (_("Room progress"), room_progress, False),
    "renewals": (_("Renewals due"), renewals_due, False),
    "attendance": (_("Attendance"), attendance, True),
    "payout": (_("Instructor payout (monthly)"), instructor_payout, True),
    "timetable": (_("Weekly timetable"), weekly_timetable, False),
    "recordings": (_("Recordings"), recordings_usage, False),
}
