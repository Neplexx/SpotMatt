"""Filtrage et classement final des recommandations issues du graphe collaboratif."""
import pandas as pd


def fuse_and_filter_recommendations(
    df_all: pd.DataFrame,
    content_recs: pd.DataFrame | None = None,
    collab_recs: pd.DataFrame | None = None,
    known_artists: set[str] | None = None,
    user_tracks: list[dict] | None = None,
    min_popularity: int = 1,
    max_popularity: int = 25,
    allowed_languages: list[str] | None = None,
    max_per_artist: int = 1,
    final_top_n: int = 30,
    **_unused_kwargs,
) -> pd.DataFrame:
    """
    Applique les filtres stricts sur le catalogue du graphe collaboratif :
    - Contrôle de l'obscurité (Anti-Pop : min_popularity <= popularity <= max_popularity, NaN conservé)
    - Filtre des langues autorisées
    - Exclusion stricte des artistes déjà connus et des titres déjà écoutés
    - Diversité : max `max_per_artist` titre(s) par artiste recommandé
    """
    if df_all.empty:
        return pd.DataFrame()

    filtered_df = df_all.copy()

    if collab_recs is not None and not collab_recs.empty and "collab_score" not in filtered_df.columns:
        collab_map = dict(zip(collab_recs["track_id"], collab_recs["collab_score"]))
        filtered_df["collab_score"] = filtered_df["track_id"].map(collab_map).fillna(0.0)

    if "artist_list_clean" not in filtered_df.columns:
        filtered_df["artist_list_clean"] = (
            filtered_df["artists"].astype(str).str.strip().str.lower().apply(
                lambda s: [a.strip() for a in s.split(";") if a.strip()]
            )
        )

    # 1. Filtre d'obscurité (Anti-Pop) — une popularité NaN (inconnue) n'est jamais rejetée
    if "popularity" in filtered_df.columns:
        pop = filtered_df["popularity"]
        filtered_df = filtered_df[
            pop.isna() | ((pop >= min_popularity) & (pop <= max_popularity))
        ].copy()

    if "artist_max_popularity" in filtered_df.columns:
        amp = filtered_df["artist_max_popularity"]
        filtered_df = filtered_df[amp.isna() | (amp <= min(100, max_popularity + 20))].copy()

    # 2. Filtre des langues sélectionnées
    if allowed_languages and "language" in filtered_df.columns:
        filtered_df = filtered_df[filtered_df["language"].isin(allowed_languages)].copy()

    # 3. Garde-fou anti-doublons (exclusion stricte des artistes et titres déjà connus)
    known_artists_lower = {a.strip().lower() for a in (known_artists or set())}
    user_track_ids = {t["track_id"] for t in (user_tracks or []) if t.get("track_id")}

    filtered_df = filtered_df[~filtered_df["track_id"].isin(user_track_ids)]
    filtered_df = filtered_df[
        ~filtered_df["artist_list_clean"].apply(
            lambda art_list: any(art in known_artists_lower for art in art_list)
        )
    ].copy()

    # 4. Tri par score collaboratif décroissant
    filtered_df["hybrid_score"] = filtered_df["collab_score"]
    filtered_df = filtered_df.sort_values(by="collab_score", ascending=False).reset_index(drop=True)

    # 5. Diversité des artistes dans la playlist finale (max_per_artist)
    if max_per_artist > 0 and not filtered_df.empty:
        selected_indices = []
        artist_counts: dict[str, int] = {}

        for idx, row in filtered_df.iterrows():
            artists_of_track = row["artist_list_clean"]
            if any(artist_counts.get(a, 0) >= max_per_artist for a in artists_of_track):
                continue
            selected_indices.append(idx)
            for a in artists_of_track:
                artist_counts[a] = artist_counts.get(a, 0) + 1
            if len(selected_indices) >= final_top_n:
                break

        return filtered_df.loc[selected_indices].reset_index(drop=True)

    return filtered_df.head(final_top_n).reset_index(drop=True)
