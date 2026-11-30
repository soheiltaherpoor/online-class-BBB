import csv
import io
import secrets
from datetime import datetime, time, timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, HttpResponseForbidden, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from . import bbb, reports, services
from .forms import (AdjustmentForm, CompletionReasonForm, ExtraSessionForm, InstructorForm, ReportFilterForm, RoomForm,
                    SettingsForm, UserCreateForm, UserEditForm)
from .formatting import fmt_dt
from .models import (WEEKDAYS, AuditLog, CompletionReason, Instructor, Recording, Room, Session, SessionAdjustment,
                     SiteSettings, User)


def staff_required(view):
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_active:
            return HttpResponseForbidden()
        return view(request, *args, **kwargs)

    return wrapper


def write_required(view):
    """Staff who may change things: administrators and coordinators. Viewers are read-only."""

    @wraps(view)
    @staff_required
    def wrapper(request, *args, **kwargs):
        if request.user.is_viewer:
            return HttpResponseForbidden(_("Your account is read-only."))
        return view(request, *args, **kwargs)

    return wrapper


def admin_required(view):
    @wraps(view)
    @staff_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_admin_role:
            return HttpResponseForbidden(_("Administrators only."))
        return view(request, *args, **kwargs)

    return wrapper


def _client_or_message(request):
    try:
        return bbb.client_from_settings(request.site)
    except bbb.BBBError as exc:
        messages.error(request, exc.message)
        return None


# --------------------------------------------------------------------------- dashboard
@staff_required
def dashboard(request):
    site, now = request.site, timezone.now()
    local_today = now.astimezone(site.tz).date()
    day_start = datetime.combine(local_today, time.min, tzinfo=site.tz)
    day_end = day_start + timedelta(days=1)
    rooms = list(Room.objects.with_usage().filter(is_active=True, archived_at__isnull=True).select_related("instructor"))
    sessions = {(s.room_id, s.scheduled_start): s for s in Session.objects.select_related("completion").filter(scheduled_start__range=(day_start - timedelta(hours=1), day_end))}
    today = []
    for room in rooms:
        for start in services.scheduled_starts(room, site, day_start, day_end):
            sess = sessions.get((room.pk, start))
            if sess and sess.status == Session.Status.CANCELLED:
                continue
            if room.remaining <= 0 and not sess:
                continue
            _o, closes = services.window(start, room.duration_minutes, site.join_buffer_before, site.join_buffer_after)
            if sess and sess.completion_text:
                label, tone = sess.completion_text, sess.completion_tone or "muted"
            elif sess:
                label = sess.get_outcome_display() if sess.status == Session.Status.ENDED else sess.get_status_display()
                tone = sess.status_badge
            elif closes < now:
                label, tone = _("Not started"), "bad"
            else:
                label, tone = _("Upcoming"), "muted"
            today.append({"start": start, "room": room, "label": label, "tone": tone, "session": sess})
    today.sort(key=lambda r: r["start"])
    running = Session.objects.filter(status=Session.Status.RUNNING).select_related("room")
    low = [r for r in rooms if r.remaining <= site.renewal_threshold]
    ctx = {
        "today": today, "running": running, "low_rooms": sorted(low, key=lambda r: r.remaining)[:8],
        "counts": {
            "instructors": Instructor.objects.filter(is_active=True).count(),
            "rooms": len(rooms),
            "recordings": Recording.objects.count(),
            "exhausted": Room.objects.with_usage().filter(archived_at__isnull=True, remaining__lte=0).count(),
        },
    }
    return render(request, "stp/panel/dashboard.html", ctx)


# --------------------------------------------------------------------------- instructors
@staff_required
def instructor_list(request):
    qs = Instructor.objects.annotate(room_count=Count("rooms", filter=Q(rooms__archived_at__isnull=True), distinct=True))
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(mobile__icontains=q))
    return render(request, "stp/panel/instructor_list.html", {"instructors": qs, "q": q, "missing_codes": Instructor.objects.filter(code_enc="").count()})


