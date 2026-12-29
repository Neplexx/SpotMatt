<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { resolve } from '$app/paths';
	import {
		applyFeedback,
		buildArtistCards,
		completeFeedback,
		type ArtistCardData,
		type Edge,
		type FeedbackState,
		type RecommendationMode,
		type Track
	} from '../lib/recommender';
	import { extractSources, extractTags } from '../lib/format';
	import Icon from '../lib/components/Icon.svelte';
	import ArtistCard from '../lib/components/ArtistCard.svelte';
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
	let feedbackState = $state<FeedbackState>(completeFeedback());
	let lastfmError = $state('');
	// Dernier choix, pour le bouton « Annuler »
	let lastChoice = $state<{ id: string; name: string; label: string; snoozed: boolean } | null>(null);
	let lastChoiceTimer: ReturnType<typeof setTimeout> | null = null;

	let mode = $state<RecommendationMode>('balanced');
	let diversify = $state(true);
	let discoveryOpen = $state(false);
	let syncStatus = $state<'synced' | 'pending' | 'error' | 'offline'>('offline');
	let passphraseRequired = $state(false);
	let passphraseInput = $state('');
	let passphraseError = $state('');

	// Filtres de mixage
	let filters = $state({
		languages: ['Français 🇫🇷', 'Anglais / International 🇬🇧'],
		max_pop: 100,
		min_pop: 0,
		max_per_artist: 3,
		final_top_n: 20,
		solo_only: true,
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

	// 1. Applique le feedback (exclusion des artistes notés & ajustement des scores)
	let ratable = $derived(applyFeedback(dataset, feedbackState, edges));

	// 2. Filtrage & diversité selon les réglages, puis regroupement par artiste
	let selection = $derived(
		buildArtistCards(ratable, {
			min_popularity: filters.min_pop,
			max_popularity: filters.max_pop,
			allowed_languages: filters.languages.length > 0 ? filters.languages : null,
			max_per_artist: filters.max_per_artist,
			final_top_n: filters.final_top_n,
			known_artists: knownArtists,
			user_tracks: userTracks,
			mode,
			diversify,
			solo_only: filters.solo_only
		})
	);
	let cards = $derived(selection.cards);
	let finalRecs = $derived(cards.map((c) => c.tracks[0]));

	// Artistes évaluables mais masqués par les réglages : sert à expliquer une liste vide
	let hiddenByFilters = $derived(
		buildArtistCards(ratable, {
			max_per_artist: 1,
			known_artists: knownArtists,
			user_tracks: userTracks
		}).total - selection.total
	);

	// Recherche automatique quand il reste peu d'artistes à évaluer (au plus une fois toutes les 6 h)
	const LOW_STOCK = 8;
	const AUTO_CRAWL_KEY = 'spotmatt_auto_crawl_at';
	const AUTO_CRAWL_DELAY_MS = 6 * 3600 * 1000;

	$effect(() => {
		if (!backendOnline || isCrawling || dataset.length === 0 || selection.total >= LOW_STOCK) return;
		untrack(() => {
			try {
				const last = Number(localStorage.getItem(AUTO_CRAWL_KEY) || 0);
				if (Date.now() - last < AUTO_CRAWL_DELAY_MS) return;
				localStorage.setItem(AUTO_CRAWL_KEY, String(Date.now()));
			} catch {
				return; // sans mémoire du dernier lancement, on risquerait de boucler
			}
			runCrawler();
		});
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
			lastfmError = status.lastfm_error || '';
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
							const endStatus = crawlStatus;
							fetch(`${API_BASE}/status`)
								.then((r) => r.json())
								.then((s) => (lastfmError = s.lastfm_error || ''))
								.catch(() => {});
							fetch(`${API_BASE}/bundle`)
								.then((r) => r.json())
								.then(async (b) => {
									// Le crawl a pu reconstituer le contexte d'anciens votes
									if (b.feedback) {
										feedbackState = mergeFeedbackStates(feedbackState, b.feedback).merged;
										await saveFeedback(feedbackState);
									}
									if (b.dataset && b.dataset.length > 0) {
										dataset = b.dataset;
										await saveDataset(dataset);
										if (Array.isArray(b.edges)) {
											edges = b.edges;
											await saveEdges(edges);
										}
										const isProblem = /^[❌⏳]/u.test(endStatus);
										showToast(
											isProblem ? endStatus : `${selection.total} artistes à découvrir`,
											isProblem ? 'warning' : 'positive',
											5000
										);
									}
								})
								.catch(() => {});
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
	function rememberChoice(id: string, name: string, label: string, snoozed: boolean) {
		lastChoice = { id, name, label, snoozed };
		if (lastChoiceTimer) clearTimeout(lastChoiceTimer);
		lastChoiceTimer = setTimeout(() => (lastChoice = null), 8000);
	}

	async function handleCardVote(card: ArtistCardData, liked: boolean) {
		const track = card.tracks[0];
		rememberChoice(card.id, card.name, liked ? 'aimé' : 'écarté', false);
		await handleVerdict(card.id, card.name, liked, {
			sources: extractSources(track),
			tags: extractTags(track, 4)
		});
	}

	async function setSnooze(artistId: string, until: number) {
		feedbackState = {
			...feedbackState,
			snoozed: { ...(feedbackState.snoozed || {}), [artistId]: { until, ts: Date.now() } }
		};
		await saveFeedback(feedbackState);
		debouncedPushToGist(feedbackState);
		if (backendOnline) {
			fetch(`${API_BASE}/feedback/merge`, {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify(feedbackState)
			}).catch((e) => console.warn('Erreur sync « Plus tard » :', e));
		}
	}

	async function handleSnooze(card: ArtistCardData) {
		rememberChoice(card.id, card.name, 'remis à dans 14 jours', true);
		await setSnooze(card.id, Date.now() + 14 * 86400 * 1000);
	}

	async function undoLastChoice() {
		if (!lastChoice) return;
		const { id, name, snoozed } = lastChoice;
		lastChoice = null;
		if (snoozed) await setSnooze(id, 0);
		else await handleRemoveVerdict(id, name);
	}

	function widenFilters() {
		filters.languages = [];
		filters.min_pop = 0;
		filters.max_pop = 100;
		filters.solo_only = false;
	}

	async function handleNewSelection() {
		const now = Date.now();
		const newShown = { ...(feedbackState.shown_at || {}) };
		for (const card of cards) {
			for (const t of card.tracks) newShown[t.track_id] = now;
		}
		feedbackState = { ...feedbackState, version: 2, shown_at: newShown };
		await saveFeedback(feedbackState);
		debouncedPushToGist(feedbackState);
		showToast('🔄 Nouvelle sélection générée', 'info', 2000);
	}

	function handleSelectMode(newMode: RecommendationMode) {
		mode = newMode;
		filters.max_pop = newMode === 'gems' ? 60 : 100;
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

	async function handleVerdict(
		artistId: string,
		artistName: string,
		liked: boolean,
		context?: { sources: string[]; tags: string[] }
	) {
		const now = Date.now();
		const newVotes = { ...(feedbackState.artist_votes || {}) };
		if (context) newVotes[artistId] = { ...context, ts: now };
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
			artist_votes: newVotes,
			updated_at: newUpdatedAt,
			removed: newRemoved
		};

		await saveFeedback(feedbackState);
		debouncedPushToGist(feedbackState);

		// Depuis une carte, la barre « Annuler » confirme déjà le choix
		if (!context) showToast(`${artistName} ${liked ? 'ajouté à tes artistes aimés' : 'écarté'}`, liked ? 'positive' : 'dark');

		if (backendOnline) {
			fetch(`${API_BASE}/feedback`, {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ artist_id: artistId, artist_name: artistName, liked, ...(context || {}) })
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
		const newVotes = { ...(feedbackState.artist_votes || {}) };
		delete newVotes[artistId];

		feedbackState = {
			...feedbackState,
			artist_votes: newVotes,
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
	<title>SpotMatt</title>
</svelte:head>

<!-- CONTENEUR CENTRAL UNIQUE (ZÉRO BARRE LATÉRALE) -->
<main
	class="w-full max-w-6xl mx-auto px-3 sm:px-8 flex flex-col gap-4 sm:gap-6"
	style="padding-top: max(1.5rem, calc(env(safe-area-inset-top, 0px) + 0.85rem)); padding-bottom: max(2rem, calc(env(safe-area-inset-bottom, 0px) + 1.25rem));"
>

	<!-- =====================================================================
	     1. BARRE DE NAVIGATION FLOTTANTE ARRONDIE (HERO BAR)
	     ===================================================================== -->
	<header class="flex w-full items-center justify-between gap-3 px-1">
		<div class="flex min-w-0 items-center gap-3">
			<div class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-accent">
				<Icon name="music" size={17} class="text-white" />
			</div>
			<div class="min-w-0">
				<h1 class="text-base font-bold leading-tight tracking-tight text-fg">SpotMatt</h1>
				<p class="flex items-center gap-1.5 text-xs text-muted" title={`${profileName} · ${userTracks.length} titres analysés`}>
					<span
						class="h-2 w-2 shrink-0 rounded-full {syncStatus === 'error'
							? 'bg-accent-soft'
							: syncStatus === 'pending'
								? 'bg-warn'
								: syncStatus === 'synced' || backendOnline
									? 'bg-ok'
									: 'bg-muted'}"
					></span>
					<span class="truncate">
						{syncStatus === 'synced'
							? 'Synchronisé'
							: syncStatus === 'pending'
								? 'En attente'
								: syncStatus === 'error'
									? 'Échec synchro'
									: backendOnline
										? 'PC connecté'
										: 'Hors ligne'}
					</span>
				</p>
			</div>
		</div>

		<!-- Bas mobile / Droite PC : Profil, Sync JSON PWA & Bouton Crawler -->
		<div class="flex shrink-0 items-center gap-2">
			<!-- Lancer le serveur Python (PC uniquement, si hors-ligne) -->
			{#if !backendOnline && isDesktop}
				<button
					type="button"
					onclick={launchPythonServer}
					class="soft-btn flex h-11 min-w-11 cursor-pointer items-center justify-center gap-2 text-sm font-semibold sm:px-4"
					title="Démarre le serveur Python local via le lanceur spotmatt://"
					aria-label="Lancer le serveur PC"
				>
					<Icon name="power" size={18} />
					<span class="hidden sm:inline">Serveur PC</span>
				</button>
			{/if}

			<!-- Bouton Sync (Mobile & Desktop) -->
			<button
				type="button"
				onclick={() => (syncModalOpen = true)}
				class="soft-btn flex h-11 min-w-11 cursor-pointer items-center justify-center gap-2 text-sm font-semibold sm:px-4"
				title="Synchronisation et transfert de dataset"
				aria-label="Synchronisation"
			>
				<Icon name="sync" size={18} />
				<span class="hidden sm:inline">Sync / JSON</span>
			</button>

			<!-- Bouton Actualiser le Graphe (uniquement si serveur PC connecté) -->
			{#if backendOnline}
				<button
					type="button"
					onclick={runCrawler}
					disabled={isCrawling}
					class="soft-btn flex h-11 min-w-11 cursor-pointer items-center justify-center gap-2 text-sm font-semibold sm:px-4"
					title="Actualiser le graphe : chercher de nouveaux artistes"
					aria-label="Actualiser le graphe"
				>
					<Icon name="radar" size={18} class={isCrawling ? 'animate-spin' : ''} />
					<span class="hidden sm:inline">{isCrawling ? 'Exploration...' : 'Actualiser le graphe'}</span>
				</button>
			{/if}
		</div>
	</header>

	<!-- Bannière de progression du crawler (visible uniquement pendant un crawl) -->
	{#if isCrawling}
		<div class="glass-panel w-full px-6 py-4 flex flex-col gap-2 transition-all">
			<div class="flex items-center justify-between text-xs font-medium text-muted">
				<span>{crawlStatus}</span>
				<span class="font-bold text-accent-soft">{Math.round(crawlProgress * 100)}%</span>
			</div>
			<div class="w-full bg-ink rounded-full h-2 overflow-hidden border border-line">
				<div
					class="h-full bg-accent transition-all duration-300"
					style="width: {Math.max(5, crawlProgress * 100)}%"
				></div>
			</div>
		</div>
	{/if}

	<!-- Champ mot de passe intégré (remplace window.prompt) -->
	{#if passphraseRequired}
		<div class="glass-panel w-full p-4">
			<p class="text-xs font-semibold text-warn">
				Dataset chiffré disponible : entrez le mot de passe (une seule fois).
			</p>
			<form class="mt-2.5 flex gap-2" onsubmit={handlePassphraseSubmit}>
				<input
					type="password"
					bind:value={passphraseInput}
					placeholder="Mot de passe du dataset"
					class="min-h-11 flex-1 rounded-xl border border-line bg-ink px-3 text-sm text-white outline-none focus:border-accent-soft"
				/>
				<button type="submit" class="red-glow-btn min-h-11 px-4 text-xs font-bold">Déchiffrer</button>
			</form>
			{#if passphraseError}
				<p class="mt-1.5 text-xs text-accent-soft">{passphraseError}</p>
			{/if}
		</div>
	{/if}

	<!-- Barre rapide : 3 modes + Mode Découverte + Nouvelle sélection -->
	<section class="flex w-full flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
		<div class="grid grid-cols-3 rounded-xl bg-surface p-1" role="group" aria-label="Mode de recommandation">
			{#each [
				{ id: 'close', label: 'Proche' },
				{ id: 'balanced', label: 'Équilibré' },
				{ id: 'gems', label: 'Pépites' }
			] as m}
				<button
					type="button"
					onclick={() => handleSelectMode(m.id as RecommendationMode)}
					aria-pressed={mode === m.id}
					class="h-9 cursor-pointer rounded-lg px-3 text-sm font-medium transition-colors {mode === m.id
						? 'bg-raised text-fg'
						: 'text-muted hover:text-fg'}"
				>
					{m.label}
				</button>
			{/each}
		</div>

		<div class="flex items-center gap-2">
			<button
				type="button"
				onclick={() => (discoveryOpen = true)}
				disabled={finalRecs.length === 0}
				class="red-glow-btn flex h-11 flex-1 cursor-pointer items-center justify-center gap-2 px-5 text-sm font-semibold"
			>
				<Icon name="spark" size={15} />
				<span>Découvrir</span>
			</button>
			<button
				type="button"
				onclick={exportToSpotify}
				disabled={isExporting || finalRecs.length === 0}
				class="soft-btn flex h-11 min-w-11 cursor-pointer items-center justify-center gap-2 whitespace-nowrap text-sm font-medium sm:px-4"
				title="Créer la playlist"
				aria-label="Créer la playlist"
			>
				<Icon name="playlist" size={17} class={isExporting ? 'animate-pulse' : ''} />
				<span class="hidden sm:inline">{isExporting ? 'Création...' : 'Créer la playlist'}</span>
			</button>
			<button
				type="button"
				onclick={handleNewSelection}
				disabled={finalRecs.length === 0}
				class="soft-btn flex h-11 min-w-11 cursor-pointer items-center justify-center gap-2 whitespace-nowrap text-sm font-medium sm:px-4"
				title="Mélanger"
				aria-label="Mélanger la sélection"
			>
				<Icon name="shuffle" size={17} />
				<span class="hidden sm:inline">Mélanger</span>
			</button>
		</div>
	</section>

	<!-- Réglages et statistiques, repliés par défaut -->
	<!-- Sur téléphone, réglages et avis passent sous les artistes (order-last) -->
	<details class="glass-panel order-last w-full sm:order-none">
		<summary class="cursor-pointer px-4 py-3 text-sm font-medium text-fg">
			Réglages
		</summary>
		<div class="flex flex-col gap-4 p-4 pt-0">
	<!-- =====================================================================
	     2. COMPTEURS BENTO (4 PILULES EXACTES)
	     ===================================================================== -->
	<section class="w-full grid grid-cols-2 lg:grid-cols-4 gap-2.5 sm:gap-4">
		<!-- 1. Titres dans le graphe -->
		<div class="metric-pill p-3 sm:px-5 sm:py-4 flex flex-col sm:flex-row justify-between sm:items-center gap-1 sm:gap-0">
			<div class="flex items-center justify-between sm:hidden w-full mb-1">
				<span class="text-xs font-semibold text-muted">Titres</span>
				<div class="w-7 h-7 rounded-lg bg-raised flex items-center justify-center flex-shrink-0">
					<Icon name="music" size={15} class="text-accent-soft" />
				</div>
			</div>
			<div class="flex flex-col gap-0.5 min-w-0">
				<span class="text-xs font-medium text-muted hidden sm:block truncate">Titres dans le graphe</span>
				<span class="text-2xl sm:text-3xl font-extrabold text-white tracking-tight">{dataset.length}</span>
				<span class="text-xs text-muted truncate">Catalogue collaboratif</span>
			</div>
			<div
				class="hidden sm:flex w-11 h-11 rounded-2xl bg-raised items-center justify-center flex-shrink-0"
			>
				<Icon name="music" size={22} class="text-accent-soft" />
			</div>
		</div>

		<!-- 2. Artistes découverts -->
		<div class="metric-pill p-3 sm:px-5 sm:py-4 flex flex-col sm:flex-row justify-between sm:items-center gap-1 sm:gap-0">
			<div class="flex items-center justify-between sm:hidden w-full mb-1">
				<span class="text-xs font-semibold text-muted">Découverts</span>
				<div class="w-7 h-7 rounded-lg bg-raised flex items-center justify-center flex-shrink-0">
					<Icon name="radar" size={15} class="text-accent-soft" />
				</div>
			</div>
			<div class="flex flex-col gap-0.5 min-w-0">
				<span class="text-xs font-medium text-muted hidden sm:block truncate">Artistes découverts</span>
				<span class="text-2xl sm:text-3xl font-extrabold text-white tracking-tight">{uniqueArtistsCount}</span>
				<span class="text-xs text-muted truncate">1er & 2e degré</span>
			</div>
			<div
				class="hidden sm:flex w-11 h-11 rounded-2xl bg-raised items-center justify-center flex-shrink-0"
			>
				<Icon name="radar" size={22} class="text-accent-soft" />
			</div>
		</div>

		<!-- 3. Artistes connus exclus -->
		<div class="metric-pill p-3 sm:px-5 sm:py-4 flex flex-col sm:flex-row justify-between sm:items-center gap-1 sm:gap-0">
			<div class="flex items-center justify-between sm:hidden w-full mb-1">
				<span class="text-xs font-semibold text-muted">Connus exclus</span>
				<div class="w-7 h-7 rounded-lg bg-raised flex items-center justify-center flex-shrink-0">
					<Icon name="check" size={15} class="text-accent-soft" />
				</div>
			</div>
			<div class="flex flex-col gap-0.5 min-w-0">
				<span class="text-xs font-medium text-muted hidden sm:block truncate">Artistes connus exclus</span>
				<span class="text-2xl sm:text-3xl font-extrabold text-white tracking-tight">{knownArtists.length}</span>
				<span class="text-xs text-muted truncate">Zéro doublon</span>
			</div>
			<div
				class="hidden sm:flex w-11 h-11 rounded-2xl bg-raised items-center justify-center flex-shrink-0"
			>
				<Icon name="check" size={22} class="text-accent-soft" />
			</div>
		</div>

		<!-- 4. Graines ajoutées -->
		<div class="metric-pill p-3 sm:px-5 sm:py-4 flex flex-col sm:flex-row justify-between sm:items-center gap-1 sm:gap-0">
			<div class="flex items-center justify-between sm:hidden w-full mb-1">
				<span class="text-xs font-semibold text-muted">Graines ajoutées</span>
				<div class="w-7 h-7 rounded-lg bg-raised flex items-center justify-center flex-shrink-0">
					<Icon name="star" size={15} class="text-accent-soft" />
				</div>
			</div>
			<div class="flex flex-col gap-0.5 min-w-0">
				<span class="text-xs font-medium text-muted hidden sm:block truncate">Graines ajoutées</span>
				<span class="text-2xl sm:text-3xl font-extrabold text-white tracking-tight">{likedList.length}</span>
				<span class="text-xs text-muted truncate">{dislikedList.length} bannis</span>
			</div>
			<div
				class="hidden sm:flex w-11 h-11 rounded-2xl bg-raised items-center justify-center flex-shrink-0"
			>
				<Icon name="star" size={22} class="text-accent-soft" />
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
				<Icon name="spark" size={22} class="text-accent-soft" />
				<h2 class="text-base font-bold text-white tracking-tight">Console de filtrage</h2>
			</div>

			<div class="flex items-center gap-4 flex-wrap">
				{#if lastfmConnected}
					<span
						title={lastfmError ? `Last.fm a refusé l'accès (${lastfmError}). Deezer le remplace.` : ''}
						class="text-xs font-semibold text-accent-soft bg-raised px-3 py-1 rounded-full flex items-center gap-1.5"
					>
						<span class="w-1.5 h-1.5 rounded-full bg-ok"></span>
						{lastfmError ? 'Styles via Deezer' : 'Last.fm configuré'}
					</span>
				{/if}

				<label class="flex items-center gap-2 cursor-pointer text-xs text-fg">
					<input type="checkbox" bind:checked={filters.solo_only} class="h-4 w-4 cursor-pointer accent-accent" />
					<span>Titres solo uniquement</span>
				</label>

				<!-- Switch Explorer le 2e degré -->
				<label class="flex items-center gap-2.5 cursor-pointer text-xs text-fg">
					<span>Explorer le 2e degré</span>
					<div class="relative">
						<input
							type="checkbox"
							bind:checked={filters.degree2}
							class="sr-only peer"
						/>
						<div
							class="w-9 h-5 bg-line peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-gray-300 after:border after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:bg-accent"
						></div>
					</div>
				</label>
			</div>
		</div>

		<!-- Grille des 4 curseurs principaux -->
		<div class="w-full grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
			<!-- Curseur 1 : Popularité Max -->
			<div class="bg-ink border border-line rounded-2xl p-4 flex flex-col gap-2">
				<div class="w-full flex justify-between items-center">
					<span class="text-xs font-medium text-muted">Popularité max</span>
					<span class="text-xs font-extrabold text-accent-soft bg-raised px-2.5 py-0.5 rounded-full">
						{filters.max_pop}/100
					</span>
				</div>
				<input
					type="range"
					min="5"
					max="100"
					step="1"
					bind:value={filters.max_pop}
					class="w-full cursor-pointer accent-accent"
				/>
			</div>

			<!-- Curseur 2 : Popularité Min -->
			<div class="bg-ink border border-line rounded-2xl p-4 flex flex-col gap-2">
				<div class="w-full flex justify-between items-center">
					<span class="text-xs font-medium text-muted">Popularité min</span>
					<span class="text-xs font-extrabold text-accent-soft bg-raised px-2.5 py-0.5 rounded-full">
						{filters.min_pop}/100
					</span>
				</div>
				<input
					type="range"
					min="0"
					max="30"
					step="1"
					bind:value={filters.min_pop}
					class="w-full cursor-pointer accent-accent"
				/>
			</div>

			<!-- Curseur 3 : Max titres / artiste -->
			<div class="bg-ink border border-line rounded-2xl p-4 flex flex-col gap-2">
				<div class="w-full flex justify-between items-center">
					<span class="text-xs font-medium text-muted">Titres à écouter par artiste</span>
					<span class="text-xs font-extrabold text-accent-soft bg-raised px-2.5 py-0.5 rounded-full">
						{filters.max_per_artist}
					</span>
				</div>
				<input
					type="range"
					min="1"
					max="3"
					step="1"
					bind:value={filters.max_per_artist}
					class="w-full cursor-pointer accent-accent"
				/>
			</div>

			<!-- Curseur 4 : Taille de la sélection -->
			<div class="bg-ink border border-line rounded-2xl p-4 flex flex-col gap-2">
				<div class="w-full flex justify-between items-center">
					<span class="text-xs font-medium text-muted">Artistes affichés</span>
					<span class="text-xs font-extrabold text-accent-soft bg-raised px-2.5 py-0.5 rounded-full">
						{filters.final_top_n}
					</span>
				</div>
				<input
					type="range"
					min="10"
					max="50"
					step="5"
					bind:value={filters.final_top_n}
					class="w-full cursor-pointer accent-accent"
				/>
			</div>
		</div>

		<!-- Ligne inférieure de la console : Sélecteur Langues + Nom Playlist + Export Spotify -->
		<div class="w-full grid grid-cols-1 lg:grid-cols-12 gap-4 items-center pt-1">
			<!-- Langues autorisées -->
			<div class="lg:col-span-5 relative">
				<div
					class="w-full bg-ink border border-line rounded-2xl px-4 py-2 flex flex-col gap-1.5 transition-all cursor-pointer"
					onclick={() => (langDropdownOpen = !langDropdownOpen)}
					role="button"
					tabindex="0"
					onkeydown={(e) => e.key === 'Enter' && (langDropdownOpen = !langDropdownOpen)}
				>
					<div class="flex items-center justify-between text-xs text-muted">
						<span>Langues autorisées</span>
						<Icon name="chevron_down" size={14} class="text-accent-soft transition-transform {langDropdownOpen ? 'rotate-180' : ''}" />
					</div>
					<div class="flex flex-wrap gap-1.5 min-h-[28px] items-center">
						{#if filters.languages.length === 0}
							<span class="text-xs text-muted">Toutes les langues acceptées</span>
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
						class="absolute top-full left-0 right-0 mt-2 bg-surface border border-line rounded-2xl p-2 shadow-2xl z-30 flex flex-col gap-1 backdrop-blur-xl"
					>
						{#each AVAILABLE_LANGUAGES as lang}
							{@const isSelected = filters.languages.includes(lang)}
							<button
								type="button"
								onclick={() => toggleLanguage(lang)}
								class="w-full px-3 py-2 rounded-xl text-left text-xs font-semibold flex items-center justify-between transition-all {isSelected ? 'bg-raised text-accent-soft' : 'text-fg hover:bg-raised'}"
							>
								<span>{lang}</span>
								{#if isSelected}
									<Icon name="check" size={12} class="text-accent-soft" />
								{/if}
							</button>
						{/each}
					</div>
				{/if}
			</div>

			<!-- Input Nom Playlist + Checkbox Publique + Bouton Exporter -->
			<div class="lg:col-span-7 flex flex-col sm:flex-row items-stretch sm:items-center gap-3">
				<div class="flex-1 bg-ink border border-line focus-within:border-accent-soft rounded-2xl px-4 py-2 flex flex-col transition-all min-w-0">
					<label for="playlist-name-input" class="text-xs text-muted font-semibold">Nom de la playlist</label>
					<input
						id="playlist-name-input"
						type="text"
						bind:value={filters.playlist_name}
						class="bg-transparent text-sm text-white focus:outline-none w-full font-semibold truncate"
					/>
				</div>

				<div class="flex items-center justify-between sm:justify-start gap-3 flex-shrink-0">
					<label class="flex items-center gap-2 cursor-pointer text-xs text-fg flex-shrink-0">
						<input
							type="checkbox"
							bind:checked={filters.is_public}
							class="w-4 h-4 rounded accent-accent cursor-pointer"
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

		</div>
	</details>

	<!-- =====================================================================
	     4. HISTORIQUE DES AVIS (PANNEAU REPLIABLE EXACT)
	     ===================================================================== -->
	<section class="glass-panel order-last w-full overflow-hidden sm:order-none">
		<button
			type="button"
			onclick={() => (historyOpen = !historyOpen)}
			class="flex w-full cursor-pointer items-center justify-between px-4 py-3 text-left text-sm font-medium text-fg"
		>
			<div class="flex items-center gap-2">
				<span>Mes avis ({likedList.length + dislikedList.length})</span>
			</div>
			<Icon name="chevron_down" size={14} class="text-muted transition-transform {historyOpen ? 'rotate-180' : ''}" />
		</button>

		{#if historyOpen}
			<div class="p-4 pt-0 border-t border-line flex flex-col gap-3">
				{#if likedList.length === 0 && dislikedList.length === 0}
					<p class="text-xs text-muted p-3">Aucun avis enregistré pour le moment.</p>
				{:else}
					<div class="w-full grid grid-cols-1 md:grid-cols-2 gap-2 max-h-72 overflow-y-auto pr-1">
						{#each [...likedList, ...dislikedList] as entry}
							<div
								class="flex items-center justify-between bg-ink px-4 py-2.5 rounded-2xl border border-line gap-2"
							>
								<div class="flex items-center gap-2.5 min-w-0">
									<span
										class="text-xs font-bold px-2.5 py-0.5 rounded-full border flex-shrink-0 {entry.liked
											? 'bg-raised text-accent-soft border-line'
											: 'bg-raised text-muted border-line'}"
									>
										{entry.liked ? 'Graine' : 'Banni'}
									</span>
									<span class="text-sm font-semibold text-white truncate">{entry.name}</span>
								</div>

								<div class="flex items-center gap-1.5 flex-shrink-0">
									<button
										type="button"
										onclick={() => handleVerdict(entry.id, entry.name, !entry.liked)}
										class="rounded-full px-2.5 py-1 text-xs text-fg hover:text-white bg-raised hover:bg-line transition-colors cursor-pointer"
									>
										{entry.liked ? 'Bannir' : 'Graine'}
									</button>
									<button
										type="button"
										onclick={() => handleRemoveVerdict(entry.id, entry.name)}
										class="w-7 h-7 rounded-full flex items-center justify-center text-muted hover:text-fg hover:bg-raised transition-colors cursor-pointer"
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
	<section class="flex flex-col gap-3 pb-4 sm:pb-12">
		<!-- En-tête de section -->
		{#if cards.length > 0}
			<h2 class="px-1 text-sm font-semibold text-muted">
				{selection.total} artiste{selection.total > 1 ? 's' : ''} à découvrir
			</h2>
		{/if}

		<!-- Conteneur des cartes de morceaux -->
		{#if dataset.length === 0}
			<div class="glass-panel w-full p-8 flex flex-col items-center justify-center gap-2 text-center">
				<Icon name="sync" size={34} class="text-accent-soft" />
				<span class="text-base font-bold text-white">Dataset vide</span>
				<span class="text-xs text-muted max-w-md">
					Synchronise ton catalogue via « Sync / JSON » ou connecte ton PC pour explorer.
				</span>
			</div>
		{:else if finalRecs.length === 0}
			<div class="glass-panel w-full p-8 flex flex-col items-center justify-center gap-2 text-center">
				<Icon name="radar" size={34} class="text-accent-soft" />
				{#if hiddenByFilters > 0}
					<span class="text-base font-bold text-white">
						{hiddenByFilters} artiste{hiddenByFilters > 1 ? 's' : ''} masqué{hiddenByFilters > 1 ? 's' : ''} par tes réglages
					</span>
					<button type="button" onclick={widenFilters} class="red-glow-btn mt-2 min-h-11 cursor-pointer px-5 text-sm font-bold">
						Les afficher
					</button>
				{:else if isCrawling}
					<span class="text-base font-bold text-white">Recherche en cours…</span>
				{:else}
					<span class="text-base font-bold text-white">Tout est évalué</span>
					{#if !backendOnline}
						<span class="text-sm text-muted">Lance le serveur sur ton PC pour en trouver d'autres.</span>
					{/if}
					{#if backendOnline}
						<button type="button" onclick={runCrawler} class="red-glow-btn mt-2 min-h-11 cursor-pointer px-5 text-sm font-bold">
							Chercher de nouveaux artistes
						</button>
					{/if}
				{/if}
			</div>
		{:else}
			<div class="grid grid-cols-1 gap-3 md:grid-cols-2">
				{#each cards as card (card.id)}
					<ArtistCard {card} onVote={handleCardVote} onSnooze={handleSnooze} />
				{/each}
			</div>
		{/if}
	</section>
</main>

<DiscoveryModal
	open={discoveryOpen}
	{cards}
	onClose={() => (discoveryOpen = false)}
	onVote={handleCardVote}
	onSnooze={handleSnooze}
	onUndo={undoLastChoice}
/>

<!-- Annulation du dernier choix (la fenêtre Découverte a son propre bouton) -->
{#if lastChoice && !discoveryOpen}
	<div
		class="fixed left-1/2 z-40 flex max-w-[calc(100vw-2rem)] -translate-x-1/2 items-center gap-3 rounded-2xl border border-line bg-raised py-1.5 pl-5 pr-1.5 text-sm text-fg shadow-xl"
		style="bottom: calc(env(safe-area-inset-bottom, 0px) + 1.5rem);"
		role="status"
	>
		<span class="max-w-48 truncate sm:max-w-xs">{lastChoice.name} {lastChoice.label}</span>
		<button
			type="button"
			onclick={undoLastChoice}
			class="min-h-10 cursor-pointer rounded-full bg-line px-4 text-xs font-bold hover:bg-surface"
		>
			Annuler
		</button>
	</div>
{/if}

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
			class="glass-panel w-full max-w-lg p-5 sm:p-6 flex flex-col gap-4 sm:gap-5 border border-line rounded-3xl max-h-[85dvh] sm:max-h-[90dvh] overflow-y-auto shadow-2xl m-auto"
			onclick={(e) => e.stopPropagation()}
			onkeydown={(e) => e.stopPropagation()}
			role="dialog"
			aria-modal="true"
			tabindex="-1"
		>
			<div class="flex items-center justify-between pb-3 border-b border-line sticky top-0 bg-surface z-10 -mx-1 px-1">
				<div class="flex items-center gap-2">
					<Icon name="sync" size={20} class="text-accent-soft" />
					<h3 class="text-base sm:text-lg font-bold text-white">Synchronisation</h3>
				</div>
				<button
					type="button"
					onclick={() => {
			if (!isGistLoading) syncModalOpen = false;
		}}
					class="w-8 h-8 rounded-full flex items-center justify-center text-muted hover:text-white hover:bg-line cursor-pointer"
				>
					<Icon name="close" size={16} />
				</button>
			</div>

			<!-- Statut de synchronisation -->
			<div class="bg-ink border border-line rounded-2xl p-4 flex flex-col gap-2 text-xs">
				<div class="flex items-center justify-between">
					<span class="text-muted">Statut :</span>
					<span class="font-bold flex items-center gap-1.5 {backendOnline ? 'text-ok' : 'text-warn'}">
						<span class="w-2 h-2 rounded-full {backendOnline ? 'bg-ok' : 'bg-warn'}"></span>
						{backendOnline ? 'Connecté au PC' : 'Mode Web autonome'}
					</span>
				</div>
				<div class="flex items-center justify-between">
					<span class="text-muted">Titres en mémoire :</span>
					<span class="font-bold text-white">{dataset.length}</span>
				</div>
				<div class="flex items-center justify-between">
					<span class="text-muted">Historique avis :</span>
					<span class="font-bold text-accent-soft">{likedList.length} graines · {dislikedList.length} bannis</span>
				</div>
			</div>

			<!-- Synchro Cloud GitHub Gist (Automatique) -->
			<div class="bg-ink border border-line rounded-2xl p-4 flex flex-col gap-3 text-xs">
				<div class="flex items-center justify-between">
					<div class="flex items-center gap-2">
						<Icon name="sync" size={14} class="text-accent-soft" />
						<span class="font-bold text-white">Synchro Cloud (Gist)</span>
					</div>
					{#if gistConfig}
						<span class="inline-flex items-center gap-1 text-xs font-bold text-ok bg-raised px-2 py-0.5 rounded-full">
							<span class="w-1.5 h-1.5 rounded-full bg-ok"></span>
							Connecté
						</span>
					{:else}
						<span class="text-xs text-muted">Non configuré</span>
					{/if}
				</div>

				{#if gistConfig}
					<p class="text-fg text-xs leading-relaxed">
						Synchronisation automatique de tes avis et de ton catalogue entre PC et téléphone via GitHub Gist.
					</p>
					<div class="flex items-center justify-between text-xs bg-raised px-3 py-2 rounded-xl text-fg">
						<div class="flex items-center gap-2">
							<span>Gist ID : <code class="text-accent-soft font-mono">{gistConfig.gistId.slice(0, 8)}...{gistConfig.gistId.slice(-4)}</code></span>
							<button
								type="button"
								onclick={() => {
									if (gistConfig?.gistId) {
										navigator.clipboard.writeText(gistConfig.gistId);
										showToast('📋 Gist ID copié dans le presse-papiers !', 'positive');
									}
								}}
								title="Copier l'ID complet"
								class="text-accent-soft hover:text-fg inline-flex items-center gap-1 font-semibold cursor-pointer ml-1"
							>
								<Icon name="check" size={12} />
								<span>Copier</span>
							</button>
						</div>
						<button
							type="button"
							onclick={handleDisconnectGist}
							class="text-xs text-muted hover:text-accent-soft cursor-pointer"
						>
							Déconnecter
						</button>
					</div>
					<button
						type="button"
						disabled={isGistLoading}
						onclick={handleManualGistSync}
						class="w-full px-3 py-2 rounded-xl bg-raised hover:bg-line border border-line text-xs font-bold text-white flex items-center justify-center gap-2 transition-all cursor-pointer"
					>
						<Icon name="refresh" size={14} class={isGistLoading ? 'animate-spin' : ''} />
						<span>{isGistLoading ? 'Synchronisation...' : 'Synchroniser maintenant'}</span>
					</button>
				{:else}
					<p class="text-fg text-xs leading-relaxed">
						Synchronise tes avis et ton catalogue entre PC et téléphone sans laisser ton ordi allumé. Renseigne un token GitHub avec permission <code class="text-accent-soft font-mono">gist</code> :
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
							class="w-full px-3 py-2 rounded-xl bg-raised border border-line text-base sm:text-xs text-white placeholder-muted focus:outline-none focus:border-accent-soft"
						/>
						<input
							type="text"
							placeholder="Gist ID existant (optionnel si tu en as déjà un)"
							bind:value={gistInputId}
							autocapitalize="off"
							autocorrect="off"
							spellcheck="false"
							autocomplete="off"
							class="w-full px-3 py-2 rounded-xl bg-raised border border-line text-base sm:text-xs text-white placeholder-muted focus:outline-none focus:border-accent-soft"
						/>
						{#if gistError}
							<div class="text-xs text-accent-soft font-medium">{gistError}</div>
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
				<p class="text-xs text-muted leading-relaxed">
					Alternative manuelle : fichier <code class="text-accent-soft">spotmatt_bundle.json</code>.
				</p>

				<div class="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2">
					<!-- Télécharger le bundle -->
					<button
						type="button"
						onclick={() => exportBundle()}
						class="px-4 py-3 rounded-2xl bg-raised hover:bg-line border border-line text-xs font-bold text-white flex items-center justify-center gap-2 transition-all cursor-pointer"
					>
						<Icon name="download" size={16} class="text-accent-soft" />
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
     NOTIFICATIONS TOAST FLOTTANTES
     ========================================================================= -->
{#if toast}
	<div
		class="fixed inset-x-4 z-50 flex items-center gap-3 rounded-2xl border border-line bg-raised px-4 py-3 text-sm font-semibold text-fg shadow-xl sm:left-auto sm:max-w-sm"
		style="bottom: calc(env(safe-area-inset-bottom, 0px) + {lastChoice && !discoveryOpen ? '5.5rem' : '1.5rem'});"
		role="status"
	>
		<span
			class="h-2 w-2 shrink-0 rounded-full {toast.color === 'positive'
				? 'bg-ok'
				: toast.color === 'negative'
					? 'bg-accent-soft'
					: toast.color === 'warning'
						? 'bg-warn'
						: 'bg-muted'}"
		></span>
		<span>{toast.msg.replace(/^[^\p{L}\p{N}«"]+/u, '')}</span>
	</div>
{/if}
