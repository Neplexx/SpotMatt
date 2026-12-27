<script lang="ts">
	import type { Track } from '../recommender';
	import { extractTags, formatAffinityLabel, formatReason, isSoloTrack } from '../format';
	import Icon from './Icon.svelte';

	interface Props {
		track: Track;
		maxScore: number;
		rank: number;
		isLikedTrack?: boolean;
		onOpenSpotify: (trackId: string, trackName: string) => void;
		onLikeTrack: (track: Track) => void;
		onDislikeTrack: (track: Track) => void;
		onBoostArtist: (track: Track) => void;
		onBanArtist: (track: Track) => void;
	}

	let {
		track,
		maxScore,
		rank,
		isLikedTrack = false,
		onOpenSpotify,
		onLikeTrack,
		onDislikeTrack,
		onBoostArtist,
		onBanArtist
	}: Props = $props();

	let menuOpen = $state(false);
	const artistsLabel = $derived(String(track.artists || '').replaceAll(';', ', '));
	const solo = $derived(isSoloTrack(track));
	const reason = $derived(formatReason(track));
	const tags = $derived(extractTags(track));
	const score = $derived(Number(track.hybrid_score ?? track.collab_score ?? 0));
	const affinity = $derived(formatAffinityLabel(score, maxScore));
</script>

<svelte:window
	onkeydown={(e) => {
		if (menuOpen && e.key === 'Escape') menuOpen = false;
	}}
/>

<article
	class="track-card relative flex flex-col gap-2.5 p-3 sm:flex-row sm:items-center sm:gap-3.5 sm:p-3.5 {menuOpen
		? 'z-40'
		: ''}"
>
	<div class="flex min-w-0 flex-1 items-center gap-3">
		<span class="hidden w-6 shrink-0 text-center text-xs font-semibold text-white/40 sm:inline">
			{rank}
		</span>

		<button
			type="button"
			onclick={() => onOpenSpotify(track.track_id, track.track_name)}
			class="relative h-14 w-14 shrink-0 overflow-hidden rounded-xl bg-white/5 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#FF1744]"
			aria-label={`Écouter ${track.track_name} sur Spotify`}
		>
			{#if track.image}
				<img
					src={track.image}
					alt={`Pochette de ${track.track_name}`}
					width="56"
					height="56"
					loading="lazy"
					decoding="async"
					class="h-14 w-14 object-cover"
				/>
			{:else}
				<div class="flex h-full w-full items-center justify-center text-white/40">
					<Icon name="music" size={20} />
				</div>
			{/if}
		</button>

		<div class="min-w-0 flex-1">
			<div class="flex items-center gap-2">
				<p class="truncate text-sm font-bold text-[#FAF5F6] sm:text-[0.95rem]">
					{track.track_name}
				</p>
				<span
					class="shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide {solo
						? 'bg-emerald-500/15 text-emerald-300 border border-emerald-400/25'
						: 'bg-amber-500/15 text-amber-200 border border-amber-400/25'}"
				>
					{solo ? 'Solo' : 'Feat'}
				</span>
			</div>

			<p class="truncate text-xs text-white/70">
				{artistsLabel}
				{#if track.release_year}
					<span class="text-white/40"> · {track.release_year}</span>
				{/if}
			</p>

			<p class="mt-0.5 line-clamp-1 text-[11px] text-white/55">
				{reason}
			</p>

			<div class="mt-1 flex flex-wrap items-center gap-1.5">
				<span
					class="rounded-full px-2 py-0.5 text-[10px] font-semibold {affinity.tone === 'high'
						? 'bg-[#FF1744]/20 text-[#FF8AA0] border border-[#FF1744]/35'
						: affinity.tone === 'mid'
							? 'bg-white/10 text-white/80 border border-white/15'
							: 'bg-sky-500/15 text-sky-200 border border-sky-400/25'}"
				>
					{affinity.label}
				</span>
				{#each tags as tag}
					<span class="rounded-full bg-white/5 px-2 py-0.5 text-[10px] text-white/55">
						{tag}
					</span>
				{/each}
			</div>
		</div>
	</div>

	<div class="flex shrink-0 items-center justify-end gap-1.5">
		<button
			type="button"
			onclick={() => onOpenSpotify(track.track_id, track.track_name)}
			class="flex h-11 w-11 items-center justify-center rounded-full bg-[#1DB954]/15 text-[#1ED760] transition hover:bg-[#1DB954]/30 focus-visible:outline-2 focus-visible:outline-[#1ED760]"
			aria-label={`Ouvrir ${track.track_name} dans Spotify`}
			title="Ouvrir dans Spotify"
		>
			<Icon name="play" size={16} />
		</button>

		<button
			type="button"
			onclick={() => onLikeTrack(track)}
			class="flex h-11 w-11 items-center justify-center rounded-full border transition focus-visible:outline-2 focus-visible:outline-emerald-400 {isLikedTrack
				? 'border-emerald-400/60 bg-emerald-500/25 text-emerald-300'
				: 'border-white/10 bg-white/5 text-white/75 hover:border-emerald-400/40 hover:text-emerald-300'}"
			aria-label={`J'aime le titre ${track.track_name}`}
			aria-pressed={isLikedTrack}
			title="J'aime ce titre"
		>
			<Icon name="thumb_up" size={16} />
		</button>

		<button
			type="button"
			onclick={() => onDislikeTrack(track)}
			class="flex h-11 w-11 items-center justify-center rounded-full border border-white/10 bg-white/5 text-white/75 transition hover:border-rose-400/50 hover:text-rose-300 focus-visible:outline-2 focus-visible:outline-rose-400"
			aria-label={`Passer le titre ${track.track_name}`}
			title="Passer ce titre (garde l'artiste)"
		>
			<Icon name="thumb_down" size={16} />
		</button>

		<div class="relative">
			<button
				type="button"
				onclick={() => (menuOpen = !menuOpen)}
				class="flex h-11 w-11 items-center justify-center rounded-full border border-white/10 bg-white/5 text-white/70 transition hover:bg-white/10 focus-visible:outline-2 focus-visible:outline-[#FF1744]"
				aria-label={`Plus d'actions pour ${artistsLabel}`}
				aria-expanded={menuOpen}
				aria-haspopup="menu"
			>
				<Icon name="more" size={16} />
			</button>

			{#if menuOpen}
				<button
					type="button"
					class="fixed inset-0 z-20 cursor-default"
					aria-label="Fermer le menu"
					onclick={() => (menuOpen = false)}
				></button>
				<div
					role="menu"
					class="absolute right-0 top-12 z-30 w-56 overflow-hidden rounded-2xl border border-white/15 bg-[#180d12] p-1 shadow-2xl"
				>
					<button
						type="button"
						role="menuitem"
						onclick={() => {
							menuOpen = false;
							onBoostArtist(track);
						}}
						class="flex min-h-11 w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-xs font-medium text-emerald-200 hover:bg-emerald-500/15"
					>
						<Icon name="star" size={15} />
						<span>Plus de cet artiste (graine)</span>
					</button>
					<button
						type="button"
						role="menuitem"
						onclick={() => {
							menuOpen = false;
							onBanArtist(track);
						}}
						class="flex min-h-11 w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-xs font-medium text-rose-300 hover:bg-rose-500/15"
					>
						<Icon name="ban" size={15} />
						<span>Bannir l'artiste</span>
					</button>
				</div>
			{/if}
		</div>
	</div>
</article>
