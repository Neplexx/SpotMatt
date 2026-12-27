import type { Track } from './recommender';

/** Retourne vrai si le titre est crédité à un seul artiste (pas de featuring). */
export function isSoloTrack(track: Track): boolean {
	const artists = String(track.artists || '')
		.split(';')
		.map((a) => a.trim())
		.filter(Boolean);
	return artists.length <= 1;
}

/** Transforme une raison technique ("3 connexion(s) : X (featuring/release)") en phrase lisible. */
export function formatReason(track: Track): string {
	const rawSources =
		typeof track.sources === 'string' && track.sources.trim()
			? track.sources
					.split(';')
					.map((s: string) => s.trim())
					.filter(Boolean)
			: [];

	if (rawSources.length > 0) {
		const top = rawSources.slice(0, 2);
		if (top.length === 1) return `Parce que vous écoutez ${top[0]}.`;
		return `Parce que vous écoutez ${top[0]} et ${top[1]}.`;
	}

	const why = String(track.why || '');
	if (!why) return 'Découverte liée à votre bibliothèque.';

	const afterColon = why.includes(':') ? why.split(':').slice(1).join(':') : why;
	const names = afterColon
		.split(',')
		.map((part) => part.replace(/\([^)]*\)/g, '').trim())
		.filter(Boolean)
		.slice(0, 2);

	if (names.length === 1) return `Parce que vous écoutez ${names[0]}.`;
	if (names.length >= 2) return `Parce que vous écoutez ${names[0]} et ${names[1]}.`;
	return why;
}

/** Remplace un faux pourcentage relatif par un libellé clair. */
export function formatAffinityLabel(
	score: number,
	maxScore: number
): { label: string; tone: 'high' | 'mid' | 'low' } {
	if (!maxScore || maxScore <= 0) return { label: 'Exploration', tone: 'low' };
	const ratio = score / maxScore;
	if (ratio >= 0.78) return { label: 'Très proche', tone: 'high' };
	if (ratio >= 0.5) return { label: 'Proche', tone: 'mid' };
	return { label: 'Exploration', tone: 'low' };
}

/** Retourne les tags lisibles (max 2) pour affichage discret. */
export function extractTags(track: Track): string[] {
	if (typeof track.tags === 'string' && track.tags.trim()) {
		return track.tags
			.split(';')
			.map((t: string) => t.trim())
			.filter(Boolean)
			.slice(0, 2);
	}
	const genre = String(track.track_genre || '');
	const m = genre.match(/^\[([^\]]+)\]/);
	if (!m) return [];
	return m[1]
		.split('/')
		.map((t) => t.trim())
		.filter(Boolean)
		.slice(0, 2);
}

/** Retourne les sources normalisées (max 4) pour apprentissage par titre. */
export function extractSources(track: Track): string[] {
	if (typeof track.sources === 'string' && track.sources.trim()) {
		return track.sources
			.split(';')
			.map((s: string) => s.trim())
			.filter(Boolean)
			.slice(0, 4);
	}
	const why = String(track.why || '');
	const afterColon = why.includes(':') ? why.split(':').slice(1).join(':') : '';
	return afterColon
		.split(',')
		.map((p) => p.replace(/\([^)]*\)/g, '').trim())
		.filter(Boolean)
		.slice(0, 4);
}
