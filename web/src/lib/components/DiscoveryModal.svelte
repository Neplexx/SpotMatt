<script lang="ts">
	import { untrack } from 'svelte';
	import type { ArtistCardData } from '../recommender';
	import { formatContext, isSoloTrack } from '../format';
	import Icon from './Icon.svelte';

	interface Props {
		open: boolean;
		cards: ArtistCardData[];
		onClose: () => void;
		onVote: (card: ArtistCardData, liked: boolean) => void;
		onSnooze: (card: ArtistCardData) => void;
		onUndo: () => void;
	}

	let { open, cards, onClose, onVote, onSnooze, onUndo }: Props = $props();

	// File figée à l'ouverture : `cards` se raccourcit à chaque vote, s'en servir directement sautait un artiste sur deux
	let queue = $state.raw<ArtistCardData[]>([]);
	let index = $state(0);
	let trackIndex = $state(0);
	let dragX = $state(0);
	let dragging = $state(false);
	let canUndo = $state(false);
	let startX = 0;

	const current = $derived(queue[index] ?? null);
	const track = $derived(current ? (current.tracks[trackIndex] ?? current.tracks[0]) : null);

	function restart() {
		queue = [...cards];
		index = 0;
		trackIndex = 0;
		dragX = 0;
		canUndo = false;
	}

	$effect(() => {
		if (open) untrack(restart);
	});

	function next() {
		index += 1;
		trackIndex = 0;
		dragX = 0;
		canUndo = true;
	}

	function vote(liked: boolean) {
		if (!current) return;
		onVote(current, liked);
		next();
	}

	function snooze() {
		if (!current) return;
		onSnooze(current);
		next();
	}

	function undo() {
		if (!canUndo) return;
		onUndo();
		index = Math.max(0, index - 1);
		trackIndex = 0;
		canUndo = false;
	}

	function onKeydown(e: KeyboardEvent) {
		if (!open) return;
		if (e.key === 'Escape') onClose();
		else if (e.key === 'ArrowRight') vote(true);
		else if (e.key === 'ArrowLeft') vote(false);
		else if (e.key === 'ArrowDown') {
			e.preventDefault();
			snooze();
		} else if (e.key === 'z' || e.key === 'Z') undo();
	}

	function onPointerDown(e: PointerEvent) {
		// Capturer le pointeur sur un bouton empêcherait son clic
		if ((e.target as HTMLElement).closest('button, iframe')) return;
		dragging = true;
		startX = e.clientX;
		(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
	}
	function onPointerMove(e: PointerEvent) {
		if (dragging) dragX = e.clientX - startX;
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
		class="fixed inset-0 z-50 flex justify-center overflow-hidden bg-ink px-4"
		style="padding-top: calc(env(safe-area-inset-top, 0px) + 0.75rem); padding-bottom: calc(env(safe-area-inset-bottom, 0px) + 0.75rem);"
		role="dialog"
		aria-modal="true"
		aria-label="Mode Découverte"
	>
		<!-- Seule la carte défile si l'écran est petit : les boutons d'avis restent toujours visibles -->
		<div class="flex h-full w-full max-w-sm flex-col gap-3 sm:h-auto sm:max-h-full sm:self-center">
			<div class="flex w-full shrink-0 items-center justify-between">
				<span class="text-sm font-semibold text-muted">
					{current ? `${index + 1} / ${queue.length}` : 'Terminé'}
				</span>
				<div class="flex gap-2">
					{#if canUndo}
						<button
							type="button"
							onclick={undo}
							class="soft-btn flex h-10 w-10 cursor-pointer items-center justify-center"
							title="Annuler le dernier choix"
							aria-label="Annuler le dernier choix"
						>
							<Icon name="undo" size={17} />
						</button>
					{/if}
					<button
						type="button"
						onclick={onClose}
						class="soft-btn flex h-10 w-10 cursor-pointer items-center justify-center"
						aria-label="Fermer le mode Découverte"
					>
						<Icon name="close" size={17} />
					</button>
				</div>
			</div>

			{#if current && track}
				<!-- Pas de transform au repos : il peut fausser l'affichage du lecteur Spotify intégré -->
				<div
					class="glass-panel my-auto min-h-0 w-full touch-pan-y select-none overflow-y-auto p-4"
					style={dragX === 0 ? '' : `transform: translateX(${dragX}px) rotate(${dragX * 0.03}deg);`}
					role="group"
					aria-label={`Carte de ${current.name}`}
					onpointerdown={onPointerDown}
					onpointermove={onPointerMove}
					onpointerup={onPointerUp}
					onpointercancel={onPointerUp}
				>
					{#if track.image}
						<img
							src={track.image}
							alt=""
							draggable="false"
							class="mx-auto aspect-square w-[min(13rem,26dvh)] rounded-2xl object-cover"
						/>
					{/if}

					<div class="mt-3 text-center">
						<h3 class="truncate text-xl font-bold text-fg">{current.name}</h3>
						<p class="truncate text-xs text-muted">{formatContext(track, current.explore)}</p>
					</div>

					{#key track.track_id}
						<iframe
							title={`Extrait Spotify : ${track.track_name}`}
							src={`https://open.spotify.com/embed/track/${track.track_id}?utm_source=generator&theme=0`}
							width="100%"
							height="80"
							frameborder="0"
							scrolling="no"
							class="mt-3 rounded-xl"
							allow="autoplay; clipboard-write; encrypted-media; fullscreen; picture-in-picture"
						></iframe>
					{/key}

					<div class="mt-2 flex flex-col gap-1">
						{#each current.tracks as t, i (t.track_id)}
							<button
								type="button"
								onclick={() => (trackIndex = i)}
								aria-pressed={i === trackIndex}
								class="flex min-h-10 cursor-pointer items-center gap-2 rounded-xl px-3 text-left text-sm {i === trackIndex
									? 'bg-raised font-bold text-fg'
									: 'text-muted hover:text-fg'}"
							>
								<span class="truncate">{t.track_name}</span>
								{#if !isSoloTrack(t)}<span class="shrink-0 text-xs text-muted">Feat</span>{/if}
							</button>
						{/each}
					</div>
				</div>

				<div class="grid w-full shrink-0 grid-cols-3 gap-2.5">
					<button
						type="button"
						onclick={() => vote(false)}
						class="soft-btn flex h-13 cursor-pointer items-center justify-center"
						title="Pas pour moi"
						aria-label="Pas pour moi"
					>
						<Icon name="thumb_down" size={20} />
					</button>
					<button
						type="button"
						onclick={snooze}
						class="soft-btn flex h-13 cursor-pointer items-center justify-center"
						title="Plus tard"
						aria-label="Plus tard"
					>
						<Icon name="clock" size={20} />
					</button>
					<button
						type="button"
						onclick={() => vote(true)}
						class="red-glow-btn flex h-13 cursor-pointer items-center justify-center"
						title="J'aime"
						aria-label="J'aime"
					>
						<Icon name="thumb_up" size={20} />
					</button>
				</div>
				<p class="hidden shrink-0 text-center text-xs text-muted sm:block">← Pas pour moi · ↓ Plus tard · → J'aime · Z Annuler</p>
			{:else}
				<div class="glass-panel my-auto w-full p-8 text-center">
					<p class="text-lg font-bold text-white">Sélection terminée</p>
					<p class="mt-1 text-sm text-muted">
						{cards.length > 0
							? `Tes votes ont déjà affiné la suite : ${cards.length} artistes t'attendent.`
							: 'Tu as évalué tous les artistes disponibles.'}
					</p>
					<button
						type="button"
						onclick={cards.length > 0 ? restart : onClose}
						class="red-glow-btn mt-4 min-h-11 cursor-pointer px-6 text-sm font-bold"
					>
						{cards.length > 0 ? 'Continuer' : 'Fermer'}
					</button>
				</div>
			{/if}
		</div>
	</div>
{/if}
