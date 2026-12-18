"""Ask Komga to scan its Comics library when Kapowarr has imported comics.

Komga cannot watch the NFS share and Kapowarr has no usable post-import hook,
so this polls Kapowarr's API. When the download queue is idle and the number
of downloaded issues has changed, it asks Komga to scan the library whose root
holds KOMGA_LIBRARY_PATH.

The filesystem is not watched on purpose: Komga converts CBR to CBZ in place
and deletes the originals, so its own writes would look like new imports.

Kapowarr only accepts its API key as a query parameter, so request URLs carry
the key. Never log a URL or a raw exception; log paths, statuses and class
names only.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 30
# Paused and seeding downloads do not hold back a scan.
BUSY_STATUSES = {"queued", "downloading", "importing"}


def log(message):
    print(message, flush=True)


def env_float(env, name, default):
    try:
        return float(env.get(name, default))
    except ValueError:
        log(f"{name} is not a number, using {default}")
        return float(default)


class RequestFailed(Exception):
    """Carries a log-safe description: never a URL, never a key."""

    def __init__(self, description, status=None):
        super().__init__(description)
        self.description = description
        self.status = status


def request(url, path, method="GET", headers=None):
    """Return (status, parsed JSON body or None). `path` is only for logs."""
    req = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = resp.read()
            status = resp.status
    except urllib.error.HTTPError as e:
        e.close()
        raise RequestFailed(f"{path} returned HTTP {e.code}", status=e.code) from None
    except urllib.error.URLError as e:
        raise RequestFailed(f"{path} not reachable ({type(e.reason).__name__})") from None
    except Exception as e:  # timeouts, resets, anything else from the socket
        raise RequestFailed(f"{path} not reachable ({type(e).__name__})") from None
    if not body:
        return status, None
    try:
        return status, json.loads(body)
    except ValueError:
        raise RequestFailed(f"{path} returned a body that is not JSON") from None


class Syncer:
    def __init__(self, environ=None):
        env = os.environ if environ is None else environ
        self.kapowarr_url = env.get("KAPOWARR_URL", "http://localhost:5656").rstrip("/")
        self.kapowarr_key = env.get("KAPOWARR_API_KEY", "")
        self.komga_url = env.get("KOMGA_URL", "http://komga.media.svc.cluster.local:8080").rstrip("/")
        self.komga_key = env.get("KOMGA_API_KEY", "")
        self.komga_path = env.get("KOMGA_LIBRARY_PATH", "/data/comics").rstrip("/") or "/"
        self.busy_warn = env_float(env, "BUSY_WARN_SECONDS", 1800)

        self.library_id = None
        self.last_count = None
        # Scan once on start: anything imported while this container was down
        # would otherwise be missed.
        self.pending = True
        self.busy_since = None
        self.busy_warned = False
        self.kapowarr_failure = None
        self.komga_failure = None
        self.missing_keys_logged = False

    # Kapowarr

    def kapowarr(self, path):
        query = urllib.parse.urlencode({"api_key": self.kapowarr_key})
        try:
            _, body = request(f"{self.kapowarr_url}{path}?{query}", path)
        except RequestFailed as e:
            if e.status == 401:
                raise RequestFailed("Kapowarr API key rejected") from None
            raise RequestFailed(f"Kapowarr API {e.description}") from None
        if not isinstance(body, dict) or body.get("error") is not None:
            raise RequestFailed(f"Kapowarr API {path} returned an error")
        return body.get("result")

    def kapowarr_state(self):
        """Return (busy, downloaded_issues)."""
        stats = self.kapowarr("/api/volumes/stats")
        count = stats.get("downloaded_issues") if isinstance(stats, dict) else None
        if not isinstance(count, int):
            raise RequestFailed("Kapowarr API /api/volumes/stats has no downloaded_issues")
        queue = self.kapowarr("/api/activity/queue")
        if not isinstance(queue, list):
            raise RequestFailed("Kapowarr API /api/activity/queue is not a list")
        busy = any(isinstance(item, dict) and item.get("status") in BUSY_STATUSES for item in queue)
        return busy, count

    # Komga

    def komga(self, path, method="GET"):
        return request(f"{self.komga_url}{path}", path, method, {"X-API-Key": self.komga_key})

    def resolve_library(self):
        """Komga only shows `root` to admins. The longest matching root wins."""
        _, libraries = self.komga("/api/v1/libraries")
        best = None
        for lib in libraries if isinstance(libraries, list) else []:
            root = lib.get("root") if isinstance(lib, dict) else None
            if not isinstance(root, str):
                continue
            root = root.rstrip("/") or "/"
            prefix = root if root.endswith("/") else root + "/"
            if self.komga_path == root or self.komga_path.startswith(prefix):
                if best is None or len(root) > best[0]:
                    best = (len(root), lib.get("id"))
        if best is None or not best[1]:
            raise RequestFailed(f"no Komga library found whose root contains {self.komga_path}")
        self.library_id = best[1]
        log(f"Komga library for {self.komga_path}: {self.library_id}")

    def trigger_scan(self):
        """A 404 means the library was recreated under a new id: look it up again once."""
        for _ in range(2):
            if not self.library_id:
                self.resolve_library()
            path = f"/api/v1/libraries/{self.library_id}/scan"
            try:
                self.komga(path, method="POST")
            except RequestFailed as e:
                if e.status == 404:
                    self.library_id = None
                    continue
                raise RequestFailed(f"Komga scan request {e.description}") from None
            log(f"Komga scan requested for library {self.library_id}")
            return
        raise RequestFailed(f"Komga library for {self.komga_path} still returns 404")

    # Loop

    def track_busy(self, busy, now):
        if busy:
            if self.busy_since is None:
                self.busy_since = now
            if not self.busy_warned and now - self.busy_since >= self.busy_warn:
                minutes = int((now - self.busy_since) // 60)
                log(f"Kapowarr queue busy for {minutes} min, Komga scans held")
                self.busy_warned = True
            return
        if self.busy_warned:
            minutes = int((now - self.busy_since) // 60)
            log(f"Kapowarr queue idle again after {minutes} min, Komga scans resume")
        self.busy_since = None
        self.busy_warned = False

    def poll(self, now=None):
        now = time.monotonic() if now is None else now
        if not self.kapowarr_key or not self.komga_key:
            if not self.missing_keys_logged:
                missing = [n for n, v in (("KAPOWARR_API_KEY", self.kapowarr_key), ("KOMGA_API_KEY", self.komga_key)) if not v]
                log(f"{' and '.join(missing)} not set, Komga scans disabled")
                self.missing_keys_logged = True
            return

        try:
            busy, count = self.kapowarr_state()
        except RequestFailed as e:
            # Logged once per outage, so scans never stop without a trace.
            if self.kapowarr_failure != e.description:
                log(f"{e.description}, Komga scans paused until it recovers")
                self.kapowarr_failure = e.description
            return
        if self.kapowarr_failure is not None:
            log("Kapowarr API readable again")
            self.kapowarr_failure = None

        # A queue stuck in "downloading" (Kapowarr #375) holds scans for ever;
        # track_busy logs one line per stretch for the Loki alert to match.
        self.track_busy(busy, now)
        if busy or (count == self.last_count and not self.pending):
            return

        try:
            self.trigger_scan()
        except RequestFailed as e:
            if self.komga_failure != e.description:
                log(f"{e.description}, retrying later")
                self.komga_failure = e.description
            return
        if self.komga_failure is not None:
            log("Komga reachable again")
            self.komga_failure = None
        self.last_count = count
        self.pending = False


def main():
    interval = env_float(os.environ, "POLL_INTERVAL_SECONDS", 60)
    run_once = bool(os.environ.get("RUN_ONCE"))
    syncer = Syncer()
    while True:
        try:
            syncer.poll()
        except Exception as e:  # never crash-loop; the class name is log-safe
            log(f"unexpected error in poll ({type(e).__name__}), retrying later")
        if run_once:
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
