"""Évaluation par masquage : mesure le rappel, la lift, la diversité des sources et la nouveauté.

Supporte plusieurs tirages aléatoires, le degré 2 et Last.fm (optionnel).
"""
import random

from spotmatt import config
from spotmatt.api_cache import ApiCache
from spotmatt.dataset_builder import _crawl_artist, _Graph, _seed_artists
from spotmatt.lastfm import LastFm


def _eval_single_split(
    sp,
    cache: ApiCache,
    user_tracks: list[dict],
    holdout_frac: float,
    ks: tuple[int, ...],
    n_seeds: int,
    rng_seed: int,
    degree2: bool,
    use_lastfm: bool,
) -> dict:
    seeds = _seed_artists(user_tracks, n_seeds)
    rng = random.Random(rng_seed)
    shuffled = seeds[:]
    rng.shuffle(shuffled)
    n_hold = max(1, int(len(shuffled) * holdout_frac))
    holdout, train = shuffled[:n_hold], shuffled[n_hold:]
    holdout_ids = {a_id for a_id, _, _ in holdout}
    train_ids = {a_id for a_id, _, _ in train}
    train_names = {config.norm_name(n) for _, n, _ in train}

    graph = _Graph()
    lastfm = LastFm(cache) if use_lastfm else None
    for a_id, name, w in train:
        _crawl_artist(sp, cache, graph, train_ids, train_names, a_id, name, w)
        if lastfm and lastfm.enabled:
            for sim_name, match in lastfm.similar_artists(name):
                sim_norm = config.norm_name(sim_name)
                if sim_norm and sim_norm not in train_names:
                    graph.add(f"lfm:{sim_norm}", sim_name, name, config.LINK_WEIGHT_SAME_RELEASE * match * w, "lastfm")

    if degree2:
        firsts = graph.resolve_top(config.MAX_DEGREE2_SOURCES, sp, cache, train_ids, cache_only=True)
        for d_id in firsts:
            d_name = graph.name[d_id]
            factor = config.DEGREE2_ATTENUATION * min(1.0, graph.score(d_id) / (2 * config.LINK_WEIGHT_SAME_TRACK))
            _crawl_artist(sp, cache, graph, train_ids | {d_id}, train_names, d_id, f"{d_name} (2e degré)", factor, max_album_inspections=1, cache_only=True)

    ranked = graph.ranked()
    reachable = holdout_ids & set(ranked)
    top30 = ranked[:30]
    distinct_sources = {src for aid in top30 for src in graph.edges.get(aid, {})}
    novel_share = sum(1 for aid in top30 if aid not in holdout_ids) / len(top30) if top30 else 0.0

    result = {
        "train": len(train),
        "holdout": len(holdout),
        "discovered": len(ranked),
        "reachable": len(reachable),
        "source_diversity_30": len(distinct_sources),
        "novelty_30": round(novel_share, 3),
        "per_k": {},
    }
    for k in ks:
        hits = len(set(ranked[:k]) & holdout_ids)
        random_hits = k * len(reachable) / len(ranked) if ranked else 0.0
        result["per_k"][k] = {
            "hits": hits,
            "recall": hits / len(holdout),
            "random_hits": round(random_hits, 2),
            "lift": round(hits / random_hits, 2) if random_hits else None,
        }
    return result


def evaluate_graph(
    sp,
    user_tracks,
    holdout_frac=0.3,
    ks=(10, 30, 50),
    n_seeds=60,
    rng_seed=0,
    rng_seeds=None,
    degree2=False,
    use_lastfm=False,
):
    cache = ApiCache()
    if rng_seeds is None:
        res = _eval_single_split(sp, cache, user_tracks, holdout_frac, ks, n_seeds, rng_seed, degree2, use_lastfm)
        cache.save()
        return res

    splits = [
        _eval_single_split(sp, cache, user_tracks, holdout_frac, ks, n_seeds, s, degree2, use_lastfm)
        for s in rng_seeds
    ]
    cache.save()
    agg_per_k = {}
    for k in ks:
        recalls = [sp_res["per_k"][k]["recall"] for sp_res in splits]
        lifts = [sp_res["per_k"][k]["lift"] for sp_res in splits if sp_res["per_k"][k]["lift"] is not None]
        agg_per_k[k] = {
            "hits": round(sum(sp_res["per_k"][k]["hits"] for sp_res in splits) / len(splits), 2),
            "recall": sum(recalls) / len(recalls),
            "lift": round(sum(lifts) / len(lifts), 2) if lifts else None,
        }
    return {
        "splits": len(splits),
        "source_diversity_30": round(sum(s["source_diversity_30"] for s in splits) / len(splits), 2),
        "novelty_30": round(sum(s["novelty_30"] for s in splits) / len(splits), 3),
        "per_k": agg_per_k,
    }


if __name__ == "__main__":
    import sys

    from spotmatt.spotify_client import get_spotify_client, get_user_top_tracks

    sys.stdout.reconfigure(encoding="utf-8")
    sp = get_spotify_client()
    tracks = get_user_top_tracks(sp, limit_per_range=50, include_medium_term=True, saved_tracks_limit=0)
    res = evaluate_graph(sp, tracks, rng_seeds=(0, 1, 2, 3, 4), degree2=True, use_lastfm=True)
    print(f"Tirages: {res['splits']} | diversité sources@30: {res['source_diversity_30']} | nouveauté@30: {res['novelty_30']:.0%}")
    for k, m in res["per_k"].items():
        print(f"top-{k:<3} hits moy: {m['hits']:<5} recall moy: {m['recall']:.0%} | gain moy x{m['lift']}")
