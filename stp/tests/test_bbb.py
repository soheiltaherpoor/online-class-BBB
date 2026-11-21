import hashlib

from django.test import SimpleTestCase

from stp.bbb import BBBClient, BBBError, build_query, normalize_base_url


class ChecksumTests(SimpleTestCase):
    def test_signed_url_matches_manual_checksum(self):
        c = BBBClient("https://bbb.example.com", "s3cret", "sha256")
        url = c.signed_url("create", {"name": "Test Meeting", "meetingID": "abc 123", "record": True})
        query = "name=Test%20Meeting&meetingID=abc%20123&record=true"
        expected = hashlib.sha256(f"create{query}s3cret".encode()).hexdigest()
        self.assertEqual(url, f"https://bbb.example.com/bigbluebutton/api/create?{query}&checksum={expected}")

    def test_no_params_uses_checksum_only(self):
        c = BBBClient("https://bbb.example.com/bigbluebutton/", "k", "sha1")
        url = c.signed_url("getMeetings")
        self.assertEqual(url, "https://bbb.example.com/bigbluebutton/api/getMeetings?checksum=" + hashlib.sha1(b"getMeetingsk").hexdigest())

    def test_none_params_dropped_and_unicode_quoted(self):
        q = build_query({"a": None, "fullName": "علی", "x": "a&b"})
        self.assertNotIn("a=", q.split("&")[0] if q.startswith("a=") else "")
        self.assertIn("fullName=%D8%B9%D9%84%DB%8C", q)
        self.assertIn("x=a%26b", q)

    def test_url_normalisation(self):
        for raw in ("https://h", "https://h/", "https://h/bigbluebutton", "https://h/bigbluebutton/", "https://h/bigbluebutton/api"):
            self.assertEqual(normalize_base_url(raw), "https://h/bigbluebutton")

    def test_requires_config_and_valid_role(self):
        with self.assertRaises(BBBError):
            BBBClient("", "x")
        c = BBBClient("https://h", "x")
        with self.assertRaises(ValueError):
            c.join_url("m", "n", "ADMIN", "u")
        self.assertIn("role=VIEWER", c.join_url("m", "n", "VIEWER", "u"))
