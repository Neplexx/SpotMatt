<script lang="ts">
	interface Props {
		name:
			| 'play'
			| 'thumb_up'
			| 'thumb_down'
			| 'more'
			| 'sync'
			| 'refresh'
			| 'spark'
			| 'close'
			| 'undo'
			| 'music'
			| 'playlist'
			| 'radar'
			| 'download'
			| 'upload'
			| 'ban'
			| 'star'
			| 'chevron_down'
			| 'check'
			| 'clock'
			| 'shuffle'
			| 'power';
		size?: number;
		class?: string;
	}
	let { name, size = 18, class: className = '' }: Props = $props();
</script>

<svg
	width={size}
	height={size}
	viewBox="0 0 24 24"
	fill="none"
	stroke="currentColor"
	stroke-width="2"
	stroke-linecap="round"
	stroke-linejoin="round"
	class={className}
	aria-hidden="true"
>
	{#if name === 'play'}
		<polygon points="6 4 20 12 6 20 6 4" fill="currentColor" stroke="none" />
	{:else if name === 'thumb_up'}
		<path d="M7 10v12" />
		<path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z" />
	{:else if name === 'thumb_down'}
		<path d="M17 14V2" />
		<path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z" />
	{:else if name === 'more'}
		<circle cx="12" cy="5" r="1.5" fill="currentColor" />
		<circle cx="12" cy="12" r="1.5" fill="currentColor" />
		<circle cx="12" cy="19" r="1.5" fill="currentColor" />
	{:else if name === 'sync' || name === 'refresh'}
		<path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
		<path d="M3 3v5h5" />
		<path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16" />
		<path d="M16 16h5v5" />
	{:else if name === 'spark'}
		<path d="M12 3l1.9 5.8a2 2 0 0 0 1.3 1.3L21 12l-5.8 1.9a2 2 0 0 0-1.3 1.3L12 21l-1.9-5.8a2 2 0 0 0-1.3-1.3L3 12l5.8-1.9a2 2 0 0 0 1.3-1.3Z" />
	{:else if name === 'close'}
		<path d="M18 6 6 18" />
		<path d="m6 6 12 12" />
	{:else if name === 'undo'}
		<path d="M3 7v6h6" />
		<path d="M21 17a9 9 0 0 0-9-9 9 9 0 0 0-6 2.3L3 13" />
	{:else if name === 'music'}
		<path d="M9 18V5l12-2v13" />
		<circle cx="6" cy="18" r="3" />
		<circle cx="18" cy="16" r="3" />
	{:else if name === 'playlist'}
		<path d="M21 15V6" />
		<path d="M18.5 18a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z" />
		<path d="M12 12H3" />
		<path d="M16 6H3" />
		<path d="M12 18H3" />
	{:else if name === 'radar'}
		<path d="M19.07 4.93A10 10 0 0 0 6.99 3.34" />
		<path d="M4 6h.01" />
		<path d="M2.29 9.62A10 10 0 1 0 21.31 8.35" />
		<circle cx="12" cy="12" r="2" />
		<path d="m13.41 10.59 5.66-5.66" />
	{:else if name === 'download'}
		<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
		<polyline points="7 10 12 15 17 10" />
		<line x1="12" x2="12" y1="15" y2="3" />
	{:else if name === 'upload'}
		<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
		<polyline points="17 8 12 3 7 8" />
		<line x1="12" x2="12" y1="3" y2="15" />
	{:else if name === 'ban'}
		<circle cx="12" cy="12" r="10" />
		<path d="m4.9 4.9 14.2 14.2" />
	{:else if name === 'star'}
		<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
	{:else if name === 'chevron_down'}
		<path d="m6 9 6 6 6-6" />
	{:else if name === 'check'}
		<path d="M20 6 9 17l-5-5" />
	{:else if name === 'clock'}
		<circle cx="12" cy="12" r="9" />
		<path d="M12 7v5l3 2" />
	{:else if name === 'shuffle'}
		<path d="M16 3h5v5" />
		<path d="M4 20 21 3" />
		<path d="M21 16v5h-5" />
		<path d="m15 15 6 6" />
		<path d="m4 4 5 5" />
	{:else if name === 'power'}
		<path d="M12 2v10" />
		<path d="M18.4 6.6a9 9 0 1 1-12.77.04" />
	{/if}
</svg>
