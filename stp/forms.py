import re
from datetime import date, time

import jdatetime
from django import forms
from django.contrib.auth import password_validation
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import WEEKDAYS, CompletionReason, Instructor, Room, SiteSettings, User
from .utils import to_latin_digits, to_persian_digits


def _calendar() -> str:
    return SiteSettings.load().calendar


def format_date(value: date) -> str:
    if _calendar() == "jalali":
        j = jdatetime.date.fromgregorian(date=value)
        return j.strftime("%Y/%m/%d")
    return value.isoformat()


class DatePickerWidget(forms.TextInput):
    """Read-only text box that opens the site's calendar picker (Jalali or Gregorian) when clicked."""

    def __init__(self, attrs=None):
        base = {"dir": "ltr", "autocomplete": "off", "readonly": "readonly", "data-picker": "date", "inputmode": "none"}
        super().__init__({**base, **(attrs or {})})

    def get_context(self, name, value, attrs):
        site = SiteSettings.load()
        attrs = {**(attrs or {}), "data-calendar": site.calendar, "data-lang": site.language,
                 "data-today": timezone.now().astimezone(site.tz).date().isoformat()}
        return super().get_context(name, value, attrs)


class TimePickerWidget(forms.TextInput):
    """Read-only text box that opens an hour/minute picker when clicked. Value is HH:MM."""

    def __init__(self, attrs=None):
        base = {"dir": "ltr", "autocomplete": "off", "readonly": "readonly", "data-picker": "time", "inputmode": "none"}
        super().__init__({**base, **(attrs or {})})

    def format_value(self, value):
        if isinstance(value, time):
            value = value.strftime("%H:%M")
        if value in (None, ""):
            return None
        return to_persian_digits(str(value)) if SiteSettings.load().language == "fa" else str(value)

    def get_context(self, name, value, attrs):
        attrs = {**(attrs or {}), "data-lang": SiteSettings.load().language}
        return super().get_context(name, value, attrs)


class LocalTimeField(forms.TimeField):
    """Time of day picked from the time picker; also accepts Persian/Arabic digits."""

    widget = TimePickerWidget

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("input_formats", ["%H:%M", "%H:%M:%S"])
        super().__init__(*args, **kwargs)

    def to_python(self, value):
        if isinstance(value, str):
            value = to_latin_digits(value.strip())
        return super().to_python(value)


class LocalDateField(forms.DateField):
    """Date picked from the calendar picker, following the site calendar: Jalali (1405/08/28) or Gregorian (2026-11-19)."""

    widget = DatePickerWidget

    def widget_attrs(self, widget):
        attrs = super().widget_attrs(widget)
        if not self.required:
            attrs["data-clearable"] = "1"
        return attrs

    def prepare_value(self, value):
        if isinstance(value, date):
            text = format_date(value)
            return to_persian_digits(text) if SiteSettings.load().language == "fa" else text
        return value

    def to_python(self, value):
        value = to_latin_digits((value or "").strip())
        if not value:
            return None
        try:
            if _calendar() == "jalali":
                m = re.fullmatch(r"(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})", value)
                if not m:
                    raise ValueError
                return jdatetime.date(int(m[1]), int(m[2]), int(m[3])).togregorian()
            return date.fromisoformat(value)
        except ValueError:
            hint = "1405/08/28" if _calendar() == "jalali" else "2026-11-19"
            raise forms.ValidationError(_("Enter a valid date, for example %(hint)s."), params={"hint": hint}, code="invalid")


class StyledForm(forms.Form):
    pass


class InstructorForm(forms.ModelForm):
    class Meta:
        model = Instructor
        fields = ["name", "mobile", "notes", "is_active"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}


