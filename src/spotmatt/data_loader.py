"""Chargement du dataset collaboratif issu de l'API Spotify et détection d'alphabets."""
import re
from pathlib import Path

import pandas as pd

from spotmatt import config

AVAILABLE_LANGUAGES: list[str] = [
    "Français 🇫🇷",
    "Anglais / International 🇬🇧",
    "Japonais 🇯🇵",
    "Coréen 🇰🇷",
    "Chinois 🇨🇳",
    "Russe / Slave 🇷🇺",
    "Indien 🇮🇳",
    "Arabe / Persan 🌍",
    "Indéterminée",
]

_RE_KANA = re.compile(r"[\u3040-\u30ff]")
_RE_HANGUL = re.compile(r"[\uac00-\ud7af]")
_RE_CJK = re.compile(r"[\u4e00-\u9fff]")
_RE_CYRILLIC = re.compile(r"[\u0400-\u04ff]")
_RE_ARABIC = re.compile(r"[\u0600-\u06ff]")
_RE_INDIC = re.compile(r"[\u0900-\u0d7f]")


def _detect_language(
    text: str,
    genre: str = "",
    lang_genre_override: str | None = None,
    instrumentalness: float = 0.0,
) -> str:
    """Détecte les alphabets non-latins explicites dans le titre ou l'album."""
    if _RE_KANA.search(text):
        return "Japonais 🇯🇵"
    if _RE_HANGUL.search(text):
        return "Coréen 🇰🇷"
    if _RE_CYRILLIC.search(text):
        return "Russe / Slave 🇷🇺"
    if _RE_ARABIC.search(text):
        return "Arabe / Persan 🌍"
    if _RE_INDIC.search(text):
        return "Indien 🇮🇳"
    if _RE_CJK.search(text):
        return "Chinois 🇨🇳"
    return "Indéterminée"


def load_custom_api_dataset(csv_path: str | Path = config.CUSTOM_CSV) -> pd.DataFrame:
    """Charge le dataset collaboratif personnalisé généré par le crawler (`data/custom_api_dataset.csv`)."""
    path = Path(csv_path)
    if not path.exists():
        return pd.DataFrame()

    df = pd.read_csv(path)
    if df.empty:
        return df

    df["track_name_clean"] = df["track_name"].astype(str).apply(config.norm_name)
    df["artists_clean"] = df["artists"].astype(str).str.strip().str.lower()
    df["artist_list_clean"] = df["artists"].astype(str).apply(
        lambda s: [config.norm_name(a) for a in s.split(";") if a.strip()]
    )
    if "artist_max_popularity" not in df.columns:
        df["artist_max_popularity"] = df["popularity"]
    return df
