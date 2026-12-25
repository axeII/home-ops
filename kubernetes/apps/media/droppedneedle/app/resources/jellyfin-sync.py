"""Tell Jellyfin about albums DroppedNeedle has added, changed or removed.

DroppedNeedle has no "album imported" webhook and Jellyfin cannot watch the
NFS share, so this polls the library folder. An album is announced with
POST /Library/Media/Updated once nothing in it has changed for QUIET_SECONDS.

Jellyfin only holds an accepted path in memory for a minute before it refreshes,
so every album is announced a second time after CONFIRM_SECONDS. STATE_FILE is
updated after that second time, so an outage or a restart on either side loses
nothing, and a restart does not announce the whole library again.

Paths go to Jellyfin as they are here: both pods mount the export at /media.
"""

import hashlib
import json
import os
import signal
import sys
import time
import urllib.error
import urllib.request

TIMEOUT = 30
AUDIO = {
    ".aac", ".aif", ".aiff", ".alac", ".ape", ".dsf", ".flac", ".m4a",
    ".mp3", ".mpc", ".oga", ".ogg", ".opus", ".wav", ".wma", ".wv",
}
# Artist/Album. Disc folders below an album count as part of it.
ALBUM_DEPTH = 2


def log(message):
    print(message, flush=True)


def env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        log(f"{name} is not a number, using {default}")
        return float(default)


class AnnounceFailed(Exception):
    """Carries a log-safe description: never the key or a raw exception."""


class AlbumRefused(AnnounceFailed):
    """Jellyfin answered, but would not take this one path."""


def scan(root):
    """Return {album folder: fingerprint} for every folder that holds audio.

    Raises OSError when anything cannot be read, so that a NAS hiccup is never
    mistaken for removed albums. Hidden entries are skipped: DroppedNeedle
    stages files under dot names and keeps its recycle bin in .recycle.
    """
    albums = {}
    stack = [()]
    while stack:
        parts = stack.pop()
        folder = os.path.join(root, *parts)
        files = []
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append((*parts, entry.name))
                elif entry.is_file(follow_symlinks=False):
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # renamed since the listing; the next poll settles it
                    path = "/".join((*parts, entry.name))
                    files.append((path, info.st_size, info.st_mtime_ns))
        album = albums.setdefault("/".join(parts[:ALBUM_DEPTH]), [])
        album.extend(files)
    return {
        key: hashlib.sha256(json.dumps(sorted(files)).encode()).hexdigest()
        for key, files in albums.items()
        if any(os.path.splitext(name)[1].lower() in AUDIO for name, _, _ in files)
    }


