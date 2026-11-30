# STP-Online-Class-BBB

A small, private platform for **one-on-one online classes** on top of [BigBlueButton](https://bigbluebutton.org/).
It talks to BBB only through the public API (URL + shared secret) and has its own PostgreSQL database.
Built for a language institute; English and Persian (RTL, optional Jalali calendar) UI, no external CDN assets.

## Roles

| Role | Account? | What they do |
|---|---|---|
| **Admin** | yes | BBB URL/secret, branding, users, access window, retention, audit log, everything a coordinator can do |
| **Coordinator** | yes | Instructors, class rooms, recordings (publish/unpublish/delete), reports |
| **Viewer** | yes | Read-only: sees the same pages as a coordinator (dashboard, classes, instructors, recordings, reports) but cannot change anything. The only action allowed is **Start class now**; recordings can be opened but not published or deleted. Instructor access codes are hidden. Enforced on the server (403), not just by hiding buttons |
| **Instructor** | no | Personal random access code (`XXXX-XXXX-XXXX-XXXX`). Opening a class link and entering the code joins as **moderator**. Code also opens the instructor portal listing their classes. |
| **Student** | no | Opens the class's static link and joins as **viewer** |

## How a class works

* One room per student, with: enabled flag, student name/mobile, description, number of sessions, start date, weekday(s), time, duration (default 60), frequency (daily/weekly/monthly, repeat every N), recording (default on).
* The link opens **10 minutes before start** and closes **10 minutes after the scheduled end** (Admin-only setting). The meeting is created on the first join and the page shows a countdown while closed.
* A "time up" notice is posted in the room chat when class time ends (before the grace period expires); BBB's own `duration` is set so the meeting is closed by BBB too. The scheduler also force-ends overdue meetings.
* **Waiting room:** when *Students wait until the instructor has joined* is on (Settings, default on), a student who opens the link early sees "Waiting for your teacher" and enters automatically once the instructor is in. Nothing is started on BBB before the instructor joins.
* **Class status (final result of every class) - the instructor decides:** the instructor can close a class at any moment with **End class** and chooses how it ended. Coordinators can change any status afterwards; instructors cannot.
  * 🟢 **Class held**: uses one session.
  * 🟠 **Class not held due to student absence**: does not use a session. Allowed at any time (a student may be late because of an internet outage; the instructor judges).
  * 🔴 **Absent with prior notice** and ⚪ **Class cancelled**: two separate buttons for the coordinator on the room page (upcoming sessions). Both skip the slot and never use a session; they are counted in separate report columns.
  * **Automatic orange default:** if the instructor leaves without choosing a status and the student never joined, the class is recorded as 🟠 student absence once *Record a student absence automatically after (minutes)* has passed since the scheduled start (default 20; 0 = never automatic). It never stops the instructor from choosing a status earlier.
  * Optional rules in *Settings → Class access window* (both **off** by default): *Earliest minute to record a student absence* - above 0 an absence cannot be recorded earlier; *Check the instructor's final status against the facts* - held needs both people joined for `min_held_minutes`, absence needs a student who never joined.
  * Admins add their own statuses under *Settings → Class statuses*. Built-in statuses cannot be deleted. Deleting a custom one keeps its name and colour on past classes.
* **Every-other-week finish:** *Settings → Defaults for new classes → Final sessions scheduled every other week* (default 0 = off). With 3 on a 20-session course, sessions 1-17 are weekly and 18, 19, 20 each come two weeks after the previous class. It applies to weekly rooms, counts the sessions still to be held, and the fortnightly rhythm follows the week of the last class that took place. The room's upcoming list, the estimated last session, the class link and the dashboard all follow it.
* **Student progress link:** on the room page a coordinator can create a read-only link `/p/<token>` (progress and class history, no phone number or recordings, `noindex`). Switching it off closes it.
* **Session counting:** a session is *held* when the instructor and student were together for at least `min_held_minutes` (default 10). No-shows and too-short sessions do not use the quota. Coordinators can skip a slot, add extra/make-up sessions and apply ± corrections (each logged).
* When the quota is used up the room refuses new sessions until a coordinator raises the number of sessions.
* **Recordings** are listed only in the panel (Admin/Coordinator). *Publishing* a recording creates a public share link `/r/<token>` (expires after N days, default 30). Recordings are deleted from BBB after N days (default 60); finished rooms can be removed automatically too. Deleting a class or an instructor removes them from every report (the history rows stay in the database).
* **Reports** (Admin/Coordinator, CSV + XLSX export): per-instructor summary (held, absent with notice, student absent, awaiting status, hours), room progress, renewals due, attendance (with status, who set it, note), **instructor payout** (held classes and hours per instructor per month, minutes capped at the planned duration), weekly timetable, recordings. Colours follow the class status.

## Install (Docker Compose)

```bash
git clone <your repo> STP-Online-Class-BBB && cd STP-Online-Class-BBB
cp .env.example .env
# edit .env: DJANGO_SECRET_KEY, POSTGRES_PASSWORD, PUBLIC_URL, ALLOWED_HOSTS
docker compose up -d --build
docker compose logs web | grep -i password   # only if you left ADMIN_PASSWORD empty
```

Services: `db` (Postgres 16), `web` (gunicorn; runs migrations and creates the first admin), `scheduler` (poller: attendance, time-up notice, forced end, missed slots, recording sync, retention).
The web port is bound to `127.0.0.1:8000` by default - put your TLS reverse proxy in front.

Then sign in at `PUBLIC_URL/login/` → **Settings**: enter the BBB URL and secret (`bbb-conf --secret` on the BBB server) and press **Test connection**.

### Reverse proxy (HAProxy example)

```
frontend https_in
    bind :443 ssl crt /etc/haproxy/certs/class.pem
    acl is_class hdr(host) -i class.example.com
    use_backend stp if is_class
backend stp
    server web 127.0.0.1:8000 check
    http-request set-header X-Forwarded-Proto https
```

Use an `https://` `PUBLIC_URL` so secure cookies and HSTS are enabled. `HSTS_SECONDS` (default 30 days; `0` turns it off) controls the header. Raise it only after HTTPS works everywhere.

### Docker registry mirror

If Docker Hub is blocked from your server, set `REGISTRY` in `.env` to a mirror prefix **ending with a slash**, for example `REGISTRY=docker.arvancloud.ir/library/`, then `docker compose build --pull && docker compose up -d`. Leave it empty to use Docker Hub.

### Health check

`/healthz` answers before host validation, so the container health check (`127.0.0.1`) works even when `ALLOWED_HOSTS` lists only your domain. It checks the database and nothing else.

### Upgrading

Run `docker compose exec web python manage.py migrate` (migrations `0003` and `0004` add the class statuses and back-fill history (held → green, student no-show → orange, skipped → red), add the gray *Class cancelled* status and switch the 20-minute rule off). Then `python manage.py makemigrations --check` should report no changes.

### Important: BBB must reach the panel

The end-of-meeting callback (`/hooks/ended/<token>/`) is called **by the BBB server** at `PUBLIC_URL`. If BBB cannot reach it, nothing breaks: the scheduler polls every 30 s and finalises sessions anyway.

## Security notes

* No secrets in the repo; `.env` is git-ignored. The BBB secret is stored **encrypted** (Fernet) - set `FIELD_ENCRYPTION_KEY`, otherwise the key derives from `DJANGO_SECRET_KEY` (rotating it then requires re-entering the secret).
* Instructor codes are stored as HMAC hashes and shown once. Wrong codes are throttled (5 failures / 15 min / IP).
* **Recording privacy is panel-level.** BBB playback URLs are unguessable but not access-controlled by BBB; anyone who has a playback URL can watch it. "Unpublished" means the panel never shows or shares it.
* Student links are static and can be forwarded; `maxParticipants` (default 3) limits damage.

## Things to verify on your BBB (3.0.x) after first deploy

1. The "time-up" chat message (`sendChatMessage`) - best effort; failure is logged and ignored.
2. Who becomes presenter: the API can't set it, so the instructor (moderator) may need to take presenter. Test a real class.
3. What BBB does when the same user ID joins twice (instructor re-joining from a second device).
4. Recording appears in the panel a few minutes after the class ends (BBB processing time).

## Development

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
export DJANGO_DEBUG=1            # SQLite is used when POSTGRES_HOST is unset
python manage.py migrate && python manage.py createcachetable && python manage.py bootstrap_admin
python scripts/compile_messages.py
python manage.py runserver &  python manage.py run_scheduler
python manage.py test stp
```

Translations: `python scripts/extract_messages.py fa` merges new strings into `stp/locale/fa/LC_MESSAGES/django.po`; edit it, then `python scripts/compile_messages.py` (no GNU gettext needed). The Docker build compiles automatically.

## License

MIT - see `LICENSE`. Change it before publishing if you prefer another license.
