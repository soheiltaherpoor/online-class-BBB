import logging
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.forms import AuthenticationForm
from django.db import connection
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from . import services, throttle
from .models import Instructor, Recording, Room, Session
from .utils import client_ip

log = logging.getLogger(__name__)


def healthz(request):
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
    except Exception:
        return HttpResponse("db error", status=503, content_type="text/plain")
    return HttpResponse("ok", content_type="text/plain")


def home(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    return redirect("login")


def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    ip = client_ip(request)
    form = AuthenticationForm(request, data=request.POST or None)
    if request.method == "POST":
        username = (request.POST.get("username") or "").lower()[:150]
        ident = f"{ip}:{username}"
        if throttle.is_locked("login", ident):
            messages.error(request, _("Too many failed attempts. Try again in 15 minutes."))
            return render(request, "stp/login.html", {"form": AuthenticationForm(request)}, status=429)
        user = authenticate(request, username=request.POST.get("username"), password=request.POST.get("password"))
        if user is not None and user.is_active:
            throttle.clear("login", ident)
            login(request, user)
            services.audit(user, "login")
            nxt = request.POST.get("next") or request.GET.get("next") or ""
            if nxt.startswith("/panel/"):
                return HttpResponseRedirect(nxt)
            return redirect("dashboard")
        throttle.register_failure("login", ident)
    return render(request, "stp/login.html", {"form": form, "next": request.GET.get("next", "")})


@require_POST
def logout_view(request):
    logout(request)
    return redirect("login")


# --------------------------------------------------------------------------- instructor session helpers
def _instructor_id(request) -> int | None:
    stamp = request.session.get("instructor_auth_at")
    iid = request.session.get("instructor_id")
    if not stamp or not iid:
        return None
    if timezone.now().timestamp() - stamp > settings.INSTRUCTOR_SESSION_HOURS * 3600:
        request.session.pop("instructor_id", None)
        request.session.pop("instructor_auth_at", None)
        return None
    return iid


def _authenticate_instructor(request, code: str) -> Instructor | None:
    ip = client_ip(request)
    if throttle.is_locked("code", ip):
        return None
    instructor = Instructor.find_by_code(code)
    if instructor is None or not instructor.is_active:
        throttle.register_failure("code", ip)
        return None
    throttle.clear("code", ip)
    request.session["instructor_id"] = instructor.pk
    request.session["instructor_auth_at"] = timezone.now().timestamp()
    return instructor


# --------------------------------------------------------------------------- class page
@require_http_methods(["GET", "POST"])
def join_page(request, token):
    room = get_object_or_404(Room.objects.select_related("instructor"), token=token)
    site = request.site
    now = timezone.now()
    error = ""
    instructor_id = _instructor_id(request)
    is_instructor = instructor_id == room.instructor_id and room.instructor.is_active
    show_code = False

    if request.method == "POST":
        action = request.POST.get("action")
        role_instructor = False
        if action == "instructor":
            if throttle.is_locked("code", client_ip(request)):
                error = _("Too many wrong codes. Try again in 15 minutes.")
                show_code = True
            else:
                if is_instructor:
                    role_instructor = True
                else:
                    ins = _authenticate_instructor(request, request.POST.get("code", ""))
                    if ins is not None and ins.pk == room.instructor_id:
                        role_instructor = True
                    else:
                        if ins is not None:  # valid code of someone else: don't reveal that, forget the login
                            request.session.pop("instructor_id", None)
                        error = _("That code is not valid for this class.")
                        show_code = True
        if not error:
            try:
                if role_instructor:
                    url = services.request_join(room, "MODERATOR", room.instructor.name, f"ins-{room.instructor_id}", now=now, site=site)
                else:
                    url = services.request_join(room, "VIEWER", room.student_name, f"stu-{room.pk}", now=now, site=site)
                return HttpResponseRedirect(url)
            except services.JoinError as exc:
                error = str(exc)

    state = services.access_state(room, now, site)
    ctx = {
        "room": room,
        "state": state,
        "error": error,
        "is_instructor": is_instructor,
        "show_code": show_code,
        "left": request.GET.get("left") == "1",
        "now": now,
    }
    return render(request, "stp/public/join.html", ctx, status=200)


def instructor_portal(request):
    error = ""
    instructor_id = _instructor_id(request)
    if request.method == "POST":
        ins = _authenticate_instructor(request, request.POST.get("code", ""))
        if ins is None:
            error = _("That code is not valid.") if not throttle.is_locked("code", client_ip(request)) else _("Too many wrong codes. Try again in 15 minutes.")
        else:
            return redirect("instructor_portal")
    if not instructor_id:
        return render(request, "stp/public/instructor_login.html", {"error": error})
    instructor = Instructor.objects.filter(pk=instructor_id, is_active=True).first()
    if not instructor:
        request.session.pop("instructor_id", None)
        return redirect("instructor_portal")
    site, now = request.site, timezone.now()
    rows = []
    for room in Room.objects.with_usage().filter(instructor=instructor, is_active=True, archived_at__isnull=True):
        if room.remaining <= 0:
            continue
        nxt = services.next_opening(room, now, site)
        rows.append({"room": room, "next": nxt, "url": f"{site.base_url}{room.link_path()}"})
    rows.sort(key=lambda r: (r["next"] is None, r["next"]))
    return render(request, "stp/public/instructor_portal.html", {"instructor": instructor, "rows": rows})


@require_POST
def instructor_logout(request):
    request.session.pop("instructor_id", None)
    request.session.pop("instructor_auth_at", None)
    return redirect("instructor_portal")


# --------------------------------------------------------------------------- BBB callbacks / share links
@csrf_exempt
def meeting_ended_hook(request, callback_token):
    """BBB calls this when a meeting ends. We never trust the payload: we re-check with BBB and close the session."""
    session = Session.objects.filter(callback_token=callback_token).first()
    if session is not None:
        try:
            services.finalize_if_ended(session, site=request.site)
        except Exception:
            log.exception("end callback failed for %s", session.meeting_id)
    return JsonResponse({"ok": True})


def recording_share(request, share_token):
    rec = Recording.objects.filter(share_token=share_token).first()
    if rec is None or not rec.share_active() or not rec.playback_url:
        raise Http404()
    return HttpResponseRedirect(rec.playback_url)
