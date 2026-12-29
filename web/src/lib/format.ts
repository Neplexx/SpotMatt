import type { Track } from './recommender';

/** Retourne vrai si le titre est crédité à un seul artiste (pas de featuring). */
export function isSoloTrack(track: Track): boolean {
	const artists = String(track.artists || '')
		.split(';')
		.map((a) => a.trim())
		.filter(Boolean);
	return artists.length <= 1;
}

/** Une ligne courte pour situer l'artiste : « Via Ziak, Selug · rap », ou « Exploration · rap ». */
export function formatContext(track: Track, explore = false): string {
	const names = extractSources(track)
		.slice(0, 2)
		.map((s) => s.replace(/\s*\(2e degré\)$/, ''));
	const origin = explore ? 'Exploration' : names.length > 0 ? `Via ${names.join(', ')}` : '';
	return [origin, ...extractTags(track, 1)].filter(Boolean).join(' · ');
}

/** Retourne les tags lisibles (2 par défaut, pour un affichage discret). */
export function extractTags(track: Track, max = 2): string[] {
	if (typeof track.tags === 'string' && track.tags.trim()) {
		return track.tags
			.split(';')
			.map((t: string) => t.trim())
			.filter(Boolean)
			.slice(0, max);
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
