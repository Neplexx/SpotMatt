/**
 * Module de persistance IndexedDB (idb-keyval) & Synchronisation Hybride SpotMatt.
 * Permet à l'application de fonctionner 100% hors-ligne sur iPhone PWA avec un dataset complet.
 */
import { get, set, del } from 'idb-keyval';
import { mergeFeedbackStates, type Edge, type FeedbackState, type Track } from './recommender';
import { loadGistConfig, saveGistConfig } from './gistSync';

export interface SpotMattBundle {
	version: number;
	exported_at: string;
	dataset: Track[];
	edges?: Edge[];
	feedback: FeedbackState;
	profile: {
		display_name?: string;
		id?: string;
		[key: string]: any;
	};
	user_tracks: Array<{ track_id: string; [key: string]: any }>;
	known_artists: string[];
	gist_config?: { token?: string; gist_id?: string };
}

/** Copie JSON pure : IndexedDB ne sait pas cloner les proxies `$state` de Svelte 5. */
const plain = <T>(v: T): T => JSON.parse(JSON.stringify(v ?? null));

const KEYS = {
	DATASET: 'spotmatt_dataset',
	EDGES: 'spotmatt_edges',
	FEEDBACK: 'spotmatt_feedback',
	PROFILE: 'spotmatt_profile',
	USER_TRACKS: 'spotmatt_user_tracks',
	KNOWN_ARTISTS: 'spotmatt_known_artists'
};

export async function saveDataset(dataset: Track[]): Promise<void> {
	await set(KEYS.DATASET, plain(dataset));
}

export async function loadDataset(): Promise<Track[]> {
	try {
		const data = await get<Track[]>(KEYS.DATASET);
		return Array.isArray(data) ? data : [];
	} catch (e) {
		console.warn('Erreur lecture dataset idb-keyval:', e);
		return [];
	}
}

export async function saveEdges(edges: Edge[]): Promise<void> {
	await set(KEYS.EDGES, plain(edges));
}

export async function loadEdges(): Promise<Edge[]> {
	try {
		const data = await get<Edge[]>(KEYS.EDGES);
		return Array.isArray(data) ? data : [];
	} catch (e) {
		console.warn('Erreur lecture edges idb-keyval:', e);
		return [];
	}
}

export async function saveFeedback(feedback: FeedbackState): Promise<void> {
	await set(KEYS.FEEDBACK, plain(feedback));
}

export async function loadFeedback(): Promise<FeedbackState> {
	try {
		const data = await get<FeedbackState>(KEYS.FEEDBACK);
		if (data && typeof data === 'object') {
			return {
				liked: data.liked || {},
				disliked: data.disliked || {},
				history: Array.isArray(data.history) ? data.history : [],
				updated_at: data.updated_at || {},
				removed: data.removed || {}
			};
		}
	} catch (e) {
		console.warn('Erreur lecture feedback idb-keyval:', e);
	}
	return { liked: {}, disliked: {}, history: [], updated_at: {}, removed: {} };
}

export async function saveProfileData(
	profile: any,
	userTracks: any[],
	knownArtists: string[]
): Promise<void> {
	await Promise.all([
		set(KEYS.PROFILE, plain(profile || {})),
		set(KEYS.USER_TRACKS, plain(userTracks || [])),
		set(KEYS.KNOWN_ARTISTS, plain(knownArtists || []))
	]);
}

export async function loadProfileData(): Promise<{
	profile: any;
	userTracks: any[];
	knownArtists: string[];
}> {
	try {
		const [profile, userTracks, knownArtists] = await Promise.all([
			get(KEYS.PROFILE),
			get(KEYS.USER_TRACKS),
			get(KEYS.KNOWN_ARTISTS)
		]);
		return {
			profile: profile || {},
			userTracks: Array.isArray(userTracks) ? userTracks : [],
			knownArtists: Array.isArray(knownArtists) ? knownArtists : []
		};
	} catch (e) {
		console.warn('Erreur lecture profile idb-keyval:', e);
		return { profile: {}, userTracks: [], knownArtists: [] };
	}
}

/**
 * Crée et télécharge le fichier `spotmatt_bundle.json` pour transfert PC -> iPhone.
 */
export async function exportBundle(): Promise<void> {
	const [dataset, edges, feedback, { profile, userTracks, knownArtists }, gistCfg] =
		await Promise.all([
			loadDataset(),
			loadEdges(),
			loadFeedback(),
			loadProfileData(),
			loadGistConfig()
		]);

	const bundle: SpotMattBundle = {
		version: 1,
		exported_at: new Date().toISOString(),
		dataset,
		edges,
		feedback,
		profile,
		user_tracks: userTracks,
		known_artists: knownArtists,
		...(gistCfg ? { gist_config: { token: gistCfg.token, gist_id: gistCfg.gistId } } : {})
	};

	const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' });
	const url = URL.createObjectURL(blob);
	const a = document.createElement('a');
	a.href = url;
	a.download = `spotmatt_bundle_${new Date().toISOString().slice(0, 10)}.json`;
	document.body.appendChild(a);
	a.click();
	document.body.removeChild(a);
	URL.revokeObjectURL(url);
}