@write_required
def instructor_edit(request, pk=None):
    instance = get_object_or_404(Instructor, pk=pk) if pk else None
    form = InstructorForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        if instance is None:
            obj, code = Instructor.create_with_code(**form.cleaned_data)
            services.audit(request.user, "instructor.create", target=obj.name)
            return render(request, "stp/panel/instructor_code.html", {"instructor": obj, "code": code, "created": True})
        form.save()
        services.audit(request.user, "instructor.update", target=instance.name)
        messages.success(request, _("Saved."))
        return redirect("instructor_list")
    return render(request, "stp/panel/form.html", {"form": form, "title": instance.name if instance else _("New instructor"), "back": "instructor_list"})


@require_POST
@write_required
def instructor_regenerate(request, pk):
    obj = get_object_or_404(Instructor, pk=pk)
    code = obj.regenerate_code()
    obj.save(update_fields=["code_hash", "code_enc", "code_rotated_at"])
    services.audit(request.user, "instructor.code_regenerated", target=obj.name)
    return render(request, "stp/panel/instructor_code.html", {"instructor": obj, "code": code, "created": False})


@require_POST
@write_required
def instructor_codes_generate(request):
    """Give every instructor that has no viewable code a new one (their old code stops working)."""
    n = 0
    for obj in Instructor.objects.filter(code_enc=""):
        obj.regenerate_code()
        obj.save(update_fields=["code_hash", "code_enc", "code_rotated_at"])
        services.audit(request.user, "instructor.code_regenerated", target=obj.name)
        n += 1
    messages.success(request, _("New access codes created: %(n)s") % {"n": n})
    return redirect("instructor_list")


@write_required
def instructor_delete(request, pk):
    obj = get_object_or_404(Instructor, pk=pk)
    blocking = obj.rooms.count()
    if request.method == "POST":
        if blocking:
            messages.error(request, _("This instructor still has rooms. Move or delete them first, or just deactivate the instructor."))
        else:
            name = obj.name
            obj.delete()
            services.audit(request.user, "instructor.delete", target=name)
            messages.success(request, _("Instructor deleted."))
            return redirect("instructor_list")
    return render(request, "stp/panel/confirm.html", {
        "title": _("Delete instructor"), "message": _("Delete %(name)s? They will no longer appear in the reports.") % {"name": obj.name},
        "blocked": blocking > 0, "back": "instructor_list",
    })


# --------------------------------------------------------------------------- rooms
@staff_required
def room_list(request):
    qs = Room.objects.with_usage().select_related("instructor")
    q = request.GET.get("q", "").strip()
    instructor = request.GET.get("instructor", "")
    state = request.GET.get("state", "")
    day = request.GET.get("day", "")
    if q:
        qs = qs.filter(Q(student_name__icontains=q) | Q(student_mobile__icontains=q) | Q(description__icontains=q) | Q(instructor__name__icontains=q))
    if instructor.isdigit():
        qs = qs.filter(instructor_id=int(instructor))
    if state == "active":
        qs = qs.filter(is_active=True, archived_at__isnull=True, remaining__gt=0)
    elif state == "disabled":
        qs = qs.filter(is_active=False, archived_at__isnull=True)
    elif state == "exhausted":
        qs = qs.filter(is_active=True, archived_at__isnull=True, remaining__lte=0)
    elif state == "archived":
        qs = qs.filter(archived_at__isnull=False)
    else:
        qs = qs.filter(archived_at__isnull=True)
    if day.isdigit():
        qs = qs.filter(Q(weekdays__regex=rf"(^|,){int(day)}(,|$)") | ~Q(frequency="weekly"))
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "stp/panel/room_list.html", {
        "page": page, "q": q, "instructors": Instructor.objects.all(), "sel_instructor": instructor,
        "sel_state": state, "sel_day": day, "weekdays": WEEKDAYS, "qs": params.urlencode(),
    })


