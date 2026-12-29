"""API publique de Deezer (sans clé) : artistes proches, popularité et styles.

Elle remplace Last.fm quand celui-ci est absent ou refuse l'accès. En cas de panne, le crawl continue sans elle.
"""
import threading
import time
from collections import Counter

import requests

from spotmatt import config
from spotmatt.api_cache import ApiCache

API_URL = "https://api.deezer.com"
MIN_INTERVAL = 0.12  # secondes entre deux appels : Deezer limite à 50 requêtes par tranche de 5 s

# Genres Deezer traduits dans le vocabulaire des tags Last.fm, pour prolonger ce qui a déjà été appris
GENRE_TAGS: dict[int, tuple[str, ...]] = {
    116: ("rap", "hip-hop"),
    132: ("pop",),
    152: ("rock",),
    113: ("dance",),
    165: ("rnb",),
    85: ("alternative",),
    106: ("electronic",),
    466: ("folk",),
    144: ("reggae",),
    129: ("jazz",),
    84: ("country",),
    98: ("classical",),
    464: ("metal",),
    169: ("soul", "funk"),
    153: ("blues",),
    52: ("chanson",),
    197: ("latin",),
}


def _request(path: str, params: dict) -> list[dict]:
    r = requests.get(f"{API_URL}/{path}", params=params, timeout=10)
    r.raise_for_status()
    data = r.json()
    # Deezer renvoie ses erreurs avec un code HTTP 200
    if "error" in data:
        raise RuntimeError(f"Deezer : {data['error']}")
    return data.get("data", [])


def _artists(rows: list[dict]) -> list[dict]:
    return [{"id": a["id"], "name": a["name"], "nb_fan": a.get("nb_fan", 0)} for a in rows if a.get("id") and a.get("name")]


def _genre_ids(rows: list[dict]) -> list[int]:
    return [a["genre_id"] for a in rows if a.get("genre_id") in GENRE_TAGS]


class Deezer:
    MAX_FAILURES = 3  # échecs consécutifs avant de ne plus utiliser que le cache

    def __init__(self, cache: ApiCache, enabled: bool = True):
        self.cache = cache
        self.enabled = enabled
        self.failures = 0
        self._lock = threading.Lock()
        self._last_call = 0.0

    def _throttled(self, path: str, params: dict) -> list[dict]:
        with self._lock:
            time.sleep(max(0.0, self._last_call + MIN_INTERVAL - time.monotonic()))
            self._last_call = time.monotonic()
        return _request(path, params)

    def _get(self, key: str, path: str, parse, **params) -> list:
        if not self.enabled or self.failures >= self.MAX_FAILURES:
            return self.cache.data.get(key) or []
        result = self.cache.call(key, lambda: parse(self._throttled(path, params)), retries=2, pause_seconds=0)
        self.failures = self.failures + 1 if result is None else 0
        return result or []

    def _find(self, name: str) -> dict | None:
        """L'artiste dont le nom correspond exactement (le plus suivi en cas d'homonymes), sinon None."""
        target = config.norm_name(name)
        found = self._get(f"deezer:search:{target}", "search/artist", _artists, q=name, limit=5) if target else []
        exact = [a for a in found if config.norm_name(a["name"]) == target]
        return max(exact, key=lambda a: a["nb_fan"] or 0) if exact else None

    def similar_artists(self, name: str, limit: int = 20) -> list[tuple[str, float]]:
        """[(nom, proximité 0.5..1)]"""
        best = self._find(name)
        if best is None:
            return []
        related = self._get(f"deezer:related:{best['id']}", f"artist/{best['id']}/related", _artists, limit=20)[:limit]
        return [(a["name"], 1.0 - 0.5 * i / len(related)) for i, a in enumerate(related)]

    def fans(self, name: str) -> int | None:
        best = self._find(name)
        return best["nb_fan"] if best else None

    def weighted_tags(self, name: str) -> dict[str, float]:
        """Styles pondérés (0..1) d'après le genre de ses albums, {} si inconnus."""
        best = self._find(name)
        if best is None:
            return {}
        ids = self._get(f"deezer:genres:{best['id']}", f"artist/{best['id']}/albums", _genre_ids, limit=25)
        counts = Counter(ids).most_common(3)
        return {tag: round(n / counts[0][1], 4) for genre_id, n in counts for tag in GENRE_TAGS[genre_id]}
