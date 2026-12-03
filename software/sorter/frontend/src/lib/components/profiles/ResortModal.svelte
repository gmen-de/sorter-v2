<script lang="ts">
	// A resort profile from what went to the exit since the running profile was
	// put in place: one bin per part shape (colour and mold version do not
	// matter), the shapes with the most pieces first. Lists every shape with its
	// count to choose from, then makes the profile and puts it in place.
	import Alert from '$lib/components/ui/Alert.svelte';
	import Button from '$lib/components/ui/Button.svelte';
	import Checkbox from '$lib/components/ui/Checkbox.svelte';
	import Modal from '$lib/components/ui/Modal.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Stat from '$lib/components/ui/Stat.svelte';
	import { fetchResortPreview, type ResortPreview } from '$lib/sorting-profiles/api';
	import { formatRelativeTime } from '$lib/sorting-profiles/format';

	type Props = {
		open: boolean;
		baseUrl: string;
		creating: boolean;
		// The chosen shapes, most pieces first.
		onConfirm: (shapes: string[]) => void;
	};

	let { open = $bindable(false), baseUrl, creating, onConfirm }: Props = $props();

	let preview = $state<ResortPreview | null>(null);
	let loading = $state(false);
	let error = $state<string | null>(null);
	// Shape part number -> in the profile.
	let chosen = $state<Record<string, boolean>>({});

	$effect(() => {
		if (open) void load();
	});

	async function load() {
		loading = true;
		error = null;
		preview = null;
		try {
			preview = await fetchResortPreview(baseUrl);
			chosen = Object.fromEntries(preview.shapes.map((s) => [s.part_id, true]));
		} catch (e: unknown) {
			error = e instanceof Error ? e.message : 'Could not read what went to the exit.';
		} finally {
			loading = false;
		}
	}

	function chooseAll(value: boolean) {
		if (!preview) return;
		chosen = Object.fromEntries(preview.shapes.map((s) => [s.part_id, value]));
	}

	// Only the shapes that get a bin: the most pieces first, as many as there are bins.
	function chooseThoseWithABin() {
		if (!preview) return;
		const bins = preview.bin_count;
		chosen = Object.fromEntries(preview.shapes.map((s, i) => [s.part_id, i < bins]));
	}

	function whole(n: number) {
		return n.toLocaleString('en-US');
	}

	const picked = $derived(preview ? preview.shapes.filter((s) => chosen[s.part_id]) : []);
	const pickedPieces = $derived(picked.reduce((sum, s) => sum + s.pieces, 0));
	// Among the chosen, the bin each one gets: its place in line, if there is a bin for it.
	const place = $derived(new Map(picked.map((s, i) => [s.part_id, i])));
	const withABin = $derived(
		preview ? picked.slice(0, preview.bin_count).reduce((sum, s) => sum + s.pieces, 0) : 0
	);
</script>

<Modal bind:open title="Sort the leftovers" size="lg">
	{#if loading}
		<div class="flex items-center gap-2 text-ink-muted"><Spinner /> Reading what went to the exit</div>
	{:else if error}
		<Alert tone="danger">{error}</Alert>
	{:else if preview}
		<div class="flex flex-col gap-4">
			<p>
				A new profile from the pieces that went to the exit since
				<span class="font-semibold">{preview.profile_name ?? 'the running profile'}</span> was put in
				place {formatRelativeTime(preview.since)}. Each part shape you keep gets a bin of its own,
				whatever its colour or mold version, the shapes with the most pieces first. Shapes left out go
				to the exit again. Activating it empties the bins' assignments.
			</p>

			<div class="grid grid-cols-2 divide-x divide-line bg-well sm:grid-cols-4">
				<Stat label="Went to the exit" value={whole(preview.exited_pieces)} />
				<Stat
					label="Shapes chosen"
					value={whole(picked.length)}
					hint="of {whole(preview.shape_count)}"
				/>
				<Stat label="Free bins" value={whole(preview.bin_count)} />
				<Stat
					label="Get a bin"
					value={whole(withABin)}
					hint="of {whole(preview.identified_pieces)} pieces"
				/>
			</div>

			{#if preview.unidentified_pieces > 0}
				<Alert tone="info">
					{whole(preview.unidentified_pieces)} pieces had no part number and go to the exit again.
				</Alert>
			{/if}
			{#if picked.length > preview.bin_count}
				<Alert tone="warning">
					{whole(picked.length - preview.bin_count)} chosen shapes with fewer pieces get no bin this time
					and go to the exit again, ready for the next round.
				</Alert>
			{/if}

			{#if preview.shapes.length > 0}
				<div class="flex flex-wrap items-center gap-2">
					<Button size="sm" variant="ghost" onclick={() => chooseAll(true)}>All</Button>
					<Button size="sm" variant="ghost" onclick={() => chooseAll(false)}>None</Button>
					<Button size="sm" variant="ghost" onclick={chooseThoseWithABin}>
						The first {whole(preview.bin_count)}
					</Button>
					<span class="ml-auto text-sm text-ink-muted">
						{whole(pickedPieces)} pieces in the chosen shapes
					</span>
				</div>
				<ol class="flex flex-col">
					{#each preview.shapes as shape (shape.part_id)}
						{@const index = place.get(shape.part_id)}
						<li class="flex items-center gap-3 border-b border-line py-1.5 last:border-b-0">
							<Checkbox bind:checked={chosen[shape.part_id]} aria-label="Keep {shape.part_id}" />
							<span class="min-w-0 flex-1 truncate text-sm">
								<span class="font-medium text-ink">{shape.part_id}</span>
								{#if shape.part_name}<span class="text-ink-muted"> {shape.part_name}</span>{/if}
								{#if shape.variants.length > 1 || shape.variants[0]?.part_id !== shape.part_id}
									<span class="text-xs text-ink-muted">
										({shape.variants.map((v) => `${v.part_id} ×${v.pieces}`).join(', ')})</span
									>
								{/if}
							</span>
							<span class="num shrink-0 text-sm text-ink">{whole(shape.pieces)}</span>
							<span class="w-14 shrink-0 text-right text-xs text-ink-muted">
								{#if index === undefined}left out{:else if index < preview.bin_count}bin {index +
										1}{:else}no bin{/if}
							</span>
						</li>
					{/each}
				</ol>
			{/if}
		</div>
	{/if}

	{#snippet footer()}
		<Button variant="ghost" onclick={() => (open = false)}>Cancel</Button>
		<Button
			variant="primary"
			loading={creating}
			disabled={picked.length === 0}
			onclick={() => onConfirm(picked.map((s) => s.part_id))}
		>
			Make it and start
		</Button>
	{/snippet}
</Modal>
