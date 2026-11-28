/**
 * Moteur de recommandation musical SpotMatt — Portage TypeScript fidèle à 100% de
 * `src/spotmatt/hybrid_mixer.py` et `src/spotmatt/feedback.py`.
 *
 * Permet un calcul instantané à 60 FPS directement dans le navigateur ou en PWA iOS hors-ligne.
 */

export interface Track {
	track_id: string;
	track_name: string;
	artists: string;
	artist_ids?: string;
	image?: string;
	why?: string;
	track_genre?: string;
	language?: string;
	release_year?: number | string;
	popularity?: number | null;
	artist_max_popularity?: number | null;
	collab_score?: number;
	content_score?: number;
	hybrid_score?: number;
	[key: string]: any;
}

export interface FeedbackState {
	liked: Record<string, string>; // artist_id -> artist_name
	disliked: Record<string, string>; // artist_id -> artist_name
	history: Array<Record<string, any>>;
	updated_at?: Record<string, number>; // artist_id -> epoch ms
	removed?: Record<string, number>; // artist_id -> epoch ms
}

export interface Edge {
	source: string;
	artist: string;
	weight?: number;
}

export interface FilterOptions {
	min_popularity?: number;
	max_popularity?: number;
	allowed_languages?: string[] | null;
	max_per_artist?: number;
	final_top_n?: number;
	known_artists?: string[] | Set<string>;
	user_tracks?: Array<{ track_id?: string; [key: string]: any }>;
}

/**
 * Nettoie une chaîne d'artistes séparés par des points-virgules en tableau de noms minuscules.
 */
export function cleanArtistNames(artistsStr: string | null | undefined): string[] {
	if (!artistsStr) return [];
	return String(artistsStr)
		.split(';')
		.map((a) => a.trim().toLowerCase())
		.filter((a) => a.length > 0);
}

/**
 * Nettoie une chaîne d'IDs d'artistes séparés par des points-virgules.
 */
export function cleanArtistIds(artistIdsStr: string | null | undefined): string[] {
	if (!artistIdsStr) return [];
	return String(artistIdsStr)
		.split(';')
		.map((a) => a.trim())
		.filter((a) => a.length > 0);
}

/**
 * Reproduit fidèlement `feedback.apply_feedback(df)` :
 * 1. Retire les artistes déjà évalués (👍 ou 👎, y compris en featuring).
 * 2. Retire les titres déjà exportés dans l'historique.
 * 3. Ajuste dynamiquement collab_score selon les branches 👍/👎 du graphe.
 */
export function applyFeedback(
	tracks: Track[],
	feedbackState: FeedbackState,
	edges?: Edge[]
): Track[] {
	if (!tracks || tracks.length === 0) return [];

	const evaluatedIds = new Set([
		...Object.keys(feedbackState.liked || {}),
		...Object.keys(feedbackState.disliked || {})
	]);

	const seenTracks = new Set<string>();
	if (Array.isArray(feedbackState.history)) {
		for (const h of feedbackState.history) {
			if (Array.isArray(h.track_ids)) {
				for (const tid of h.track_ids) {
					if (tid) seenTracks.add(tid);
				}
			}
		}
	}

	// 1. Filtrage des artistes déjà évalués et morceaux déjà exportés
	const unratedTracks: Track[] = [];
	for (const t of tracks) {
		if (seenTracks.has(t.track_id)) continue;

		const ids = cleanArtistIds(t.artist_ids);
		const hasEvaluated = ids.some((id) => evaluatedIds.has(id));
		if (hasEvaluated) continue;

		unratedTracks.push({ ...t });
	}

	if (unratedTracks.length === 0) return [];

	// 2. Préparation des noms pour l'ajustement contextuel
	const likedNames = new Set(
		Object.values(feedbackState.liked || {})
			.filter(Boolean)
			.map((n) => n.trim().toLowerCase())
	);

	const dislikedNames = new Set(
		Object.values(feedbackState.disliked || {})
			.filter(Boolean)
			.map((n) => n.trim().toLowerCase())
	);

	if (likedNames.size === 0 && dislikedNames.size === 0) {
		return unratedTracks;
	}

	const boostedSources = new Set<string>(likedNames);
	if (edges && edges.length > 0 && likedNames.size > 0) {
		for (const edge of edges) {
			const art = (edge.artist || '').trim().toLowerCase();
			if (likedNames.has(art) && edge.source) {
				boostedSources.add(edge.source.trim().toLowerCase());
			}
		}
	}
	for (const dName of dislikedNames) {
		boostedSources.delete(dName);
	}

	// 3. Application des multiplicateurs sur le score collaboratif
	const escapeRegex = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
	const toArtistRegex = (name: string) =>
		new RegExp(`(?:^|[^\\p{L}\\p{N}_])${escapeRegex(name)}(?:$|[^\\p{L}\\p{N}_])`, 'iu');
	const dislikedRegexes = Array.from(dislikedNames).filter(Boolean).map(toArtistRegex);
	const boostedRegexes = Array.from(boostedSources).filter(Boolean).map(toArtistRegex);

	return unratedTracks.map((t) => {
		const context = `${t.why || ''} ${t.track_genre || ''}`.toLowerCase();
		let multiplier = 1.0;

		for (const re of dislikedRegexes) {
			if (re.test(context)) {
				multiplier *= 0.7;
			}
		}

		for (const re of boostedRegexes) {
			if (re.test(context)) {
				multiplier *= 1.12;
			}
		}

		const baseScore = typeof t.collab_score === 'number' ? t.collab_score : 0.0;
		const adjusted = Math.min(1.0, Math.max(0.0, +(baseScore * multiplier).toFixed(4)));

		return {
			...t,
			collab_score: adjusted,
			content_score: adjusted,
			hybrid_score: adjusted
		};
	});
}

