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

export interface TrackVerdictEntry {
	artist_ids: string[];
	sources: string[];
	tags: string[];
	ts: number;
}

export type RecommendationMode = 'balanced' | 'close' | 'gems';

export interface FeedbackState {
	version?: number;
	liked: Record<string, string>; // artist_id -> artist_name (Plus de cet artiste / graine)
	disliked: Record<string, string>; // artist_id -> artist_name (Bannir l'artiste)
	liked_tracks?: Record<string, TrackVerdictEntry>;
	disliked_tracks?: Record<string, TrackVerdictEntry>;
	shown_at?: Record<string, number>; // track_id -> epoch ms (décroissance 14 jours)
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
	mode?: RecommendationMode;
	diversify?: boolean;
}

export function normName(text: string | null | undefined): string {
	if (!text) return '';
	return String(text)
		.normalize('NFKD')
		.replace(/\p{M}+/gu, '')
		.toLowerCase()
		.trim()
		.replace(/\s+/g, ' ');
}

export const MODE_WEIGHTS: Record<
	RecommendationMode,
	{ graph: number; tags: number; affinity: number; recency: number; discovery: number }
> = {
	balanced: { graph: 0.45, tags: 0.25, affinity: 0.15, recency: 0.1, discovery: 0.05 },
	close: { graph: 0.55, tags: 0.25, affinity: 0.15, recency: 0.05, discovery: 0.0 },
	gems: { graph: 0.3, tags: 0.25, affinity: 0.15, recency: 0.1, discovery: 0.2 }
};

/**
 * Nettoie une chaîne d'artistes séparés par des points-virgules en tableau normalisé (NFKD).
 */
