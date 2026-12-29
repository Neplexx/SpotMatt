import requests
import spotipy
from dotenv import load_dotenv
from spotipy.oauth2 import SpotifyOAuth

load_dotenv()

# Les permissions (scopes) nécessaires pour notre cahier des charges :
SCOPES = (
    "user-top-read "           # Lire tes Top Tracks (court et long terme)
    "user-follow-read "        # Lire les artistes que tu suis (garde-fou doublons)
    "user-library-read "       # Lire tes titres likés
    "playlist-modify-private " # Créer une playlist privée
    "playlist-modify-public"   # Créer une playlist publique
)


def get_spotify_client() -> spotipy.Spotify:
    """Initialise et retourne le client Spotipy connecté à ton compte.

    retries=0 : sur un 429 (rate limit) spotipy dormirait pendant toute la durée du Retry-After,
    parfois des heures, sans rien afficher. On préfère échouer tout de suite (voir api_cache.RateLimited).
    """
    auth_manager = SpotifyOAuth(scope=SCOPES)
    return spotipy.Spotify(auth_manager=auth_manager, retries=0, status_retries=0, requests_timeout=15)


def get_user_top_tracks(
    sp: spotipy.Spotify,
    limit_per_range: int = 50,
    include_medium_term: bool = True,
    saved_tracks_limit: int = 100,
) -> list[dict]:
    """
    Extraction multi-temporelle :
    Récupère tes Top Tracks à court terme (~4 semaines), moyen terme (~6 mois)
    et long terme (plusieurs années), ainsi que tes derniers titres likés pour
    maximiser les correspondances avec les datasets locaux.
    """
    time_ranges = ["short_term", "long_term"]
    if include_medium_term:
        time_ranges.append("medium_term")

    tracks_by_id: dict[str, dict] = {}

    for time_range in time_ranges:
        response = sp.current_user_top_tracks(limit=limit_per_range, time_range=time_range)
        for item in response.get("items", []):
            track_id = item.get("id")
            if not track_id:
                continue

            artist_names = [artist["name"] for artist in item.get("artists", [])]
            artist_ids = [artist["id"] for artist in item.get("artists", []) if artist.get("id")]

            if track_id in tracks_by_id:
                existing_ranges = tracks_by_id[track_id]["time_ranges"]
                if time_range not in existing_ranges:
                    existing_ranges.append(time_range)
            else:
                tracks_by_id[track_id] = {
                    "track_id": track_id,
                    "track_name": item["name"],
                    "artists": ";".join(artist_names),  # Même format que dataset.csv
                    "artist_list": artist_names,
                    "artist_ids": artist_ids,
                    "album_name": item.get("album", {}).get("name", ""),
                    "popularity": item.get("popularity", 0),
                    "time_ranges": [time_range],
                }

    # Ajout des titres likés (Saved Tracks) — saved_tracks_limit <= 0 = pagination complète (max 2000)
    if saved_tracks_limit >= 0:
        max_saved = saved_tracks_limit if saved_tracks_limit > 0 else 2000
        for offset in range(0, max_saved, 50):
            batch_limit = min(50, max_saved - offset)
            saved_resp = sp.current_user_saved_tracks(limit=batch_limit, offset=offset)
            items = saved_resp.get("items", [])
            if not items:
                break
            for entry in items:
                item = entry.get("track")
                if not item or not item.get("id"):
                    continue
                track_id = item["id"]
                artist_names = [artist["name"] for artist in item.get("artists", [])]
                artist_ids = [artist["id"] for artist in item.get("artists", []) if artist.get("id")]
                if track_id in tracks_by_id:
                    if "saved" not in tracks_by_id[track_id]["time_ranges"]:
                        tracks_by_id[track_id]["time_ranges"].append("saved")
                else:
                    tracks_by_id[track_id] = {
                        "track_id": track_id,
                        "track_name": item["name"],
                        "artists": ";".join(artist_names),
                        "artist_list": artist_names,
                        "artist_ids": artist_ids,
                        "album_name": item.get("album", {}).get("name", ""),
                        "popularity": item.get("popularity", 0),
                        "time_ranges": ["saved"],
                    }
            if len(items) < batch_limit:
                break

    return list(tracks_by_id.values())


