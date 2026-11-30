import secrets
import uuid
from datetime import timedelta

from django.contrib.auth.models import AbstractUser
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Count, F, IntegerField, OuterRef, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone, translation
from django.utils.translation import gettext_lazy as _

from . import crypto
from .utils import get_tz

# Iranian week order (Saturday first); values follow Python's weekday() (Monday = 0).
WEEKDAYS = [
    (5, _("Saturday")),
    (6, _("Sunday")),
    (0, _("Monday")),
    (1, _("Tuesday")),
    (2, _("Wednesday")),
    (3, _("Thursday")),
    (4, _("Friday")),
]
WEEKDAY_NAMES = dict(WEEKDAYS)

hex_color = RegexValidator(r"^#[0-9a-fA-F]{6}$", _("Use a color like #1f6feb."))


def new_room_token() -> str:
    return secrets.token_urlsafe(12)


def new_callback_token() -> str:
    return uuid.uuid4().hex


class User(AbstractUser):
    class Role(models.TextChoices):
        ADMIN = "admin", _("Administrator")
        COORDINATOR = "coordinator", _("Coordinator")
        VIEWER = "viewer", _("Viewer (read-only)")

    role = models.CharField(_("Role"), max_length=20, choices=Role.choices, default=Role.COORDINATOR)

    @property
    def is_admin_role(self) -> bool:
        return self.is_superuser or self.role == self.Role.ADMIN

    @property
    def is_viewer(self) -> bool:
        """Read-only staff: sees what a coordinator sees, may only start a class by hand."""
        return self.role == self.Role.VIEWER and not self.is_superuser

    def display_name(self) -> str:
        return self.get_full_name() or self.username