export function cleanArtistNames(artistsStr: string | null | undefined): string[] {
	if (!artistsStr) return [];
	return String(artistsStr)
		.split(';')
		.map((a) => normName(a))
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
 * Reproduit fidèlement `feedback.apply_feedback(df)` (v2) :
 * - Retire les artistes évalués au niveau artiste, les titres 👎 et exportés.
 * - Calcule l'affinité lissée de Laplace par source `(likes+1)/(likes+dislikes+2)`.
 * - Utilise `sources` / `edges` directement (repli mot-entier sur `why` pour anciens CSV).
 * - Calcule `exposure_penalty` sur 14 jours sans plafonner `collab_score` à 1.0 avant tri.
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

	const dislikedTracksMap = feedbackState.disliked_tracks || {};
	const likedTracksMap = feedbackState.liked_tracks || {};
	const shownAtMap = feedbackState.shown_at || {};

	const seenTracks = new Set<string>(Object.keys(dislikedTracksMap));
	if (Array.isArray(feedbackState.history)) {
		for (const h of feedbackState.history) {
			if (Array.isArray(h.track_ids)) {
				for (const tid of h.track_ids) {
					if (tid) seenTracks.add(tid);
				}
			}
		}
	}

	const unratedTracks: Track[] = [];
	for (const t of tracks) {
		if (seenTracks.has(t.track_id)) continue;
		const ids = cleanArtistIds(t.artist_ids);
		if (ids.some((id) => evaluatedIds.has(id))) continue;
		unratedTracks.push({ ...t });
	}
	if (unratedTracks.length === 0) return [];

	const likedNames = new Set(
		Object.values(feedbackState.liked || {}).filter(Boolean).map((n) => normName(n))
	);
	const dislikedNames = new Set(
		Object.values(feedbackState.disliked || {}).filter(Boolean).map((n) => normName(n))
	);

	const srcLikes = new Map<string, number>();
	const srcDislikes = new Map<string, number>();
	for (const entry of Object.values(likedTracksMap)) {
		for (const s of entry?.sources || []) {
			const sn = normName(s);
			if (sn) srcLikes.set(sn, (srcLikes.get(sn) ?? 0) + 1);
		}
	}
	for (const entry of Object.values(dislikedTracksMap)) {
		for (const s of entry?.sources || []) {
			const sn = normName(s);
			if (sn) srcDislikes.set(sn, (srcDislikes.get(sn) ?? 0) + 1);
		}
	}

	const edgesMap = new Map<string, Set<string>>();
	const boostedSources = new Set<string>(likedNames);
	if (edges && edges.length > 0) {
		for (const edge of edges) {
			const sn = normName(edge.source);
			const an = normName(edge.artist);
			if (!sn || !an) continue;
			const sSet = edgesMap.get(an) ?? new Set<string>();
			sSet.add(sn);
			edgesMap.set(an, sSet);
			if (likedNames.has(an)) boostedSources.add(sn);
			if (dislikedNames.has(an)) srcDislikes.set(sn, (srcDislikes.get(sn) ?? 0) + 1);
		}
	}
	for (const dName of dislikedNames) {
		boostedSources.delete(dName);
	}

	const escapeRegex = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
	const toArtistRegex = (name: string) =>
		new RegExp(`(?:^|[^\\p{L}\\p{N}_])${escapeRegex(name)}(?:$|[^\\p{L}\\p{N}_])`, 'iu');
	const dislikedRegexes = Array.from(dislikedNames).filter(Boolean).map((n) => [n, toArtistRegex(n)] as const);
	const boostedRegexes = Array.from(boostedSources).filter(Boolean).map((n) => [n, toArtistRegex(n)] as const);

	const nowMs = Date.now();
	const decayWindowMs = 14 * 86400 * 1000;

	return unratedTracks.map((t) => {
		let trackSources: string[] = [];
		if (typeof t.sources === 'string' && t.sources.trim()) {
			trackSources = t.sources
				.split(';')
				.map((s: string) => normName(s))
				.filter(Boolean);
		} else if (edgesMap.size > 0 && t.artists) {
			for (const a of String(t.artists).split(';')) {
				const mapped = edgesMap.get(normName(a));
				if (mapped) trackSources.push(...mapped);
			}
		}

		const srcSet = new Set(trackSources);
		const context = trackSources.length === 0 ? normName(`${t.why || ''} ${t.track_genre || ''}`) : '';

		let aff = 0.5;
		if (srcSet.size > 0) {
			let sum = 0;
			for (const s of srcSet) {
				const l = srcLikes.get(s) ?? 0;
				const d = srcDislikes.get(s) ?? 0;
				sum += (l + 1) / (l + d + 2);
			}
			aff = sum / srcSet.size;
		}

		let multiplier = 1.0;
		for (const [name, re] of dislikedRegexes) {
			if (srcSet.has(name) || (context && re.test(context))) multiplier *= 0.7;
		}
		for (const [name, re] of boostedRegexes) {
			if (srcSet.has(name) || (context && re.test(context))) multiplier *= 1.12;
		}

		const ts = shownAtMap[t.track_id];
		let exposurePenalty = 0.0;
		if (ts && nowMs - ts < decayWindowMs) {
			const ageFrac = Math.max(0, (nowMs - ts) / decayWindowMs);
			exposurePenalty = +(0.25 * (1 - ageFrac)).toFixed(4);
		}

		const baseScore = typeof t.collab_score === 'number' ? t.collab_score : 0.0;
		const adjusted = Math.max(0.0, +(baseScore * multiplier).toFixed(4));

		return {
			...t,
			collab_score: adjusted,
			content_score: adjusted,
			hybrid_score: adjusted,
			affinity_score: +aff.toFixed(4),
			exposure_penalty: exposurePenalty
		};
	});
}

function computeHybridScore(
	t: Track,
	weights: { graph: number; tags: number; affinity: number; recency: number; discovery: number }
): number {
	let num = 0;
	let den = 0;

	const graphVal = typeof t.collab_score === 'number' && !isNaN(t.collab_score) ? t.collab_score : 0;
	num += weights.graph * graphVal;
	den += weights.graph;

	if (t.tag_similarity != null && !isNaN(Number(t.tag_similarity)) && weights.tags > 0) {
		num += weights.tags * Number(t.tag_similarity);
		den += weights.tags;
	}
	if (t.affinity_score != null && !isNaN(Number(t.affinity_score)) && weights.affinity > 0) {
		num += weights.affinity * Number(t.affinity_score);
		den += weights.affinity;
	}
	if (t.release_year != null && t.release_year !== '' && !isNaN(Number(t.release_year)) && weights.recency > 0) {
		const rec = Math.min(1, Math.max(0, (Number(t.release_year) - 2018) / 8));
		num += weights.recency * rec;
		den += weights.recency;
	}
	if (t.popularity != null && !isNaN(Number(t.popularity)) && weights.discovery > 0) {
		const disc = Math.min(1, Math.max(0, 1 - Number(t.popularity) / 100));
		num += weights.discovery * disc;
		den += weights.discovery;
	}

	const base = den > 0 ? num / den : graphVal;
	const penalty =
		t.exposure_penalty != null && !isNaN(Number(t.exposure_penalty)) ? Number(t.exposure_penalty) : 0;
	return +Math.max(0, base - penalty).toFixed(6);
}

