<script lang="ts">
	import type { Track } from '../recommender';
	import { formatReason, isSoloTrack } from '../format';
	import Icon from './Icon.svelte';

	interface Props {
		open: boolean;
		tracks: Track[];
		onClose: () => void;
		onLike: (track: Track) => void;
		onDislike: (track: Track) => void;
		onOpenSpotify: (trackId: string, trackName: string) => void;
	}

	let { open, tracks, onClose, onLike, onDislike, onOpenSpotify }: Props = $props();

	let index = $state(0);
	let dragX = $state(0);
	let dragging = $state(false);
	let startX = 0;
	let showEmbed = $state(false);
	let lastAction = $state<{ track: Track; index: number; liked: boolean } | null>(null);
	let undoTimer: ReturnType<typeof setTimeout> | null = null;

	const current = $derived(tracks[index] ?? null);

	$effect(() => {
		if (open) {
			index = 0;
			dragX = 0;
			showEmbed = false;
			lastAction = null;
		}
	});

	function vote(liked: boolean) {
		if (!current) return;
		const voted = current;
		lastAction = { track: voted, index, liked };
		if (undoTimer) clearTimeout(undoTimer);
		undoTimer = setTimeout(() => {
			lastAction = null;
		}, 5000);
		if (liked) onLike(voted);
		else onDislike(voted);
		dragX = 0;
		showEmbed = false;
		index = Math.min(tracks.length, index + 1);
	}

	function undo() {
		if (!lastAction) return;
		index = lastAction.index;
		lastAction = null;
		if (undoTimer) clearTimeout(undoTimer);
	}

	function onKeydown(e: KeyboardEvent) {
		if (!open) return;
		if (e.key === 'Escape') onClose();
		else if (e.key === 'ArrowRight') vote(true);
		else if (e.key === 'ArrowLeft') vote(false);
		else if (e.key === 'z' || e.key === 'Z') undo();
		else if (e.key === ' ') {
			e.preventDefault();
			if (current) showEmbed = !showEmbed;
		}
	}

	function onPointerDown(e: PointerEvent) {
		dragging = true;
		startX = e.clientX;
		(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
	}
	function onPointerMove(e: PointerEvent) {
		if (!dragging) return;
		dragX = e.clientX - startX;
	}
	function onPointerUp() {
		if (!dragging) return;
		dragging = false;
		if (dragX > 90) vote(true);
		else if (dragX < -90) vote(false);
		else dragX = 0;
	}
</script>

<svelte:window onkeydown={onKeydown} />

{#if open}
	<div
		class="fixed inset-0 z-50 flex flex-col items-center justify-center bg-[#080507]/95 p-4 backdrop-blur-md"
		role="dialog"
		aria-modal="true"
		aria-label="Mode Découverte"
	>
		<div class="mb-4 flex w-full max-w-sm items-center justify-between">
			<span class="text-xs font-semibold text-white/60">
				{#if current}
					Mode Découverte · {index + 1} / {tracks.length}
				{:else}
					Terminé
				{/if}
			</span>
			<button
				type="button"
				onclick={onClose}
				class="flex h-11 w-11 items-center justify-center rounded-full border border-white/15 bg-white/5 text-white"
				aria-label="Fermer le mode Découverte"
			>
				<Icon name="close" size={18} />
			</button>
		</div>

		{#if current}
			<div
				class="glass-panel w-full max-w-sm touch-pan-y select-none overflow-hidden p-4 transition-transform"
				style={`transform: translateX(${dragX}px) rotate(${dragX * 0.03}deg);`}
				role="group"
				aria-label="Carte de découverte"
				onpointerdown={onPointerDown}
				onpointermove={onPointerMove}
				onpointerup={onPointerUp}
				onpointercancel={onPointerUp}
			>
				<div class="relative aspect-square w-full overflow-hidden rounded-2xl bg-white/5">
					{#if showEmbed}
						<iframe
							title={`Extrait Spotify : ${current.track_name}`}
							src={`https://open.spotify.com/embed/track/${current.track_id}?utm_source=generator&theme=0`}
							width="100%"
							height="100%"
							frameborder="0"
							allow="autoplay; clipboard-write; encrypted-media; fullscreen; picture-in-picture"
							loading="lazy"
						></iframe>
					{:else if current.image}
						<img
							src={current.image}
							alt={`Pochette de ${current.track_name}`}
							class="h-full w-full object-cover"
						/>
					{:else}
						<div class="flex h-full w-full items-center justify-center text-white/30">
							<Icon name="music" size={48} />
						</div>
					{/if}
					<span
						class="absolute left-3 top-3 rounded-full px-2.5 py-1 text-[11px] font-bold uppercase backdrop-blur-md {isSoloTrack(current)
							? 'bg-emerald-500/80 text-white'
							: 'bg-amber-500/80 text-black'}"
					>
						{isSoloTrack(current) ? 'Solo' : 'Feat'}
					</span>
				</div>

				<div class="mt-4 text-center">
					<h3 class="truncate text-lg font-extrabold text-white">{current.track_name}</h3>
					<p class="truncate text-sm text-white/75">
						{String(current.artists || '').replaceAll(';', ', ')}
					</p>
					<p class="mt-1.5 text-xs text-white/55">{formatReason(current)}</p>
				</div>

				<div class="mt-3 flex justify-center gap-2">
					<button
						type="button"
						onclick={() => (showEmbed = !showEmbed)}
						class="min-h-10 rounded-full border border-white/15 bg-white/5 px-3.5 text-xs font-semibold text-white/85 hover:bg-white/10"
					>
						{showEmbed ? 'Afficher pochette' : 'Extrait Spotify'}
					</button>
					<button
						type="button"
						onclick={() => onOpenSpotify(current.track_id, current.track_name)}
						class="min-h-10 rounded-full border border-[#1DB954]/40 bg-[#1DB954]/15 px-3.5 text-xs font-semibold text-[#1ED760]"
					>
						Ouvrir app
					</button>
				</div>
			</div>

			<div class="mt-5 flex items-center gap-5">
				<button
					type="button"
					onclick={() => vote(false)}
					class="flex h-16 w-16 items-center justify-center rounded-full border border-rose-400/50 bg-rose-500/15 text-rose-300 shadow-lg transition hover:scale-105"
					aria-label="Passer ce titre"
				>
					<Icon name="thumb_down" size={26} />
				</button>

				{#if lastAction}
					<button
						type="button"
						onclick={undo}
						class="flex h-12 w-12 items-center justify-center rounded-full border border-white/20 bg-white/10 text-white"
						aria-label="Annuler le dernier vote"
						title="Annuler (Z)"
					>
						<Icon name="undo" size={18} />
					</button>
				{/if}

				<button
					type="button"
					onclick={() => vote(true)}
					class="flex h-16 w-16 items-center justify-center rounded-full border border-emerald-400/50 bg-emerald-500/20 text-emerald-300 shadow-lg transition hover:scale-105"
					aria-label="J'aime ce titre"
				>
					<Icon name="thumb_up" size={26} />
				</button>
			</div>

			<p class="mt-3 text-[11px] text-white/40">
				Glisser ou ← / → · Espace = extrait · Z = annuler
			</p>
		{:else}
			<div class="glass-panel max-w-sm p-8 text-center">
				<p class="text-lg font-bold text-white">Vous avez parcouru toute la sélection</p>
				<button
					type="button"
					onclick={onClose}
					class="red-glow-btn mt-4 min-h-11 px-6 text-xs font-bold"
				>
					Retour à la liste
				</button>
			</div>
		{/if}
	</div>
{/if}
