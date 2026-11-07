import asyncio
import json
import os
import sys
import webbrowser
from pathlib import Path

import pandas as pd
from nicegui import run, ui

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from spotmatt import config, feedback
from spotmatt.api_cache import RateLimited
from spotmatt.data_loader import AVAILABLE_LANGUAGES, load_custom_api_dataset
from spotmatt.dataset_builder import build_custom_api_dataset
from spotmatt.hybrid_mixer import fuse_and_filter_recommendations
from spotmatt.spotify_client import (
    create_recommendation_playlist,
    get_known_artists,
    get_spotify_client,
    get_user_top_tracks,
)


def fetch_spotify_profile(saved_tracks_limit: int = 100) -> tuple[dict, list[dict], set[str]]:
    """Charge le profil Spotify (ou le cache local `data/profile_cache.json` en cas de RateLimit/hors-ligne)."""
    try:
        sp = get_spotify_client()
        me = sp.current_user()
        user_tracks = get_user_top_tracks(
            sp,
            limit_per_range=50,
            include_medium_term=True,
            saved_tracks_limit=saved_tracks_limit,
        )
        known_artists = get_known_artists(sp, top_tracks=user_tracks)
        config.PROFILE_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.PROFILE_CACHE_FILE.write_text(
            json.dumps(
                {"me": me, "user_tracks": user_tracks, "known_artists": sorted(known_artists)},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return me, user_tracks, known_artists
    except Exception:
        if config.PROFILE_CACHE_FILE.exists():
            saved = json.loads(config.PROFILE_CACHE_FILE.read_text(encoding="utf-8"))
            return saved.get("me", {}), saved.get("user_tracks", []), set(saved.get("known_artists", []))
        return {"display_name": "Mode Hors-Ligne"}, [], set()


def open_in_spotify(track_id: str, track_name: str = "") -> None:
    """Ouvre directement le morceau dans l'application Spotify Desktop (ou navigateur en secours)."""
    try:
        os.startfile(f"spotify:track:{track_id}")
        ui.notify(
            f"▶️ Lecture de « {track_name or track_id} » sur Spotify",
            color="negative",
            position="bottom-right",
        )
    except Exception:
        webbrowser.open(f"https://open.spotify.com/track/{track_id}")


STATE: dict = {
    "df_custom": pd.DataFrame(),
    "me": {},
    "user_tracks": [],
    "known_artists": set(),
    "loaded": False,
}


def ensure_initial_data() -> None:
    if not STATE["loaded"]:
        STATE["df_custom"] = load_custom_api_dataset()
        me, user_tracks, known_artists = fetch_spotify_profile(saved_tracks_limit=100)
        STATE["me"] = me
        STATE["user_tracks"] = user_tracks
        STATE["known_artists"] = known_artists
        STATE["loaded"] = True


@ui.page("/")
def index_page() -> None:
    ensure_initial_data()
    ui.dark_mode().enable()
    ui.colors(
        primary="#FF1744",
        secondary="#FF5252",
        accent="#FF2A54",
        dark="#0A0608",
        positive="#FF2A54",
        negative="#FF1744",
    )
    ui.add_head_html(
        """
        <link rel="preconnect" href="https://fonts.googleapis.com">
        <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
        <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@400;500;600;700;800&display=swap" rel="stylesheet">
        <style>
        body {
            background-color: #080507;
            background-image:
                radial-gradient(circle at 15% 0%, rgba(255, 23, 68, 0.16) 0%, transparent 42%),
                radial-gradient(circle at 85% 10%, rgba(213, 0, 50, 0.12) 0%, transparent 40%),
                radial-gradient(circle at 50% 100%, rgba(255, 42, 84, 0.08) 0%, transparent 50%);
            background-attachment: fixed;
            color: #FAF5F6;
            font-family: 'Outfit', system-ui, -apple-system, sans-serif;
        }
        .glass-panel {
            background: rgba(20, 12, 16, 0.72);
            backdrop-filter: blur(20px);
            -webkit-backdrop-filter: blur(20px);
            border: 1px solid rgba(255, 42, 84, 0.16);
            border-radius: 26px;
            box-shadow: 0 12px 40px rgba(0, 0, 0, 0.45);
        }
        .metric-pill {
            background: linear-gradient(145deg, rgba(30, 15, 21, 0.85), rgba(16, 9, 13, 0.9));
            border: 1px solid rgba(255, 23, 68, 0.22);
            border-radius: 24px;
            transition: all 0.25s cubic-bezier(0.22, 1, 0.36, 1);
        }
        .metric-pill:hover {
            border-color: rgba(255, 23, 68, 0.55);
            transform: translateY(-2px);
            box-shadow: 0 8px 28px rgba(255, 23, 68, 0.15);
        }
        .track-card {
            background: rgba(22, 13, 17, 0.78);
            border: 1px solid rgba(255, 255, 255, 0.06);
            border-radius: 22px;
            transition: all 0.2s cubic-bezier(0.22, 1, 0.36, 1);
        }
        .track-card:hover {
            background: rgba(34, 16, 23, 0.92);
            border-color: rgba(255, 23, 68, 0.48);
            transform: translateY(-2px) scale(1.003);
            box-shadow: 0 10px 30px rgba(255, 23, 68, 0.14);
        }
        .red-glow-btn {
            background: linear-gradient(135deg, #FF1744 0%, #FF4569 50%, #D50032 100%) !important;
            color: #FFFFFF !important;
            border-radius: 9999px !important;
            box-shadow: 0 6px 22px rgba(255, 23, 68, 0.38);
            transition: all 0.2s ease !important;
        }
        .red-glow-btn:hover {
            box-shadow: 0 8px 30px rgba(255, 23, 68, 0.6) !important;
            transform: translateY(-1px);
        }
        .album-art-wrap {
            position: relative;
            border-radius: 16px;
            overflow: hidden;
            box-shadow: 0 6px 18px rgba(0, 0, 0, 0.5);
        }
        .q-field--dark .q-chip {
            background: rgba(255, 23, 68, 0.22) !important;
            color: #FFFFFF !important;
            border: 1px solid rgba(255, 23, 68, 0.45);
            font-weight: 600;
        }
        .q-field--dark .q-chip .q-chip__content {
            color: #FFFFFF !important;
        }
        .q-field--dark .q-chip .q-chip__icon {
            color: rgba(255, 255, 255, 0.75) !important;
        }
        .q-field--outlined .q-field__control {
            background: rgba(0, 0, 0, 0.32) !important;
        }
        .q-field--outlined .q-field__control:before {
            border-color: rgba(255, 23, 68, 0.28) !important;
            border-width: 1px !important;
        }
        .q-field--outlined:hover .q-field__control:before {
            border-color: rgba(255, 23, 68, 0.6) !important;
        }
        .q-field--outlined.q-field--focused .q-field__control:after {
            border-color: #FF1744 !important;
            border-width: 1.5px !important;
        }
        .q-field--dark .q-field__label {
            color: rgba(254, 205, 211, 0.7) !important;
        }
        </style>
        """
    )

    filters = {
        "languages": ["Français 🇫🇷", "Anglais / International 🇬🇧"],
        "max_pop": 62,
        "min_pop": 1,
        "max_per_artist": 1,
        "final_top_n": 30,
        "min_year": config.DEFAULT_MIN_YEAR,
        "degree2": True,
        "playlist_name": "SpotMatt — Pépites Graphe Collaboratif",
        "is_public": False,
    }
    current_recs: dict[str, pd.DataFrame] = {"df": pd.DataFrame()}

    # =========================================================================
    # CONTENEUR CENTRAL UNIQUE (ZÉRO BARRE LATÉRALE)
    # =========================================================================
    with ui.column().classes("w-full max-w-6xl mx-auto px-4 sm:px-8 py-6 gap-6"):

        # ---------------------------------------------------------------------
        # 1. BARRE DE NAVIGATION FLOTTANTE ARRONDIE (HERO BAR)
        # ---------------------------------------------------------------------
        with ui.row().classes(
            "glass-panel w-full items-center justify-between px-6 py-4 rounded-full"
        ):
            with ui.row().classes("items-center gap-3.5"):
                with ui.element("div").classes(
                    "w-11 h-11 rounded-full flex items-center justify-center shadow-lg"
                ).style("background: linear-gradient(135deg, #FF1744, #D50032); box-shadow: 0 0 20px rgba(255,23,68,0.5);"):
                    ui.icon("graphic_eq", color="white", size="24px")
                with ui.column().classes("gap-0"):
                    with ui.row().classes("items-center gap-2"):
                        ui.label("SpotMatt").classes("text-2xl font-extrabold tracking-tight text-white")
                        ui.label("STUDIO").classes(
                            "text-[10px] font-extrabold tracking-widest px-2.5 py-0.5 rounded-full bg-[#FF1744]/20 text-[#FF4569] border border-[#FF1744]/40"
                        )
                    ui.label("Explorateur de graphe collaboratif au 1er & 2e degré").classes(
                        "text-xs text-rose-200/60 hidden sm:block"
                    )

            with ui.row().classes("items-center gap-3"):
                profile_badge = ui.label().classes(
                    "text-xs font-medium text-rose-100/90 bg-white/5 border border-white/10 px-4 py-2 rounded-full"
                )

                async def run_crawler() -> None:
                    crawl_btn.disable()
                    crawl_progress.set_value(0.0)
                    crawl_banner.classes(remove="hidden")
                    crawl_status.set_text("Initialisation du crawler Spotify API...")
                    loop = asyncio.get_running_loop()

                    def progress_cb(p: float, msg: str) -> None:
                        loop.call_soon_threadsafe(crawl_progress.set_value, min(1.0, float(p)))
                        loop.call_soon_threadsafe(crawl_status.set_text, msg)

                    def work():
                        sp_live = get_spotify_client()
                        return build_custom_api_dataset(
                            sp=sp_live,
                            user_tracks=STATE["user_tracks"],
                            known_artists=STATE["known_artists"],
                            degree2=filters["degree2"],
                            min_year=filters["min_year"],
                            extra_seeds=feedback.liked_seeds(),
                            progress_callback=progress_cb,
                        )

                    try:
                        await run.io_bound(work)
                        STATE["df_custom"] = load_custom_api_dataset()
                        ui.notify(f"✨ Dataset mis à jour ({len(STATE['df_custom'])} titres) !", color="positive")
                    except RateLimited as exc:
                        STATE["df_custom"] = load_custom_api_dataset()
                        ui.notify(
                            f"⏳ {exc} — Dataset sauvegardé avec {len(STATE['df_custom'])} titres en cache.",
                            color="warning",
                            timeout=8000,
                        )
                    except Exception as exc:
                        ui.notify(f"❌ Erreur lors du crawl : {exc}", color="negative", timeout=8000)
                    finally:
                        crawl_btn.enable()
                        crawl_banner.classes(add="hidden")
                        refresh_ui()

                crawl_btn = (
                    ui.button("🔄 Actualiser le Graphe", on_click=run_crawler)
                    .props("unelevated no-caps")
                    .classes("red-glow-btn px-5 py-2 text-xs font-bold")
                )

        # Bannière de progression du crawler (visible uniquement pendant un crawl)
        with ui.column().classes("glass-panel w-full px-6 py-4 gap-2 hidden") as crawl_banner:
            crawl_status = ui.label("Exploration en cours...").classes("text-xs font-medium text-rose-200")
            crawl_progress = ui.linear_progress(value=0.0, show_value=False, color="primary").classes(
                "w-full rounded-full"
            )

        # ---------------------------------------------------------------------
        # 2. COMPTEURS BENTO (4 PILULES ARRONDIS)
        # ---------------------------------------------------------------------
        metrics_row = ui.row().classes("w-full grid grid-cols-2 lg:grid-cols-4 gap-4")

        # ---------------------------------------------------------------------
        # 3. CONSOLE DE MIXAGE & FILTRES (BENTO STUDIO CENTRALE)
        # ---------------------------------------------------------------------
        with ui.column().classes("glass-panel w-full p-6 gap-5"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-3"):
                with ui.row().classes("items-center gap-2.5"):
                    ui.icon("tune", color="#FF1744", size="22px")
                    ui.label("Console de Filtrage & Calibrage").classes("text-base font-bold text-white tracking-tight")
                with ui.row().classes("items-center gap-4 flex-wrap"):
                    if os.getenv(config.LASTFM_ENV_KEY):
                        ui.label("● Last.fm connecté").classes(
                            "text-xs font-semibold text-[#FF4569] bg-[#FF1744]/15 border border-[#FF1744]/30 px-3 py-1 rounded-full"
                        )
                    deg2_switch = ui.switch("Explorer le 2e degré", value=filters["degree2"]).props("color=primary dense").classes(
                        "text-xs text-rose-100/80"
                    )
                    deg2_switch.on_value_change(lambda e: filters.update(degree2=bool(e.value)))

            # Grille des 4 curseurs principaux
            with ui.row().classes("w-full grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5"):
                # Curseur 1 : Obscurité Max
                with ui.column().classes("bg-black/30 border border-white/5 rounded-2xl p-4 gap-1.5"):
                    with ui.row().classes("w-full justify-between items-center"):
                        ui.label("🕵️ Popularité Max").classes("text-xs font-medium text-rose-200/70")
                        max_pop_lbl = ui.label(f"{filters['max_pop']}/100").classes(
                            "text-xs font-extrabold text-[#FF4569] bg-[#FF1744]/15 px-2.5 py-0.5 rounded-full"
                        )
                    max_pop_slider = ui.slider(min=5, max=100, step=1, value=filters["max_pop"]).props("color=primary")
                    max_pop_slider.on_value_change(
                        lambda e: (
                            filters.update(max_pop=int(e.value)),
                            max_pop_lbl.set_text(f"{int(e.value)}/100"),
                            refresh_ui(),
                        )
                    )

                # Curseur 2 : Obscurité Min
                with ui.column().classes("bg-black/30 border border-white/5 rounded-2xl p-4 gap-1.5"):
                    with ui.row().classes("w-full justify-between items-center"):
                        ui.label("🔥 Popularité Min").classes("text-xs font-medium text-rose-200/70")
                        min_pop_lbl = ui.label(f"{filters['min_pop']}/100").classes(
                            "text-xs font-extrabold text-[#FF4569] bg-[#FF1744]/15 px-2.5 py-0.5 rounded-full"
                        )
                    min_pop_slider = ui.slider(min=0, max=30, step=1, value=filters["min_pop"]).props("color=primary")
                    min_pop_slider.on_value_change(
                        lambda e: (
                            filters.update(min_pop=int(e.value)),
                            min_pop_lbl.set_text(f"{int(e.value)}/100"),
                            refresh_ui(),
                        )
                    )

                # Curseur 3 : Max titres par artiste
                with ui.column().classes("bg-black/30 border border-white/5 rounded-2xl p-4 gap-1.5"):
                    with ui.row().classes("w-full justify-between items-center"):
                        ui.label("🎯 Max titres / artiste").classes("text-xs font-medium text-rose-200/70")
                        mpa_lbl = ui.label(str(filters["max_per_artist"])).classes(
                            "text-xs font-extrabold text-[#FF4569] bg-[#FF1744]/15 px-2.5 py-0.5 rounded-full"
                        )
                    mpa_slider = ui.slider(min=1, max=3, step=1, value=filters["max_per_artist"]).props("color=primary")
                    mpa_slider.on_value_change(
                        lambda e: (
                            filters.update(max_per_artist=int(e.value)),
                            mpa_lbl.set_text(str(int(e.value))),
                            refresh_ui(),
                        )
                    )

                # Curseur 4 : Nombre de titres + Année min du crawler
                with ui.column().classes("bg-black/30 border border-white/5 rounded-2xl p-4 gap-1.5"):
                    with ui.row().classes("w-full justify-between items-center"):
                        ui.label("🎵 Taille de la sélection").classes("text-xs font-medium text-rose-200/70")
                        topn_lbl = ui.label(f"{filters['final_top_n']} titres").classes(
                            "text-xs font-extrabold text-[#FF4569] bg-[#FF1744]/15 px-2.5 py-0.5 rounded-full"
                        )
                    topn_slider = ui.slider(min=10, max=50, step=5, value=filters["final_top_n"]).props("color=primary")
                    topn_slider.on_value_change(
                        lambda e: (
                            filters.update(final_top_n=int(e.value)),
                            topn_lbl.set_text(f"{int(e.value)} titres"),
                            refresh_ui(),
                        )
                    )

            # Ligne inférieure de la console : Langues + Année min + Export Spotify en 1 clic
            with ui.row().classes("w-full grid grid-cols-1 lg:grid-cols-12 gap-4 items-center pt-1"):
                with ui.row().classes("lg:col-span-5 items-center gap-3"):
                    lang_select = (
                        ui.select(
                            options=AVAILABLE_LANGUAGES,
                            value=filters["languages"],
                            multiple=True,
                            label="🌍 Scènes & Langues autorisées",
                        )
                        .props("use-chips dense rounded outlined dark color=primary")
                        .classes("w-full")
                    )
                    lang_select.on_value_change(lambda e: (filters.update(languages=list(e.value or [])), refresh_ui()))

                with ui.row().classes("lg:col-span-7 items-center gap-3 flex-wrap sm:flex-nowrap"):
                    playlist_input = (
                        ui.input(
                            label="Nom de la playlist à créer",
                            value=filters["playlist_name"],
                        )
                        .props("dense rounded outlined dark color=primary")
                        .classes("flex-grow")
                    )
                    playlist_input.on_value_change(lambda e: filters.update(playlist_name=str(e.value)))

                    pub_check = ui.checkbox("Publique", value=filters["is_public"]).props("color=primary dense").classes(
                        "text-xs text-rose-200/80"
                    )
                    pub_check.on_value_change(lambda e: filters.update(is_public=bool(e.value)))

                    async def export_playlist() -> None:
                        recs = current_recs["df"]
                        if recs.empty:
                            ui.notify("Aucun titre à exporter !", color="warning")
                            return
                        export_btn.disable()
                        try:
                            track_ids = recs["track_id"].astype(str).tolist()
                            desc = "Générée par SpotMatt | 100% nouveaux artistes connectés à mon écosystème (1er & 2e degré)."

                            def _create():
                                sp = get_spotify_client()
                                return create_recommendation_playlist(
                                    sp=sp,
                                    track_ids=track_ids,
                                    name=filters["playlist_name"],
                                    description=desc,
                                    public=filters["is_public"],
                                )

                            url = await run.io_bound(_create)
                            feedback.record_playlist(track_ids)
                            ui.notify("🎉 Playlist créée sur ton compte Spotify !", color="positive")
                            webbrowser.open(url)
                            refresh_ui()
                        except Exception as exc:
                            ui.notify(f"❌ Erreur export Spotify : {exc}", color="negative", timeout=8000)
                        finally:
                            export_btn.enable()

                    export_btn = (
                        ui.button("🎧 Exporter vers Spotify", on_click=export_playlist)
                        .props("unelevated no-caps")
                        .classes("red-glow-btn px-5 py-2.5 text-xs font-bold flex-shrink-0")
                    )

        # ---------------------------------------------------------------------
        # 4. HISTORIQUE DES AVIS (PANNEAU REPLIABLE RAFFINÉ)
        # ---------------------------------------------------------------------
        history_expansion = (
            ui.expansion("📜 Historique de tes avis — Modifier ou annuler", icon="history")
            .props(" header-class='text-rose-100 font-semibold'")
            .classes("glass-panel w-full px-3 py-1 text-sm overflow-hidden")
        )

        # ---------------------------------------------------------------------
        # 5. LISTE DES DÉCOUVERTES MUSICALES
        # ---------------------------------------------------------------------
        with ui.row().classes("w-full items-end justify-between px-1 pt-2"):
            with ui.column().classes("gap-0.5"):
                recs_header = ui.label().classes("text-2xl font-extrabold text-white tracking-tight")
                ui.label(
                    "Clique sur un morceau pour le lancer directement dans ton application Spotify Desktop, ou note-le avec 👍 / 👎."
                ).classes("text-xs text-rose-200/60")

        tracks_container = ui.column().classes("w-full gap-3 pb-10")

    # =========================================================================
    # ACTIONS INSTANTANÉES & RENDU DYNAMIQUE
    # =========================================================================
    def handle_verdict(artist_id: str, artist_name: str, liked: bool) -> None:
        feedback.record_verdict(artist_id, artist_name, liked=liked)
        icon = "❤️" if liked else "✕"
        msg = f"{icon} {artist_name} ajouté aux graines" if liked else f"{icon} {artist_name} écarté des recommandations"
        ui.notify(msg, color="positive" if liked else "dark", position="bottom-right")
        refresh_ui()

    def handle_remove_verdict(artist_id: str, artist_name: str) -> None:
        feedback.remove_verdict(artist_id)
        ui.notify(f"↩️ Avis annulé pour {artist_name}", color="info", position="bottom-right")
        refresh_ui()

    def refresh_ui() -> None:
        df_custom = STATE["df_custom"]
        known_artists = STATE["known_artists"]
        user_tracks = STATE["user_tracks"]
        liked_list = feedback.liked_seeds()
        disliked_list = feedback.disliked_artists()

        profile_name = STATE["me"].get("display_name") or STATE["me"].get("id") or "Utilisateur"
        profile_badge.set_text(f"● {profile_name}  ·  {len(user_tracks)} titres analysés")

        metrics_row.clear()
        with metrics_row:
            for icon_name, title, val, sub in [
                ("album", "Titres dans le graphe", len(df_custom), "Catalogue collaboratif"),
                (
                    "hub",
                    "Artistes découverts",
                    df_custom["artists"].nunique() if "artists" in df_custom.columns else 0,
                    "1er & 2e degré",
                ),
                ("shield", "Artistes connus exclus", len(known_artists), "Zéro doublon"),
                ("favorite", "Graines 👍 ajoutées", len(liked_list), f"{len(disliked_list)} bannis (👎)"),
            ]:
                with ui.row().classes("metric-pill px-5 py-4 items-center justify-between"):
                    with ui.column().classes("gap-0.5"):
                        ui.label(title).classes("text-xs font-medium text-rose-200/60")
                        ui.label(str(val)).classes("text-3xl font-extrabold text-white tracking-tight")
                        ui.label(sub).classes("text-[11px] text-[#FF4569]/80")
                    with ui.element("div").classes(
                        "w-11 h-11 rounded-2xl bg-[#FF1744]/15 border border-[#FF1744]/30 flex items-center justify-center"
                    ):
                        ui.icon(icon_name, color="#FF1744", size="22px")

        # Mise à jour de l'historique des avis
        history_expansion.text = (
            f"📜 Historique de tes avis ({len(liked_list)} 👍 J'aime  ·  {len(disliked_list)} 👎 Pas pour moi)"
        )
        history_expansion.clear()
        with history_expansion:
            entries = (
                [(a_id, a_name, True) for a_id, a_name in liked_list]
                + [(a_id, a_name, False) for a_id, a_name in disliked_list]
            )
            if not entries:
                ui.label("Aucun avis enregistré pour le moment.").classes("text-xs text-rose-200/50 p-3")
            else:
                with ui.row().classes("w-full grid grid-cols-1 md:grid-cols-2 gap-2 p-3 max-h-72 overflow-y-auto"):
                    for a_id, a_name, is_liked in entries:
                        with ui.row().classes(
                            "items-center justify-between bg-black/40 px-4 py-2.5 rounded-2xl border border-white/5"
                        ):
                            with ui.row().classes("items-center gap-2.5 min-w-0"):
                                badge_txt = "👍 Graine" if is_liked else "👎 Écarté"
                                badge_cls = (
                                    "bg-[#FF1744]/20 text-[#FF4569] border-[#FF1744]/40"
                                    if is_liked
                                    else "bg-white/5 text-neutral-400 border-white/10"
                                )
                                ui.label(badge_txt).classes(f"text-[11px] font-bold px-2.5 py-0.5 rounded-full border {badge_cls}")
                                ui.label(a_name).classes("text-sm font-semibold text-white truncate")
                            with ui.row().classes("items-center gap-1.5 flex-shrink-0"):
                                toggle_lbl = "Passer en 👎" if is_liked else "Passer en 👍"
                                ui.button(
                                    toggle_lbl,
                                    on_click=lambda _, i=a_id, n=a_name, lk=is_liked: handle_verdict(i, n, not lk),
                                ).props("flat dense no-caps size=sm color=grey-4").classes("rounded-full px-2.5")
                                ui.button(
                                    icon="delete_outline",
                                    on_click=lambda _, i=a_id, n=a_name: handle_remove_verdict(i, n),
                                ).props("flat round dense size=sm color=red-4").tooltip("Annuler cet avis")

        if df_custom.empty:
            current_recs["df"] = pd.DataFrame()
            recs_header.set_text("Aucune recommandation (Dataset vide)")
            tracks_container.clear()
            with tracks_container:
                ui.label("Clique sur « 🔄 Actualiser le Graphe » en haut à droite pour lancer l'exploration.").classes(
                    "text-sm text-rose-300"
                )
            return

        custom_clean = feedback.apply_feedback(df_custom)
        final_recs = fuse_and_filter_recommendations(
            df_all=custom_clean,
            known_artists=known_artists,
            user_tracks=user_tracks,
            min_popularity=filters["min_pop"],
            max_popularity=filters["max_pop"],
            allowed_languages=filters["languages"] if filters["languages"] else None,
            max_per_artist=filters["max_per_artist"],
            final_top_n=filters["final_top_n"],
        )
        current_recs["df"] = final_recs
        recs_header.set_text(f"🔥 Top {len(final_recs)} Découvertes Musicales")

        tracks_container.clear()
        with tracks_container:
            if final_recs.empty:
                with ui.column().classes("glass-panel w-full p-8 items-center justify-center gap-2"):
                    ui.icon("search_off", color="#FF1744", size="36px")
                    ui.label("Aucun titre ne correspond à ces filtres.").classes("text-base font-bold text-white")
                    ui.label("Augmente légèrement le curseur « Popularité Max » ou ajoute d'autres langues.").classes(
                        "text-xs text-rose-200/60"
                    )
                return

            for rank, (_, row) in enumerate(final_recs.iterrows(), 1):
                t_id = str(row["track_id"])
                t_name = str(row["track_name"])
                artists_str = str(row.get("artists", "")).replace(";", ", ")
                raw_ids = [a.strip() for a in str(row.get("artist_ids", "")).split(";") if a.strip()]
                raw_names = [a.strip() for a in str(row.get("artists", "")).split(";") if a.strip()]
                first_id = raw_ids[0] if raw_ids else ""
                first_name = raw_names[0] if raw_names else artists_str
                img_url = str(row.get("image", "") or "")
                why_txt = str(row.get("why", "") or row.get("track_genre", "") or "")
                lang_txt = str(row.get("language", "") or "")
                year_val = row.get("release_year")
                year_txt = str(int(year_val)) if pd.notna(year_val) and str(year_val) != "" else ""
                pop_val = row.get("popularity")
                pop_txt = f"Pop {int(pop_val)}/100" if pd.notna(pop_val) else "Underground"
                score_val = float(row.get("collab_score", 0.0))

                with ui.row().classes(
                    "track-card w-full items-center justify-between px-5 py-3.5 gap-4 no-wrap"
                ):
                    # Gauche : Rang + Pochette arrondie + Infos du titre
                    with ui.row().classes("items-center gap-4 flex-grow min-w-0 cursor-pointer").on(
                        "click", lambda _, tid=t_id, tn=t_name: open_in_spotify(tid, tn)
                    ):
                        ui.label(f"{rank:02d}").classes(
                            "text-xs font-extrabold text-[#FF4569]/70 w-6 text-center"
                        )
                        if img_url and img_url != "nan":
                            ui.image(img_url).classes("w-14 h-14 rounded-2xl object-cover flex-shrink-0 shadow-lg")
                        else:
                            with ui.element("div").classes(
                                "w-14 h-14 rounded-2xl bg-[#FF1744]/10 border border-[#FF1744]/20 flex items-center justify-center flex-shrink-0"
                            ):
                                ui.icon("music_note", color="#FF1744", size="24px")

                        with ui.column().classes("gap-0.5 min-w-0 flex-grow"):
                            with ui.row().classes("items-center gap-2 no-wrap"):
                                ui.label(t_name).classes(
                                    "text-base font-bold text-white truncate hover:text-[#FF4569] transition-colors"
                                )
                                if year_txt:
                                    ui.label(year_txt).classes(
                                        "text-[11px] font-semibold text-rose-200/50 bg-white/5 px-2 py-0.5 rounded-full flex-shrink-0"
                                    )
                            ui.label(artists_str).classes("text-sm font-semibold text-[#FF4569] truncate")
                            if why_txt:
                                ui.label(why_txt).classes("text-xs text-rose-100/50 truncate")

                    # Centre : Pilules raffinées (Langue, Popularité, Affinité)
                    with ui.row().classes("items-center gap-2 hidden md:flex flex-shrink-0"):
                        if lang_txt:
                            ui.label(lang_txt).classes(
                                "text-[11px] font-medium bg-white/5 border border-white/10 text-rose-100/80 px-3 py-1 rounded-full"
                            )
                        ui.label(pop_txt).classes(
                            "text-[11px] font-medium bg-white/5 border border-white/10 text-rose-100/80 px-3 py-1 rounded-full"
                        )
                        ui.label(f"Affinité {int(score_val * 100)}%").classes(
                            "text-xs font-extrabold bg-[#FF1744]/15 text-[#FF4569] border border-[#FF1744]/35 px-3.5 py-1 rounded-full"
                        )

                    # Droite : Boutons pilules arrondis (▶️ / 👍 / 👎)
                    with ui.row().classes("items-center gap-2 flex-shrink-0"):
                        ui.button(
                            icon="play_arrow",
                            on_click=lambda _, tid=t_id, tn=t_name: open_in_spotify(tid, tn),
                        ).props("round unelevated").classes("red-glow-btn").tooltip("Écouter sur Spotify Desktop")

                        ui.button(
                            "👍",
                            on_click=lambda _, aid=first_id, aname=first_name: handle_verdict(aid, aname, True),
                        ).props("unelevated").classes(
                            "rounded-full bg-white/5 hover:bg-[#FF1744]/25 border border-white/10 hover:border-[#FF1744] px-3 py-1.5 transition-all"
                        ).tooltip(f"J'aime {first_name} (ajouter aux graines)")

                        ui.button(
                            "👎",
                            on_click=lambda _, aid=first_id, aname=first_name: handle_verdict(aid, aname, False),
                        ).props("unelevated").classes(
                            "rounded-full bg-white/5 hover:bg-white/15 border border-white/10 px-3 py-1.5 transition-all"
                        ).tooltip(f"Pas pour moi ({first_name})")

    refresh_ui()


def main() -> None:
    ui.run(
        title="SpotMatt Studio — Explorateur Musical",
        favicon="🎧",
        dark=True,
        port=8080,
        reload=False,
        show=True,
    )


if __name__ in {"__main__", "__mp_main__"}:
    main()