/**
 * Reproduit fidèlement `hybrid_mixer.fuse_and_filter_recommendations` (parité stricte Python/TS) :
 * - Obscurité, langues (absente ou « Indéterminée » conservées), exclusion artistes connus / titres écoutés
 * - Score hybride sans plafonnement avant tri
 * - Priorité solo par artiste (repli feat si aucun solo)
 * - Diversité sources si `diversify=true`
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
		user_tracks = [],
		mode = 'balanced',
		diversify = false
	} = options;

	const knownSet = new Set<string>();
	if (known_artists instanceof Set) {
		for (const a of known_artists) knownSet.add(normName(a));
	} else if (Array.isArray(known_artists)) {
		for (const a of known_artists) knownSet.add(normName(String(a)));
	}

	const userTrackIds = new Set<string>(
		user_tracks.map((t) => t.track_id).filter((id): id is string => Boolean(id))
	);

	const allowedLangsSet =
		allowed_languages && allowed_languages.length > 0 ? new Set(allowed_languages) : null;

	const maxArtistPopThreshold = Math.min(100, max_popularity + 20);
	const weights = MODE_WEIGHTS[mode] ?? MODE_WEIGHTS.balanced;
	const hasHybridSignals = tracks.some(
		(t) =>
			t.tag_similarity != null ||
			t.affinity_score != null ||
			t.exposure_penalty != null
	);
	const useHybrid = hasHybridSignals || mode !== 'balanced';

	// 1. Filtrage individuel des pistes
	const candidates: Array<{ track: Track; artistListClean: string[]; sortScore: number }> = [];

	for (const t of tracks) {
		if (userTrackIds.has(t.track_id)) continue;

		if (t.popularity != null && !isNaN(Number(t.popularity))) {
			const pop = Number(t.popularity);
			if (pop < min_popularity || pop > max_popularity) continue;
		}

		if (t.artist_max_popularity != null && !isNaN(Number(t.artist_max_popularity))) {
			const amp = Number(t.artist_max_popularity);
			if (amp > maxArtistPopThreshold) continue;
		}

		// Parité Python/TS : langue absente ou « Indéterminée » conservée
		if (
			allowedLangsSet &&
			t.language &&
			t.language.trim() !== '' &&
			t.language !== 'Indéterminée' &&
			!allowedLangsSet.has(t.language)
		) {
			continue;
		}

		const artistsClean = cleanArtistNames(t.artists);
		if (artistsClean.some((art) => knownSet.has(art))) continue;

		const sortScore = useHybrid
			? computeHybridScore(t, weights)
			: Number(t.collab_score ?? 0);
		candidates.push({
			track: { ...t, hybrid_score: sortScore },
			artistListClean: artistsClean,
			sortScore
		});
	}

	if (candidates.length === 0) return [];

	// 2. Tri stable décroissant par sortScore
	candidates.sort((a, b) => b.sortScore - a.sortScore);

	// 3. Diversité : max_per_artist + solo-first + étalement sources
	if (max_per_artist > 0) {
		const numOrNeg = (v: unknown) => {
			if (v == null || v === '') return -1;
			const n = Number(v);
			return isNaN(n) ? -1 : n;
		};
		const soloByArtist = new Map<string, number[]>();
		for (let i = 0; i < candidates.length; i++) {
			const arts = candidates[i].artistListClean;
			if (arts.length === 1) {
				const list = soloByArtist.get(arts[0]) ?? [];
				list.push(i);
				soloByArtist.set(arts[0], list);
			}
		}
		for (const list of soloByArtist.values()) {
			list.sort((ia, ib) => {
				const scoreDiff = candidates[ib].sortScore - candidates[ia].sortScore;
				if (scoreDiff !== 0) return scoreDiff;
				const popDiff =
					numOrNeg(candidates[ib].track.popularity) - numOrNeg(candidates[ia].track.popularity);
				if (popDiff !== 0) return popDiff;
				const yearDiff =
					numOrNeg(candidates[ib].track.release_year) - numOrNeg(candidates[ia].track.release_year);
				if (yearDiff !== 0) return yearDiff;
				return ia - ib;
			});
		}

		const result: Track[] = [];
		const selectedIndices = new Set<number>();
		const artistCounts = new Map<string, number>();
		const pending = candidates.map((_, idx) => idx);
		let lastPrimarySource = '';

		while (pending.length > 0 && result.length < final_top_n) {
			let pickedPos = -1;
			for (let pos = 0; pos < pending.length; pos++) {
				const idx = pending[pos];
				if (selectedIndices.has(idx)) continue;
				const arts = candidates[idx].artistListClean;
				if (arts.some((a) => (artistCounts.get(a) ?? 0) >= max_per_artist)) continue;
				if (diversify && lastPrimarySource && pos < pending.length - 1) {
					const src = String(candidates[idx].track.sources ?? '').split(';')[0].trim().toLowerCase();
					if (src && src === lastPrimarySource) continue;
				}
				pickedPos = pos;
				break;
			}
			if (pickedPos === -1) {
				for (let pos = 0; pos < pending.length; pos++) {
					const idx = pending[pos];
					if (selectedIndices.has(idx)) continue;
					const arts = candidates[idx].artistListClean;
					if (!arts.some((a) => (artistCounts.get(a) ?? 0) >= max_per_artist)) {
						pickedPos = pos;
						break;
					}
				}
			}
			if (pickedPos === -1) break;

			const i = pending.splice(pickedPos, 1)[0];
			const { artistListClean } = candidates[i];
			let chosenIdx = i;
			if (artistListClean.length > 1) {
				const lead = artistListClean[0];
				const alt = (soloByArtist.get(lead) ?? []).find((si) => !selectedIndices.has(si));
				if (alt !== undefined) chosenIdx = alt;
			}

			const chosen = candidates[chosenIdx];
			selectedIndices.add(chosenIdx);
			result.push(chosen.track);
			for (const a of chosen.artistListClean) {
				artistCounts.set(a, (artistCounts.get(a) ?? 0) + 1);
			}
			lastPrimarySource = String(chosen.track.sources ?? '').split(';')[0].trim().toLowerCase();
		}

		return result;
	}

	return candidates.slice(0, final_top_n).map((c) => c.track);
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

	const mergeTrackMap = (
		locMap: Record<string, TrackVerdictEntry>,
		remMap: Record<string, TrackVerdictEntry>
	): Record<string, TrackVerdictEntry> => {
		const out: Record<string, TrackVerdictEntry> = {};
		for (const tid of new Set([...Object.keys(locMap), ...Object.keys(remMap)])) {
			const lv = locMap[tid];
			const rv = remMap[tid];
			if (lv && !rv) out[tid] = lv;
			else if (rv && !lv) out[tid] = rv;
			else out[tid] = (lv.ts ?? 0) >= (rv.ts ?? 0) ? lv : rv;
		}
		return out;
	};

	const mergedLikedTracks = mergeTrackMap(local.liked_tracks || {}, remote.liked_tracks || {});
	const mergedDislikedTracks = mergeTrackMap(
		local.disliked_tracks || {},
		remote.disliked_tracks || {}
	);
	for (const tid of Object.keys(mergedLikedTracks)) {
		if (tid in mergedDislikedTracks) {
			if ((mergedLikedTracks[tid].ts ?? 0) >= (mergedDislikedTracks[tid].ts ?? 0)) {
				delete mergedDislikedTracks[tid];
			} else {
				delete mergedLikedTracks[tid];
			}
		}
	}

	const mergedShownAt: Record<string, number> = {};
	const locShown = local.shown_at || {};
	const remShown = remote.shown_at || {};
	for (const tid of new Set([...Object.keys(locShown), ...Object.keys(remShown)])) {
		mergedShownAt[tid] = Math.max(locShown[tid] ?? 0, remShown[tid] ?? 0);
	}

	const merged: FeedbackState = {
		version: 2,
		liked: mergedLiked,
		disliked: mergedDisliked,
		liked_tracks: mergedLikedTracks,
		disliked_tracks: mergedDislikedTracks,
		shown_at: mergedShownAt,
		history: mergedHistory,
		updated_at: mergedUpdatedAt,
		removed: mergedRemoved
	};

	const changed =
		canonicalRecord(merged.liked) !== canonicalRecord(remote.liked) ||
		canonicalRecord(merged.disliked) !== canonicalRecord(remote.disliked) ||
		canonicalRecord(merged.liked_tracks) !== canonicalRecord(remote.liked_tracks) ||
		canonicalRecord(merged.disliked_tracks) !== canonicalRecord(remote.disliked_tracks) ||
		canonicalRecord(merged.shown_at) !== canonicalRecord(remote.shown_at) ||
		canonicalRecord(merged.removed) !== canonicalRecord(remote.removed) ||
		merged.history.length !== (remote.history || []).length;

	return { merged, changed };
}