class RoomForm(forms.ModelForm):
    start_date = LocalDateField(label=_("Start date"))
    start_time = LocalTimeField(label=_("Start time"))
    weekdays = forms.MultipleChoiceField(
        label=_("Days of the week"),
        choices=[(str(k), v) for k, v in WEEKDAYS],
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_("Used for weekly classes."),
    )

    class Meta:
        model = Room
        fields = [
            "instructor", "student_name", "student_mobile", "description", "is_active", "sessions_total",
            "start_date", "start_time", "frequency", "interval", "weekdays", "duration_minutes", "record", "mute_on_join",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["instructor"].queryset = Instructor.objects.filter(is_active=True).order_by("name")
        if self.instance.pk:
            # keep the current instructor selectable even if they were deactivated afterwards
            self.fields["instructor"].queryset = Instructor.objects.filter(is_active=True) | Instructor.objects.filter(pk=self.instance.instructor_id)
            self.initial["weekdays"] = [str(d) for d in self.instance.weekday_list]

    def clean(self):
        data = super().clean()
        if data.get("frequency") == Room.Frequency.WEEKLY and not data.get("weekdays") and data.get("start_date"):
            data["weekdays"] = [str(data["start_date"].weekday())]
        if data.get("duration_minutes") is not None and not (10 <= data["duration_minutes"] <= 480):
            self.add_error("duration_minutes", _("Duration must be between 10 and 480 minutes."))
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.weekday_list = [int(x) for x in self.cleaned_data.get("weekdays", [])]
        if commit:
            obj.save()
        return obj


class AdjustmentForm(forms.Form):
    delta = forms.IntegerField(label=_("Sessions to add to the used count"), min_value=-50, max_value=50,
                               help_text=_("Use a negative number to give sessions back."))
    reason = forms.CharField(label=_("Reason"), max_length=200)

    def clean_delta(self):
        if self.cleaned_data["delta"] == 0:
            raise forms.ValidationError(_("Enter a non-zero number."))
        return self.cleaned_data["delta"]


class ExtraSessionForm(forms.Form):
    date = LocalDateField(label=_("Date"))
    time = LocalTimeField(label=_("Time"))


class SettingsForm(forms.ModelForm):
    bbb_secret_new = forms.CharField(
        label=_("BBB shared secret"), required=False, widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        help_text=_("Leave empty to keep the current secret. Shown nowhere after saving."),
    )
    clear_logo = forms.BooleanField(label=_("Remove the current logo"), required=False)

    class Meta:
        model = SiteSettings
        exclude = ["bbb_secret_enc", "updated_at"]
        widgets = {"primary_color": forms.TextInput(attrs={"type": "color"})}

    def clean_timezone(self):
        from zoneinfo import ZoneInfo

        value = self.cleaned_data["timezone"].strip()
        try:
            ZoneInfo(value)
        except Exception:
            raise forms.ValidationError(_("Unknown time zone. Use a name like Asia/Tehran."))
        return value

    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        if logo and hasattr(logo, "size") and logo.size > 1024 * 1024:
            raise forms.ValidationError(_("The logo must be smaller than 1 MB."))
        return logo

    def save(self, commit=True):
        obj = super().save(commit=False)
        new_secret = self.cleaned_data.get("bbb_secret_new")
        if new_secret:
            obj.bbb_secret = new_secret
        if self.cleaned_data.get("clear_logo") and not self.files.get("logo"):
            obj.logo = ""
        if commit:
            obj.save()
        return obj


class UserCreateForm(forms.ModelForm):
    password = forms.CharField(label=_("Password"), widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    class Meta:
        model = User
        fields = ["username", "first_name", "last_name", "email", "role", "is_active"]

    def clean_password(self):
        pw = self.cleaned_data["password"]
        password_validation.validate_password(pw)
        return pw

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password"])
        user.is_staff = True
        user.is_superuser = user.role == User.Role.ADMIN
        if commit:
            user.save()
        return user


class UserEditForm(forms.ModelForm):
    new_password = forms.CharField(
        label=_("New password"), required=False, widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text=_("Leave empty to keep the current password."),
    )

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email", "role", "is_active"]

    def clean_new_password(self):
        pw = self.cleaned_data["new_password"]
        if pw:
            password_validation.validate_password(pw, self.instance)
        return pw

    def save(self, commit=True):
        user = super().save(commit=False)
        if self.cleaned_data.get("new_password"):
            user.set_password(self.cleaned_data["new_password"])
        user.is_superuser = user.role == User.Role.ADMIN
        if commit:
            user.save()
        return user


class ReportFilterForm(forms.Form):
    date_from = LocalDateField(label=_("From"), required=False)
    date_to = LocalDateField(label=_("To"), required=False)
    instructor = forms.ModelChoiceField(label=_("Instructor"), queryset=Instructor.objects.all(), required=False)


class CompletionReasonForm(forms.ModelForm):
    class Meta:
        model = CompletionReason
        fields = ["name", "name_fa", "color", "counts_as_held", "instructor_selectable", "is_skip", "is_active", "position"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.is_builtin:  # built-in statuses keep their behaviour; only the look can change
            for name in ("counts_as_held", "instructor_selectable", "is_skip", "is_active"):
                self.fields[name].disabled = True

    def clean(self):
        data = super().clean()
        if data.get("counts_as_held") and data.get("is_skip"):
            raise forms.ValidationError(_("A skip status cannot count as a held session."))
        if data.get("is_skip"):
            data["instructor_selectable"] = False  # only coordinators skip a class
        return data
