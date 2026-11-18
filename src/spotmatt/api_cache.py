"""Appels API robustes : cache disque, retry avec backoff, logs (fini les `except: pass`)."""
import json
import logging
import time
from collections.abc import Callable
from typing import Any

from spotmatt import config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(config.LOG_FILE, encoding="utf-8")],
)
log = logging.getLogger("spotmatt")


class RateLimited(Exception):
    """Spotify a répondu 429 : inutile d'insister, on arrête proprement (le cache garde le travail fait)."""

    def __init__(self, retry_after: int | None):
        self.retry_after = retry_after
        super().__init__(f"Limite de requêtes Spotify atteinte, réessaie dans {_human(retry_after)}.")


def _human(seconds: int | None) -> str:
    if seconds is None:
        return "un moment (durée inconnue)"
    h, m = divmod(seconds // 60, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


class ApiCache:
    """Cache JSON persistant : un appel déjà fait n'est jamais refait (crawler incrémental)."""

    def __init__(self, path=config.API_CACHE_FILE):
        self.path = path
        self.data: dict[str, Any] = {}
        self.failures = 0
        self.dirty = False
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                log.warning("Cache corrompu, ignoré : %s", path)

    def call(
        self,
        key: str,
        fn: Callable[[], Any],
        retries: int = 3,
        pause_seconds: float | None = None,
    ) -> Any:
        if key in self.data:
            return self.data[key]
        pause = config.API_PAUSE_SECONDS if pause_seconds is None else pause_seconds
        for attempt in range(retries):
            try:
                if pause > 0:
                    time.sleep(pause)  # courtoisie envers l'API : évite les 429
                result = fn()
                self.data[key] = result
                self.dirty = True
                return result
            except Exception as exc:  # spotipy lève SpotifyException, requests lève HTTPError/RetryError...
                status = getattr(exc, "http_status", None)
                if status == 429 or "too many 429 error responses" in str(exc):
                    headers = getattr(exc, "headers", None) or {}
                    retry = headers.get("Retry-After")
                    self.save()
                    raise RateLimited(int(retry) if retry and str(retry).isdigit() else None) from exc
                if status in (400, 401, 403, 404):
                    log.warning("Echec client HTTP %s sur %s (pas de retry) : %s", status, key, exc)
                    self.failures += 1
                    return None
                wait = 2 ** attempt
                log.warning("Echec %s (essai %d/%d) : %s", key, attempt + 1, retries, exc)
                time.sleep(wait)
        self.failures += 1
        return None

    def save(self) -> None:
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
        self.dirty = False