/**
 * Importe un fichier `spotmatt_bundle.json` et remplace les caches locaux.
 */
export async function importBundle(file: File): Promise<SpotMattBundle> {
	const text = await file.text();
	return applyBundle(JSON.parse(text) as Partial<SpotMattBundle>, true);
}

/** Applique un bundle déjà parsé (import manuel ou synchro automatique). */
export async function applyBundle(parsed: Partial<SpotMattBundle>, mergeFeedback = false): Promise<SpotMattBundle> {

	if (!parsed || !Array.isArray(parsed.dataset)) {
		throw new Error("Format de bundle invalide : clé 'dataset' manquante.");
	}

	const dataset = parsed.dataset;
	const edges = Array.isArray(parsed.edges) ? parsed.edges : [];
	let feedback: FeedbackState = {
		liked: parsed.feedback?.liked || {},
		disliked: parsed.feedback?.disliked || {},
		history: Array.isArray(parsed.feedback?.history) ? parsed.feedback.history : [],
		updated_at: parsed.feedback?.updated_at || {},
		removed: parsed.feedback?.removed || {}
	};
	if (mergeFeedback) {
		// Fusion horodatée : l'état local prime en cas d'égalité
		const local = await loadFeedback();
		feedback = mergeFeedbackStates(local, feedback).merged;
	}
	const profile = parsed.profile || {};
	const userTracks = Array.isArray(parsed.user_tracks) ? parsed.user_tracks : [];
	const knownArtists = Array.isArray(parsed.known_artists) ? parsed.known_artists : [];

	await Promise.all([
		saveDataset(dataset),
		saveEdges(edges),
		saveFeedback(feedback),
		saveProfileData(profile, userTracks, knownArtists)
	]);

	if (parsed.gist_config?.token && parsed.gist_config?.gist_id) {
		saveGistConfig(parsed.gist_config.token, parsed.gist_config.gist_id);
	}

	return {
		version: parsed.version || 1,
		exported_at: parsed.exported_at || new Date().toISOString(),
		dataset,
		edges,
		feedback,
		profile,
		user_tracks: userTracks,
		known_artists: knownArtists
	};
}


// ---------------------------------------------------------------------------
// Synchro automatique : dataset chiffré (AES-GCM) publié avec le site
// ---------------------------------------------------------------------------
const PASS_KEY = 'spotmatt_passphrase';
const SYNCED_KEY = 'spotmatt_synced_at';

function b64(s: string): Uint8Array {
	return Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
}

async function decryptBundle(enc: { salt: string; iv: string; data: string }, pass: string) {
	const base = await crypto.subtle.importKey('raw', new TextEncoder().encode(pass), 'PBKDF2', false, [
		'deriveKey'
	]);
	const key = await crypto.subtle.deriveKey(
		{ name: 'PBKDF2', salt: b64(enc.salt) as BufferSource, iterations: 200000, hash: 'SHA-256' },
		base,
		{ name: 'AES-GCM', length: 256 },
		false,
		['decrypt']
	);
	const buf = await crypto.subtle.decrypt(
		{ name: 'AES-GCM', iv: b64(enc.iv) as BufferSource },
		key,
		b64(enc.data) as BufferSource
	);
	return JSON.parse(new TextDecoder().decode(buf)) as Partial<SpotMattBundle>;
}

/**
 * Télécharge `dataset.enc` publié avec le site, le déchiffre et l'applique s'il est plus récent.
 * Retourne le bundle appliqué, `null` si rien de nouveau / aucun fichier publié.
 * Lève une erreur si le mot de passe est incorrect (il est alors oublié).
 */
export async function syncPublishedDataset(url: string): Promise<SpotMattBundle | null> {
	const res = await fetch(url, { cache: 'no-cache' }).catch(() => null);
	if (!res || !res.ok) return null;
	const enc = await res.json().catch(() => null);
	if (!enc || !enc.data) return null;
	if (localStorage.getItem(SYNCED_KEY) === enc.exported_at) return null;

	let pass = localStorage.getItem(PASS_KEY);
	if (!pass) pass = window.prompt('Mot de passe du dataset SpotMatt (une seule fois) :');
	if (!pass) return null;

	let bundle: Partial<SpotMattBundle>;
	try {
		bundle = await decryptBundle(enc, pass);
	} catch {
		localStorage.removeItem(PASS_KEY);
		throw new Error('Mot de passe incorrect');
	}
	localStorage.setItem(PASS_KEY, pass);
	const applied = await applyBundle(bundle, true);
	localStorage.setItem(SYNCED_KEY, enc.exported_at);
	return applied;
}