@write_required
def room_edit(request, pk=None):
    site = request.site
    instance = get_object_or_404(Room, pk=pk) if pk else None
    initial = {} if instance else {
        "duration_minutes": site.default_duration, "sessions_total": site.default_sessions, "record": site.default_record,
        "mute_on_join": site.default_mute_on_join, "frequency": "weekly", "interval": 1,
        "instructor": request.GET.get("instructor") or None,
    }
    form = RoomForm(request.POST or None, instance=instance, initial=initial)
    if request.method == "POST" and form.is_valid():
        room = form.save()
        services.audit(request.user, "room.update" if instance else "room.create", target=str(room))
        messages.success(request, _("Saved."))
        return redirect("room_detail", pk=room.pk)
    return render(request, "stp/panel/form.html", {"form": form, "title": str(instance) if instance else _("New class room"), "back": "room_list", "wide": True})


@staff_required
def room_detail(request, pk):
    site, now = request.site, timezone.now()
    room = get_object_or_404(Room.objects.with_usage().select_related("instructor"), pk=pk)
    ctx = {
        "room": room, "state": room.state(room.remaining), "link": f"{site.base_url}{room.link_path()}",
        "sessions": room.sessions.select_related("completion").all()[:40], "adjustments": room.adjustments.select_related("user")[:20],
        "upcoming": services.upcoming_for_display(room, site, now, count=max(0, min(6, room.remaining))), "extra_starts": services.future_extra_starts(room, now), "estimated_end": services.estimated_end(room, site, room.remaining, now),
        "adjust_form": AdjustmentForm(), "extra_form": ExtraSessionForm(),
        "running": room.sessions.filter(status=Session.Status.RUNNING).first(),
        "recordings": room.recordings.all()[:10],
        "reasons": CompletionReason.objects.filter(is_active=True),
        "skip_reasons": list(CompletionReason.objects.filter(is_active=True, is_skip=True).exclude(code=CompletionReason.CANCELLED)),
        "progress_link": f"{site.base_url}{room.progress_path()}" if room.progress_token else "",
    }
    return render(request, "stp/panel/room_detail.html", ctx)


