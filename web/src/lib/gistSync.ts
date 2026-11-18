import { get, set, del } from 'idb-keyval';
import { mergeFeedbackStates, type FeedbackState } from './recommender';
import { saveFeedback } from './storage';

export { mergeFeedbackStates };

const GIST_TOKEN_KEY = 'spotmatt_gist_token';
const GIST_ID_KEY = 'spotmatt_gist_id';
const GIST_FILENAME = 'spotmatt_feedback.json';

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
	currentFeedback?: FeedbackState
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
	const payload = {
		description: 'SpotMatt — Synchronisation Feedback (Secret)',
		public: false,
		files: {
			[GIST_FILENAME]: {
				content: JSON.stringify(
					currentFeedback || { liked: {}, disliked: {}, history: [] },
					null,
					2
				)
			}
		}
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
 * Envoie l'état au Gist GitHub.
 */
export async function pushFeedbackToGist(state: FeedbackState, cfg?: GistConfig): Promise<void> {
	const config = cfg || getGistConfig();
	if (!config) return;

	const headers = {
		Accept: 'application/vnd.github+json',
		Authorization: `Bearer ${config.token}`,
		'X-GitHub-Api-Version': '2022-11-28',
		'Content-Type': 'application/json'
	};

	const payload = {
		description: 'SpotMatt — Synchronisation Feedback (Secret)',
		files: {
			[GIST_FILENAME]: {
				content: JSON.stringify(state, null, 2)
			}
		}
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

/**
 * Récupère le Gist, fusionne avec le local, pousse les ajouts locaux vers le Gist, et sauvegarde en IndexedDB.
 */
export async function syncGist(
	localFeedback: FeedbackState
): Promise<{ merged: FeedbackState; changed: boolean } | null> {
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
	const file = data.files?.[GIST_FILENAME];
	let remoteFeedback: Partial<FeedbackState> = {};
	if (file && file.content) {
		try {
			remoteFeedback = JSON.parse(file.content);
		} catch (e) {
			console.warn('Erreur JSON du fichier Gist:', e);
		}
	}

	const { merged, changed } = mergeFeedbackStates(localFeedback, remoteFeedback);

	if (changed) {
		// Le local avait des votes non présents sur le Gist -> on met à jour le Gist
		await pushFeedbackToGist(merged, config);
	}

	await saveFeedback(merged);
	return { merged, changed };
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
