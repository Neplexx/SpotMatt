"""Configuration centralisée de SpotMatt : tous les seuils et chemins au même endroit."""
from pathlib import Path
import unicodedata

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"

# --- Chemins ---
CUSTOM_CSV = DATA_DIR / "custom_api_dataset.csv"
EDGES_CSV = DATA_DIR / "graph_edges.csv"
API_CACHE_FILE = DATA_DIR / "api_cache.json"
API_CACHE_DB = DATA_DIR / "api_cache.sqlite"
PROFILE_CACHE_FILE = DATA_DIR / "profile_cache.json"
FEEDBACK_FILE = DATA_DIR / "feedback.json"
LOG_FILE = DATA_DIR / "spotmatt.log"

# --- Crawler : poids par type de lien entre ton artiste et un artiste découvert ---
LINK_WEIGHT_SAME_TRACK = 3.0    # featuring sur un même morceau
LINK_WEIGHT_SAME_RELEASE = 2.0  # crédité sur le même single/album
LINK_WEIGHT_APPEARS_ON = 1.0    # présent sur la même compilation
DEGREE2_ATTENUATION = 0.35      # un lien de degré 2 compte 35 % d'un lien direct

# --- Crawler : tailles (calibrées pour le quota strict de Spotify Dev Mode) ---
MAX_SEED_ARTISTS = 20
MAX_DISCOVERED_ARTISTS = 45
MAX_DEGREE2_SOURCES = 8    # nombre d'artistes découverts qu'on re-crawle au degré 2
TRACKS_PER_ARTIST = 10
API_PAUSE_SECONDS = 0.35   # pause avant chaque appel API non caché

# --- Durées de vie du cache API (secondes) ---
CACHE_TTL_ALBUMS = 7 * 86400
CACHE_TTL_SEARCH = 14 * 86400
CACHE_TTL_LASTFM = 30 * 86400

# --- Fraîcheur ---
RECENCY_BOOST_RECENT = 0.15   # sorties >= 2023
RECENCY_BOOST_MID = 0.05      # sorties >= 2020

# --- Filtres par défaut ---
DEFAULT_MIN_YEAR = 2020
DEFAULT_MAX_POPULARITY = 100
DEFAULT_PROFILE_SAVED_TRACKS_LIMIT = 0  # 0 = tous les titres likés (pagination complète)
EXCLUDED_VERSION_PATTERN = (
    r"\b(remix|live|instrumental|sped up|slowed|acoustic version|karaoke|"
    r"radio edit|reprise|version orchestrale|session|intro|outro|interlude|skit|teaser)\b"
)

# --- Last.fm (optionnel) : clé gratuite sur https://www.last.fm/api/account/create ---
LASTFM_ENV_KEY = "LASTFM_API_KEY"


def norm_name(text: str | None) -> str:
    """Normalisation canonique des noms d'artistes (NFKD, sans accents, minuscules)."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(text))
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.lower().split())
