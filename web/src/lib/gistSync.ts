import type { FeedbackState } from './recommender';
import { saveFeedback } from './storage';

const GIST_TOKEN_KEY = 'spotmatt_gist_token';
const GIST_ID_KEY = 'spotmatt_gist_id';
const GIST_FILENAME = 'spotmatt_feedback.json';

export interface GistConfig {
	token: string;
	gistId: string;
}

export function getGistConfig(): GistConfig | null {
	if (typeof localStorage === 'undefined') return null;
	const token = localStorage.getItem(GIST_TOKEN_KEY)?.trim();
	const gistId = localStorage.getItem(GIST_ID_KEY)?.trim();
	if (!token || !gistId) return null;
	return { token, gistId };
}

export function saveGistConfig(token: string, gistId: string): void {
	if (typeof localStorage === 'undefined') return;
	localStorage.setItem(GIST_TOKEN_KEY, token.trim());
	localStorage.setItem(GIST_ID_KEY, gistId.trim());
}

export function clearGistConfig(): void {
	if (typeof localStorage === 'undefined') return;
	localStorage.removeItem(GIST_TOKEN_KEY);
	localStorage.removeItem(GIST_ID_KEY);
}

/**
 * Configure la liaison avec un Gist GitHub.
 * Si un ID existant est fourni, vérifie son existence.
 * Sinon, crée automatiquement un Gist secret avec le feedback actuel.
 */
export async function setupGist(
	token: string,
	existingGistId?: string,
	currentFeedback?: FeedbackState
): Promise<{ gistId: string; isNew: boolean }> {
	const cleanToken = token.trim();
	const headers: Record<string, string> = {
		Accept: 'application/vnd.github+json',
		Authorization: `Bearer ${cleanToken}`,
		'X-GitHub-Api-Version': '2022-11-28',
		'Content-Type': 'application/json'
	};

	if (existingGistId && existingGistId.trim()) {
		const id = existingGistId.trim();
		const res = await fetch(`https://api.github.com/gists/${id}`, { headers });
		if (!res.ok) {
			throw new Error(`Gist introuvable ou token GitHub invalide (code ${res.status}).`);
		}
		saveGistConfig(cleanToken, id);
		return { gistId: id, isNew: false };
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
 * Fusionne local et remote (les avis les plus complets et l'historique sans doublon).
 */
export function mergeFeedbackStates(
	local: FeedbackState,
	remote: Partial<FeedbackState>
): { merged: FeedbackState; changed: boolean } {
	const remoteLiked = remote.liked || {};
	const remoteDisliked = remote.disliked || {};

	const mergedLiked = { ...remoteLiked, ...(local.liked || {}) };
	const mergedDisliked = { ...remoteDisliked, ...(local.disliked || {}) };

	// Cohérence : exclut de disliked tout ce qui est dans liked
	for (const k of Object.keys(mergedLiked)) {
		delete mergedDisliked[k];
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
		history: mergedHistory
	};

	const remoteLikedCount = Object.keys(remoteLiked).length;
	const remoteDislikedCount = Object.keys(remoteDisliked).length;
	const remoteHistCount = (remote.history || []).length;

	const changed =
		Object.keys(mergedLiked).length !== remoteLikedCount ||
		Object.keys(mergedDisliked).length !== remoteDislikedCount ||
		mergedHistory.length !== remoteHistCount;

	return { merged, changed };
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
	const config = getGistConfig();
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
	const config = getGistConfig();
	if (!config) return;

	if (pushTimer) clearTimeout(pushTimer);
	pushTimer = setTimeout(() => {
		pushFeedbackToGist(state).catch((e) => console.warn('Debounced Gist push failed:', e));
	}, delay);
}
