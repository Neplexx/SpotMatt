"""Configuration centralisée de SpotMatt : tous les seuils et chemins au même endroit."""
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"

# --- Chemins ---
CUSTOM_CSV = DATA_DIR / "custom_api_dataset.csv"
EDGES_CSV = DATA_DIR / "graph_edges.csv"
API_CACHE_FILE = DATA_DIR / "api_cache.json"
API_CACHE_DB = DATA_DIR / "api_cache.sqlite"
PROFILE_CACHE_FILE = DATA_DIR / "profile_cache.json"
FEEDBACK_FILE = DATA_DIR / "feedback.json"
CRAWL_STATE_FILE = DATA_DIR / "crawl_state.json"
LOG_FILE = DATA_DIR / "spotmatt.log"

# --- Crawler : poids par type de lien entre ton artiste et un artiste découvert ---
LINK_WEIGHT_SAME_TRACK = 3.0    # featuring sur un même morceau
LINK_WEIGHT_SAME_RELEASE = 2.0  # crédité sur le même single/album
LINK_WEIGHT_APPEARS_ON = 1.0    # présent sur la même compilation
DEGREE2_ATTENUATION = 0.35      # un lien de degré 2 compte 35 % d'un lien direct

# --- Crawler : tailles (calibrées pour le quota strict de Spotify Dev Mode) ---
MAX_SEED_ARTISTS = 20
SEED_POOL_SIZE = 80 # réservoir d'artistes dans lequel tourne la moitié des graines
ROTATING_SEED_MIN_WEIGHT = 0.4  # poids plancher d'une graine tournante (sinon elle ne pèserait rien)
ALBUM_PAGES = 3            # pages de discographie parcourues à tour de rôle, un crawl après l'autre
MAX_DISCOVERED_ARTISTS = 90     # candidats examinés au maximum
TARGET_USABLE_ARTISTS = 50      # on s'arrête dès que ce nombre d'artistes a au moins un titre solo
MAX_DEGREE2_SOURCES = 12   # nombre d'artistes découverts qu'on re-crawle au degré 2
TRACKS_PER_ARTIST = 10
API_PAUSE_SECONDS = 0.35   # pause avant chaque appel API non caché

# --- Durées de vie du cache API (secondes) ---
CACHE_TTL_ALBUMS = 7 * 86400
CACHE_TTL_SEARCH = 14 * 86400
CACHE_TTL_LASTFM = 30 * 86400

# --- Fraîcheur ---
RECENCY_BOOST_RECENT = 0.15   # sorties >= 2023
RECENCY_BOOST_MID = 0.05      # sorties >= 2020

# --- Stock conservé d'un crawl à l'autre (artistes pas encore évalués) ---
CARRY_OVER_DECAY = 0.9
CARRY_OVER_MIN_SCORE = 0.15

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


def norm_source(text: str | None) -> str:
    """Nom normalisé d'une source, sans le suffixe « (2e degré) »."""
    return norm_name(text).removesuffix("(2e degre)").strip()