@require_POST
@staff_required
def room_action(request, pk):
    if request.user.is_viewer and request.POST.get("action") != "start_now":
        return HttpResponseForbidden(_("Your account is read-only."))
    site, now = request.site, timezone.now()
    room = get_object_or_404(Room, pk=pk)
    action = request.POST.get("action")
    back = redirect("room_detail", pk=room.pk)
    if action == "toggle":
        room.is_active = not room.is_active
        room.save(update_fields=["is_active"])
        services.audit(request.user, "room.enable" if room.is_active else "room.disable", target=str(room))
    elif action == "archive":
        room.archived_at = None if room.archived_at else now
        room.save(update_fields=["archived_at"])
        services.audit(request.user, "room.archive" if room.archived_at else "room.unarchive", target=str(room))
    elif action == "regenerate_link":
        room.token = secrets.token_urlsafe(12)
        room.save(update_fields=["token"])
        services.audit(request.user, "room.link_regenerated", target=str(room))
        messages.success(request, _("A new class link was created. The old link no longer works."))
    elif action == "adjust":
        form = AdjustmentForm(request.POST)
        if form.is_valid():
            services.add_adjustment(room, form.cleaned_data["delta"], form.cleaned_data["reason"], request.user)
            services.audit(request.user, "room.adjust", target=str(room), detail=f"{form.cleaned_data['delta']:+d}: {form.cleaned_data['reason']}")
            messages.success(request, _("Adjustment saved."))
        else:
            messages.error(request, _("Check the adjustment fields."))
    elif action == "extra":
        form = ExtraSessionForm(request.POST)
        if form.is_valid():
            start = datetime.combine(form.cleaned_data["date"], form.cleaned_data["time"], tzinfo=site.tz)
            if start < now - timedelta(hours=1):
                messages.error(request, _("The extra session must be in the future."))
            else:
                try:
                    services.add_extra_session(room, start)
                    services.audit(request.user, "room.extra_session", target=str(room), detail=fmt_dt(start, site))
                    messages.success(request, _("Extra session added."))
                except Exception:
                    messages.error(request, _("Could not add that session (maybe one already exists at that time)."))
        else:
            messages.error(request, _("Check the date and time."))
    elif action == "skip":
        try:
            start = datetime.fromisoformat(request.POST.get("start", ""))
            rid = request.POST.get("reason", "")
            reason = CompletionReason.objects.filter(pk=int(rid), is_active=True, is_skip=True).exclude(code=CompletionReason.CANCELLED).first() if rid.isdigit() else None
            services.skip_occurrence(room, start, reason=reason, by=request.user.username, now=now)
            services.audit(request.user, "room.skip", target=str(room), detail=fmt_dt(start, site))
            messages.success(request, _("Marked as absent with prior notice. The session is skipped (red) and does not use up the quota."))
        except Exception:
            messages.error(request, _("That session cannot be skipped."))
    elif action == "cancel":
        try:
            start = datetime.fromisoformat(request.POST.get("start", ""))
            services.skip_occurrence(room, start, reason=CompletionReason.builtin(CompletionReason.CANCELLED), by=request.user.username, now=now)
            services.audit(request.user, "room.cancel", target=str(room), detail=fmt_dt(start, site))
            messages.success(request, _("The class was cancelled (gray). It does not use up the quota."))
        except Exception:
            messages.error(request, _("That session cannot be cancelled."))
    elif action == "set_completion":
        sid, rid = request.POST.get("session", ""), request.POST.get("reason", "")
        session = room.sessions.filter(pk=int(sid)).first() if sid.isdigit() else None
        reason = CompletionReason.objects.filter(pk=int(rid), is_active=True).first() if rid.isdigit() else None
        if session is None or reason is None or session.status not in (Session.Status.ENDED, Session.Status.SKIPPED):
            messages.error(request, _("That class status cannot be changed."))
        else:
            services.apply_completion(session, reason, request.user.username, now, request.POST.get("note", ""))
            services.audit(request.user, "session.completion", target=str(room), detail=f"{fmt_dt(session.scheduled_start, site)}: {reason.name}")
            messages.success(request, _("The class status was updated."))
    elif action == "progress_link":
        mode = request.POST.get("mode")
        room.progress_token = None if mode == "off" else secrets.token_urlsafe(12)
        room.save(update_fields=["progress_token"])
        services.audit(request.user, "room.progress_link_off" if mode == "off" else "room.progress_link_on", target=str(room))
        messages.success(request, _("The progress link was switched off.") if mode == "off" else _("The progress link is ready."))
    elif action == "end_now":
        session = room.sessions.filter(status=Session.Status.RUNNING).first()
        client = _client_or_message(request)
        if session and client:
            try:
                services.end_session_now(session, client, site)
                services.audit(request.user, "session.end_now", target=str(room))
                messages.success(request, _("The class was ended."))
            except bbb.BBBError as exc:
                messages.error(request, exc.message)
    elif action == "start_now":
        client = _client_or_message(request)
        if client:
            try:
                services.start_now(room, client, site, now)
                services.audit(request.user, "room.start_now", target=str(room))
                url = services.request_join(
                    room, "MODERATOR", f"{request.user.display_name()} ({_('coordinator')})", f"staff-{request.user.pk}",
                    now=now, client=client, site=site, as_observer=True,
                )
                return HttpResponseRedirect(url)
            except bbb.BBBError as exc:
                messages.error(request, exc.message)
            except services.JoinError as exc:
                messages.error(request, str(exc))
    elif action == "observe":
        try:
            url = services.request_join(
                room, "MODERATOR", f"{request.user.display_name()} ({_('coordinator')})", f"staff-{request.user.pk}",
                now=now, site=site, as_observer=True,
            )
            services.audit(request.user, "room.observe", target=str(room))
            return HttpResponseRedirect(url)
        except services.JoinError as exc:
            messages.error(request, str(exc))
    return back


@write_required
def room_delete(request, pk):
    room = get_object_or_404(Room, pk=pk)
    rec_count = room.recordings.count()
    if request.method == "POST":
        with_recordings = request.POST.get("with_recordings") == "1"
        client = None
        if with_recordings and rec_count:
            client = _client_or_message(request)
            if client is None:
                return redirect("room_delete", pk=pk)
        try:
            services.delete_room(room, client=client, delete_recordings=with_recordings, user=request.user)
        except bbb.BBBError as exc:
            messages.error(request, exc.message)
            return redirect("room_delete", pk=pk)
        messages.success(request, _("Room deleted."))
        return redirect("room_list")
    return render(request, "stp/panel/confirm.html", {
        "title": _("Delete room"), "back": "room_list",
        "message": _("Delete the room of %(name)s? The class link stops working and the class disappears from the reports.") % {"name": room.student_name},
        "recordings": rec_count,
    })


