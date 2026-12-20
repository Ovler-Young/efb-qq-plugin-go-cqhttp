"""Persistent content-MD5 index for local QQ image files.

The QQ client's image downloads land in ``/root/cq/data/cache`` under arbitrary
cache names.  A failed message still knows the image MD5 (from ``<md5>.image``
or the ``gchatpic_new/...-<MD5>`` URL), so this index maps that MD5 back to a
local file whose *content* hashes to it.

Only one file is hashed at a time and rows are updated by ``(size, mtime)``, so
a refresh after the first build does not read the 6 GB cache again.  The
SQLite database lives in the plugin profile directory; callers use ``read()``
on a worker thread because it copies and verifies the file.
"""

from __future__ import annotations

import csv
import hashlib
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import IO, Optional, Sequence

logger = logging.getLogger(__name__)

MD5_RE = re.compile(r"[0-9A-Fa-f]{32}")

# Read-only local stores.  Directory names in the rescue trees are MD5s, but the
# content check below is what matters.  The remote refill store is not indexed:
# enumerating it over HTTP is not cheap and the image scan already covers local
# copies.
DEFAULT_ROOTS: Sequence[str] = (
    "/root/rescue/out/b_solve/b-stores/stable35",
    "/root/cq/data/cache",
    "/root/cq/data/images",
    "/root/rescue/out/b_recovery/files",
    "/root/rescue/out/b_recovery/files_c",
    "/root/rescue/out/b_recovery/files_parts",
    "/root/rescue/out/b_recovery/files_plain0",
    "/root/rescue/out/b_solve/b-nt/recovered",
    "/root/rescue/out/b_solve/b-stores/files",
    "/root/rescue/out/b_solve/b-stores/files_refill",
)
DEFAULT_SEED_TSV = "/root/rescue/out/b_solve/b-nt/cache_content_all.tsv"
SEED_ROOT = "/root/cq/data/cache"
DEFAULT_SEED_MANIFEST = "/root/rescue/out/b_solve/b-stores/stable35/MANIFEST.csv"
SEED_MANIFEST_BASE = "/root/rescue/out/b_solve/b-stores"
# Manifest/README files next to the stable images are not images.
_NON_IMAGE_NAMES = frozenset({"MANIFEST.csv", "MANIFEST.json", "README", "README.md", "README.txt"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path  TEXT PRIMARY KEY,
    root  TEXT NOT NULL,
    size  INTEGER NOT NULL,
    mtime REAL NOT NULL,
    md5   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS files_md5 ON files (md5);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def md5_of_file(path: str | os.PathLike, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


class ImageCacheIndex:
    """SQLite index of ``content md5 -> local file``.

    ``start()`` seeds from the TSV when it changed, then refreshes in a daemon
    thread.  ``scan()`` and ``read()`` are synchronous and safe to call from a
    worker thread.
    """

    def __init__(
        self,
        db_path: str | os.PathLike,
        roots: Sequence[str] = DEFAULT_ROOTS,
        seed_tsv: Optional[str] = DEFAULT_SEED_TSV,
        seed_root: str = SEED_ROOT,
        seed_manifest: Optional[str] = DEFAULT_SEED_MANIFEST,
        seed_manifest_base: str = SEED_MANIFEST_BASE,
        refresh_seconds: float = 600.0,
        max_file_bytes: int = 256 * 1024 * 1024,
    ) -> None:
        self.db_path = str(db_path)
        self.roots = tuple(r for r in roots if os.path.isdir(r))
        self.seed_tsv = seed_tsv
        self.seed_root = seed_root
        self.seed_manifest = seed_manifest
        self.seed_manifest_base = seed_manifest_base
        self.refresh_seconds = refresh_seconds
        self.max_file_bytes = max_file_bytes
        self._scan_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._started = False

    # --- lifecycle ---------------------------------------------------------

    def has_roots(self) -> bool:
        return bool(self.roots)

    def open(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA)
            conn.commit()
        finally:
            conn.close()

    def start(self) -> None:
        if self._started or not self.roots:
            return
        self._started = True
        self.open()
        self._thread = threading.Thread(target=self._refresh_loop, name="qq-image-cache", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _refresh_loop(self) -> None:
        try:
            self.seed()
            self.scan()
            logger.info("Local image cache index ready: %s", self.stats())
        except Exception:
            logger.exception("Local image cache index build failed")
        while not self._stop.wait(self.refresh_seconds):
            try:
                self.scan()
            except Exception:
                logger.exception("Local image cache index refresh failed")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    # --- build -------------------------------------------------------------

    def seed(self) -> int:
        """Load both pre-computed inventories, each only when its file changed."""
        return self._seed_tsv() + self._seed_manifest()

    def _seed_manifest(self) -> int:
        """Seed the stable35 manifest (hash, bytes, local_path) without hashing it."""
        if not self.seed_manifest or not os.path.isfile(self.seed_manifest):
            return 0
        stat = os.stat(self.seed_manifest)
        stamp = f"{self.seed_manifest_base}|{stat.st_mtime_ns}|{stat.st_size}"
        self.open()
        conn = self._connect()
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='seed_manifest'").fetchone()
            if row and row[0] == stamp:
                return 0
            inserted = 0
            seen = set()
            with open(self.seed_manifest, encoding="utf-8", errors="replace") as handle:
                for record in csv.DictReader(handle):
                    digest = (record.get("hash") or "").strip().lower()
                    size_text = (record.get("bytes") or "").strip()
                    relative = (record.get("local_path") or "").strip()
                    if not MD5_RE.fullmatch(digest) or not relative:
                        continue
                    try:
                        size = int(size_text)
                    except ValueError:
                        continue
                    path = os.path.join(self.seed_manifest_base, relative)
                    if path in seen:
                        continue
                    try:
                        actual = os.stat(path)
                    except OSError:
                        continue
                    if actual.st_size <= 0 or actual.st_size != size:
                        continue
                    seen.add(path)
                    conn.execute(
                        "INSERT INTO files(path, root, size, mtime, md5) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(path) DO UPDATE SET root=excluded.root, size=excluded.size, "
                        "mtime=excluded.mtime, md5=excluded.md5",
                        (path, os.path.dirname(path), actual.st_size, actual.st_mtime, digest),
                    )
                    inserted += 1
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('seed_manifest', ?)", (stamp,))
            conn.commit()
            logger.info("Seeded %d stable manifest files from %s", inserted, self.seed_manifest)
            return inserted
        finally:
            conn.close()

    def _seed_tsv(self) -> int:
        """Load the pre-computed cache TSV when it is new; stat-check every row.

        The TSV only maps ``md5, size, cache filename``.  It is trusted for the
        hash, but a row is ignored when the file is gone or its size changed.
        """
        if not self.seed_tsv or not os.path.isfile(self.seed_tsv) or not os.path.isdir(self.seed_root):
            return 0
        stat = os.stat(self.seed_tsv)
        stamp = f"{self.seed_root}|{stat.st_mtime_ns}|{stat.st_size}"
        self.open()
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA)
            row = conn.execute("SELECT value FROM meta WHERE key='seed_tsv'").fetchone()
            if row and row[0] == stamp:
                return 0
            inserted = 0
            with open(self.seed_tsv, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    parts = line.rstrip("\n").split("\t")
                    if len(parts) < 3:
                        continue
                    digest, size_text, name = parts[0].strip().lower(), parts[1].strip(), parts[2].strip()
                    if not MD5_RE.fullmatch(digest) or not name:
                        continue
                    try:
                        size = int(size_text)
                    except ValueError:
                        continue
                    path = os.path.join(self.seed_root, os.path.basename(name))
                    try:
                        actual = os.stat(path)
                    except OSError:
                        continue
                    if actual.st_size <= 0 or actual.st_size != size:
                        continue
                    conn.execute(
                        "INSERT INTO files(path, root, size, mtime, md5) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(path) DO UPDATE SET root=excluded.root, size=excluded.size, "
                        "mtime=excluded.mtime, md5=excluded.md5",
                        (path, self.seed_root, actual.st_size, actual.st_mtime, digest),
                    )
                    inserted += 1
                    if inserted % 500 == 0:
                        conn.commit()
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('seed_tsv', ?)", (stamp,))
            conn.commit()
            logger.info("Seeded %d cache files from %s", inserted, self.seed_tsv)
            return inserted
        finally:
            conn.close()

    def scan(self) -> dict:
        """Add new files, re-hash changed ones, and drop vanished rows."""
        if not self.roots:
            return {"files": 0, "hashed": 0, "skipped": 0, "removed": 0, "seconds": 0.0}
        if not self._scan_lock.acquire(blocking=False):
            return {"files": 0, "hashed": 0, "skipped": 0, "removed": 0, "seconds": 0.0, "busy": True}
        started = time.monotonic()
        files = hashed = skipped = removed = 0
        try:
            self.open()
            conn = self._connect()
            try:
                for root in self.roots:
                    existing = {
                        path: (size, mtime)
                        for path, size, mtime in conn.execute(
                            "SELECT path, size, mtime FROM files WHERE root=?", (root,)
                        )
                    }
                    seen = set()
                    for dirpath, _dirnames, filenames in os.walk(root):
                        for name in filenames:
                            if name in _NON_IMAGE_NAMES:
                                continue
                            path = os.path.join(dirpath, name)
                            try:
                                stat = os.stat(path)
                            except OSError:
                                continue
                            if stat.st_size <= 0:
                                continue
                            seen.add(path)
                            files += 1
                            old = existing.get(path)
                            if old and old[0] == stat.st_size and abs(old[1] - stat.st_mtime) < 1e-6:
                                skipped += 1
                                continue
                            try:
                                digest = md5_of_file(path)
                            except OSError:
                                continue
                            conn.execute(
                                "INSERT INTO files(path, root, size, mtime, md5) VALUES(?,?,?,?,?) "
                                "ON CONFLICT(path) DO UPDATE SET root=excluded.root, size=excluded.size, "
                                "mtime=excluded.mtime, md5=excluded.md5",
                                (path, root, stat.st_size, stat.st_mtime, digest),
                            )
                            hashed += 1
                            if hashed % 200 == 0:
                                conn.commit()
                    for path in set(existing) - seen:
                        conn.execute("DELETE FROM files WHERE path=?", (path,))
                        removed += 1
                conn.commit()
            finally:
                conn.close()
        finally:
            self._scan_lock.release()
        result = {
            "files": files,
            "hashed": hashed,
            "skipped": skipped,
            "removed": removed,
            "seconds": round(time.monotonic() - started, 2),
        }
        logger.info("Local image cache scan: %s", result)
        return result

    # --- lookup ------------------------------------------------------------

    def lookup(self, md5: str) -> list[str]:
        """Return candidate paths for a content MD5, newest first."""
        digest = (md5 or "").lower()
        if not MD5_RE.fullmatch(digest) or not os.path.isfile(self.db_path):
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT path FROM files WHERE md5=? ORDER BY mtime DESC", (digest,)
            ).fetchall()
        finally:
            conn.close()
        return [row[0] for row in rows]

    def read(self, md5: str, max_bytes: Optional[int] = None) -> Optional[IO]:
        """Copy a verified local file to a temporary file, or return None.

        The content hash is checked again during the copy; a stale row (changed
        file or a bad seed) is dropped instead of being returned.
        """
        digest = (md5 or "").lower()
        limit = self.max_file_bytes
        if max_bytes is not None:
            limit = min(limit, max_bytes)
        for path in self.lookup(digest):
            try:
                stat = os.stat(path)
            except OSError:
                self._drop(path)
                continue
            if stat.st_size <= 0 or stat.st_size > limit:
                continue
            handle = tempfile.NamedTemporaryFile()
            hasher = hashlib.md5()
            try:
                with open(path, "rb") as source:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        hasher.update(chunk)
                        handle.write(chunk)
                if hasher.hexdigest() != digest:
                    handle.close()
                    self._drop(path)
                    continue
                handle.seek(0)
                handle.downloaded_url = path
                return handle
            except OSError:
                handle.close()
                self._drop(path)
                continue
        return None

    def _drop(self, path: str) -> None:
        try:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM files WHERE path=?", (path,))
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    def stats(self) -> dict:
        result = {"db_bytes": os.path.getsize(self.db_path) if os.path.isfile(self.db_path) else 0}
        if not os.path.isfile(self.db_path):
            return result
        conn = self._connect()
        try:
            result["rows"] = conn.execute("SELECT count(*) FROM files").fetchone()[0]
            result["md5s"] = conn.execute("SELECT count(DISTINCT md5) FROM files").fetchone()[0]
            result["content_bytes"] = conn.execute("SELECT coalesce(sum(size), 0) FROM files").fetchone()[0]
        finally:
            conn.close()
        return result