/**
 * Reproduit fidèlement `hybrid_mixer.fuse_and_filter_recommendations` :
 * - Contrôle de l'obscurité (min_popularity <= popularity <= max_popularity, null conservé)
 * - Filtre artist_max_popularity <= max_popularity + 20
 * - Filtre des langues autorisées
 * - Exclusion des artistes connus et titres de l'utilisateur
 * - Tri par collab_score décroissant
 * - Diversité : max `max_per_artist` titres par artiste
 * - Troncature au `final_top_n`
 */
export function fuseAndFilterRecommendations(
	tracks: Track[],
	options: FilterOptions = {}
): Track[] {
	if (!tracks || tracks.length === 0) return [];

	const {
		min_popularity = 1,
		max_popularity = 100,
		allowed_languages = null,
		max_per_artist = 1,
		final_top_n = 30,
		known_artists = new Set<string>(),
		user_tracks = []
	} = options;

	const knownSet = new Set<string>();
	if (known_artists instanceof Set) {
		for (const a of known_artists) knownSet.add(a.trim().toLowerCase());
	} else if (Array.isArray(known_artists)) {
		for (const a of known_artists) knownSet.add(String(a).trim().toLowerCase());
	}

	const userTrackIds = new Set<string>(
		user_tracks.map((t) => t.track_id).filter((id): id is string => Boolean(id))
	);

	const allowedLangsSet =
		allowed_languages && allowed_languages.length > 0 ? new Set(allowed_languages) : null;

	const maxArtistPopThreshold = Math.min(100, max_popularity + 20);

	// 1. Filtrage individuel des pistes
	const candidates: Array<{ track: Track; artistListClean: string[] }> = [];

	for (const t of tracks) {
		// Exclusion des morceaux déjà écoutés par l'utilisateur
		if (userTrackIds.has(t.track_id)) continue;

		// 1.1 Obscurité (Anti-Pop) : si non nul / non NaN, doit respecter l'intervalle
		if (t.popularity != null && !isNaN(Number(t.popularity))) {
			const pop = Number(t.popularity);
			if (pop < min_popularity || pop > max_popularity) continue;
		}

		// 1.2 Limite popularité max de l'artiste
		if (t.artist_max_popularity != null && !isNaN(Number(t.artist_max_popularity))) {
			const amp = Number(t.artist_max_popularity);
			if (amp > maxArtistPopThreshold) continue;
		}

		// 1.3 Langues autorisées
		if (allowedLangsSet && t.language && !allowedLangsSet.has(t.language)) {
			continue;
		}

		// 1.4 Garde-fou anti-doublons (artistes déjà connus)
		const artistsClean = cleanArtistNames(t.artists);
		const isKnown = artistsClean.some((art) => knownSet.has(art));
		if (isKnown) continue;

		candidates.push({ track: t, artistListClean: artistsClean });
	}

	if (candidates.length === 0) return [];

	// 2. Tri par collab_score décroissant
	candidates.sort((a, b) => {
		const scoreA = Number(a.track.collab_score ?? 0);
		const scoreB = Number(b.track.collab_score ?? 0);
		return scoreB - scoreA;
	});

	// 3. Diversité : max_per_artist
	if (max_per_artist > 0) {
		const result: Track[] = [];
		const artistCounts = new Map<string, number>();

		for (const item of candidates) {
			const { track, artistListClean } = item;

			// Si l'un des artistes du morceau a atteint le quota, on ignore ce morceau
			const quotaExceeded = artistListClean.some(
				(a) => (artistCounts.get(a) ?? 0) >= max_per_artist
			);
			if (quotaExceeded) continue;

			result.push({
				...track,
				hybrid_score: track.collab_score
			});

			for (const a of artistListClean) {
				artistCounts.set(a, (artistCounts.get(a) ?? 0) + 1);
			}

			if (result.length >= final_top_n) break;
		}

		return result;
	}

	return candidates.slice(0, final_top_n).map((c) => ({
		...c.track,
		hybrid_score: c.track.collab_score
	}));
}

