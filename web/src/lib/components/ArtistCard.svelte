<script lang="ts">
	import type { ArtistCardData } from '../recommender';
	import { formatContext, isSoloTrack } from '../format';
	import Icon from './Icon.svelte';

	interface Props {
		card: ArtistCardData;
		onVote: (card: ArtistCardData, liked: boolean) => void;
		onSnooze: (card: ArtistCardData) => void;
	}

	let { card, onVote, onSnooze }: Props = $props();

	let playingId = $state<string | null>(null);
	const main = $derived(card.tracks[0]);
	const context = $derived(formatContext(main, card.explore));
</script>

<article class="track-card flex flex-col gap-2 p-3">
	<div class="flex items-center gap-3">
		{#if main.image}
			<img
				src={main.image}
				alt=""
				width="48"
				height="48"
				loading="lazy"
				decoding="async"
				class="h-12 w-12 shrink-0 rounded-xl object-cover"
			/>
		{:else}
			<div class="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-raised text-muted">
				<Icon name="music" size={18} />
			</div>
		{/if}
		<div class="min-w-0 flex-1">
			<h3 class="truncate text-base font-bold leading-tight text-fg">{card.name}</h3>
			{#if context}
				<p class="truncate text-xs text-muted" title={context}>{context}</p>
			{/if}
		</div>
	</div>

	<!-- Le lecteur Spotify contient déjà un lien vers le titre -->
	<ul>
		{#each card.tracks as track (track.track_id)}
			<li>
				<button
					type="button"
					onclick={() => (playingId = playingId === track.track_id ? null : track.track_id)}
					class="flex min-h-10 w-full cursor-pointer items-center gap-2.5 rounded-lg px-2 text-left hover:bg-raised"
					aria-expanded={playingId === track.track_id}
					aria-label={`Écouter ${track.track_name}`}
				>
					<Icon name={playingId === track.track_id ? 'close' : 'play'} size={12} class="shrink-0 text-accent-soft" />
					<span class="truncate text-sm text-fg">{track.track_name}</span>
					{#if !isSoloTrack(track)}
						<span class="shrink-0 text-xs text-muted">feat</span>
					{/if}
				</button>
				{#if playingId === track.track_id}
					<iframe
						title={`Extrait Spotify : ${track.track_name}`}
						src={`https://open.spotify.com/embed/track/${track.track_id}?utm_source=generator&theme=0`}
						width="100%"
						height="80"
						frameborder="0"
						scrolling="no"
						class="my-1 rounded-xl"
						allow="autoplay; clipboard-write; encrypted-media; fullscreen; picture-in-picture"
					></iframe>
				{/if}
			</li>
		{/each}
	</ul>

	<div class="mt-auto grid grid-cols-3 gap-2">
		<button
			type="button"
			onclick={() => onVote(card, false)}
			class="soft-btn flex h-10 cursor-pointer items-center justify-center"
			title="Pas pour moi"
			aria-label={`Pas pour moi : ${card.name}`}
		>
			<Icon name="thumb_down" size={17} />
		</button>
		<button
			type="button"
			onclick={() => onSnooze(card)}
			class="soft-btn flex h-10 cursor-pointer items-center justify-center"
			title="Plus tard"
			aria-label={`Plus tard : ${card.name}`}
		>
			<Icon name="clock" size={17} />
		</button>
		<button
			type="button"
			onclick={() => onVote(card, true)}
			class="red-glow-btn flex h-10 cursor-pointer items-center justify-center"
			title="J'aime"
			aria-label={`J'aime : ${card.name}`}
		>
			<Icon name="thumb_up" size={17} />
		</button>
	</div>
</article>