class Syncer:
    def __init__(self, root, state_file, url, key, quiet, confirm):
        self.root = root.rstrip("/")
        self.state_file = state_file
        self.url = url.rstrip("/")
        self.key = key
        self.quiet = quiet
        self.confirm = confirm
        # album: (fingerprint or None when removed, time of last step, announced once)
        self.pending = {}
        self.refused = {}
        self.failure = None
        self.announced = self.load()

    def load(self):
        try:
            with open(self.state_file, encoding="utf-8") as f:
                albums = json.load(f)["albums"]
            if not isinstance(albums, dict):
                raise ValueError
        except FileNotFoundError:
            log("no saved state, every album found is announced")
            return {}
        except (OSError, ValueError, KeyError, TypeError) as e:
            log(f"saved state is not readable ({type(e).__name__}), every album found is announced")
            return {}
        log(f"{len(albums)} albums already announced")
        return albums

    def save(self):
        temp = f"{self.state_file}.tmp"
        with open(temp, "w", encoding="utf-8") as f:
            json.dump({"albums": self.announced}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, self.state_file)

    def announce(self, path, kind):
        """Jellyfin 12 reads the key only from the MediaBrowser scheme."""
        req = urllib.request.Request(
            f"{self.url}/Library/Media/Updated",
            data=json.dumps({"Updates": [{"Path": path, "UpdateType": kind}]}).encode(),
            headers={
                "Authorization": f'MediaBrowser Token="{self.key}"',
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                status = resp.status
        except urllib.error.HTTPError as e:
            e.close()
            status = e.code
        except urllib.error.URLError as e:
            raise AnnounceFailed(f"Jellyfin not reachable ({type(e.reason).__name__})") from None
        except Exception as e:
            raise AnnounceFailed(f"Jellyfin not reachable ({type(e).__name__})") from None
        if status in (401, 403):
            raise AnnounceFailed(f"Jellyfin rejected JELLYFIN_API_KEY (HTTP {status})")
        if 400 <= status < 500:
            raise AlbumRefused(f"HTTP {status}")
        if status != 204:
            raise AnnounceFailed(f"Jellyfin answered HTTP {status}")

    def fail(self, description):
        """Log an outage once, not on every poll."""
        if self.failure != description:
            log(f"{description}, retrying")
            self.failure = description

    def poll(self, now):
        try:
            current = scan(self.root)
        except OSError as e:
            self.fail(f"library folder {self.root} not readable ({type(e).__name__})")
            return

        for album in self.pending.keys() - current.keys() - self.announced.keys():
            del self.pending[album]

        finished = False
        try:
            for album in sorted(current.keys() | self.announced.keys()):
                finished |= self.step(album, current.get(album), now)
        except AnnounceFailed as e:
            self.fail(str(e))
            return
        finally:
            if finished:
                self.save()

        if self.failure is not None:
            log("working again")
            self.failure = None

    def step(self, album, fingerprint, now):
        """Move one album on. True once it is done and belongs in the saved state."""
        if fingerprint == self.announced.get(album):
            self.pending.pop(album, None)
            return False
        entry = self.pending.get(album)
        if entry is None or entry[0] != fingerprint:
            self.pending[album] = (fingerprint, now, False)
            return False
        _, since, repeated = entry
        if now - since < (self.confirm if repeated else self.quiet):
            return False

        kind = "Modified" if album in self.announced else "Created"
        if fingerprint is None:
            kind = "Deleted"
        path = f"{self.root}/{album}".rstrip("/")
        try:
            self.announce(path, kind)
        except AlbumRefused as e:
            if self.refused.get(album) != fingerprint:
                log(f"Jellyfin refused {path} ({e}), retrying")
                self.refused[album] = fingerprint
            self.pending[album] = (fingerprint, now, repeated)
            return False
        if not repeated:
            log(f"announced to Jellyfin ({kind.lower()}): {path}")
            self.pending[album] = (fingerprint, now, True)
            return False
        del self.pending[album]
        if fingerprint is None:
            del self.announced[album]
        else:
            self.announced[album] = fingerprint
        return True


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.stdout.reconfigure(errors="backslashreplace")
    interval = env_float("POLL_INTERVAL_SECONDS", 30)
    key = os.environ.get("JELLYFIN_API_KEY", "").strip()
    while not key:
        # Exiting would take the pod, and so the web UI, out of the Service.
        log("JELLYFIN_API_KEY is not set, no album is announced to Jellyfin")
        time.sleep(3600)

    syncer = Syncer(
        root=os.environ.get("LIBRARY_DIR", "/media/Albums"),
        state_file=os.environ.get("STATE_FILE", "/state/announced.json"),
        url=os.environ.get("JELLYFIN_URL", "http://jellyfin.media.svc.cluster.local:8096"),
        key=key,
        quiet=env_float("QUIET_SECONDS", 60),
        confirm=env_float("CONFIRM_SECONDS", 300),
    )
    log(f"watching {syncer.root}")
    while True:
        try:
            syncer.poll(time.monotonic())
        except Exception as e:
            log(f"unexpected error ({type(e).__name__}), retrying")
        time.sleep(interval)


if __name__ == "__main__":
    main()
