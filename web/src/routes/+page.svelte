<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import {
		applyFeedback,
		fuseAndFilterRecommendations,
		type Edge,
		type FeedbackState,
		type RecommendationMode,
		type Track
	} from '../lib/recommender';
	import { extractSources, extractTags } from '../lib/format';
	import Icon from '../lib/components/Icon.svelte';
	import TrackCard from '../lib/components/TrackCard.svelte';
	import DiscoveryModal from '../lib/components/DiscoveryModal.svelte';
	import {
		exportBundle,
		importBundle,
		applyBundle,
		syncPublishedDataset,
		loadDataset,
		loadEdges,
		loadFeedback,
		loadProfileData,
		saveDataset,
		saveEdges,
		saveFeedback,
		saveProfileData
	} from '../lib/storage';
	import {
		getGistConfig,
		loadGistConfig,
		saveGistConfig,
		setupGist,
		clearGistConfig,
		syncGist,
		mergeFeedbackStates,
		debouncedPushToGist,
		type GistCatalog,
		type GistConfig
	} from '../lib/gistSync';

	// =========================================================================
	// CONSTANTES & CONFIGURATION
	// =========================================================================
	// Utilisation stricte de chemins relatifs pour fonctionner sur localhost:5173 (via proxy Vite)
	// et directement sur le serveur FastAPI (127.0.0.1:8000)
	// En local (serveur Python ou proxy Vite) : chemin relatif. Sur GitHub Pages : on vise le serveur
	// Python lancé sur le PC (127.0.0.1:8000) ; s'il est absent, l'app reste en mode autonome.
	const isLocalHost =
		typeof window === 'undefined' || ['localhost', '127.0.0.1'].includes(window.location.hostname);
	const API_BASE = isLocalHost ? '/api' : 'http://127.0.0.1:8000/api';
	const isDesktop = typeof navigator !== 'undefined' && !/Android|iPhone|iPad|iPod/i.test(navigator.userAgent);

	const AVAILABLE_LANGUAGES = [
		'Français 🇫🇷',
		'Anglais / International 🇬🇧',
		'Japonais 🇯🇵',
		'Coréen 🇰🇷',
		'Chinois 🇨🇳',
		'Russe / Slave 🇷🇺',
		'Indien 🇮🇳',
		'Arabe / Persan 🌍',
		'Indéterminée'
	];

	// =========================================================================
	// ÉTAT RÉACTIF (SVELTE 5 RUNES)
	// =========================================================================
	let backendOnline = $state(false);
	let profileName = $state('Mode Hors-Ligne');
	let userTracks = $state<Array<{ track_id: string; [key: string]: any }>>([]);
	let knownArtists = $state<string[]>([]);
	let lastfmConnected = $state(false);

	let dataset = $state<Track[]>([]);
	let edges = $state<Edge[]>([]);
	let feedbackState = $state<FeedbackState>({
		version: 2,
		liked: {},
		disliked: {},
		liked_tracks: {},
		disliked_tracks: {},
		shown_at: {},
		history: [],
		updated_at: {},
		removed: {}
	});

	let mode = $state<RecommendationMode>('balanced');
	let diversify = $state(true);
	let discoveryOpen = $state(false);
	let syncStatus = $state<'synced' | 'pending' | 'error' | 'offline'>('offline');
	let passphraseRequired = $state(false);
	let passphraseInput = $state('');
	let passphraseError = $state('');

	// Filtres de mixage (identiques à app.py)
	let filters = $state({
		languages: ['Français 🇫🇷', 'Anglais / International 🇬🇧'],
		max_pop: 100,
		min_pop: 1,
		max_per_artist: 1,
		final_top_n: 30,
		min_year: 2020,
		degree2: true,
		playlist_name: 'SpotMatt — Pépites Graphe Collaboratif',
		is_public: false
	});

	// État UI (Crawler, Modales, Toast, Accordéon)
	let isCrawling = $state(false);
	let crawlProgress = $state(0.0);
	let crawlStatus = $state('Initialisation...');
	let isExporting = $state(false);
	let historyOpen = $state(false);
	let syncModalOpen = $state(false);
	let langDropdownOpen = $state(false);
	let toast = $state<{ msg: string; color: 'positive' | 'negative' | 'warning' | 'info' | 'dark' } | null>(null);

	let fileInputRef = $state<HTMLInputElement | null>(null);

	// Synchronisation Cloud GitHub Gist
	let gistConfig = $state<GistConfig | null>(null);
	let gistInputToken = $state('');
	let gistInputId = $state('');
	let isGistLoading = $state(false);
	let gistError = $state<string | null>(null);

	function showToast(
		msg: string,
		color: 'positive' | 'negative' | 'warning' | 'info' | 'dark' = 'positive',
		duration = 3500
	) {
		toast = { msg, color };
		setTimeout(() => {
			if (toast?.msg === msg) toast = null;
		}, duration);
	}

	// =========================================================================
	// DÉRIVATIONS & ALGORITHME INSTANTANÉ (60 FPS CLIENT-SIDE)
	// =========================================================================
	let likedList = $derived(
		Object.entries(feedbackState.liked || {}).map(([id, name]) => ({
			id: String(id),
			name: String(name),
			liked: true
		}))
	);

	let dislikedList = $derived(
		Object.entries(feedbackState.disliked || {}).map(([id, name]) => ({
			id: String(id),
			name: String(name),
			liked: false
		}))
	);

	let uniqueArtistsCount = $derived.by(() => {
		if (!dataset.length) return 0;
		const set = new Set<string>();
		for (const t of dataset) {
			if (t.artists) {
				for (const a of String(t.artists).split(';')) {
					const trimmed = a.trim();
					if (trimmed) set.add(trimmed.toLowerCase());
				}
			}
		}
		return set.size;
	});

	let finalRecs = $derived.by(() => {
		if (!dataset || dataset.length === 0) return [];

		// 1. Applique le feedback (exclusion des artistes notés & ajustement des scores)
		const cleaned = applyFeedback(dataset, feedbackState, edges);
		if (cleaned.length === 0) return [];

		// 2. Filtrage & diversité selon les curseurs de la console
		return fuseAndFilterRecommendations(cleaned, {
			min_popularity: filters.min_pop,
			max_popularity: filters.max_pop,
			allowed_languages: filters.languages.length > 0 ? filters.languages : null,
			max_per_artist: filters.max_per_artist,
			final_top_n: filters.final_top_n,
			known_artists: knownArtists,
			user_tracks: userTracks,
			mode,
			diversify
		});
	});

	let maxHybridScore = $derived.by(() => {
		let m = 0;
		for (const t of finalRecs) {
			const s = Number(t.hybrid_score ?? t.collab_score ?? 0);
			if (s > m) m = s;
		}
		return m || 1;
	});

	// =========================================================================
	// SYNCHRONISATION INITIALE & CYCLE DE VIE
	// =========================================================================
	const CATALOG_EXPORTED_AT_KEY = 'spotmatt_catalog_exported_at';
	const GIST_PUSHED_SIG_KEY = 'spotmatt_gist_pushed_sig';

	function getCatalogSignature(): string {
		return `${dataset.length}:${edges.length}:${knownArtists.length}:${userTracks.length}`;
	}

	function buildLocalCatalog(): GistCatalog | null {
		if (!dataset || dataset.length === 0) return null;
		let exportedAt = '';
		if (typeof localStorage !== 'undefined') {
			try {
				exportedAt = localStorage.getItem(CATALOG_EXPORTED_AT_KEY) || '';
			} catch {
				// Ignore localStorage errors
			}
		}
		return {
			version: 1,
			exported_at: exportedAt || new Date().toISOString(),
			dataset,
			edges,
			profile: { display_name: profileName },
			user_tracks: userTracks,
			known_artists: knownArtists
		};
	}

	async function applyRemoteCatalog(remote: GistCatalog, mergedFeedback: FeedbackState) {
		const applied = await applyBundle(
			{
				...remote,
				feedback: mergedFeedback
			},
			false
		);
		dataset = applied.dataset;
		edges = applied.edges || [];
		userTracks = applied.user_tracks;
		knownArtists = applied.known_artists;
		profileName = applied.profile?.display_name || applied.profile?.id || profileName;
		if (typeof localStorage !== 'undefined' && remote.exported_at) {
			try {
				localStorage.setItem(CATALOG_EXPORTED_AT_KEY, remote.exported_at);
			} catch {
				// Ignore localStorage errors
			}
		}
	}

	async function initApp() {
		// 1. Charge d'abord l'état persistant IndexedDB (immédiat pour PWA hors-ligne)
		try {
			const [localData, localEdges, localFb, localProfile] = await Promise.all([
				loadDataset(),
				loadEdges(),
				loadFeedback(),
				loadProfileData()
			]);

			if (localData && localData.length > 0) dataset = localData;
			if (localEdges && localEdges.length > 0) edges = localEdges;
			if (localFb) feedbackState = localFb;
			if (localProfile) {
				profileName = localProfile.profile?.display_name || localProfile.profile?.id || 'Mode Hors-Ligne';
				userTracks = localProfile.userTracks || [];
				knownArtists = localProfile.knownArtists || [];
			}
		} catch (e) {
			console.warn('Erreur lecture IndexedDB initiale:', e);
		}

		// 1b. Synchro auto du dataset chiffré publié avec le site (téléphone sans serveur)
		if (!isLocalHost) {
			try {
				const b = await syncPublishedDataset(resolve('/') + 'dataset.enc');
				if (b) {
					dataset = b.dataset;
					edges = b.edges || [];
					feedbackState = b.feedback;
					userTracks = b.user_tracks;
					knownArtists = b.known_artists;
					profileName = b.profile.display_name || b.profile.id || 'Mode Hors-Ligne';
					gistConfig = await loadGistConfig();
					showToast(`✅ Dataset synchronisé (${dataset.length} titres)`, 'positive');
				}
			} catch (e: any) {
				if (e?.message === 'PASSPHRASE_REQUIRED') {
					passphraseRequired = true;
					passphraseError = '';
				} else {
					showToast(`❌ Synchro dataset : ${e.message}`, 'negative', 5000);
				}
			}
		}

		// 1c. Synchro auto des avis et du catalogue avec le Gist GitHub secret (si configuré)
		gistConfig = await loadGistConfig();
		if (gistConfig) {
			gistInputToken = gistConfig.token;
			gistInputId = gistConfig.gistId;
			try {
				const gRes = await syncGist(feedbackState, buildLocalCatalog());
				if (gRes) {
					feedbackState = gRes.merged;
					if (gRes.remoteCatalog) {
						await applyRemoteCatalog(gRes.remoteCatalog, gRes.merged);
						showToast(
							`☁️ Catalogue (${gRes.remoteCatalog.dataset.length} titres) et avis synchronisés !`,
							'positive',
							3000
						);
					} else if (gRes.changed) {
						showToast('☁️ Avis synchronisés avec GitHub Gist', 'positive', 2500);
					}
				}
			} catch (e: any) {
				console.warn('Erreur synchro auto Gist:', e);
			}
		} else if (typeof localStorage !== 'undefined') {
			try {
				const partialToken = localStorage.getItem('spotmatt_gist_token')?.trim() || '';
				const partialId = localStorage.getItem('spotmatt_gist_id')?.trim() || '';
				if (partialToken) gistInputToken = partialToken;
				if (partialId) gistInputId = partialId;
			} catch {
				// Ignore localStorage errors
			}
		}

		// 2. Tente de contacter le backend Python FastAPI
		await checkBackendAndSync();

		// 3. Sur ordinateur (page publique) : démarre le serveur local à la demande, une fois par session
		if (!backendOnline && isDesktop && !isLocalHost && !sessionStorage.getItem('spotmatt_launched')) {
			sessionStorage.setItem('spotmatt_launched', '1');
			launchPythonServer();
		}
	}

	async function checkBackendAndSync() {
		try {
			const res = await fetch(`${API_BASE}/status`, { signal: AbortSignal.timeout(3000) });
			if (!res.ok) throw new Error(`API status error: ${res.status}`);

			const status = await res.json();
			backendOnline = true;
			lastfmConnected = !!status.has_lastfm;
			isCrawling = !!status.is_crawling;
			crawlProgress = status.crawl_progress || 0.0;
			crawlStatus = status.crawl_status || '';

			if (status.profile && (status.profile.display_name || status.profile.id)) {
				profileName = status.profile.display_name || status.profile.id;
			}
			syncStatus = 'synced';

			// Synchronise le feedback avec le serveur (fusion bidirectionnelle)
			const fbRes = await fetch(`${API_BASE}/feedback`);
			if (fbRes.ok) {
				const fbData = await fbRes.json();
				if (fbData.state) {
					const { merged, changed } = mergeFeedbackStates(feedbackState, fbData.state);
					feedbackState = merged;
					await saveFeedback(feedbackState).catch((e) => console.warn('saveFeedback:', e));
					if (changed) {
						fetch(`${API_BASE}/feedback/merge`, {
							method: 'POST',
							headers: { 'Content-Type': 'application/json' },
							body: JSON.stringify(feedbackState)
						}).catch(() => {});
					}
				}
			}

			// Récupère le bundle complet du serveur (dataset + profil + artistes connus)
			const bundleRes = await fetch(`${API_BASE}/bundle`);
			if (bundleRes.ok) {
				const bundle = await bundleRes.json();
				if (bundle.dataset && bundle.dataset.length > 0) {
					dataset = bundle.dataset;
					userTracks = bundle.user_tracks || [];
					knownArtists = bundle.known_artists || [];
					await saveDataset(dataset).catch((e) => console.warn('saveDataset:', e));
					await saveProfileData(bundle.profile, userTracks, knownArtists).catch((e) =>
						console.warn('saveProfileData:', e)
					);
				}
				if (Array.isArray(bundle.edges)) {
					edges = bundle.edges;
					await saveEdges(edges).catch((e) => console.warn('saveEdges:', e));
				}
				if (bundle.exported_at && typeof localStorage !== 'undefined') {
					try {
						localStorage.setItem(CATALOG_EXPORTED_AT_KEY, bundle.exported_at);
					} catch {
						// Ignore localStorage errors
					}
				}
				if (!gistConfig && bundle.gist_config?.token && bundle.gist_config?.gist_id) {
					saveGistConfig(bundle.gist_config.token, bundle.gist_config.gist_id);
					gistConfig = await loadGistConfig();
				}
				if (gistConfig && dataset.length > 0 && typeof localStorage !== 'undefined') {
					const sig = getCatalogSignature();
					if (localStorage.getItem(GIST_PUSHED_SIG_KEY) !== sig) {
						syncGist(feedbackState, buildLocalCatalog(), { pushCatalog: true })
							.then((res) => {
								if (res?.pushedCatalog) localStorage.setItem(GIST_PUSHED_SIG_KEY, sig);
							})
							.catch((e) => console.warn('Auto-push catalogue Gist:', e));
					}
				}
			}
		} catch (err) {
			backendOnline = false;
			console.log('Mode autonome PWA actif (backend local non accessible) :', err);
		}
	}

	function launchPythonServer() {
		showToast('🖥️ Démarrage du serveur Python...', 'info', 4000);
		window.location.href = 'spotmatt://start';
		let tries = 0;
		const timer = setInterval(async () => {
			tries++;
			await checkBackendAndSync();
			if (backendOnline || tries >= 20) {
				clearInterval(timer);
				if (backendOnline) showToast('✅ Serveur Python connecté !', 'positive');
				else showToast('⚠️ Serveur injoignable (launcher installé ? voir README).', 'warning', 5000);
			}
		}, 1500);
	}

	onMount(() => {
		initApp();

		// Polling de progression si un crawl est en cours
		const pollInterval = setInterval(() => {
			if (backendOnline && isCrawling) {
				fetch(`${API_BASE}/crawl/status`)
					.then((r) => r.json())
					.then((data) => {
						isCrawling = !!data.is_crawling;
						crawlProgress = data.crawl_progress || 0.0;
						crawlStatus = data.crawl_status || '';
						if (!data.is_crawling) {
							// Le crawl vient de se terminer, recharger le dataset
							fetch(`${API_BASE}/bundle`)
								.then((r) => r.json())
								.then(async (b) => {
									if (b.dataset && b.dataset.length > 0) {
										dataset = b.dataset;
										await saveDataset(dataset);
										if (Array.isArray(b.edges)) {
											edges = b.edges;
											await saveEdges(edges);
										}
										showToast(`✨ Dataset mis à jour (${dataset.length} titres) !`, 'positive');
									}
								});
						}
					})
					.catch(() => {});
			}
		}, 1200);

		// Battement de coeur : tant que la page est ouverte, le serveur reste actif (il s'arrête sinon)
		const heartbeat = setInterval(() => {
			if (backendOnline) fetch(`${API_BASE}/crawl/status`).catch(() => {});
		}, 45000);

		return () => {
			clearInterval(pollInterval);
			clearInterval(heartbeat);
		};
	});

	// =========================================================================
	// ACTIONS : LECTURE SPOTIFY, CRAWLER, VERDICT, EXPORT
	// =========================================================================
	let knownArtistsSet = $derived(new Set(knownArtists.map((a) => a.trim().toLowerCase())));

	function pickTargetArtist(
		rawIds: string[],
		rawNames: string[],
		fallbackName: string
	): { id: string; name: string } {
		if (rawIds.length > 1 && rawNames.length > 1) {
			const idx = rawNames.findIndex((name) => !knownArtistsSet.has(name.trim().toLowerCase()));
			if (idx !== -1 && rawIds[idx]) {
				return { id: rawIds[idx], name: rawNames[idx] };
			}
		}
		return { id: rawIds[0] || '', name: rawNames[0] || fallbackName };
	}

	function openInSpotify(trackId: string, trackName = '') {
		showToast(`▶️ Lecture de « ${trackName || trackId} » sur Spotify`, 'negative', 2500);

		const spotifyUri = `spotify:track:${trackId}`;
		const webUrl = `https://open.spotify.com/track/${trackId}`;
		const openedAt = Date.now();

		window.location.href = spotifyUri;

		setTimeout(() => {
			if (!document.hidden && document.hasFocus() && Date.now() - openedAt < 2000) {
				window.open(webUrl, '_blank');
			}
		}, 900);
	}

	async function handleTrackVerdict(track: Track, liked: boolean) {
		const now = Date.now();
		const artistIds = String(track.artist_ids || '').split(';').map((s) => s.trim()).filter(Boolean);
		const sources = extractSources(track);
		const tags = extractTags(track);
		const entry = { artist_ids: artistIds, sources, tags, ts: now };

		const newLikedTracks = { ...(feedbackState.liked_tracks || {}) };
		const newDislikedTracks = { ...(feedbackState.disliked_tracks || {}) };
		if (liked) {
			newLikedTracks[track.track_id] = entry;
			delete newDislikedTracks[track.track_id];
		} else {
			newDislikedTracks[track.track_id] = entry;
			delete newLikedTracks[track.track_id];
		}

		feedbackState = {
			...feedbackState,
			version: 2,
			liked_tracks: newLikedTracks,
			disliked_tracks: newDislikedTracks
		};
		syncStatus = 'pending';
		await saveFeedback(feedbackState);
		debouncedPushToGist(feedbackState);
		showToast(
			liked ? `👍 ${track.track_name} apprécié` : `👎 Titre masqué (artiste conservé)`,
			liked ? 'positive' : 'dark'
		);
		if (backendOnline) {
			fetch(`${API_BASE}/feedback/track`, {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ track_id: track.track_id, liked, artist_ids: artistIds, sources, tags })
			})
				.then(() => { syncStatus = 'synced'; })
				.catch(() => { syncStatus = 'error'; });
		}
	}

	async function handleNewSelection() {
		const now = Date.now();
		const newShown = { ...(feedbackState.shown_at || {}) };
		for (const t of finalRecs.slice(0, 10)) {
			if (t.track_id) newShown[t.track_id] = now;
		}
		feedbackState = { ...feedbackState, version: 2, shown_at: newShown };
		await saveFeedback(feedbackState);
		debouncedPushToGist(feedbackState);
		showToast('🔄 Nouvelle sélection générée', 'info', 2000);
	}

	function handleSelectMode(newMode: RecommendationMode) {
		mode = newMode;
		if (newMode === 'close') {
			filters.max_pop = 100;
		} else if (newMode === 'balanced') {
			filters.max_pop = 75;
		} else {
			filters.max_pop = 45;
		}
	}

	async function handlePassphraseSubmit(e: Event) {
		e.preventDefault();
		const pass = passphraseInput.trim();
		if (!pass) return;
		try {
			const b = await syncPublishedDataset(resolve('/') + 'dataset.enc', pass);
			if (b) {
				dataset = b.dataset;
				edges = b.edges || [];
				feedbackState = b.feedback;
				userTracks = b.user_tracks;
				knownArtists = b.known_artists;
				profileName = b.profile.display_name || b.profile.id || 'Mode Hors-Ligne';
				passphraseRequired = false;
				passphraseError = '';
				passphraseInput = '';
				showToast(`✅ Dataset déchiffré (${dataset.length} titres)`, 'positive');
			}
		} catch (err: any) {
			passphraseError = err?.message || 'Mot de passe incorrect';
		}
	}

	async function handleVerdict(artistId: string, artistName: string, liked: boolean) {
		const now = Date.now();
		const newLiked = { ...feedbackState.liked };
		const newDisliked = { ...feedbackState.disliked };
		const newUpdatedAt = { ...(feedbackState.updated_at || {}), [artistId]: now };
		const newRemoved = { ...(feedbackState.removed || {}) };
		delete newRemoved[artistId];

		if (liked) {
			newLiked[artistId] = artistName;
			delete newDisliked[artistId];
		} else {
			newDisliked[artistId] = artistName;
			delete newLiked[artistId];
		}

		feedbackState = {
			...feedbackState,
			liked: newLiked,
			disliked: newDisliked,
			updated_at: newUpdatedAt,
			removed: newRemoved
		};

		await saveFeedback(feedbackState);
		debouncedPushToGist(feedbackState);

		const icon = liked ? '❤️' : '✕';
		const msg = liked
			? `${icon} ${artistName} ajouté aux graines`
			: `${icon} ${artistName} écarté des recommandations`;
		showToast(msg, liked ? 'positive' : 'dark');

		if (backendOnline) {
			fetch(`${API_BASE}/feedback`, {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ artist_id: artistId, artist_name: artistName, liked })
			}).catch((e) => console.warn('Erreur sync verdict backend:', e));
		}
	}

	async function handleRemoveVerdict(artistId: string, artistName: string) {
		const now = Date.now();
		const newLiked = { ...feedbackState.liked };
		const newDisliked = { ...feedbackState.disliked };
		const newUpdatedAt = { ...(feedbackState.updated_at || {}), [artistId]: now };
		const newRemoved = { ...(feedbackState.removed || {}), [artistId]: now };

		delete newLiked[artistId];
		delete newDisliked[artistId];

		feedbackState = {
			...feedbackState,
			liked: newLiked,
			disliked: newDisliked,
			updated_at: newUpdatedAt,
			removed: newRemoved
		};

		await saveFeedback(feedbackState);
		debouncedPushToGist(feedbackState);
		showToast(`↩️ Avis annulé pour ${artistName}`, 'info');

		if (backendOnline) {
			fetch(`${API_BASE}/feedback`, {
				method: 'DELETE',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ artist_id: artistId })
			}).catch((e) => console.warn('Erreur sync remove verdict backend:', e));
		}
	}

	async function handleConnectGist() {
		if (!gistInputToken.trim()) {
			gistError = 'Le token GitHub est obligatoire.';
			return;
		}
		isGistLoading = true;
		gistError = null;
		try {
			const localCatalog = buildLocalCatalog();
			const res = await setupGist(gistInputToken, gistInputId, feedbackState, localCatalog);
			gistInputId = res.gistId;
			gistConfig = await loadGistConfig();
			showToast(
				res.isNew ? '✨ Nouveau Gist secret créé et connecté !' : '🔗 Gist secret connecté !',
				'positive'
			);
			const syncRes = await syncGist(feedbackState, localCatalog, { pushCatalog: backendOnline });
			if (syncRes) {
				feedbackState = syncRes.merged;
				if (syncRes.remoteCatalog) {
					await applyRemoteCatalog(syncRes.remoteCatalog, syncRes.merged);
					showToast(
						`☁️ Catalogue (${syncRes.remoteCatalog.dataset.length} titres) récupéré depuis Gist !`,
						'positive'
					);
				} else if (syncRes.pushedCatalog && typeof localStorage !== 'undefined') {
					localStorage.setItem(GIST_PUSHED_SIG_KEY, getCatalogSignature());
				}
				if (backendOnline) {
					fetch(`${API_BASE}/feedback/merge`, {
						method: 'POST',
						headers: { 'Content-Type': 'application/json' },
						body: JSON.stringify(feedbackState)
					}).catch(() => {});
				}
			}
		} catch (err: any) {
			gistError = err.message || 'Erreur de connexion';
			showToast(`❌ ${gistError}`, 'negative', 5000);
		} finally {
			isGistLoading = false;
		}
	}

	async function handleManualGistSync() {
		isGistLoading = true;
		gistError = null;
		try {
			const res = await syncGist(feedbackState, buildLocalCatalog(), { pushCatalog: backendOnline });
			if (res) {
				feedbackState = res.merged;
				if (res.remoteCatalog) {
					await applyRemoteCatalog(res.remoteCatalog, res.merged);
					showToast(
						`✅ Gist synchronisé (${res.remoteCatalog.dataset.length} titres récupérés) !`,
						'positive'
					);
				} else {
					if (res.pushedCatalog && typeof localStorage !== 'undefined') {
						localStorage.setItem(GIST_PUSHED_SIG_KEY, getCatalogSignature());
					}
					showToast(
						res.pushedCatalog
							? `✅ Catalogue (${dataset.length} titres) et avis envoyés sur Gist !`
							: '✅ Synchronisation Gist réussie !',
						'positive'
					);
				}
				if (backendOnline) {
					fetch(`${API_BASE}/feedback/merge`, {
						method: 'POST',
						headers: { 'Content-Type': 'application/json' },
						body: JSON.stringify(feedbackState)
					}).catch(() => {});
				}
			}
		} catch (err: any) {
			gistError = err.message;
			showToast(`❌ Erreur synchro : ${err.message}`, 'negative', 5000);
		} finally {
			isGistLoading = false;
		}
	}

	function handleDisconnectGist() {
		clearGistConfig();
		gistConfig = null;
		gistInputToken = '';
		gistInputId = '';
		showToast('Liaison Gist déconnectée sur cet appareil', 'info');
	}

	async function runCrawler() {
		if (!backendOnline) {
			showToast('⚠️ Le crawler nécessite le serveur Python actif sur PC.', 'warning', 4000);
			return;
		}

		isCrawling = true;
		crawlProgress = 0.05;
		crawlStatus = 'Initialisation du crawler Spotify API...';

		try {
			const res = await fetch(`${API_BASE}/crawl`, {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({
					degree2: filters.degree2,
					min_year: filters.min_year
				})
			});
			if (!res.ok) throw new Error('Échec du démarrage du crawler');
			showToast('🔄 Exploration Spotify démarrée en tâche de fond...', 'info');
		} catch (err: any) {
			isCrawling = false;
			showToast(`❌ Erreur crawl : ${err.message}`, 'negative');
		}
	}

	async function exportToSpotify() {
		if (!finalRecs.length) {
			showToast('Aucun titre à exporter !', 'warning');
			return;
		}

		if (!backendOnline) {
			showToast("⚠️ La création de playlist nécessite la connexion au serveur Python sur PC.", 'warning', 4500);
			return;
		}

		isExporting = true;
		try {
			const trackIds = finalRecs.map((t: Track) => t.track_id);
			const res = await fetch(`${API_BASE}/playlist`, {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({
					name: filters.playlist_name,
					public: filters.is_public,
					track_ids: trackIds
				})
			});

			if (!res.ok) {
				const err = await res.json().catch(() => ({}));
				throw new Error(err.detail || 'Erreur lors de la création');
			}

			const data = await res.json();
			const newHistory = [
				...(feedbackState.history || []),
				{ date: new Date().toISOString(), track_ids: trackIds }
			];
			feedbackState = { ...feedbackState, history: newHistory };
			await saveFeedback(feedbackState);
			debouncedPushToGist(feedbackState);

			showToast('🎉 Playlist créée sur ton compte Spotify !', 'positive');
			if (data.url) {
				window.open(data.url, '_blank');
			}
		} catch (err: any) {
			showToast(`❌ Erreur export Spotify : ${err.message}`, 'negative', 5000);
		} finally {
			isExporting = false;
		}
	}

	async function handleBundleImport(e: Event) {
		const target = e.target as HTMLInputElement;
		const file = target.files?.[0];
		if (!file) return;

		try {
			const bundle = await importBundle(file);
			dataset = bundle.dataset;
			edges = bundle.edges || [];
			feedbackState = bundle.feedback;
			userTracks = bundle.user_tracks;
			knownArtists = bundle.known_artists;
			profileName = bundle.profile.display_name || bundle.profile.id || 'Mode Hors-Ligne';
			gistConfig = await loadGistConfig();
			if (gistConfig) {
				gistInputToken = gistConfig.token;
				gistInputId = gistConfig.gistId;
			}

			showToast(`✅ Bundle importé avec succès (${dataset.length} titres) !`, 'positive');
			syncModalOpen = false;
		} catch (err: any) {
			showToast(`❌ Erreur d'import : ${err.message}`, 'negative', 5000);
		} finally {
			if (fileInputRef) fileInputRef.value = '';
		}
	}

	function toggleLanguage(lang: string) {
		if (filters.languages.includes(lang)) {
			filters.languages = filters.languages.filter((l) => l !== lang);
		} else {
			filters.languages = [...filters.languages, lang];
		}
	}
