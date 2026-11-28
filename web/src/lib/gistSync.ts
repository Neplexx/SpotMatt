import { get, set, del } from 'idb-keyval';
import { mergeFeedbackStates, type Edge, type FeedbackState, type Track } from './recommender';
import { saveFeedback } from './storage';

export { mergeFeedbackStates };

const GIST_TOKEN_KEY = 'spotmatt_gist_token';
const GIST_ID_KEY = 'spotmatt_gist_id';
const GIST_FILENAME = 'spotmatt_feedback.json';
const GIST_BUNDLE_FILENAME = 'spotmatt_bundle.json';

export interface GistCatalog {
	version: number;
	exported_at: string;
	dataset: Track[];
	edges?: Edge[];
	profile?: { display_name?: string; id?: string; [key: string]: any };
	user_tracks?: Array<{ track_id: string; [key: string]: any }>;
	known_artists?: string[];
}

export interface GistConfig {
	token: string;
	gistId: string;
}

export function cleanGistId(raw: string): string {
	const trimmed = raw.trim();
	if (!trimmed) return '';
	const urlMatch = trimmed.match(/gist\.github\.com\/(?:[^/\s?#]+\/)?([a-f0-9]{16,64})/i);
	if (urlMatch) return urlMatch[1];
	return trimmed.replace(/\s+/g, '');
}

export function getGistConfig(): GistConfig | null {
	if (typeof localStorage === 'undefined') return null;
	try {
		const token = localStorage.getItem(GIST_TOKEN_KEY)?.trim();
		const gistId = localStorage.getItem(GIST_ID_KEY)?.trim();
		if (!token || !gistId) return null;
		return { token, gistId };
	} catch {
		return null;
	}
}

export async function loadGistConfig(): Promise<GistConfig | null> {
	const fromLs = getGistConfig();
	if (fromLs) return fromLs;

	try {
		const [idbToken, idbId] = await Promise.all([
			get<string>(GIST_TOKEN_KEY),
			get<string>(GIST_ID_KEY)
		]);
		const token = idbToken?.trim();
		const gistId = idbId?.trim();
		if (!token || !gistId) return null;

		if (typeof localStorage !== 'undefined') {
			try {
				localStorage.setItem(GIST_TOKEN_KEY, token);
				localStorage.setItem(GIST_ID_KEY, gistId);
			} catch {
				// Ignore localStorage quota/privacy errors
			}
		}
		return { token, gistId };
	} catch {
		return null;
	}
}

export function saveGistConfig(token: string, gistId: string): void {
	const cleanToken = token.replace(/\s+/g, '');
	const cleanId = cleanGistId(gistId);
	if (typeof localStorage !== 'undefined') {
		try {
			localStorage.setItem(GIST_TOKEN_KEY, cleanToken);
			localStorage.setItem(GIST_ID_KEY, cleanId);
		} catch {
			// Ignore localStorage quota/privacy errors
		}
	}
	set(GIST_TOKEN_KEY, cleanToken).catch(() => {});
	set(GIST_ID_KEY, cleanId).catch(() => {});
}

export function clearGistConfig(): void {
	if (typeof localStorage !== 'undefined') {
		try {
			localStorage.removeItem(GIST_TOKEN_KEY);
			localStorage.removeItem(GIST_ID_KEY);
		} catch {
			// Ignore localStorage errors
		}
	}
	del(GIST_TOKEN_KEY).catch(() => {});
	del(GIST_ID_KEY).catch(() => {});
}

/**
 * Configure la liaison avec un Gist GitHub.
 * Si un ID existant est fourni, vérifie son existence.
 * Sinon, cherche un Gist existant contenant `spotmatt_feedback.json`, ou en crée un nouveau.
 */
export async function setupGist(
	token: string,
	existingGistId?: string,
	currentFeedback?: FeedbackState,
	currentCatalog?: GistCatalog | null
): Promise<{ gistId: string; isNew: boolean }> {
	const cleanToken = token.replace(/\s+/g, '');
	const cleanId = existingGistId ? cleanGistId(existingGistId) : '';
	const headers: Record<string, string> = {
		Accept: 'application/vnd.github+json',
		Authorization: `Bearer ${cleanToken}`,
		'X-GitHub-Api-Version': '2022-11-28',
		'Content-Type': 'application/json'
	};

	if (cleanId) {
		const res = await fetch(`https://api.github.com/gists/${cleanId}`, { headers });
		if (!res.ok) {
			throw new Error(`Gist introuvable ou token GitHub invalide (code ${res.status}).`);
		}
		saveGistConfig(cleanToken, cleanId);
		return { gistId: cleanId, isNew: false };
	}

	// Cherche si un Gist contenant spotmatt_feedback.json existe déjà sur le compte
	try {
		const listRes = await fetch('https://api.github.com/gists?per_page=100', {
			headers,
			cache: 'no-cache'
		});
		if (listRes.ok) {
			const gists = (await listRes.json()) as Array<{
				id: string;
				files?: Record<string, unknown>;
			}>;
			const existing = gists.find(
				(g) => g.files && Object.prototype.hasOwnProperty.call(g.files, GIST_FILENAME)
			);
			if (existing?.id) {
				saveGistConfig(cleanToken, existing.id);
				return { gistId: existing.id, isNew: false };
			}
		}
	} catch {
		// En cas d'erreur réseau sur la liste, on tente la création ci-dessous
	}

	// Création automatique d'un nouveau Gist secret
	const files: Record<string, { content: string }> = {
		[GIST_FILENAME]: {
			content: JSON.stringify(
				currentFeedback || { liked: {}, disliked: {}, history: [] },
				null,
				2
			)
		}
	};
	if (currentCatalog && currentCatalog.dataset.length > 0) {
		files[GIST_BUNDLE_FILENAME] = {
			content: JSON.stringify(currentCatalog)
		};
	}

	const payload = {
		description: 'SpotMatt — Synchronisation Feedback (Secret)',
		public: false,
		files
	};

	const res = await fetch('https://api.github.com/gists', {
		method: 'POST',
		headers,
		body: JSON.stringify(payload)
	});

	if (!res.ok) {
		const err = await res.json().catch(() => ({}));
		throw new Error(`Échec création Gist : ${err.message || res.statusText}`);
	}

	const data = await res.json();
	const newId = data.id as string;
	saveGistConfig(cleanToken, newId);
	return { gistId: newId, isNew: true };
}

/**
 * Envoie les fichiers modifiés (avis et/ou catalogue) au Gist GitHub.
 */
export async function pushFeedbackToGist(
	state: FeedbackState,
	cfg?: GistConfig,
	catalog?: GistCatalog | null
): Promise<void> {
	const config = cfg || getGistConfig();
	if (!config) return;

	const headers = {
		Accept: 'application/vnd.github+json',
		Authorization: `Bearer ${config.token}`,
		'X-GitHub-Api-Version': '2022-11-28',
		'Content-Type': 'application/json'
	};

	const files: Record<string, { content: string }> = {
		[GIST_FILENAME]: {
			content: JSON.stringify(state, null, 2)
		}
	};
	if (catalog && catalog.dataset.length > 0) {
		files[GIST_BUNDLE_FILENAME] = {
			content: JSON.stringify(catalog)
		};
	}

	const payload = {
		description: 'SpotMatt — Synchronisation Feedback (Secret)',
		files
	};

	const res = await fetch(`https://api.github.com/gists/${config.gistId}`, {
		method: 'PATCH',
		headers,
		body: JSON.stringify(payload)
	});

	if (!res.ok) {
		console.warn(`[SpotMatt] Erreur push Gist: ${res.status}`);
	}
}

async function readGistFileJson<T>(file: any): Promise<T | null> {
	if (!file) return null;
	try {
		if (file.truncated && file.raw_url) {
			const rawRes = await fetch(file.raw_url, { cache: 'no-cache' });
			if (rawRes.ok) return (await rawRes.json()) as T;
		}
		if (file.content) {
			return JSON.parse(file.content) as T;
		}
	} catch (e) {
		console.warn('Erreur lecture fichier Gist:', e);
	}
	return null;
}

/**
 * Récupère le Gist, fusionne les avis et synchronise le catalogue (dataset + graphe) entre PC et téléphone.
 */
export async function syncGist(
	localFeedback: FeedbackState,
	localCatalog?: GistCatalog | null,
	options?: { pushCatalog?: boolean }
): Promise<{
	merged: FeedbackState;
	changed: boolean;
	remoteCatalog: GistCatalog | null;
	pushedCatalog: boolean;
} | null> {
	const config = await loadGistConfig();
	if (!config) return null;

	const headers = {
		Accept: 'application/vnd.github+json',
		Authorization: `Bearer ${config.token}`,
		'X-GitHub-Api-Version': '2022-11-28'
	};

	const res = await fetch(`https://api.github.com/gists/${config.gistId}`, {
		headers,
		cache: 'no-cache'
	});
	if (!res.ok) {
		throw new Error(`Impossible de contacter le Gist (code ${res.status})`);
	}

	const data = await res.json();
	const remoteFeedback =
		(await readGistFileJson<Partial<FeedbackState>>(data.files?.[GIST_FILENAME])) || {};
	const remoteBundle = await readGistFileJson<GistCatalog>(data.files?.[GIST_BUNDLE_FILENAME]);

	const { merged, changed } = mergeFeedbackStates(localFeedback, remoteFeedback);

	const hasLocalCatalog = !!localCatalog && Array.isArray(localCatalog.dataset) && localCatalog.dataset.length > 0;
	const hasRemoteCatalog = !!remoteBundle && Array.isArray(remoteBundle.dataset) && remoteBundle.dataset.length > 0;

	const shouldPushCatalog =
		hasLocalCatalog &&
		(!hasRemoteCatalog ||
			!!options?.pushCatalog ||
			(!!localCatalog?.exported_at &&
				(!remoteBundle?.exported_at || localCatalog.exported_at > remoteBundle.exported_at)));

	let remoteCatalogToApply: GistCatalog | null = null;
	if (
		!shouldPushCatalog &&
		hasRemoteCatalog &&
		(!hasLocalCatalog ||
			(!!remoteBundle?.exported_at &&
				(!localCatalog?.exported_at || remoteBundle.exported_at > localCatalog.exported_at)))
	) {
		remoteCatalogToApply = remoteBundle;
	}

	if (changed || shouldPushCatalog) {
		await pushFeedbackToGist(merged, config, shouldPushCatalog ? localCatalog : null);
	}

	await saveFeedback(merged);
	return {
		merged,
		changed,
		remoteCatalog: remoteCatalogToApply,
		pushedCatalog: shouldPushCatalog
	};
}

// Débounceur pour ne pas spammer l'API GitHub quand l'utilisateur clique vite
let pushTimer: ReturnType<typeof setTimeout> | null = null;
export function debouncedPushToGist(state: FeedbackState, delay = 1200): void {
	if (pushTimer) clearTimeout(pushTimer);
	pushTimer = setTimeout(() => {
		const sync = async () => {
			const cfg = getGistConfig() || (await loadGistConfig());
			if (!cfg) return;
			await pushFeedbackToGist(state, cfg);
		};
		sync().catch((e) => console.warn('Debounced Gist push failed:', e));
	}, delay);
}