# --------------------------------------------------------------------------- recordings
@staff_required
def recording_list(request):
    qs = Recording.objects.select_related("room")
    q = request.GET.get("q", "").strip()
    instructor = request.GET.get("instructor", "")
    shared = request.GET.get("shared", "")
    if q:
        qs = qs.filter(Q(room_name__icontains=q) | Q(instructor_name__icontains=q))
    if instructor.isdigit():
        qs = qs.filter(instructor_id=int(instructor))
    if shared == "1":
        qs = qs.filter(published=True)
    elif shared == "0":
        qs = qs.filter(published=False)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    site = request.site
    for rec in page:
        rec.share_url = f"{site.base_url}/r/{rec.share_token}/" if rec.share_active() else ""
    return render(request, "stp/panel/recording_list.html", {
        "page": page, "q": q, "instructors": Instructor.objects.all(), "sel_instructor": instructor, "sel_shared": shared,
    })


@require_POST
@staff_required
def recording_action(request, pk, action):
    site = request.site
    rec = get_object_or_404(Recording, pk=pk)
    if request.user.is_viewer and action != "open":
        return HttpResponseForbidden(_("Your account is read-only."))
    if action == "open":
        if not rec.playback_url:
            raise Http404()
        services.audit(request.user, "recording.open", target=rec.room_name)
        return HttpResponseRedirect(rec.playback_url)
    if action == "publish":
        rec.published = True
        rec.share_token = rec.share_token or secrets.token_urlsafe(16)
        days = site.share_default_days
        rec.share_expires_at = timezone.now() + timedelta(days=days) if days else None
        rec.save()
        services.audit(request.user, "recording.publish", target=rec.room_name)
        messages.success(request, _("The recording can now be opened with its public link."))
    elif action == "unpublish":
        rec.published = False
        rec.share_expires_at = None
        rec.save()
        services.audit(request.user, "recording.unpublish", target=rec.room_name)
        messages.success(request, _("The public link was switched off."))
    elif action == "delete":
        client = _client_or_message(request)
        if client:
            try:
                services.delete_recording(rec, client)
                services.audit(request.user, "recording.delete", target=rec.room_name)
                messages.success(request, _("Recording deleted."))
            except bbb.BBBError as exc:
                messages.error(request, exc.message)
    else:
        raise Http404()
    return redirect(request.POST.get("next") or "recording_list")


# --------------------------------------------------------------------------- reports
@staff_required
def report_index(request):
    return render(request, "stp/panel/report_index.html", {"reports": [(k, v[0]) for k, v in reports.REPORTS.items()]})


def _plain(value):
    return "" if value is None else str(value)


