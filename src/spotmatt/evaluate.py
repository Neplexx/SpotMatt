"""Évaluation par masquage : le crawler retrouve-t-il des artistes que tu écoutes mais qu'on lui cache ?

On cache ~30 % de tes artistes, on crawle depuis les 70 % restants, puis on regarde où les artistes cachés
se classent dans le résultat. Comparé à un classement aléatoire, ça mesure si le graphe apporte un vrai signal.
"""
import random

from spotmatt.api_cache import ApiCache
from spotmatt.dataset_builder import _crawl_artist, _Graph, _seed_artists


def evaluate_graph(sp, user_tracks, holdout_frac=0.3, ks=(10, 30, 50), n_seeds=60, rng_seed=0, degree2=False):
    seeds = _seed_artists(user_tracks, n_seeds)
    rng = random.Random(rng_seed)
    shuffled = seeds[:]
    rng.shuffle(shuffled)
    n_hold = max(1, int(len(shuffled) * holdout_frac))
    holdout, train = shuffled[:n_hold], shuffled[n_hold:]
    holdout_ids = {a_id for a_id, _, _ in holdout}
    train_ids = {a_id for a_id, _, _ in train}
    train_names = {n.lower() for _, n, _ in train}

    cache, graph = ApiCache(), _Graph()
    for a_id, name, w in train:
        _crawl_artist(sp, cache, graph, train_ids, train_names, a_id, name, w)
    cache.save()

    ranked = graph.ranked()
    reachable = holdout_ids & set(ranked)
    result = {"train": len(train), "holdout": len(holdout), "discovered": len(ranked),
              "reachable": len(reachable), "per_k": {}}
    for k in ks:
        hits = len(set(ranked[:k]) & holdout_ids)
        # Espérance d'un tirage aléatoire parmi les artistes découverts
        random_hits = k * len(reachable) / len(ranked) if ranked else 0.0
        result["per_k"][k] = {"hits": hits, "recall": hits / len(holdout), "random_hits": round(random_hits, 2),
                              "lift": round(hits / random_hits, 2) if random_hits else None}
    return result


if __name__ == "__main__":
    import sys

    from spotmatt.spotify_client import get_spotify_client, get_user_top_tracks

    sys.stdout.reconfigure(encoding="utf-8")
    sp = get_spotify_client()
    tracks = get_user_top_tracks(sp, limit_per_range=50, include_medium_term=True, saved_tracks_limit=100)
    res = evaluate_graph(sp, tracks)
    print(f"Graines: {res['train']} | cachés: {res['holdout']} | artistes découverts: {res['discovered']} "
          f"| cachés atteignables: {res['reachable']}")
    for k, m in res["per_k"].items():
        print(f"top-{k:<3} retrouvés: {m['hits']:<3} recall: {m['recall']:.0%} | hasard: {m['random_hits']} | gain x{m['lift']}")