</script>

<svelte:head>
	<title>SpotMatt Studio — Explorateur Musical</title>
</svelte:head>

<!-- CONTENEUR CENTRAL UNIQUE (ZÉRO BARRE LATÉRALE) -->
<main
	class="w-full max-w-6xl mx-auto px-3 sm:px-8 flex flex-col gap-4 sm:gap-6"
	style="padding-top: max(1.5rem, calc(env(safe-area-inset-top, 0px) + 0.85rem)); padding-bottom: max(2rem, calc(env(safe-area-inset-bottom, 0px) + 1.25rem));"
>

	<!-- =====================================================================
	     1. BARRE DE NAVIGATION FLOTTANTE ARRONDIE (HERO BAR)
	     ===================================================================== -->
	<header class="glass-panel w-full flex flex-col sm:flex-row items-stretch sm:items-center justify-between p-3.5 sm:px-6 sm:py-4 rounded-3xl sm:rounded-full gap-3 sm:gap-4">
		<!-- Haut mobile / Gauche PC : Logo Studio SpotMatt -->
		<div class="flex items-center gap-2.5 sm:gap-3.5 w-full sm:w-auto">
	<!-- Logo + Actions -->
			<div
				class="w-10 h-10 sm:w-11 sm:h-11 rounded-full flex items-center justify-center shadow-lg flex-shrink-0"
				style="background: linear-gradient(135deg, #FF1744, #D50032); box-shadow: 0 0 20px rgba(255,23,68,0.5);"
			>
				<Icon name="music" size={20} class="text-white" />
			</div>
			<div class="flex flex-col">
				<div class="flex items-center gap-1.5 sm:gap-2">
					<span class="text-xl sm:text-2xl font-extrabold tracking-tight text-white">SpotMatt</span>
					<span
						class="text-[9px] sm:text-[10px] font-extrabold tracking-widest px-2 sm:px-2.5 py-0.5 rounded-full bg-[#FF1744]/20 text-[#FF4569] border border-[#FF1744]/40"
					>
						STUDIO
					</span>
				</div>
				<span class="text-xs text-rose-200/60 hidden sm:block">
					Explorateur de graphe collaboratif au 1er & 2e degré
				</span>
			</div>
		</div>

		<!-- Bas mobile / Droite PC : Profil, Sync JSON PWA & Bouton Crawler -->
		<div class="flex flex-wrap items-center gap-2 sm:gap-3 justify-between sm:justify-end w-full sm:w-auto">
			<!-- Badge profil -->
			<div
				class="text-[11px] sm:text-xs font-medium text-rose-100/90 bg-white/5 border border-white/10 px-3 sm:px-4 py-1.5 sm:py-2 rounded-full flex items-center gap-2 w-full sm:w-auto min-w-0 truncate"
			>
				<span
					class="w-2 h-2 rounded-full flex-shrink-0 {backendOnline ? 'bg-emerald-400 shadow-[0_0_8px_#34d399]' : 'bg-amber-400'}"
				></span>
				<span class="truncate">{profileName} · {userTracks.length} titres analysés</span>
			</div>

			<!-- Lancer le serveur Python (PC uniquement, si hors-ligne) -->
			{#if !backendOnline && isDesktop}
				<button
					type="button"
					onclick={launchPythonServer}
					class="px-3 sm:px-4 py-1.5 sm:py-2 rounded-full bg-white/5 hover:bg-white/10 border border-[#FF1744]/40 text-xs font-bold text-rose-100 flex items-center gap-1.5 transition-all cursor-pointer flex-shrink-0"
					title="Démarre le serveur Python local via le lanceur spotmatt://"
				>
					<Icon name="power" size={14} class="text-[#FF4569]" />
					<span>Serveur PC</span>
				</button>
			{/if}

			<!-- Bouton Sync (Mobile & Desktop) -->
			<button
				type="button"
				onclick={() => (syncModalOpen = true)}
				class="px-3 sm:px-4 py-1.5 sm:py-2 rounded-full bg-white/5 hover:bg-white/10 border border-white/10 text-xs font-bold text-rose-100 flex items-center gap-1.5 transition-all cursor-pointer flex-shrink-0"
				title="Synchronisation et transfert de dataset"
			>
				<Icon name="sync" size={14} class="text-[#FF4569]" />
				<span class="sm:hidden">Sync</span>
				<span class="hidden sm:inline">Sync / JSON</span>
			</button>

			<!-- Bouton Actualiser le Graphe (uniquement si serveur PC connecté) -->
			{#if backendOnline}
				<button
					type="button"
					onclick={runCrawler}
					disabled={isCrawling}
					class="red-glow-btn px-4 sm:px-5 py-1.5 sm:py-2 text-xs font-bold flex items-center gap-2 cursor-pointer flex-shrink-0"
					title="Relancer l’exploration"
				>
					<Icon name="refresh" size={14} class={isCrawling ? 'animate-spin' : ''} />
					<span>{isCrawling ? 'Exploration...' : 'Actualiser le graphe'}</span>
				</button>
			{/if}
		</div>
	</header>

	<!-- Bannière de progression du crawler (visible uniquement pendant un crawl) -->
	{#if isCrawling}
		<div class="glass-panel w-full px-6 py-4 flex flex-col gap-2 transition-all">
			<div class="flex items-center justify-between text-xs font-medium text-rose-200">
				<span>{crawlStatus}</span>
				<span class="font-bold text-[#FF4569]">{Math.round(crawlProgress * 100)}%</span>
			</div>
			<div class="w-full bg-black/40 rounded-full h-2 overflow-hidden border border-white/10">
				<div
					class="h-full bg-gradient-to-r from-[#FF1744] to-[#FF4569] transition-all duration-300"
					style="width: {Math.max(5, crawlProgress * 100)}%"
				></div>
			</div>
		</div>
	{/if}

	<!-- Champ mot de passe intégré (remplace window.prompt) -->
	{#if passphraseRequired}
		<div class="glass-panel w-full p-4 border border-amber-400/35 bg-amber-500/10">
			<p class="text-xs font-semibold text-amber-200">
				Dataset chiffré disponible : entrez le mot de passe (une seule fois).
			</p>
			<form class="mt-2.5 flex gap-2" onsubmit={handlePassphraseSubmit}>
				<input
					type="password"
					bind:value={passphraseInput}
					placeholder="Mot de passe du dataset"
					class="min-h-11 flex-1 rounded-xl border border-white/15 bg-black/40 px-3 text-sm text-white outline-none focus:border-[#FF1744]"
				/>
				<button type="submit" class="red-glow-btn min-h-11 px-4 text-xs font-bold">Déchiffrer</button>
			</form>
			{#if passphraseError}
				<p class="mt-1.5 text-xs text-rose-300">{passphraseError}</p>
			{/if}
		</div>
	{/if}

	<!-- Barre rapide : 3 modes + Mode Découverte + Nouvelle sélection -->
	<section class="glass-panel w-full p-3.5 sm:px-5 sm:py-3.5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
		<div class="grid grid-cols-3 gap-1.5 sm:flex sm:gap-2" role="group" aria-label="Mode de recommandation">
			{#each [
				{ id: 'close', label: 'Proche' },
				{ id: 'balanced', label: 'Équilibré' },
				{ id: 'gems', label: 'Pépites rares' }
			] as m}
				<button
					type="button"
					onclick={() => handleSelectMode(m.id as RecommendationMode)}
					aria-pressed={mode === m.id}
					class="min-h-11 rounded-2xl border px-3 py-2 text-xs font-semibold transition cursor-pointer {mode === m.id
						? 'border-[#FF1744]/70 bg-[#FF1744]/25 text-white shadow-[0_0_16px_rgba(255,23,68,0.25)]'
						: 'border-white/10 bg-white/5 text-white/70 hover:bg-white/10 hover:text-white'}"
				>
					{m.label}
				</button>
			{/each}
		</div>

		<div class="flex flex-wrap items-center gap-2">
			<button
				type="button"
				onclick={() => (discoveryOpen = true)}
				disabled={finalRecs.length === 0}
				class="red-glow-btn min-h-11 px-4 text-xs font-bold flex items-center gap-1.5 cursor-pointer"
			>
				<Icon name="spark" size={15} />
				<span>Découverte</span>
			</button>
			<button
				type="button"
				onclick={handleNewSelection}
				disabled={finalRecs.length === 0}
				class="min-h-11 rounded-full border border-white/15 bg-white/5 px-3.5 text-xs font-semibold text-white/85 flex items-center gap-1.5 hover:bg-white/10 cursor-pointer disabled:opacity-45"
			>
				<Icon name="refresh" size={14} />
				<span>Nouvelle sélection</span>
			</button>
			<span
				class="rounded-full border px-2.5 py-1 text-[10px] font-semibold {syncStatus === 'synced'
					? 'border-emerald-400/35 bg-emerald-500/15 text-emerald-300'
					: syncStatus === 'pending'
						? 'border-amber-400/35 bg-amber-500/15 text-amber-200'
						: syncStatus === 'error'
							? 'border-rose-400/35 bg-rose-500/15 text-rose-300'
							: 'border-white/10 bg-white/5 text-white/55'}"
			>
				{syncStatus === 'synced'
					? 'Synchronisé'
					: syncStatus === 'pending'
						? 'En attente'
						: syncStatus === 'error'
							? 'Échec synchro'
							: 'Hors-ligne'}
			</span>
		</div>
	</section>

	<!-- =====================================================================
	     2. COMPTEURS BENTO (4 PILULES EXACTES)
	     ===================================================================== -->
	<section class="w-full grid grid-cols-2 lg:grid-cols-4 gap-2.5 sm:gap-4">
		<!-- 1. Titres dans le graphe -->
		<div class="metric-pill p-3 sm:px-5 sm:py-4 flex flex-col sm:flex-row justify-between sm:items-center gap-1 sm:gap-0">
			<div class="flex items-center justify-between sm:hidden w-full mb-1">
				<span class="text-[11px] font-semibold text-rose-200/70">Titres</span>
				<div class="w-7 h-7 rounded-lg bg-[#FF1744]/15 border border-[#FF1744]/30 flex items-center justify-center flex-shrink-0">
					<Icon name="music" size={15} class="text-[#FF1744]" />
				</div>
			</div>
			<div class="flex flex-col gap-0.5 min-w-0">
				<span class="text-xs font-medium text-rose-200/60 hidden sm:block truncate">Titres dans le graphe</span>
				<span class="text-2xl sm:text-3xl font-extrabold text-white tracking-tight">{dataset.length}</span>
				<span class="text-[10px] sm:text-[11px] text-[#FF4569]/80 truncate">Catalogue collaboratif</span>
			</div>
			<div
				class="hidden sm:flex w-11 h-11 rounded-2xl bg-[#FF1744]/15 border border-[#FF1744]/30 items-center justify-center flex-shrink-0"
			>
				<Icon name="music" size={22} class="text-[#FF1744]" />
			</div>
		</div>

		<!-- 2. Artistes découverts -->
		<div class="metric-pill p-3 sm:px-5 sm:py-4 flex flex-col sm:flex-row justify-between sm:items-center gap-1 sm:gap-0">
			<div class="flex items-center justify-between sm:hidden w-full mb-1">
				<span class="text-[11px] font-semibold text-rose-200/70">Découverts</span>
				<div class="w-7 h-7 rounded-lg bg-[#FF1744]/15 border border-[#FF1744]/30 flex items-center justify-center flex-shrink-0">
					<Icon name="radar" size={15} class="text-[#FF1744]" />
				</div>
			</div>
			<div class="flex flex-col gap-0.5 min-w-0">
				<span class="text-xs font-medium text-rose-200/60 hidden sm:block truncate">Artistes découverts</span>
				<span class="text-2xl sm:text-3xl font-extrabold text-white tracking-tight">{uniqueArtistsCount}</span>
				<span class="text-[10px] sm:text-[11px] text-[#FF4569]/80 truncate">1er & 2e degré</span>
			</div>
			<div
				class="hidden sm:flex w-11 h-11 rounded-2xl bg-[#FF1744]/15 border border-[#FF1744]/30 items-center justify-center flex-shrink-0"
			>
				<Icon name="radar" size={22} class="text-[#FF1744]" />
			</div>
		</div>

		<!-- 3. Artistes connus exclus -->
		<div class="metric-pill p-3 sm:px-5 sm:py-4 flex flex-col sm:flex-row justify-between sm:items-center gap-1 sm:gap-0">
			<div class="flex items-center justify-between sm:hidden w-full mb-1">
				<span class="text-[11px] font-semibold text-rose-200/70">Connus exclus</span>
				<div class="w-7 h-7 rounded-lg bg-[#FF1744]/15 border border-[#FF1744]/30 flex items-center justify-center flex-shrink-0">
					<Icon name="check" size={15} class="text-[#FF1744]" />
				</div>
			</div>
			<div class="flex flex-col gap-0.5 min-w-0">
				<span class="text-xs font-medium text-rose-200/60 hidden sm:block truncate">Artistes connus exclus</span>
				<span class="text-2xl sm:text-3xl font-extrabold text-white tracking-tight">{knownArtists.length}</span>
				<span class="text-[10px] sm:text-[11px] text-[#FF4569]/80 truncate">Zéro doublon</span>
			</div>
			<div
				class="hidden sm:flex w-11 h-11 rounded-2xl bg-[#FF1744]/15 border border-[#FF1744]/30 items-center justify-center flex-shrink-0"
			>
				<Icon name="check" size={22} class="text-[#FF1744]" />
			</div>
		</div>

		<!-- 4. Graines ajoutées -->
		<div class="metric-pill p-3 sm:px-5 sm:py-4 flex flex-col sm:flex-row justify-between sm:items-center gap-1 sm:gap-0">
			<div class="flex items-center justify-between sm:hidden w-full mb-1">
				<span class="text-[11px] font-semibold text-rose-200/70">Graines ajoutées</span>
				<div class="w-7 h-7 rounded-lg bg-[#FF1744]/15 border border-[#FF1744]/30 flex items-center justify-center flex-shrink-0">
					<Icon name="star" size={15} class="text-[#FF1744]" />
				</div>
			</div>
			<div class="flex flex-col gap-0.5 min-w-0">
				<span class="text-xs font-medium text-rose-200/60 hidden sm:block truncate">Graines ajoutées</span>
				<span class="text-2xl sm:text-3xl font-extrabold text-white tracking-tight">{likedList.length}</span>
				<span class="text-[10px] sm:text-[11px] text-[#FF4569]/80 truncate">{dislikedList.length} bannis</span>
			</div>
			<div
				class="hidden sm:flex w-11 h-11 rounded-2xl bg-[#FF1744]/15 border border-[#FF1744]/30 items-center justify-center flex-shrink-0"
			>
				<Icon name="star" size={22} class="text-[#FF1744]" />
			</div>
		</div>
	</section>

	<!-- =====================================================================
	     3. CONSOLE DE FILTRAGE & CALIBRAGE (BENTO STUDIO CENTRALE)
	     ===================================================================== -->
	<section class="glass-panel w-full p-6 flex flex-col gap-5">
		<!-- Header Console -->
		<div class="w-full flex items-center justify-between flex-wrap gap-3">
			<div class="flex items-center gap-2.5">
				<Icon name="spark" size={22} class="text-[#FF1744]" />
				<h2 class="text-base font-bold text-white tracking-tight">Console de filtrage</h2>
			</div>

			<div class="flex items-center gap-4 flex-wrap">
				{#if lastfmConnected}
					<span
						class="text-xs font-semibold text-[#FF4569] bg-[#FF1744]/15 border border-[#FF1744]/30 px-3 py-1 rounded-full flex items-center gap-1.5"
					>
						<span class="w-1.5 h-1.5 rounded-full bg-[#FF4569] animate-pulse"></span>
						Last.fm connecté
					</span>
				{/if}

				<!-- Switch Explorer le 2e degré -->
				<label class="flex items-center gap-2.5 cursor-pointer text-xs text-rose-100/80">
					<span>Explorer le 2e degré</span>
					<div class="relative">
						<input
							type="checkbox"
							bind:checked={filters.degree2}
							class="sr-only peer"
						/>
						<div
							class="w-9 h-5 bg-white/10 peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-gray-300 after:border after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:bg-[#FF1744]"
						></div>
					</div>
				</label>
			</div>
		</div>

		<!-- Grille des 4 curseurs principaux -->
		<div class="w-full grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
			<!-- Curseur 1 : Popularité Max -->
			<div class="bg-black/30 border border-white/5 rounded-2xl p-4 flex flex-col gap-2">
				<div class="w-full flex justify-between items-center">
					<span class="text-xs font-medium text-rose-200/70">Popularité max</span>
					<span class="text-xs font-extrabold text-[#FF4569] bg-[#FF1744]/15 px-2.5 py-0.5 rounded-full">
						{filters.max_pop}/100
					</span>
				</div>
				<input
					type="range"
					min="5"
					max="100"
					step="1"
					bind:value={filters.max_pop}
					class="w-full cursor-pointer accent-[#FF1744]"
				/>
			</div>

			<!-- Curseur 2 : Popularité Min -->
			<div class="bg-black/30 border border-white/5 rounded-2xl p-4 flex flex-col gap-2">
				<div class="w-full flex justify-between items-center">
					<span class="text-xs font-medium text-rose-200/70">Popularité min</span>
					<span class="text-xs font-extrabold text-[#FF4569] bg-[#FF1744]/15 px-2.5 py-0.5 rounded-full">
						{filters.min_pop}/100
					</span>
				</div>
				<input
					type="range"
					min="0"
					max="30"
					step="1"
					bind:value={filters.min_pop}
					class="w-full cursor-pointer accent-[#FF1744]"
				/>
			</div>

			<!-- Curseur 3 : Max titres / artiste -->
			<div class="bg-black/30 border border-white/5 rounded-2xl p-4 flex flex-col gap-2">
				<div class="w-full flex justify-between items-center">
					<span class="text-xs font-medium text-rose-200/70">Max titres par artiste</span>
					<span class="text-xs font-extrabold text-[#FF4569] bg-[#FF1744]/15 px-2.5 py-0.5 rounded-full">
						{filters.max_per_artist}
					</span>
				</div>
				<input
					type="range"
					min="1"
					max="3"
					step="1"
					bind:value={filters.max_per_artist}
					class="w-full cursor-pointer accent-[#FF1744]"
				/>
			</div>

			<!-- Curseur 4 : Taille de la sélection -->
			<div class="bg-black/30 border border-white/5 rounded-2xl p-4 flex flex-col gap-2">
				<div class="w-full flex justify-between items-center">
					<span class="text-xs font-medium text-rose-200/70">Taille de la sélection</span>
					<span class="text-xs font-extrabold text-[#FF4569] bg-[#FF1744]/15 px-2.5 py-0.5 rounded-full">
						{filters.final_top_n} titres
					</span>
				</div>
				<input
					type="range"
					min="10"
					max="50"
					step="5"
					bind:value={filters.final_top_n}
					class="w-full cursor-pointer accent-[#FF1744]"
				/>
			</div>
		</div>

		<!-- Ligne inférieure de la console : Sélecteur Langues + Nom Playlist + Export Spotify -->
		<div class="w-full grid grid-cols-1 lg:grid-cols-12 gap-4 items-center pt-1">
			<!-- Langues autorisées -->
			<div class="lg:col-span-5 relative">
				<div
					class="w-full bg-black/30 border border-[#FF1744]/40 hover:border-[#FF1744]/70 rounded-2xl px-4 py-2 flex flex-col gap-1.5 transition-all cursor-pointer"
					onclick={() => (langDropdownOpen = !langDropdownOpen)}
					role="button"
					tabindex="0"
					onkeydown={(e) => e.key === 'Enter' && (langDropdownOpen = !langDropdownOpen)}
				>
					<div class="flex items-center justify-between text-xs text-rose-200/70">
						<span>Langues autorisées</span>
						<Icon name="chevron_down" size={14} class="text-[#FF4569] transition-transform {langDropdownOpen ? 'rotate-180' : ''}" />
					</div>
					<div class="flex flex-wrap gap-1.5 min-h-[28px] items-center">
						{#if filters.languages.length === 0}
							<span class="text-xs text-neutral-400">Toutes les langues acceptées</span>
						{:else}
							{#each filters.languages as lang}
								<span class="lang-chip">
									<span>{lang}</span>
									<span
										class="inline-flex items-center hover:text-white cursor-pointer ml-0.5"
										onclick={(e) => {
											e.stopPropagation();
											toggleLanguage(lang);
										}}
										role="button"
										tabindex="0"
										onkeydown={(e) => e.key === 'Enter' && toggleLanguage(lang)}
										aria-label="Retirer {lang}"
									>
										<Icon name="close" size={11} />
									</span>
								</span>
							{/each}
						{/if}
					</div>
				</div>

				<!-- Dropdown des langues disponibles -->
				{#if langDropdownOpen}
					<div
						class="absolute top-full left-0 right-0 mt-2 bg-[#120a0e] border border-[#FF1744]/30 rounded-2xl p-2 shadow-2xl z-30 flex flex-col gap-1 backdrop-blur-xl"
					>
						{#each AVAILABLE_LANGUAGES as lang}
							{@const isSelected = filters.languages.includes(lang)}
							<button
								type="button"
								onclick={() => toggleLanguage(lang)}
								class="w-full px-3 py-2 rounded-xl text-left text-xs font-semibold flex items-center justify-between transition-all {isSelected ? 'bg-[#FF1744]/20 text-[#FF4569]' : 'text-neutral-300 hover:bg-white/5'}"
							>
								<span>{lang}</span>
								{#if isSelected}
									<Icon name="check" size={12} class="text-[#FF4569]" />
								{/if}
							</button>
						{/each}
					</div>
				{/if}
			</div>

			<!-- Input Nom Playlist + Checkbox Publique + Bouton Exporter -->
			<div class="lg:col-span-7 flex flex-col sm:flex-row items-stretch sm:items-center gap-3">
				<div class="flex-1 bg-black/30 border border-white/10 focus-within:border-[#FF1744] rounded-2xl px-4 py-2 flex flex-col transition-all min-w-0">
					<label for="playlist-name-input" class="text-[10px] text-rose-200/60 font-semibold">Nom de la playlist</label>
					<input
						id="playlist-name-input"
						type="text"
						bind:value={filters.playlist_name}
						class="bg-transparent text-sm text-white focus:outline-none w-full font-semibold truncate"
					/>
				</div>

				<div class="flex items-center justify-between sm:justify-start gap-3 flex-shrink-0">
					<label class="flex items-center gap-2 cursor-pointer text-xs text-rose-200/80 flex-shrink-0">
						<input
							type="checkbox"
							bind:checked={filters.is_public}
							class="w-4 h-4 rounded accent-[#FF1744] cursor-pointer"
						/>
						<span>Publique</span>
					</label>

					<button
						type="button"
						onclick={exportToSpotify}
						disabled={isExporting || finalRecs.length === 0}
						class="red-glow-btn px-4 sm:px-5 py-2.5 sm:py-3 text-xs font-bold flex items-center justify-center gap-2 cursor-pointer flex-1 sm:flex-initial"
						title="Créer la playlist sur ton compte Spotify"
					>
						<Icon name="playlist" size={14} />
						<span>{isExporting ? 'Création...' : 'Exporter vers Spotify'}</span>
					</button>
				</div>
			</div>
		</div>
	</section>

	<!-- =====================================================================
	     4. HISTORIQUE DES AVIS (PANNEAU REPLIABLE EXACT)
	     ===================================================================== -->
	<section class="glass-panel w-full overflow-hidden transition-all">
		<button
			type="button"
			onclick={() => (historyOpen = !historyOpen)}
			class="w-full px-6 py-4 flex items-center justify-between text-left text-sm font-semibold text-rose-100 hover:text-white transition-colors cursor-pointer"
		>
			<div class="flex items-center gap-2">
				<Icon name="refresh" size={16} class="text-[#FF1744]" />
				<span>
					Historique Avis ({likedList.length + dislikedList.length})
				</span>
			</div>
			<Icon name="chevron_down" size={14} class="text-rose-200/60 transition-transform {historyOpen ? 'rotate-180' : ''}" />
		</button>

		{#if historyOpen}
			<div class="p-4 pt-0 border-t border-white/5 flex flex-col gap-3">
				{#if likedList.length === 0 && dislikedList.length === 0}
					<p class="text-xs text-rose-200/50 p-3">Aucun avis enregistré pour le moment.</p>
				{:else}
					<div class="w-full grid grid-cols-1 md:grid-cols-2 gap-2 max-h-72 overflow-y-auto pr-1">
						{#each [...likedList, ...dislikedList] as entry}
							<div
								class="flex items-center justify-between bg-black/40 px-4 py-2.5 rounded-2xl border border-white/5 gap-2"
							>
								<div class="flex items-center gap-2.5 min-w-0">
									<span
										class="text-[11px] font-bold px-2.5 py-0.5 rounded-full border flex-shrink-0 {entry.liked
											? 'bg-[#FF1744]/20 text-[#FF4569] border-[#FF1744]/40'
											: 'bg-white/5 text-neutral-400 border-white/10'}"
									>
										{entry.liked ? 'Graine' : 'Banni'}
									</span>
									<span class="text-sm font-semibold text-white truncate">{entry.name}</span>
								</div>

								<div class="flex items-center gap-1.5 flex-shrink-0">
									<button
										type="button"
										onclick={() => handleVerdict(entry.id, entry.name, !entry.liked)}
										class="rounded-full px-2.5 py-1 text-xs text-neutral-300 hover:text-white bg-white/5 hover:bg-white/10 transition-colors cursor-pointer"
									>
										{entry.liked ? 'Bannir' : 'Graine'}
									</button>
									<button
										type="button"
										onclick={() => handleRemoveVerdict(entry.id, entry.name)}
										class="w-7 h-7 rounded-full flex items-center justify-center text-red-400 hover:text-red-300 hover:bg-red-500/10 transition-colors cursor-pointer"
										title="Annuler cet avis"
									>
										<Icon name="close" size={15} />
									</button>
								</div>
							</div>
						{/each}
					</div>
				{/if}
			</div>
		{/if}
	</section>

	<!-- =====================================================================
	     5. LISTE DES DÉCOUVERTES MUSICALES (CARTES EXACTES)
	     ===================================================================== -->
	<section class="flex flex-col gap-3 pb-12">
		<!-- En-tête de section -->
		<div class="flex items-end justify-between px-1 pt-2">
			<div class="flex flex-col gap-0.5">
				<h3 class="text-2xl font-extrabold text-white tracking-tight">
					{#if finalRecs.length > 0}
						Top {finalRecs.length} Découvertes
					{:else}
						Aucune recommandation
					{/if}
				</h3>
				<p class="text-xs text-rose-200/60">
					Touche un morceau pour l'écouter ou l'évaluer.
				</p>
			</div>
		</div>

		<!-- Conteneur des cartes de morceaux -->
		{#if dataset.length === 0}
			<div class="glass-panel w-full p-8 flex flex-col items-center justify-center gap-2 text-center">
				<Icon name="sync" size={34} class="text-[#FF1744]" />
				<span class="text-base font-bold text-white">Dataset vide</span>
				<span class="text-xs text-rose-200/60 max-w-md">
					Synchronise ton catalogue via « Sync / JSON » ou connecte ton PC pour explorer.
				</span>
			</div>
		{:else if finalRecs.length === 0}
			<div class="glass-panel w-full p-8 flex flex-col items-center justify-center gap-2 text-center">
				<Icon name="radar" size={34} class="text-[#FF1744]" />
				<span class="text-base font-bold text-white">Aucun titre ne correspond à ces filtres.</span>
				<span class="text-xs text-rose-200/60">
					Augmente légèrement le curseur « Popularité max » ou ajoute d'autres langues.
				</span>
			</div>
		{:else}
			{#each finalRecs as track, index (track.track_id)}
				{@const rawIds = String(track.artist_ids || '').split(';').map((s) => s.trim()).filter(Boolean)}
				{@const rawNames = String(track.artists || '').split(';').map((s) => s.trim()).filter(Boolean)}
				{@const targetArtist = pickTargetArtist(rawIds, rawNames, String(track.artists || ''))}
				<TrackCard
					{track}
					rank={index + 1}
					maxScore={maxHybridScore}
					isLikedTrack={Boolean(feedbackState.liked_tracks?.[track.track_id])}
					onOpenSpotify={openInSpotify}
					onLikeTrack={(t) => handleTrackVerdict(t, true)}
					onDislikeTrack={(t) => handleTrackVerdict(t, false)}
					onBoostArtist={() => handleVerdict(targetArtist.id, targetArtist.name, true)}
					onBanArtist={() => handleVerdict(targetArtist.id, targetArtist.name, false)}
				/>
			{/each}
		{/if}
	</section>
</main>

<DiscoveryModal
	open={discoveryOpen}
	tracks={finalRecs}
	onClose={() => (discoveryOpen = false)}
	onLike={(t) => handleTrackVerdict(t, true)}
	onDislike={(t) => handleTrackVerdict(t, false)}
	onOpenSpotify={openInSpotify}
/>

<!-- =========================================================================
     MODALE DE SYNCHRONISATION HYBRIDE PC / IPHONE PWA
     ========================================================================= -->
{#if syncModalOpen}
	<div
		class="fixed inset-0 bg-black/85 backdrop-blur-md flex items-center justify-center p-3 sm:p-4 z-50 transition-opacity overflow-y-auto"
		style="padding-top: max(1.5rem, calc(env(safe-area-inset-top, 0px) + 1.25rem)); padding-bottom: max(1.5rem, calc(env(safe-area-inset-bottom, 0px) + 1.25rem));"
		onclick={() => {
			if (!isGistLoading) syncModalOpen = false;
		}}
		role="presentation"
	>
		<div
			class="glass-panel w-full max-w-lg p-5 sm:p-6 flex flex-col gap-4 sm:gap-5 border border-[#FF1744]/30 rounded-3xl max-h-[85dvh] sm:max-h-[90dvh] overflow-y-auto shadow-2xl m-auto"
			onclick={(e) => e.stopPropagation()}
			onkeydown={(e) => e.stopPropagation()}
			role="dialog"
			aria-modal="true"
			tabindex="-1"
		>
			<div class="flex items-center justify-between pb-3 border-b border-white/10 sticky top-0 bg-[#0d070b]/95 backdrop-blur-md z-10 -mx-1 px-1">
				<div class="flex items-center gap-2">
					<Icon name="sync" size={20} class="text-[#FF1744]" />
					<h3 class="text-base sm:text-lg font-bold text-white">Synchronisation</h3>
				</div>
				<button
					type="button"
					onclick={() => {
			if (!isGistLoading) syncModalOpen = false;
		}}
					class="w-8 h-8 rounded-full flex items-center justify-center text-neutral-400 hover:text-white hover:bg-white/10 cursor-pointer"
				>
					<Icon name="close" size={16} />
				</button>
			</div>

			<!-- Statut de synchronisation -->
			<div class="bg-black/40 border border-white/5 rounded-2xl p-4 flex flex-col gap-2 text-xs">
				<div class="flex items-center justify-between">
					<span class="text-neutral-400">Statut :</span>
					<span class="font-bold flex items-center gap-1.5 {backendOnline ? 'text-emerald-400' : 'text-amber-400'}">
						<span class="w-2 h-2 rounded-full {backendOnline ? 'bg-emerald-400 shadow-[0_0_8px_#34d399]' : 'bg-amber-400'}"></span>
						{backendOnline ? 'Connecté au PC' : 'Mode Web autonome'}
					</span>
				</div>
				<div class="flex items-center justify-between">
					<span class="text-neutral-400">Titres en mémoire :</span>
					<span class="font-bold text-white">{dataset.length}</span>
				</div>
				<div class="flex items-center justify-between">
					<span class="text-neutral-400">Historique avis :</span>
					<span class="font-bold text-[#FF4569]">{likedList.length} graines · {dislikedList.length} bannis</span>
				</div>
			</div>

			<!-- Synchro Cloud GitHub Gist (Automatique) -->
			<div class="bg-black/40 border border-[#FF1744]/20 rounded-2xl p-4 flex flex-col gap-3 text-xs">
				<div class="flex items-center justify-between">
					<div class="flex items-center gap-2">
						<Icon name="sync" size={14} class="text-[#FF4569]" />
						<span class="font-bold text-white">Synchro Cloud (Gist)</span>
					</div>
					{#if gistConfig}
						<span class="inline-flex items-center gap-1 text-[10px] font-bold text-emerald-400 bg-emerald-950/60 border border-emerald-500/30 px-2 py-0.5 rounded-full">
							<span class="w-1.5 h-1.5 rounded-full bg-emerald-400 shadow-[0_0_6px_#34d399]"></span>
							Connecté
						</span>
					{:else}
						<span class="text-[10px] text-neutral-400">Non configuré</span>
					{/if}
				</div>

				{#if gistConfig}
					<p class="text-neutral-300 text-[11px] leading-relaxed">
						Synchronisation automatique de tes avis et de ton catalogue entre PC et téléphone via GitHub Gist.
					</p>
					<div class="flex items-center justify-between text-[11px] bg-white/5 px-3 py-2 rounded-xl text-neutral-300">
						<div class="flex items-center gap-2">
							<span>Gist ID : <code class="text-rose-300 font-mono">{gistConfig.gistId.slice(0, 8)}...{gistConfig.gistId.slice(-4)}</code></span>
							<button
								type="button"
								onclick={() => {
									if (gistConfig?.gistId) {
										navigator.clipboard.writeText(gistConfig.gistId);
										showToast('📋 Gist ID copié dans le presse-papiers !', 'positive');
									}
								}}
								title="Copier l'ID complet"
								class="text-[#FF4569] hover:text-rose-300 inline-flex items-center gap-1 font-semibold cursor-pointer ml-1"
							>
								<Icon name="check" size={12} />
								<span>Copier</span>
							</button>
						</div>
						<button
							type="button"
							onclick={handleDisconnectGist}
							class="text-[11px] text-neutral-400 hover:text-rose-400 cursor-pointer"
						>
							Déconnecter
						</button>
					</div>
					<button
						type="button"
						disabled={isGistLoading}
						onclick={handleManualGistSync}
						class="w-full px-3 py-2 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-xs font-bold text-white flex items-center justify-center gap-2 transition-all cursor-pointer"
					>
						<Icon name="refresh" size={14} class={isGistLoading ? 'animate-spin' : ''} />
						<span>{isGistLoading ? 'Synchronisation...' : 'Synchroniser maintenant'}</span>
					</button>
				{:else}
					<p class="text-neutral-300 text-[11px] leading-relaxed">
						Synchronise tes avis et ton catalogue entre PC et téléphone sans laisser ton ordi allumé. Renseigne un token GitHub avec permission <code class="text-rose-300 font-mono">gist</code> :
					</p>
					<form
						class="flex flex-col gap-2"
						onsubmit={(e) => {
							e.preventDefault();
							handleConnectGist();
						}}
					>
						<input
							type="password"
							placeholder="Token GitHub (ghp_... ou github_pat_...)"
							bind:value={gistInputToken}
							autocapitalize="off"
							autocorrect="off"
							spellcheck="false"
							autocomplete="off"
							class="w-full px-3 py-2 rounded-xl bg-black/60 border border-white/10 text-base sm:text-xs text-white placeholder-neutral-500 focus:outline-none focus:border-[#FF1744]"
						/>
						<input
							type="text"
							placeholder="Gist ID existant (optionnel si tu en as déjà un)"
							bind:value={gistInputId}
							autocapitalize="off"
							autocorrect="off"
							spellcheck="false"
							autocomplete="off"
							class="w-full px-3 py-2 rounded-xl bg-black/60 border border-white/10 text-base sm:text-xs text-white placeholder-neutral-500 focus:outline-none focus:border-[#FF1744]"
						/>
						{#if gistError}
							<div class="text-[11px] text-rose-400 font-medium">{gistError}</div>
						{/if}
						<button
							type="submit"
							disabled={isGistLoading}
							class="px-3 py-2.5 rounded-xl red-glow-btn text-xs font-bold text-white flex items-center justify-center gap-2 cursor-pointer mt-1"
						>
							<Icon name="upload" size={14} class={isGistLoading ? 'animate-spin' : ''} />
							<span>{isGistLoading ? 'Connexion en cours...' : 'Connecter / Créer le Gist'}</span>
						</button>
					</form>
				{/if}
			</div>

			<!-- Explications et boutons d'action manuels -->
			<div class="flex flex-col gap-3">
				<p class="text-[11px] text-neutral-400 leading-relaxed">
					Alternative manuelle : fichier <code class="text-[#FF4569]">spotmatt_bundle.json</code>.
				</p>

				<div class="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2">
					<!-- Télécharger le bundle -->
					<button
						type="button"
						onclick={() => exportBundle()}
						class="px-4 py-3 rounded-2xl bg-white/5 hover:bg-white/10 border border-white/10 text-xs font-bold text-white flex items-center justify-center gap-2 transition-all cursor-pointer"
					>
						<Icon name="download" size={16} class="text-[#FF4569]" />
						<span>Exporter l'archive</span>
					</button>

					<!-- Importer un bundle -->
					<button
						type="button"
						onclick={() => fileInputRef?.click()}
						class="px-4 py-3 rounded-2xl red-glow-btn text-xs font-bold text-white flex items-center justify-center gap-2 cursor-pointer"
					>
						<Icon name="upload" size={16} />
						<span>Importer un bundle</span>
					</button>
					<input
						type="file"
						accept=".json"
						bind:this={fileInputRef}
						onchange={handleBundleImport}
						class="hidden"
					/>
				</div>
			</div>
		</div>
	</div>
{/if}

<!-- =========================================================================
     NOTIFICATIONS TOAST FLOTTANTES (BOTTOM-RIGHT EXACT DE app.py)
     ========================================================================= -->
{#if toast}
	<div
		class="fixed bottom-6 right-6 z-50 px-4 py-2.5 rounded-full shadow-2xl border text-xs font-bold flex items-center gap-2 transition-all duration-300 animate-in fade-in slide-in-from-bottom-2 {toast.color === 'positive'
			? 'bg-emerald-950/90 text-emerald-200 border-emerald-500/40'
			: toast.color === 'negative'
				? 'bg-[#1e0a12]/95 text-rose-200 border-[#FF1744]/50 shadow-[0_4px_20px_rgba(255,23,68,0.35)]'
				: toast.color === 'warning'
					? 'bg-amber-950/90 text-amber-200 border-amber-500/40'
					: 'bg-black/90 text-rose-100 border-white/10'}"
	>
		<span>{toast.msg}</span>
	</div>
{/if}
