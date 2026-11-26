import logging
import signal
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from stp import bbb, services
from stp.models import SiteSettings

log = logging.getLogger("stp.scheduler")


class Command(BaseCommand):
    help = "Background loop: attendance polling, time-up notices, missed-slot records, recording sync, retention."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run every job once and exit (useful for cron/tests).")

    def handle(self, *args, once=False, **opts):
        self._stop = False
        signal.signal(signal.SIGTERM, lambda *a: setattr(self, "_stop", True))
        signal.signal(signal.SIGINT, lambda *a: setattr(self, "_stop", True))
        last = {"missed": 0.0, "recordings": 0.0, "purge": 0.0}
        log.info("scheduler started")
        while not self._stop:
            close_old_connections()
            now_ts = time.monotonic()
            try:
                site = SiteSettings.load()
                n_auto = services.autocomplete_pending(site)
                if n_auto:
                    log.info("recorded %d student absence(s) automatically", n_auto)
                if site.bbb_configured:
                    client = bbb.client_from_settings(site)
                    services.poll_running_sessions(client, site)
                    if once or now_ts - last["recordings"] > 600:
                        services.sync_recordings(client)
                        last["recordings"] = now_ts
                    if once or now_ts - last["purge"] > 3600:
                        stats = services.purge_expired(client, site)
                        if any(stats.values()):
                            log.info("retention removed %s", stats)
                        last["purge"] = now_ts
                if once or now_ts - last["missed"] > 600:
                    n = services.materialize_missed(site)
                    if n:
                        log.info("recorded %d missed slot(s)", n)
                    last["missed"] = now_ts
            except Exception:  # keep the loop alive whatever happens
                log.exception("scheduler tick failed")
            if once:
                break
            for _ in range(30):
                if self._stop:
                    break
                time.sleep(1)
        log.info("scheduler stopped at %s", timezone.now().isoformat())
