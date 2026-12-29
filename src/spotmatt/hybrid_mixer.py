"""Filtrage, score hybride et classement final des recommandations SpotMatt."""
import pandas as pd

from spotmatt import config

MODE_WEIGHTS: dict[str, dict[str, float]] = {
    "balanced": {"graph": 0.35, "tags": 0.20, "affinity": 0.30, "recency": 0.10, "discovery": 0.05},
    "close": {"graph": 0.45, "tags": 0.20, "affinity": 0.30, "recency": 0.05, "discovery": 0.00},
    "gems": {"graph": 0.20, "tags": 0.20, "affinity": 0.30, "recency": 0.10, "discovery": 0.20},
}
FEAT_PENALTY = 0.85  # un titre avec featuring permet moins bien d'évaluer l'artiste


def _compute_hybrid_score(row: pd.Series, weights: dict[str, float]) -> float:
    """Calcule le score hybride pondéré avec repli neutre si tags/année/popularité sont absents."""
    num = 0.0
    den = 0.0

    graph_val = float(row["collab_score"]) if pd.notna(row.get("collab_score")) else 0.0
    num += weights["graph"] * graph_val
    den += weights["graph"]

    tag_sim = row.get("tag_similarity")
    if tag_sim is not None and pd.notna(tag_sim) and weights["tags"] > 0:
        num += weights["tags"] * float(tag_sim)
        den += weights["tags"]

    aff_val = row.get("affinity_score")
    if aff_val is not None and pd.notna(aff_val) and weights["affinity"] > 0:
        num += weights["affinity"] * float(aff_val)
        den += weights["affinity"]

    year_val = pd.to_numeric(row.get("release_year"), errors="coerce")
    if pd.notna(year_val) and weights["recency"] > 0:
        rec = min(1.0, max(0.0, (float(year_val) - 2018.0) / 8.0))
        num += weights["recency"] * rec
        den += weights["recency"]

    pop_val = pd.to_numeric(row.get("popularity"), errors="coerce")
    if pd.notna(pop_val) and weights["discovery"] > 0:
        disc = min(1.0, max(0.0, 1.0 - float(pop_val) / 100.0))
        num += weights["discovery"] * disc
        den += weights["discovery"]

    base = (num / den) if den > 0 else graph_val
    penalty = float(row["exposure_penalty"]) if pd.notna(row.get("exposure_penalty")) else 0.0
    return round(max(0.0, base - penalty), 6)


