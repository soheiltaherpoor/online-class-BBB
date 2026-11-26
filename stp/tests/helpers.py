from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from stp.models import Instructor, Room, SiteSettings, User

TEHRAN = ZoneInfo("Asia/Tehran")


class FakeBBB:
    """In-memory stand-in for BBBClient."""

    def __init__(self):
        self.created, self.chat, self.deleted, self.ended = [], [], [], []
        self.meetings, self.recordings = {}, []
        self.fail_chat = False

    def create(self, meeting_id, name, **kw):
        self.created.append((meeting_id, name, kw))
        self.meetings.setdefault(meeting_id, {"attendees": []})
        return {"internal_id": "x", "already_exists": False}

    def join_url(self, meeting_id, full_name, role, user_id, redirect=True):
        return f"https://bbb.test/join?m={meeting_id}&r={role}&u={user_id}&n={full_name}"

    def meeting_info(self, meeting_id):
        m = self.meetings.get(meeting_id)
        if m is None:
            return None
        return {"running": True, "attendees": m["attendees"], "participant_count": len(m["attendees"])}

    def end(self, meeting_id):
        self.ended.append(meeting_id)
        self.meetings.pop(meeting_id, None)

    def send_chat_message(self, meeting_id, message, user_name="System"):
        from stp.bbb import BBBError

        if self.fail_chat:
            raise BBBError("nope", "unsupported")
        self.chat.append((meeting_id, message))

    def get_recordings(self, ids):
        return [r for r in self.recordings if r["meeting_id"] in ids]

    def delete_recordings(self, ids):
        self.deleted.extend(ids)

    def get_meetings(self):
        return list(self.meetings)

    def server_version(self):
        return "3.0.0"


def configure_site(**extra):
    site = SiteSettings.load()
    site.timezone = "Asia/Tehran"
    site.bbb_url = "https://bbb.test/bigbluebutton/"
    site.bbb_secret = "secret"
    site.language = "en"
    site.students_wait_for_instructor = False  # most tests let people join in any order; the waiting-room tests switch it on
    for k, v in extra.items():
        setattr(site, k, v)
    site.save()
    return site


def make_instructor(name="Ms Rahimi"):
    ins, code = Instructor.create_with_code(name=name)
    return ins, code


def make_room(instructor, **kw):
    defaults = dict(
        student_name="Ali Karimi", student_mobile="09120000000", sessions_total=10,
        start_date=date(2026, 11, 21), start_time=time(10, 0), frequency="weekly", duration_minutes=60,
    )
    defaults.update(kw)
    weekdays = defaults.pop("weekday_list", [5])
    room = Room(instructor=instructor, **defaults)
    room.weekday_list = weekdays
    room.save()
    return room


def local(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=TEHRAN)


def make_user(username="coord", role=User.Role.COORDINATOR, password="correct-horse-battery-1"):
    return User.objects.create_user(username=username, password=password, role=role, is_staff=True, is_superuser=role == User.Role.ADMIN)
