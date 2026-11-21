"""Minimal BigBlueButton API client (checksum signing + the handful of calls this panel needs)."""
import hashlib
import logging
from urllib.parse import quote, urlencode

import requests
from defusedxml import ElementTree

log = logging.getLogger(__name__)


class BBBError(Exception):
    def __init__(self, message: str, key: str = ""):
        super().__init__(message)
        self.key = key
        self.message = message


class BBBNotConfigured(BBBError):
    pass


def normalize_base_url(url: str) -> str:
    """Accept https://host, https://host/bigbluebutton or .../bigbluebutton/api and return .../bigbluebutton."""
    url = (url or "").strip().rstrip("/")
    if url.endswith("/api"):
        url = url[: -len("/api")]
    if not url.endswith("/bigbluebutton"):
        url += "/bigbluebutton"
    return url


def _quote(value, safe="", encoding=None, errors=None):
    return quote(str(value), safe="~", encoding=encoding or "utf-8", errors=errors or "strict")


def build_query(params: dict) -> str:
    clean = {k: (("true" if v else "false") if isinstance(v, bool) else v) for k, v in params.items() if v is not None}
    return urlencode(clean, quote_via=_quote)


class BBBClient:
    def __init__(self, url: str, secret: str, algorithm: str = "sha256", timeout: int = 10, session=None):
        if not url or not secret:
            raise BBBNotConfigured("The BBB server URL and secret are not configured.")
        if algorithm not in ("sha1", "sha256", "sha512"):
            raise ValueError("Unsupported checksum algorithm")
        self.base = normalize_base_url(url)
        self.secret = secret
        self.algorithm = algorithm
        self.timeout = timeout
        self.http = session or requests.Session()

    # -- signing ---------------------------------------------------------
    def checksum(self, call: str, query: str) -> str:
        return hashlib.new(self.algorithm, f"{call}{query}{self.secret}".encode()).hexdigest()

    def signed_url(self, call: str, params: dict | None = None) -> str:
        query = build_query(params or {})
        digest = self.checksum(call, query)
        joined = f"{query}&checksum={digest}" if query else f"checksum={digest}"
        return f"{self.base}/api/{call}?{joined}"

    # -- transport -------------------------------------------------------
    def _call(self, call: str, params: dict | None = None, body: str | None = None):
        url = self.signed_url(call, params)
        try:
            if body is not None:
                resp = self.http.post(url, data=body.encode(), headers={"Content-Type": "application/xml"}, timeout=self.timeout)
            else:
                resp = self.http.get(url, timeout=self.timeout)
        except requests.RequestException as exc:
            raise BBBError(f"Cannot reach the BBB server: {exc.__class__.__name__}", "unreachable") from exc
        try:
            root = ElementTree.fromstring(resp.content)
        except Exception as exc:
            raise BBBError(f"Unexpected response from BBB (HTTP {resp.status_code}).", "badresponse") from exc
        if (root.findtext("returncode") or "").upper() != "SUCCESS":
            raise BBBError(root.findtext("message") or "BBB returned an error.", root.findtext("messageKey") or "")
        return root

    # -- calls -----------------------------------------------------------
    def server_version(self) -> str:
        """Unauthenticated: confirms the URL points at a BBB server."""
        try:
            resp = self.http.get(f"{self.base}/api", timeout=self.timeout)
            root = ElementTree.fromstring(resp.content)
        except Exception as exc:
            raise BBBError("The URL does not look like a BBB server.", "badurl") from exc
        return root.findtext("version") or ""

    def get_meetings(self) -> list[str]:
        """Authenticated call used by the connection test; also proves the secret is right."""
        try:
            root = self._call("getMeetings")
        except BBBError as exc:
            if exc.key == "noMeetings":
                return []
            raise
        return [m.findtext("meetingID") or "" for m in root.iter("meeting")]

    def create(self, meeting_id: str, name: str, *, duration: int | None = None, record: bool = True,
               mute_on_start: bool = True, max_participants: int = 0, logout_url: str = "",
               welcome: str = "", end_callback_url: str = "", presentation_url: str = "",
               expire_if_no_user_minutes: int = 15, expire_when_empty_minutes: int = 10) -> dict:
        params = {
            "meetingID": meeting_id,
            "name": name[:100],
            "record": record,
            "autoStartRecording": record,
            "allowStartStopRecording": not record,
            "muteOnStart": mute_on_start,
            "duration": duration,
            "maxParticipants": max_participants or None,
            "logoutURL": logout_url or None,
            "welcome": welcome or None,
            "endWhenNoModerator": False,  # an instructor who drops out must be able to come back
            "meetingExpireIfNoUserJoinedInMinutes": expire_if_no_user_minutes,
            "meetingExpireWhenLastUserLeftInMinutes": expire_when_empty_minutes,
            "meta_endCallbackUrl": end_callback_url or None,
        }
        body = None
        if presentation_url:
            body = (
                "<modules><module name=\"presentation\"><document url=\""
                + presentation_url.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
                + "\" /></module></modules>"
            )
        root = self._call("create", params, body)
        return {
            "internal_id": root.findtext("internalMeetingID") or "",
            "already_exists": (root.findtext("messageKey") or "") == "duplicateWarning",
        }

    def join_url(self, meeting_id: str, full_name: str, role: str, user_id: str, redirect: bool = True) -> str:
        if role not in ("MODERATOR", "VIEWER"):
            raise ValueError("role must be MODERATOR or VIEWER")
        return self.signed_url(
            "join",
            {"meetingID": meeting_id, "fullName": full_name, "role": role, "userID": user_id, "redirect": redirect},
        )

    def meeting_info(self, meeting_id: str) -> dict | None:
        """Return running meeting details, or None when BBB no longer knows the meeting."""
        try:
            root = self._call("getMeetingInfo", {"meetingID": meeting_id})
        except BBBError as exc:
            if exc.key == "notFound":
                return None
            raise
        attendees = [
            {"user_id": a.findtext("userID") or "", "role": a.findtext("role") or "", "name": a.findtext("fullName") or ""}
            for a in root.iter("attendee")
        ]
        return {
            "running": (root.findtext("running") or "").lower() == "true",
            "attendees": attendees,
            "participant_count": int(root.findtext("participantCount") or 0),
        }

    def end(self, meeting_id: str) -> None:
        try:
            self._call("end", {"meetingID": meeting_id})
        except BBBError as exc:
            if exc.key != "notFound":
                raise

    def send_chat_message(self, meeting_id: str, message: str, user_name: str = "System") -> None:
        """BBB 3.x public-chat API. Callers must tolerate failure: not every build exposes it."""
        self._call("sendChatMessage", {"meetingID": meeting_id, "message": message, "userName": user_name})

    def get_recordings(self, meeting_ids: list[str]) -> list[dict]:
        if not meeting_ids:
            return []
        try:
            root = self._call("getRecordings", {"meetingID": ",".join(meeting_ids)})
        except BBBError as exc:
            if exc.key == "noRecordings":
                return []
            raise
        out = []
        for rec in root.iter("recording"):
            playback_url, length = "", 0
            formats = list(rec.iter("format"))
            chosen = next((f for f in formats if (f.findtext("type") or "") == "presentation"), formats[0] if formats else None)
            if chosen is not None:
                playback_url = chosen.findtext("url") or ""
                try:
                    length = int(float(chosen.findtext("length") or 0))
                except ValueError:
                    length = 0
            try:
                size = int(float(rec.findtext("size") or 0))
            except ValueError:
                size = 0
            try:
                start_ms = int(rec.findtext("startTime") or 0)
            except ValueError:
                start_ms = 0
            out.append(
                {
                    "record_id": rec.findtext("recordID") or "",
                    "meeting_id": rec.findtext("meetingID") or "",
                    "started_ms": start_ms,
                    "size": size,
                    "length": length,
                    "playback_url": playback_url,
                    "state": rec.findtext("state") or "",
                }
            )
        return [r for r in out if r["record_id"]]

    def delete_recordings(self, record_ids: list[str]) -> None:
        if not record_ids:
            return
        try:
            self._call("deleteRecordings", {"recordID": ",".join(record_ids)})
        except BBBError as exc:
            if exc.key != "notFound":
                raise


def client_from_settings(site) -> BBBClient:
    if not site.bbb_configured:
        raise BBBNotConfigured("The BBB server URL and secret are not configured. Ask an administrator to set them.")
    return BBBClient(site.bbb_url, site.bbb_secret, site.bbb_checksum, site.bbb_timeout)
