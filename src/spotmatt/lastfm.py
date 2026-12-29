"""Last.fm (optionnel) : popularité réelle, artistes similaires et tags d'ambiance.

Sans clé `LASTFM_API_KEY` dans `.env`, `LastFm.enabled` vaut False et tout est ignoré.
"""
import math
import os

import requests
from dotenv import load_dotenv

from spotmatt import config
from spotmatt.api_cache import ApiCache

load_dotenv()
API_URL = "https://ws.audioscrobbler.com/2.0/"


class LastFmDenied(RuntimeError):
    """Accès refusé (401/403). `http_status` évite les essais répétés dans `ApiCache.call`."""

    http_status = 403


def _denied_reason(r: requests.Response) -> str:
    try:
        return f"HTTP {r.status_code} : {r.json().get('message') or 'accès refusé'}"
    except (ValueError, AttributeError):
        return f"HTTP {r.status_code} : accès refusé"


class LastFm:
    MAX_DENIED = 3  # refus consécutifs avant de ne plus utiliser que le cache

    def __init__(self, cache: ApiCache, api_key: str | None = None):
        self.key = os.getenv(config.LASTFM_ENV_KEY, "") if api_key is None else api_key
        self.cache = cache
        self.enabled = bool(self.key)
        self.failure: str | None = None  # raison de la panne, affichée dans l'interface
        self.denied = 0

    def _fetch(self, method: str, params: dict) -> dict:
        query = {"method": method, "api_key": self.key, "format": "json", **params}
        r = requests.get(API_URL, params=query, timeout=15)
        if r.status_code in (401, 403):
            reason = _denied_reason(r)
            self.denied += 1
            if self.denied >= self.MAX_DENIED:
                self.failure = reason
            raise LastFmDenied(f"Last.fm {reason}")
        self.denied = 0
        r.raise_for_status()
        data = r.json()
        # Erreur 6 = "Artist not found" : on met en cache {} pour ne pas réessayer à chaque lancement
        if data.get("error") == 6:
            return {}
        if "error" in data:
            raise RuntimeError(f"Last.fm {data['error']}: {data.get('message')}")
        return data

    def _get(self, method: str, **params) -> dict | None:
        if not self.enabled:
            return None
        key = f"lastfm:{method}:{sorted(params.items())}"
        if self.failure:
            return self.cache.data.get(key)
        return self.cache.call(key, lambda: self._fetch(method, params), pause_seconds=0.05)

    def cached_tags(self, name: str, limit: int = 4) -> list[str]:
        """Tags déjà en cache pour cet artiste, sans aucun appel réseau."""
        params = {"artist": name, "autocorrect": 1}
        data = self.cache.data.get(f"lastfm:artist.gettoptags:{sorted(params.items())}")
        try:
            return [str(t["name"]).lower() for t in data["toptags"]["tag"][:limit]]
        except (TypeError, KeyError):
            return []

    def artist_listeners(self, name: str) -> int | None:
        """Nombre d'auditeurs Last.fm : notre proxy de popularité (Spotify ne la donne plus)."""
        data = self._get("artist.getinfo", artist=name, autocorrect=1)
        try:
            return int(data["artist"]["stats"]["listeners"])
        except (TypeError, KeyError, ValueError):
            return None

    def similar_artists(self, name: str, limit: int = 20) -> list[tuple[str, float]]:
        """Artistes proches basés sur l'écoute réelle : [(nom, score 0..1)]."""
        data = self._get("artist.getsimilar", artist=name, limit=limit, autocorrect=1)
        try:
            return [(a["name"], float(a["match"])) for a in data["similarartists"]["artist"]]
        except (TypeError, KeyError, ValueError):
            return []

    def top_tags(self, name: str, limit: int = 5) -> list[str]:
        data = self._get("artist.gettoptags", artist=name, autocorrect=1)
        try:
            return [t["name"].lower() for t in data["toptags"]["tag"][:limit]]
        except (TypeError, KeyError):
            return []

    def weighted_top_tags(self, name: str, limit: int = 10) -> dict[str, float]:
        """Retourne les tags pondérés (0..1) via `artist.gettoptags`, {} si indisponible."""
        data = self._get("artist.gettoptags", artist=name, autocorrect=1)
        out: dict[str, float] = {}
        try:
            for t in data["toptags"]["tag"][:limit]:
                tname = str(t.get("name", "")).strip().lower()
                count = float(t.get("count", 0) or 0)
                if tname and count > 0:
                    out[tname] = count
        except (TypeError, KeyError, ValueError):
            return {}
        mx = max(out.values(), default=1.0)
        return {k: round(v / mx, 4) for k, v in out.items()}

    def artist_tags_from_info(self, name: str, limit: int = 4) -> list[str]:
        """Extrait les tags déjà présents dans la réponse `artist.getinfo` (0 appel API supplémentaire)."""
        data = self._get("artist.getinfo", artist=name, autocorrect=1)
        try:
            tags = data["artist"]["tags"]["tag"]
            if isinstance(tags, dict):
                tags = [tags]
            return [t["name"].lower() for t in tags[:limit] if isinstance(t, dict) and t.get("name")]
        except (TypeError, KeyError):
            return []


def popularity_from_listeners(listeners: int | None) -> int | None:
    """Convertit des auditeurs Last.fm en score 0-100 (échelle log) : 1M auditeurs ~ 86, 10M ~ 100."""
    if listeners is None or listeners <= 0:
        return None
    return min(100, round(math.log10(listeners) / 7 * 100))