class SiteSettings(models.Model):
    """Single row holding every setting an administrator can change at runtime."""

    class Language(models.TextChoices):
        EN = "en", "English"
        FA = "fa", "فارسی"

    class Calendar(models.TextChoices):
        GREGORIAN = "gregorian", _("Gregorian")
        JALALI = "jalali", _("Jalali (Persian)")

    class Checksum(models.TextChoices):
        SHA256 = "sha256", "SHA-256"
        SHA1 = "sha1", "SHA-1"
        SHA512 = "sha512", "SHA-512"

    # Branding
    title = models.CharField(_("Platform title"), max_length=80, default="STP Online Class")
    tagline = models.CharField(_("Tagline"), max_length=160, blank=True)
    logo = models.ImageField(_("Logo"), upload_to="branding/", blank=True)
    primary_color = models.CharField(
        _("Primary color"), max_length=7, default="#1f6feb", validators=[hex_color]
    )
    language = models.CharField(_("Language"), max_length=5, choices=Language.choices, default="en")
    calendar = models.CharField(_("Calendar"), max_length=12, choices=Calendar.choices, default="gregorian")
    timezone = models.CharField(_("Time zone"), max_length=64, default="Asia/Tehran")
    public_url = models.URLField(
        _("Public URL of this panel"),
        blank=True,
        help_text=_("Used for class links and for the callback BBB sends when a meeting ends."),
    )

    # BBB connection
    bbb_url = models.CharField(
        _("BBB server URL"), max_length=255, blank=True, help_text=_("Example: https://bbb.example.com/bigbluebutton/")
    )
    bbb_secret_enc = models.TextField(blank=True)
    bbb_checksum = models.CharField(
        _("Checksum algorithm"), max_length=8, choices=Checksum.choices, default="sha256"
    )
    bbb_timeout = models.PositiveSmallIntegerField(_("API timeout (seconds)"), default=10)

    # Class windows
    join_buffer_before = models.PositiveSmallIntegerField(
        _("Open access minutes before start"), default=10, validators=[MinValueValidator(0)]
    )
    join_buffer_after = models.PositiveSmallIntegerField(
        _("Keep access minutes after end"), default=10, validators=[MinValueValidator(0)]
    )
    timeup_notice = models.BooleanField(_("Send a time-up notice in the room when class time ends"), default=True)
    min_held_minutes = models.PositiveSmallIntegerField(
        _("Minimum minutes for a session to count as held"), default=10
    )
    absence_wait_minutes = models.PositiveSmallIntegerField(
        _("Earliest minute to record a student absence"),
        default=0,
        help_text=_("0 = the instructor can record a student absence at any time. Above 0: not before this many minutes after the scheduled start."),
    )
    auto_absence_minutes = models.PositiveSmallIntegerField(
        _("Record a student absence automatically after (minutes)"),
        default=20,
        help_text=_("If the instructor leaves without choosing a final status and the student never joined, the class is recorded as "
                    "a student absence (orange) once this many minutes have passed since the scheduled start. 0 = never automatic."),
    )
    strict_status_rules = models.BooleanField(
        _("Check the instructor's final status against the facts"),
        default=False,
        help_text=_("Off = the instructor's choice is final. On = a class can only be recorded as held if both people joined for at "
                    "least the minimum minutes, and as a student absence only if the student never joined."),
    )
    biweekly_final_sessions = models.PositiveSmallIntegerField(
        _("Final sessions scheduled every other week"),
        default=0,
        help_text=_("0 = off. With 3, a 20-session course runs weekly for sessions 1-17 and every other week for sessions 18-20. "
                    "Applies to weekly classes; it counts the sessions still to be held, so extra sessions and corrections move it."),
    )
    students_wait_for_instructor = models.BooleanField(
        _("Students wait until the instructor has joined"),
        default=True,
        help_text=_("When on, the student sees a waiting page and enters the class automatically once the instructor is in."),
    )

    # Defaults for new rooms
    default_duration = models.PositiveSmallIntegerField(_("Default class duration (minutes)"), default=60)
    default_sessions = models.PositiveSmallIntegerField(_("Default number of sessions"), default=10)
    default_record = models.BooleanField(_("Record classes by default"), default=True)
    default_mute_on_join = models.BooleanField(_("Mute users when they join"), default=True)
    max_participants = models.PositiveSmallIntegerField(
        _("Maximum participants per class"),
        default=3,
        help_text=_("Instructor + student + one spare seat for a coordinator. 0 means unlimited."),
    )
    welcome_message = models.CharField(_("Welcome message"), max_length=300, blank=True)
    default_presentation_url = models.URLField(
        _("Default presentation URL"), blank=True, help_text=_("A PDF/office file BBB can download, shown in every new class.")
    )

    # Retention & sharing
    auto_delete_recordings = models.BooleanField(_("Delete recordings automatically"), default=True)
    recording_retention_days = models.PositiveSmallIntegerField(_("Keep recordings for (days)"), default=60)
    auto_delete_rooms = models.BooleanField(_("Delete finished rooms automatically"), default=False)
    room_retention_days = models.PositiveSmallIntegerField(
        _("Delete finished rooms after (days)"), default=60
    )
    share_default_days = models.PositiveSmallIntegerField(
        _("Public recording links expire after (days)"), default=30, help_text=_("0 means never.")
    )
    renewal_threshold = models.PositiveSmallIntegerField(
        _("Flag rooms with this many sessions left or fewer"), default=2
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Site settings")

    def __str__(self):
        return "Site settings"

    @classmethod
    def load(cls) -> "SiteSettings":
        import os

        defaults = {
            "language": os.environ.get("DEFAULT_LANGUAGE", "en") if os.environ.get("DEFAULT_LANGUAGE", "en") in ("en", "fa") else "en",
            "calendar": os.environ.get("DEFAULT_CALENDAR", "gregorian")
            if os.environ.get("DEFAULT_CALENDAR", "gregorian") in ("gregorian", "jalali")
            else "gregorian",
            "timezone": os.environ.get("DEFAULT_TIMEZONE", "Asia/Tehran"),
            "bbb_url": os.environ.get("BBB_URL", ""),
            "bbb_secret_enc": crypto.encrypt(os.environ.get("BBB_SECRET", "")),
        }
        obj, _created = cls.objects.get_or_create(pk=1, defaults=defaults)
        return obj

    @property
    def tz(self):
        return get_tz(self.timezone)

    @property
    def bbb_secret(self) -> str:
        return crypto.decrypt(self.bbb_secret_enc)

    @bbb_secret.setter
    def bbb_secret(self, value: str) -> None:
        self.bbb_secret_enc = crypto.encrypt(value)

    @property
    def bbb_configured(self) -> bool:
        return bool(self.bbb_url and self.bbb_secret)

    @property
    def base_url(self) -> str:
        from django.conf import settings

        return (self.public_url or settings.PUBLIC_URL).rstrip("/")


class Instructor(models.Model):
    name = models.CharField(_("Name"), max_length=120)
    mobile = models.CharField(_("Mobile number"), max_length=32, blank=True)
    notes = models.TextField(_("Notes"), blank=True)
    is_active = models.BooleanField(_("Active"), default=True)
    code_hash = models.CharField(max_length=64, unique=True, editable=False)
    code_rotated_at = models.DateTimeField(null=True, blank=True, editable=False)
    code_enc = models.CharField(max_length=300, blank=True, default="", editable=False)  # encrypted copy, so coordinators can view/copy it
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def code_plain(self) -> str:
        """The current access code, or "" for codes created before codes were stored encrypted."""
        return crypto.decrypt(self.code_enc)

    def regenerate_code(self) -> str:
        """Create a fresh access code, store only its hash and return the plain code (shown once)."""
        while True:
            code = crypto.generate_code()
            digest = crypto.hash_code(code)
            if not Instructor.objects.filter(code_hash=digest).exists():
                break
        self.code_hash = digest
        self.code_enc = crypto.encrypt(code)
        self.code_rotated_at = timezone.now()
        return code

    @classmethod
    def create_with_code(cls, **fields):
        obj = cls(**fields)
        code = obj.regenerate_code()
        obj.save()
        return obj, code

    @classmethod
    def find_by_code(cls, code: str):
        if not crypto.normalize_code(code):
            return None
        return cls.objects.filter(code_hash=crypto.hash_code(code)).first()


def _held_subquery():
    return (
        Session.objects.filter(room=OuterRef("pk"), outcome=Session.Outcome.HELD)
        .order_by()
        .values("room")
        .annotate(c=Count("pk"))
        .values("c")
    )


def _adjust_subquery():
    return (
        SessionAdjustment.objects.filter(room=OuterRef("pk"))
        .order_by()
        .values("room")
        .annotate(s=Sum("delta"))
        .values("s")
    )


class RoomQuerySet(models.QuerySet):
    def with_usage(self):
        """Annotate used / remaining sessions: held sessions plus coordinator adjustments."""
        return self.annotate(
            held_count=Coalesce(Subquery(_held_subquery(), output_field=IntegerField()), 0),
            adjust_total=Coalesce(Subquery(_adjust_subquery(), output_field=IntegerField()), 0),
        ).annotate(
            used=F("held_count") + F("adjust_total"),
            remaining=F("sessions_total") - F("held_count") - F("adjust_total"),
        )


class Room(models.Model):
    class Frequency(models.TextChoices):
        DAILY = "daily", _("Daily")
        WEEKLY = "weekly", _("Weekly")
        MONTHLY = "monthly", _("Monthly")

    token = models.CharField(max_length=32, unique=True, default=new_room_token, editable=False)
    # Read-only progress page for the student; empty = sharing is off.
    progress_token = models.CharField(max_length=32, unique=True, null=True, blank=True, editable=False)
    instructor = models.ForeignKey(Instructor, on_delete=models.PROTECT, related_name="rooms", verbose_name=_("Instructor"))
    student_name = models.CharField(_("Student full name"), max_length=120)
    student_mobile = models.CharField(_("Student mobile number"), max_length=32, blank=True)
    description = models.TextField(_("Description"), blank=True)
    is_active = models.BooleanField(_("Class enabled"), default=True)
    archived_at = models.DateTimeField(null=True, blank=True)

    sessions_total = models.PositiveSmallIntegerField(_("Number of sessions"), default=10)
    start_date = models.DateField(_("Start date"))
    start_time = models.TimeField(_("Start time"))
    frequency = models.CharField(_("Frequency"), max_length=10, choices=Frequency.choices, default="weekly")
    interval = models.PositiveSmallIntegerField(
        _("Repeat every"), default=1, validators=[MinValueValidator(1)], help_text=_("1 = every week/day/month, 2 = every other one, ...")
    )
    weekdays = models.CharField(_("Days of the week"), max_length=20, blank=True)
    duration_minutes = models.PositiveSmallIntegerField(_("Class duration (minutes)"), default=60)
    record = models.BooleanField(_("Record this class"), default=True)
    mute_on_join = models.BooleanField(_("Mute users when they join"), default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = RoomQuerySet.as_manager()

    class Meta:
        ordering = ["instructor__name", "student_name"]
        indexes = [models.Index(fields=["is_active", "archived_at"])]

    def __str__(self):
        return f"{self.student_name} / {self.instructor.name}"

    @property
    def weekday_list(self) -> list[int]:
        return [int(x) for x in self.weekdays.split(",") if x.strip().isdigit()]

    @weekday_list.setter
    def weekday_list(self, values):
        self.weekdays = ",".join(str(int(v)) for v in sorted({int(v) for v in values}))

    def weekday_labels(self) -> str:
        if self.frequency != self.Frequency.WEEKLY:
            return ""
        return ", ".join(str(WEEKDAY_NAMES[d]) for d, _label in WEEKDAYS if d in self.weekday_list)

    def link_path(self) -> str:
        return f"/c/{self.token}/"

    def progress_path(self) -> str:
        return f"/p/{self.progress_token}/" if self.progress_token else ""

    def state(self, remaining: int | None = None) -> str:
        if self.archived_at:
            return "archived"
        if not self.is_active:
            return "disabled"
        if remaining is not None and remaining <= 0:
            return "exhausted"
        return "active"


class CompletionReason(models.Model):
    """A final status for a class (shown with a colour). Administrators can add their own; three are built in."""

    class Color(models.TextChoices):
        GREEN = "green", _("Green")
        ORANGE = "orange", _("Orange")
        RED = "red", _("Red")
        GRAY = "gray", _("Gray")

    HELD = "held"
    STUDENT_ABSENT = "student_absent"
    PRIOR_NOTICE = "prior_notice"
    CANCELLED = "cancelled"
    # Built-in statuses: code -> default field values. Their behaviour cannot be switched off in the settings.
    BUILTIN = {
        HELD: dict(name="Class held", name_fa="کلاس برگزار شد", color="green", counts_as_held=True,
                   instructor_selectable=True, is_skip=False, position=10),
        STUDENT_ABSENT: dict(name="Class not held due to student absence", name_fa="کلاس به دلیل غیبت دانشجو برگزار نشد", color="orange",
                             counts_as_held=False, instructor_selectable=True, is_skip=False, position=20),
        PRIOR_NOTICE: dict(name="Absent with prior notice", name_fa="غیبت با اطلاع قبلی", color="red",
                           counts_as_held=False, instructor_selectable=False, is_skip=True, position=30),
        CANCELLED: dict(name="Class cancelled", name_fa="کلاس لغو شد", color="gray",
                        counts_as_held=False, instructor_selectable=False, is_skip=True, position=40),
    }

    code = models.CharField(max_length=30, unique=True, null=True, blank=True, editable=False)
    name = models.CharField(_("Name"), max_length=80)
    name_fa = models.CharField(_("Name (Persian)"), max_length=80, blank=True)
    color = models.CharField(_("Color"), max_length=10, choices=Color.choices, default="gray")
    counts_as_held = models.BooleanField(
        _("Counts as a held session"), default=False, help_text=_("The class uses up one session of the quota.")
    )
    instructor_selectable = models.BooleanField(_("The instructor can choose this status"), default=True)
    is_skip = models.BooleanField(
        _("Coordinator skip (no class takes place)"), default=False,
        help_text=_("Used when a coordinator cancels an upcoming class. It never uses up the quota."),
    )
    is_active = models.BooleanField(_("Active"), default=True)
    position = models.PositiveSmallIntegerField(_("Order"), default=100)

    class Meta:
        ordering = ["position", "pk"]

    def __str__(self):
        return self.name

    @property
    def is_builtin(self) -> bool:
        return bool(self.code)

    def label(self) -> str:
        lang = translation.get_language() or "en"
        return self.name_fa if lang.startswith("fa") and self.name_fa else self.name

    @classmethod
    def builtin(cls, code: str) -> "CompletionReason":
        obj, _created = cls.objects.get_or_create(code=code, defaults=dict(cls.BUILTIN[code]))
        return obj


class Session(models.Model):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", _("Scheduled")
        RUNNING = "running", _("Running")
        ENDED = "ended", _("Ended")
        SKIPPED = "skipped", _("Skipped")
        CANCELLED = "cancelled", _("Cancelled")

    class Outcome(models.TextChoices):
        PENDING = "", _("Pending")
        HELD = "held", _("Held")
        INCOMPLETE = "incomplete", _("Ended too early")
        NO_SHOW_STUDENT = "no_show_student", _("Student absent")
        NO_SHOW_INSTRUCTOR = "no_show_instructor", _("Instructor absent")
        NO_SHOW_BOTH = "no_show_both", _("Nobody joined")
        SKIPPED = "skipped", _("Skipped")
        CANCELLED = "cancelled", _("Cancelled")
        NOT_HELD = "not_held", _("Not held")

    class Kind(models.TextChoices):
        REGULAR = "regular", _("Regular")
        EXTRA = "extra", _("Extra / make-up")

    room = models.ForeignKey(Room, null=True, blank=True, on_delete=models.SET_NULL, related_name="sessions")
    instructor = models.ForeignKey(Instructor, null=True, blank=True, on_delete=models.SET_NULL, related_name="sessions")
    # Snapshots so reports survive room/instructor deletion.
    room_name = models.CharField(max_length=160, blank=True)
    student_name = models.CharField(max_length=120, blank=True)
    instructor_name = models.CharField(max_length=120, blank=True)

    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.REGULAR)
    scheduled_start = models.DateTimeField()
    duration_minutes = models.PositiveSmallIntegerField(default=60)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SCHEDULED)
    outcome = models.CharField(max_length=20, choices=Outcome.choices, blank=True, default="")
    meeting_id = models.CharField(max_length=100, unique=True)
    callback_token = models.CharField(max_length=40, default=new_callback_token, editable=False)
    record = models.BooleanField(default=True)

    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    instructor_joined_at = models.DateTimeField(null=True, blank=True)
    student_joined_at = models.DateTimeField(null=True, blank=True)
    actual_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    timeup_sent = models.BooleanField(default=False)
    note = models.CharField(max_length=200, blank=True)

    # Final status chosen by the instructor / coordinator (see CompletionReason). The label and colour are
    # copied so reports keep working if the status is renamed or deleted.
    completion = models.ForeignKey(CompletionReason, null=True, blank=True, on_delete=models.SET_NULL, related_name="sessions")
    completion_label = models.CharField(max_length=120, blank=True)
    completion_color = models.CharField(max_length=10, blank=True)
    completion_by = models.CharField(max_length=150, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    completion_note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-scheduled_start"]
        constraints = [models.UniqueConstraint(fields=["room", "scheduled_start"], name="uniq_room_occurrence")]
        indexes = [
            models.Index(fields=["room", "scheduled_start"]),
            models.Index(fields=["outcome", "scheduled_start"]),
            models.Index(fields=["status"]),
        ]

    def __str__(self):
        return f"{self.room_name} @ {self.scheduled_start:%Y-%m-%d %H:%M}"

    @property
    def scheduled_end(self):
        return self.scheduled_start + timedelta(minutes=self.duration_minutes)

    @property
    def completion_text(self) -> str:
        if self.completion_id and self.completion is not None:
            return self.completion.label()
        return self.completion_label

    @property
    def completion_tone(self) -> str:
        if self.completion_id and self.completion is not None:
            return self.completion.color
        return self.completion_color

    @property
    def status_badge(self) -> str:
        """Badge class for panel lists: the final status colour, else a colour implied by the facts so far."""
        if self.completion_text:
            return self.completion_tone or "muted"
        if self.outcome == self.Outcome.HELD:
            return "ok"
        if self.status == self.Status.RUNNING:
            return "run"
        if self.status == self.Status.ENDED:
            return "orange" if self.outcome == self.Outcome.NO_SHOW_STUDENT else "bad"
        return "muted"

    @property
    def display_tone(self) -> str:
        """Colour for badges: the final status colour, else the one the outcome implies."""
        return self.completion_tone or {"held": "green", "no_show_student": "orange", "skipped": "red"}.get(self.outcome, "")

    @property
    def awaiting_completion(self) -> bool:
        """An ended class the instructor attended and has not yet given a final status."""
        return bool(
            self.status == self.Status.ENDED and not self.completion_id and not self.completion_label
            and self.instructor_joined_at
            and self.outcome in (self.Outcome.HELD, self.Outcome.INCOMPLETE, self.Outcome.NO_SHOW_STUDENT)
        )


class SessionAdjustment(models.Model):
    """Manual correction to a room's used-session count (make-up lesson, counted no-show, ...)."""

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="adjustments")
    delta = models.SmallIntegerField(
        _("Sessions to add to the used count"), help_text=_("Use a negative number to give sessions back.")
    )
    reason = models.CharField(_("Reason"), max_length=200)
    user = models.ForeignKey("stp.User", null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Recording(models.Model):
    bbb_record_id = models.CharField(max_length=100, unique=True)
    meeting_id = models.CharField(max_length=100, db_index=True)
    room = models.ForeignKey(Room, null=True, blank=True, on_delete=models.SET_NULL, related_name="recordings")
    session = models.ForeignKey(Session, null=True, blank=True, on_delete=models.SET_NULL, related_name="recordings")
    instructor = models.ForeignKey(Instructor, null=True, blank=True, on_delete=models.SET_NULL, related_name="recordings")
    room_name = models.CharField(max_length=160, blank=True)
    instructor_name = models.CharField(max_length=120, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    duration_minutes = models.PositiveIntegerField(default=0)
    size_bytes = models.BigIntegerField(default=0)
    playback_url = models.URLField(max_length=500, blank=True)
    # "published" here means *shared via the panel*; unpublished recordings are only visible to staff.
    published = models.BooleanField(default=False)
    share_token = models.CharField(max_length=32, unique=True, null=True, blank=True)
    share_expires_at = models.DateTimeField(null=True, blank=True)
    synced_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-started_at", "-created_at"]

    def share_active(self, now=None) -> bool:
        now = now or timezone.now()
        return bool(
            self.published and self.share_token and (self.share_expires_at is None or self.share_expires_at > now)
        )


class AuditLog(models.Model):
    user = models.ForeignKey("stp.User", null=True, blank=True, on_delete=models.SET_NULL)
    username = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=60)
    target = models.CharField(max_length=200, blank=True)
    detail = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["-created_at"])]