function canonicalRecord(rec?: Record<string, unknown>): string {
	const obj = rec || {};
	const sorted: Record<string, unknown> = {};
	for (const k of Object.keys(obj).sort()) {
		sorted[k] = obj[k];
	}
	return JSON.stringify(sorted);
}

/**
 * Fusionne local et remote par horodatage (`updated_at` / `removed`).
 * En cas d'égalité de timestamp, l'état local prime sur le distant.
 */
export function mergeFeedbackStates(
	local: FeedbackState,
	remote: Partial<FeedbackState>
): { merged: FeedbackState; changed: boolean } {
	const locLiked = local.liked || {};
	const locDisliked = local.disliked || {};
	const locRemoved = local.removed || {};
	const locUpdated = local.updated_at || {};

	const remLiked = remote.liked || {};
	const remDisliked = remote.disliked || {};
	const remRemoved = remote.removed || {};
	const remUpdated = remote.updated_at || {};

	const mergedLiked: Record<string, string> = {};
	const mergedDisliked: Record<string, string> = {};
	const mergedRemoved: Record<string, number> = {};
	const mergedUpdatedAt: Record<string, number> = {};

	const allIds = new Set<string>([
		...Object.keys(locLiked),
		...Object.keys(locDisliked),
		...Object.keys(locRemoved),
		...Object.keys(remLiked),
		...Object.keys(remDisliked),
		...Object.keys(remRemoved)
	]);

	for (const aid of allIds) {
		const locHas = aid in locLiked || aid in locDisliked || aid in locRemoved;
		const remHas = aid in remLiked || aid in remDisliked || aid in remRemoved;
		const tLoc = locUpdated[aid] ?? locRemoved[aid] ?? 0;
		const tRem = remUpdated[aid] ?? remRemoved[aid] ?? 0;

		const useLocal = locHas && (!remHas || tLoc >= tRem);
		if (useLocal) {
			if (aid in locLiked) {
				mergedLiked[aid] = locLiked[aid];
			} else if (aid in locDisliked) {
				mergedDisliked[aid] = locDisliked[aid];
			} else {
				mergedRemoved[aid] = locRemoved[aid];
			}
			if (aid in locUpdated || tLoc > 0) {
				mergedUpdatedAt[aid] = tLoc;
			}
		} else {
			if (aid in remLiked) {
				mergedLiked[aid] = remLiked[aid];
			} else if (aid in remDisliked) {
				mergedDisliked[aid] = remDisliked[aid];
			} else {
				mergedRemoved[aid] = remRemoved[aid];
			}
			if (aid in remUpdated || tRem > 0) {
				mergedUpdatedAt[aid] = tRem;
			}
		}
	}

	const seen = new Set<string>();
	const mergedHistory = [...(local.history || []), ...(remote.history || [])].filter((h) => {
		const k = JSON.stringify(h);
		if (seen.has(k)) return false;
		seen.add(k);
		return true;
	});

	const merged: FeedbackState = {
		liked: mergedLiked,
		disliked: mergedDisliked,
		history: mergedHistory,
		updated_at: mergedUpdatedAt,
		removed: mergedRemoved
	};

	const changed =
		canonicalRecord(merged.liked) !== canonicalRecord(remote.liked) ||
		canonicalRecord(merged.disliked) !== canonicalRecord(remote.disliked) ||
		canonicalRecord(merged.removed) !== canonicalRecord(remote.removed) ||
		merged.history.length !== (remote.history || []).length;

	return { merged, changed };
}