@staff_required
def report_view(request, name):
    if name not in reports.REPORTS:
        raise Http404()
    label, func, uses_dates = reports.REPORTS[name]
    site = request.site
    form = ReportFilterForm(request.GET or None)
    kwargs = {}
    if form.is_valid():
        if form.cleaned_data.get("instructor"):
            kwargs["instructor"] = form.cleaned_data["instructor"]
        if uses_dates:
            kwargs["date_from"] = form.cleaned_data.get("date_from")
            kwargs["date_to"] = form.cleaned_data.get("date_to")
    elif request.GET:
        messages.error(request, _("Check the filters."))
    if name == "rooms" and request.GET.get("state") in ("active", "disabled", "exhausted", "archived"):
        kwargs["state"] = request.GET["state"]
    data = func(site, **kwargs)
    rows = [[_plain(c) for c in row] for row in data["rows"]]
    headers = [str(h) for h in data["headers"]]
    table_headers = [(str(h), getattr(h, "tone", "")) for h in data["headers"]]
    table_rows = [[(_plain(c), getattr(c, "tone", "")) for c in row] for row in data["rows"]]
    fmt = request.GET.get("export")
    if fmt == "csv":
        buf = io.StringIO()
        buf.write("﻿")  # BOM so Excel reads Persian text correctly
        writer = csv.writer(buf)
        writer.writerow(headers)
        writer.writerows(rows)
        resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{name}.csv"'
        return resp
    if fmt == "xlsx":
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = str(data["title"])[:31]
        ws.append(headers)
        for row in data["rows"]:
            ws.append([c if isinstance(c, (int, float)) else _plain(c) for c in row])
        out = io.BytesIO()
        wb.save(out)
        resp = HttpResponse(out.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        resp["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
        return resp
    return render(request, "stp/panel/report.html", {
        "form": form, "name": name, "title": data["title"], "headers": table_headers, "rows": table_rows, "note": data.get("note", ""),
        "uses_dates": uses_dates, "query": request.GET.urlencode(),
    })


# --------------------------------------------------------------------------- administrator area
@admin_required
def user_list(request):
    return render(request, "stp/panel/user_list.html", {"users": User.objects.order_by("username")})


@admin_required
def user_edit(request, pk=None):
    instance = get_object_or_404(User, pk=pk) if pk else None
    form_class = UserEditForm if instance else UserCreateForm
    form = form_class(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        if instance and instance.pk == request.user.pk and (not form.cleaned_data["is_active"] or form.cleaned_data["role"] != User.Role.ADMIN):
            messages.error(request, _("You cannot deactivate or demote your own account."))
        else:
            user = form.save()
            services.audit(request.user, "user.update" if instance else "user.create", target=user.username, detail=user.role)
            messages.success(request, _("Saved."))
            return redirect("user_list")
    return render(request, "stp/panel/form.html", {"form": form, "title": instance.username if instance else _("New user"), "back": "user_list"})


@admin_required
def settings_view(request):
    site = SiteSettings.load()
    if request.method == "POST" and request.POST.get("action") == "test":
        try:
            client = bbb.client_from_settings(site)
            version = client.server_version()
            running = client.get_meetings()
            messages.success(request, _("Connected to BBB %(version)s. %(n)s meeting(s) running.") % {"version": version or "?", "n": len(running)})
        except bbb.BBBError as exc:
            messages.error(request, _("BBB connection failed: %(msg)s") % {"msg": exc.message})
        return redirect("settings")
    form = SettingsForm(request.POST or None, request.FILES or None, instance=site)
    if request.method == "POST" and form.is_valid():
        form.save()
        services.audit(request.user, "settings.update")
        messages.success(request, _("Settings saved."))
        return redirect("settings")
    return render(request, "stp/panel/settings.html", {"form": form, "secret_set": bool(site.bbb_secret)})


@admin_required
def reason_list(request):
    return render(request, "stp/panel/reason_list.html", {"reasons": CompletionReason.objects.all()})


@admin_required
def reason_edit(request, pk=None):
    instance = get_object_or_404(CompletionReason, pk=pk) if pk else None
    form = CompletionReasonForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        obj = form.save()
        services.audit(request.user, "status.update" if instance else "status.create", target=obj.name)
        messages.success(request, _("Saved."))
        return redirect("reason_list")
    return render(request, "stp/panel/form.html", {"form": form, "title": instance.name if instance else _("New class status"), "back": "reason_list"})


@admin_required
def reason_delete(request, pk):
    obj = get_object_or_404(CompletionReason, pk=pk)
    if obj.is_builtin:
        messages.error(request, _("Built-in statuses cannot be deleted."))
        return redirect("reason_list")
    if request.method == "POST":
        name = obj.name
        obj.delete()
        services.audit(request.user, "status.delete", target=name)
        messages.success(request, _("Status deleted."))
        return redirect("reason_list")
    return render(request, "stp/panel/confirm.html", {
        "title": _("Delete class status"), "back": "reason_list",
        "message": _("Delete the status %(name)s? Classes that already use it keep its name and colour in the reports.") % {"name": obj.name},
    })


@admin_required
def audit_view(request):
    qs = AuditLog.objects.all()
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(action__icontains=q) | Q(username__icontains=q) | Q(target__icontains=q))
    return render(request, "stp/panel/audit.html", {"page": Paginator(qs, 100).get_page(request.GET.get("page")), "q": q})
