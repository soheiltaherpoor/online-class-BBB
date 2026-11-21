"""Report builders. Every figure is derived from recorded Session facts, never from a stored counter."""
from collections import defaultdict
from datetime import datetime, time, timedelta

from django.db.models import Count, Q, Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from . import services
from .formatting import fmt_date, fmt_dt, fmt_time
from .models import WEEKDAYS, Instructor, Recording, Room, Session

O = Session.Outcome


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
            skipped=Count("pk", filter=Q(outcome=O.SKIPPED)),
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
            ins.name, len(active), s.get("held", 0), used, remaining, s.get("skipped", 0), s.get("student_absent", 0),
            s.get("instructor_absent", 0), s.get("nobody", 0), s.get("incomplete", 0), round((s.get("minutes") or 0) / 60, 1),
        ])
    for name, s in stats.items():  # instructors that were deleted but still have history
        if name not in seen and not instructor:
            rows.append([f"{name} ({_('deleted')})", 0, s["held"], "", "", s["skipped"], s["student_absent"], s["instructor_absent"], s["nobody"], s["incomplete"], round((s["minutes"] or 0) / 60, 1)])
    headers = [_("Instructor"), _("Active rooms"), _("Held in period"), _("Used (all time)"), _("Remaining (active rooms)"),
               _("Skipped"), _("Student absent"), _("Instructor absent"), _("Nobody joined"), _("Ended too early"), _("Hours taught")]
    return {"title": _("Instructor summary"), "headers": headers, "rows": rows,
            "note": _("Period figures use the date range above; used and remaining are cumulative.")}


def room_progress(site, instructor=None, state=None, now=None):
    now = now or timezone.now()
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
                     fmt_dt(nxt, site), fmt_date(end, site), dict(STATE_LABELS)[st]])
    headers = [_("Instructor"), _("Student"), _("Mobile"), _("Total"), _("Used"), _("Remaining"), _("Next session"), _("Estimated last session"), _("Status")]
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


def attendance(site, date_from=None, date_to=None, instructor=None):
    qs = _session_qs(site, date_from, date_to, instructor).order_by("-scheduled_start")[:2000]
    rows = [[fmt_dt(s.scheduled_start, site), s.instructor_name, s.student_name, s.get_outcome_display() or s.get_status_display(),
             fmt_time(s.instructor_joined_at, site), fmt_time(s.student_joined_at, site), s.actual_minutes if s.actual_minutes is not None else "",
             s.duration_minutes, s.get_kind_display()] for s in qs]
    headers = [_("Scheduled"), _("Instructor"), _("Student"), _("Outcome"), _("Instructor joined"), _("Student joined"), _("Minutes together"), _("Planned minutes"), _("Type")]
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


STATE_LABELS = [("active", _("Active")), ("disabled", _("Disabled")), ("exhausted", _("Sessions used up")), ("archived", _("Archived"))]

REPORTS = {
    "instructors": (_("Instructor summary"), instructor_summary, True),
    "rooms": (_("Room progress"), room_progress, False),
    "renewals": (_("Renewals due"), renewals_due, False),
    "attendance": (_("Attendance"), attendance, True),
    "timetable": (_("Weekly timetable"), weekly_timetable, False),
    "recordings": (_("Recordings"), recordings_usage, False),
}
