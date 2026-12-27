"""Last.fm (optionnel) : popularité réelle, artistes similaires et tags d'ambiance.

Sans clé `LASTFM_API_KEY` dans `.env`, `LastFm.enabled` vaut False et tout est ignoré.
"""
import os

import requests
from dotenv import load_dotenv

from spotmatt import config
from spotmatt.api_cache import ApiCache

load_dotenv()
API_URL = "https://ws.audioscrobbler.com/2.0/"


class LastFm:
    def __init__(self, cache: ApiCache, api_key: str | None = None):
        self.key = os.getenv(config.LASTFM_ENV_KEY, "") if api_key is None else api_key
        self.cache = cache
        self.enabled = bool(self.key)

    def _get(self, method: str, **params) -> dict | None:
        if not self.enabled:
            return None

        def fetch():
            r = requests.get(
                API_URL,
                params={"method": method, "api_key": self.key, "format": "json", **params},
                timeout=15,
            )
            r.raise_for_status()
            data = r.json()
            if "error" in data:
                # Erreur 6 = "Artist not found" : on met en cache {} pour ne pas réessayer 3 fois à chaque lancement
                if data.get("error") == 6:
                    return {}
                raise RuntimeError(f"Last.fm {data['error']}: {data.get('message')}")
            return data

        return self.cache.call(f"lastfm:{method}:{sorted(params.items())}", fetch, pause_seconds=0.05)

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
        try:
            raw_tags = data["toptags"]["tag"][:limit]
            out: dict[str, float] = {}
            for t in raw_tags:
                tname = str(t.get("name", "")).strip().lower()
                if not tname:
                    continue
                count = float(t.get("count", 0) or 0)
                if count > 0:
                    out[tname] = count
            if not out:
                return {}
            mx = max(out.values())
            return {k: round(v / mx, 4) for k, v in out.items()}
        except (TypeError, KeyError, ValueError):
            return {}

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
    """Convertit des auditeurs Last.fm en score 0-100 (échelle log) : 1M auditeurs ~ 75, 10M ~ 100."""
    if listeners is None or listeners <= 0:
        return None
    import math
    return min(100, int(round(math.log10(listeners) / 7 * 100)))