def get_known_artists(sp: spotipy.Spotify, top_tracks: list[dict] | None = None) -> set[str]:
    """
    Garde-fou des doublons :
    Récupère tous les artistes que tu suis sur Spotify + les artistes de tes Top Tracks.
    Retourne un ensemble (set) de noms d'artistes en minuscules pour un filtrage ultra-rapide.
    """
    known_artists: set[str] = set()

    # 1. Artistes suivis (avec pagination par curseur 'after')
    after = None
    while True:
        response = sp.current_user_followed_artists(limit=50, after=after)
        artists_Block = response.get("artists", {})
        items = artists_Block.get("items", [])
        for artist in items:
            known_artists.add(artist["name"].strip().lower())

        cursors = artists_Block.get("cursors", {})
        after = cursors.get("after") if cursors else None
        if not after:
            break

    # 2. Artistes issus de tes Top Tracks (car tu les connais déjà même sans être abonné)
    if top_tracks:
        for track in top_tracks:
            for artist_name in track.get("artist_list", []):
                known_artists.add(artist_name.strip().lower())

    return known_artists


def create_recommendation_playlist(sp: spotipy.Spotify, track_ids: list[str], name: str = "SpotMatt - Découvertes Hybrides", description: str = "Générée par SpotMatt (Moteur Hybride Content-Based + Collaboratif Anti-Pop)", public: bool = False) -> str:
    """
    Export 'One-Click' :
    Crée une playlist vierge sur ton compte Spotify et y injecte les track_ids recommandés.
    Retourne l'URL Spotify de la playlist créée.
    """
    if not track_ids:
        raise ValueError("La liste des track_ids à ajouter est vide.")

    # 1. Création de la playlist vierge (Spotify Dev Mode 2026 impose POST /v1/me/playlists au lieu de /users/{id}/playlists)
    try:
        playlist = sp._post(
            "me/playlists",
            payload={"name": name, "public": public, "description": description},
        )
    except (spotipy.SpotifyException, requests.RequestException, KeyError):
        user_id = sp.current_user()["id"]
        playlist = sp.user_playlist_create(
            user=user_id,
            name=name,
            public=public,
            description=description,
        )
    playlist_id = playlist["id"]

    # 2. Injection des titres (par paquets de 100 max, limite de l'API Spotify)
    for i in range(0, len(track_ids), 100):
        batch = track_ids[i : i + 100]
        try:
            sp.playlist_add_items(playlist_id=playlist_id, items=batch)
        except (spotipy.SpotifyException, requests.RequestException):
            uris = [t if t.startswith("spotify:track:") else f"spotify:track:{t}" for t in batch]
            sp._post(f"playlists/{playlist_id}/items", payload={"uris": uris})

    return playlist["external_urls"]["spotify"]


if __name__ == "__main__":
    sp = get_spotify_client()
    me = sp.current_user()
    print(f"✅ Connecté en tant que : {me['display_name']} ({me['id']})")

    # Test de l'extraction multi-temporelle
    top_tracks = get_user_top_tracks(sp, limit_per_range=50)
    print(f"🎵 Titres uniques extraits (court + long terme) : {len(top_tracks)}")

    if top_tracks:
        print("\nExemple des 3 premiers titres extraits :")
        for t in top_tracks[:3]:
            print(f"  - {t['track_name']} par {t['artists']} | Périodes: {t['time_ranges']} | Pop: {t['popularity']}")

    # Test du garde-fou des artistes connus
    known_artists = get_known_artists(sp, top_tracks=top_tracks)
    print(f"\n🛡️ Artistes connus identifiés (suivis + top tracks) : {len(known_artists)} artistes")
