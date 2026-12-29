"""Appels API robustes : cache disque SQLite avec TTL, repli stale sur 429, retry avec backoff, logs."""
import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from spotmatt import config

log = logging.getLogger("spotmatt")
if not log.handlers:
    try:
        config.LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        _handler: logging.Handler = logging.FileHandler(config.LOG_FILE, encoding="utf-8", delay=True)
        _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(_handler)
    except OSError:
        log.addHandler(logging.NullHandler())
    log.setLevel(logging.INFO)


class RateLimited(Exception):
    """Spotify a répondu 429 : inutile d'insister, on arrête proprement (le cache garde le travail fait)."""

    def __init__(self, retry_after: int | None):
        self.retry_after = retry_after
        super().__init__(f"Limite de requêtes Spotify atteinte, réessaie dans {_human(retry_after)}.")


def _mask_secrets(exc: BaseException) -> str:
    """Masque toute clé API présente dans une URL d'erreur réseau avant écriture dans les logs."""
    return re.sub(r"api_key=[^&\s'\"]+", "api_key=***", str(exc))


def _log_retry(key: str, attempt: int, retries: int, exc: Exception) -> int:
    """Journalise un échec et retourne l'attente en secondes."""
    log.warning("Echec %s (essai %d/%d) : %s", key, attempt + 1, retries, _mask_secrets(exc))
    return 2 ** attempt


def _human(seconds: int | None) -> str:
    if seconds is None:
        return "un moment (durée inconnue)"
    h, m = divmod(seconds // 60, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def ttl_for_key(key: str) -> float | None:
    """Retourne le TTL en secondes selon le type de donnée, ou None si sans expiration."""
    if key.startswith(("own_albums:", "albums:")):
        return config.CACHE_TTL_ALBUMS
    if key.startswith(("tracks:", "artist_search:")):
        return config.CACHE_TTL_SEARCH
    if key.startswith("lastfm:"):
        return config.CACHE_TTL_LASTFM
    if key.startswith("album_tracks:"):
        return None
    return config.CACHE_TTL_LASTFM


class ApiCache:
    """Cache SQLite persistant avec expiration par type et migration auto depuis `api_cache.json`."""

    def __init__(self, path: Path | str | None = None):
        raw_path = Path(path) if path is not None else config.API_CACHE_DB
        self.path = raw_path.with_suffix(".sqlite") if raw_path.suffix == ".json" else raw_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS cache ("
            "  key TEXT PRIMARY KEY,"
            "  value TEXT NOT NULL,"
            "  fetched_at REAL NOT NULL"
            ")"
        )
        self.conn.commit()
        self.data: dict[str, Any] = {}
        self.failures = 0
        self.dirty = False

        if path is None:
            count = self.conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
            if count == 0 and config.API_CACHE_FILE.exists():
                self._migrate_from_json(config.API_CACHE_FILE)

        self._load_data_view()

    def _migrate_from_json(self, json_path: Path) -> None:
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return
            ts = json_path.stat().st_mtime
            rows = [(str(k), json.dumps(v, ensure_ascii=False), ts) for k, v in payload.items()]
            with self._lock:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO cache (key, value, fetched_at) VALUES (?, ?, ?)",
                    rows,
                )
                self.conn.commit()
            log.info("Migration cache JSON -> SQLite : %d entrées.", len(rows))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Migration cache JSON ignorée : %s", exc)

    def _load_data_view(self) -> None:
        with self._lock:
            rows = self.conn.execute("SELECT key, value FROM cache").fetchall()
            self.data = {}
            for k, v in rows:
                try:
                    self.data[k] = json.loads(v)
                except json.JSONDecodeError:
                    continue

    def _get_entry(self, key: str) -> tuple[bool, Any, float]:
        with self._lock:
            row = self.conn.execute(
                "SELECT value, fetched_at FROM cache WHERE key = ?",
                (key,),
            ).fetchone()
            if row is not None:
                try:
                    return True, json.loads(row[0]), float(row[1])
                except json.JSONDecodeError:
                    return False, None, 0.0
            if key in self.data:
                return True, self.data[key], time.time()
            return False, None, 0.0

    def set(self, key: str, value: Any, fetched_at: float | None = None) -> None:
        ts = time.time() if fetched_at is None else float(fetched_at)
        encoded = json.dumps(value, ensure_ascii=False)
        with self._lock:
            self.conn.execute(
                "INSERT INTO cache (key, value, fetched_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, fetched_at=excluded.fetched_at",
                (key, encoded, ts),
            )
            self.conn.commit()
            self.data[key] = value
            self.dirty = False

    def call(
        self,
        key: str,
        fn: Callable[[], Any],
        retries: int = 3,
        pause_seconds: float | None = None,
        ttl: float | None | object = ...,
    ) -> Any:
        found, stale_val, fetched_at = self._get_entry(key)
        if found:
            effective_ttl = ttl_for_key(key) if ttl is ... else ttl
            if effective_ttl is None or (time.time() - fetched_at) < float(effective_ttl):
                return stale_val

        pause = config.API_PAUSE_SECONDS if pause_seconds is None else pause_seconds
        for attempt in range(retries):
            try:
                if pause > 0:
                    time.sleep(pause)  # courtoisie envers l'API : évite les 429
                result = fn()
                self.set(key, result)
                return result
            except Exception as exc:  # spotipy lève SpotifyException, requests lève HTTPError/RetryError...
                status = getattr(exc, "http_status", None)
                if status == 429 or "too many 429 error responses" in str(exc):
                    if found:
                        log.info("RateLimit 429 sur %s : repli sur valeur expirée en cache.", key)
                        return stale_val
                    headers = getattr(exc, "headers", None) or {}
                    retry = headers.get("Retry-After")
                    self.save()
                    raise RateLimited(int(retry) if retry and str(retry).isdigit() else None) from exc
                if status in (400, 401, 403, 404):
                    log.warning("Echec client HTTP %s sur %s (pas de retry) : %s", status, key, _mask_secrets(exc))
                    self.failures += 1
                    return stale_val if found else None
                wait = _log_retry(key, attempt, retries, exc)
                # Attente croissante : 1, 2 puis 4 secondes
                time.sleep(wait)
        self.failures += 1
        return stale_val if found else None

    def save(self) -> None:
        with self._lock:
            now = time.time()
            existing = {r[0] for r in self.conn.execute("SELECT key FROM cache").fetchall()}
            missing = [
                (k, json.dumps(v, ensure_ascii=False), now)
                for k, v in self.data.items()
                if k not in existing
            ]
            if missing:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO cache (key, value, fetched_at) VALUES (?, ?, ?)",
                    missing,
                )
            self.conn.commit()
            self.dirty = False

    def close(self) -> None:
        with self._lock:
            self.conn.close()