def fuse_and_filter_recommendations(
    df_all: pd.DataFrame,
    content_recs: pd.DataFrame | None = None,
    collab_recs: pd.DataFrame | None = None,
    known_artists: set[str] | None = None,
    user_tracks: list[dict] | None = None,
    min_popularity: int = 0,
    max_popularity: int = config.DEFAULT_MAX_POPULARITY,
    allowed_languages: list[str] | None = None,
    max_per_artist: int = 1,
    final_top_n: int = 30,
    mode: str = "balanced",
    diversify: bool = False,
    solo_only: bool = False,
) -> pd.DataFrame:
    """
    Applique les filtres stricts et le classement hybride :
    - Contrôle de l'obscurité (min_popularity <= popularity <= max_popularity, NaN conservé)
    - Filtre des langues autorisées (les langues absentes ou « Indéterminée » sont conservées : parité TS)
    - Exclusion stricte des artistes déjà connus et des titres déjà écoutés
    - Score hybride sans plafonnement avant tri
    - Priorité aux titres solo par artiste (repli feat si aucun solo)
    - Diversité : max `max_per_artist` titre(s) par artiste recommandé + étalement sources si `diversify=True`
    """
    if df_all.empty:
        return pd.DataFrame()

    filtered_df = df_all.copy()

    if collab_recs is not None and not collab_recs.empty and "collab_score" not in filtered_df.columns:
        collab_map = dict(zip(collab_recs["track_id"], collab_recs["collab_score"]))
        filtered_df["collab_score"] = filtered_df["track_id"].map(collab_map).fillna(0.0)

    if "artist_list_clean" not in filtered_df.columns:
        filtered_df["artist_list_clean"] = filtered_df["artists"].astype(str).apply(
            lambda s: [config.norm_name(a) for a in s.split(";") if a.strip()]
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

    # 2. Filtre des langues sélectionnées (parité TS : absent ou « Indéterminée » conservé)
    if allowed_languages and "language" in filtered_df.columns:
        lang_col = filtered_df["language"]
        filtered_df = filtered_df[
            lang_col.isna()
            | (lang_col.astype(str).str.strip() == "")
            | (lang_col.astype(str) == "Indéterminée")
            | lang_col.isin(allowed_languages)
        ].copy()

    # 3. Garde-fou anti-doublons (exclusion stricte des artistes et titres déjà connus)
    known_artists_norm = {config.norm_name(a) for a in (known_artists or set()) if a}
    user_track_ids = {t["track_id"] for t in (user_tracks or []) if t.get("track_id")}

    filtered_df = filtered_df[~filtered_df["track_id"].isin(user_track_ids)]
    filtered_df = filtered_df[
        ~filtered_df["artist_list_clean"].apply(
            lambda arts: (solo_only and len(arts) != 1) or any(config.norm_name(a) in known_artists_norm for a in arts)
        )
    ].copy()

    # (les featurings sont déjà écartés ci-dessus si `solo_only`)

    if filtered_df.empty:
        return filtered_df

    # 4. Score hybride décroissant (sans plafonnement avant le tri)
    weights = MODE_WEIGHTS.get(mode, MODE_WEIGHTS["balanced"])
    has_hybrid_signals = any(c in filtered_df.columns for c in ("tag_similarity", "affinity_score", "exposure_penalty"))
    if has_hybrid_signals or mode != "balanced":
        filtered_df["hybrid_score"] = filtered_df.apply(lambda r: _compute_hybrid_score(r, weights), axis=1)
        sort_col = "hybrid_score"
    else:
        filtered_df["hybrid_score"] = filtered_df["collab_score"].astype(float)
        sort_col = "hybrid_score"
    is_feat = filtered_df["artist_list_clean"].apply(len) > 1
    filtered_df.loc[is_feat, "hybrid_score"] *= FEAT_PENALTY

    # À score égal : le plus populaire, puis le plus récent (tri stable, parité TS)
    order = pd.DataFrame({"score": filtered_df[sort_col].astype(float)})
    for col in [c for c in ("popularity", "release_year") if c in filtered_df.columns]:
        order[col] = pd.to_numeric(filtered_df[col], errors="coerce").fillna(-1.0)
    order["position"] = range(len(order))
    ascending = [c == "position" for c in order.columns]
    order = order.sort_values(by=list(order.columns), ascending=ascending)
    filtered_df = filtered_df.iloc[order["position"].tolist()].reset_index(drop=True)

    # 5. Diversité des artistes dans la playlist finale (max_per_artist)
    # Préfère un titre solo (puis meilleur score / popularité / année) lorsqu'un artiste en possède,
    # et retombe sur ses featurings s'il n'a aucun titre solo disponible.
    if max_per_artist > 0 and not filtered_df.empty:
        def _tie_key(idx: int) -> tuple[float, float, float, int]:
            row = filtered_df.loc[idx]
            score = float(row[sort_col]) if pd.notna(row.get(sort_col)) else 0.0
            pop = float(row["popularity"]) if "popularity" in filtered_df.columns and pd.notna(row.get("popularity")) else -1.0
            year_val = pd.to_numeric(row.get("release_year"), errors="coerce") if "release_year" in filtered_df.columns else 0
            year = float(year_val) if pd.notna(year_val) else 0.0
            return (-score, -pop, -year, idx)

        solo_by_artist: dict[str, list[int]] = {}
        for idx, row in filtered_df.iterrows():
            artists_of_track = row["artist_list_clean"]
            if len(artists_of_track) == 1:
                solo_by_artist.setdefault(artists_of_track[0], []).append(idx)
        for a, idxs in solo_by_artist.items():
            idxs.sort(key=_tie_key)

        selected_indices: list[int] = []
        selected_set: set[int] = set()
        artist_counts: dict[str, int] = {}
        last_primary_source = ""

        pending = list(range(len(filtered_df)))
        while pending and len(selected_indices) < final_top_n:
            picked_pos = None
            for pos, idx in enumerate(pending):
                if idx in selected_set:
                    continue
                artists_of_track = filtered_df.loc[idx, "artist_list_clean"]
                if any(artist_counts.get(a, 0) >= max_per_artist for a in artists_of_track):
                    continue
                if diversify and last_primary_source and pos < len(pending) - 1:
                    src = str(filtered_df.loc[idx].get("sources", "")).split(";")[0].strip().lower()
                    if src and src == last_primary_source:
                        continue
                picked_pos = pos
                break
            if picked_pos is None:
                # Repli si tous les candidats restants partagent la même source
                for pos, idx in enumerate(pending):
                    if idx in selected_set:
                        continue
                    artists_of_track = filtered_df.loc[idx, "artist_list_clean"]
                    if not any(artist_counts.get(a, 0) >= max_per_artist for a in artists_of_track):
                        picked_pos = pos
                        break
            if picked_pos is None:
                break

            idx = pending.pop(picked_pos)
            artists_of_track = filtered_df.loc[idx, "artist_list_clean"]
            chosen_idx = idx
            if len(artists_of_track) > 1:
                lead = artists_of_track[0]
                alt = next((si for si in solo_by_artist.get(lead, ()) if si not in selected_set), None)
                if alt is not None:
                    chosen_idx = alt

            chosen_row = filtered_df.loc[chosen_idx]
            chosen_artists = chosen_row["artist_list_clean"]
            selected_indices.append(chosen_idx)
            selected_set.add(chosen_idx)
            for a in chosen_artists:
                artist_counts[a] = artist_counts.get(a, 0) + 1
            last_primary_source = str(chosen_row.get("sources", "")).split(";")[0].strip().lower()

        return filtered_df.loc[selected_indices].reset_index(drop=True)

    return filtered_df.head(final_top_n).reset_index(drop=True)
