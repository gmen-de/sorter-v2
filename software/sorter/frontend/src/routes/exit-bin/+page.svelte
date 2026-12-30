<script lang="ts">
	// Exit Bin: everything the exit bin holds now, one card per part shape
	// (colour and mold version do not matter), with its picture and how many
	// there are. Tick the parts to sort out, say for each whether it goes to a
	// small or a large bin, give them a bin (several parts may share one), and
	// make a resort profile on Hive from them. The plan has chosen and placed
	// the shapes already; each can be changed.
	import { getBackendHttpBase, machineHttpBaseUrlFromWsUrl } from '$lib/backend';
	import AppShell from '$lib/components/AppShell.svelte';
	import Alert from '$lib/components/ui/Alert.svelte';
	import Button from '$lib/components/ui/Button.svelte';
	import Checkbox from '$lib/components/ui/Checkbox.svelte';
	import Input from '$lib/components/ui/Input.svelte';
	import PageHeader from '$lib/components/ui/PageHeader.svelte';
	import PartImage from '$lib/components/ui/PartImage.svelte';
	import SegmentedControl from '$lib/components/ui/SegmentedControl.svelte';
	import Select from '$lib/components/ui/Select.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Stat from '$lib/components/ui/Stat.svelte';
	import { getMachinesContext } from '$lib/machines/context';
	import {
		createResortProfile,
		fetchResortPlan,
		type ResortBin,
		type ResortPlan,
		type ResortResult,
		type ResortShape
	} from '$lib/sorting-profiles/api';

	type Size = 'small' | 'large';
	type Show = 'all' | Size;
	type Sort = 'pieces' | 'volume';

	const manager = getMachinesContext();
	const PAGE = 120;

	let plan = $state<ResortPlan | null>(null);
	let loading = $state(true);
	let error = $state<string | null>(null);
	let notice = $state<string | null>(null);
	let creating = $state(false);
	let result = $state<ResortResult | null>(null);
	// Shape part number -> in the profile.
	let chosen = $state<Record<string, boolean>>({});
	// Shape part number -> its bin ("layer,section,bin"), '' for none.
	let binOf = $state<Record<string, string>>({});
	// Shape part number -> the size class of bin it needs. Starts at the
	// plan's reading of its size; a person can override it.
	let sizeOf = $state<Record<string, Size>>({});
	let search = $state('');
	let show = $state<Show>('all');
	let sort = $state<Sort>('pieces');
	let onlyChosen = $state(false);
	let shown = $state(PAGE);
	// The bin the chosen parts are given together.
	let bulkBin = $state('');

	function baseUrl(): string {
		return (
			machineHttpBaseUrlFromWsUrl(
				manager.selectedMachine?.status === 'connected' ? manager.selectedMachine.url : null
			) ?? getBackendHttpBase()
		);
	}

	const key = (address: readonly number[]) => address.join(',');

	async function load() {
		loading = true;
		error = null;
		try {
			const next = await fetchResortPlan(baseUrl(), 'bin');
			chosen = Object.fromEntries(next.shapes.map((s) => [s.part_id, s.included]));
			binOf = Object.fromEntries(next.shapes.map((s) => [s.part_id, s.address ? key(s.address) : '']));
			sizeOf = Object.fromEntries(next.shapes.map((s) => [s.part_id, s.large ? 'large' : 'small']));
			plan = next;
		} catch (e: unknown) {
			error = e instanceof Error ? e.message : 'Could not read what is in the exit bin.';
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		void load();
	});

	const binClass = $derived(
		new Map<string, ResortBin['bin_class']>((plan?.bins ?? []).map((b) => [key(b.address), b.bin_class]))
	);

	// Bin -> the chosen shapes in it.
	const occupants = $derived.by(() => {
		const map = new Map<string, string[]>();
		for (const shape of plan?.shapes ?? []) {
			const bin = binOf[shape.part_id];
			if (!chosen[shape.part_id] || !bin) continue;
			map.set(bin, [...(map.get(bin) ?? []), shape.part_id]);
		}
		return map;
	});

	// The bins a size may use: large parts only the large bins; small parts the
	// small bins first, then the large ones that are left.
	function binsFor(size: Size): ResortBin[] {
		const bins = plan?.bins ?? [];
		const large = bins.filter((b) => b.bin_class === 'large');
		return size === 'large' ? large : [...bins.filter((b) => b.bin_class === 'small'), ...large];
	}

	function optionsFor(size: Size) {
		return [
			{ value: '', label: 'No bin' },
			...binsFor(size).map((b) => {
				const n = occupants.get(key(b.address))?.length ?? 0;
				return {
					value: key(b.address),
					label: `${b.bin} · ${b.bin_class}`,
					hint: n === 0 ? 'free' : n === 1 ? '1 part' : `${n} parts`
				};
			})
		];
	}
	const options = $derived({ small: optionsFor('small'), large: optionsFor('large') });
	const allBinOptions = $derived([
		{ value: '', label: 'Choose a bin' },
		...(plan?.bins ?? []).map((b) => {
			const n = occupants.get(key(b.address))?.length ?? 0;
			return {
				value: key(b.address),
				label: `${b.bin} · ${b.bin_class}`,
				hint: n === 0 ? 'free' : n === 1 ? '1 part' : `${n} parts`
			};
		})
	]);

	function fits(size: Size, bin: string): boolean {
		return size === 'small' || binClass.get(bin) === 'large';
	}

	// A part just ticked without a bin gets the first free one it may use.
	function ticked(shape: ResortShape) {
		if (!chosen[shape.part_id] || binOf[shape.part_id]) return;
		const free = binsFor(sizeOf[shape.part_id]).find((b) => !occupants.has(key(b.address)));
		if (free) binOf[shape.part_id] = key(free.address);
	}

	// A part moved to the other size keeps its bin only when the bin still suits it.
	function resized(shape: ResortShape) {
		const bin = binOf[shape.part_id];
		if (bin && !fits(sizeOf[shape.part_id], bin)) binOf[shape.part_id] = '';
		ticked(shape);
	}

	function matches(shape: ResortShape) {
		if (onlyChosen && !chosen[shape.part_id]) return false;
		if (show !== 'all' && sizeOf[shape.part_id] !== show) return false;
		const q = search.trim().toLowerCase();
		if (!q) return true;
		return (
			shape.part_id.toLowerCase().includes(q) ||
			(shape.part_name ?? '').toLowerCase().includes(q) ||
			shape.variants.some((v) => v.part_id.toLowerCase().includes(q))
		);
	}

	const found = $derived.by(() => {
		const list = (plan?.shapes ?? []).filter(matches);
		return sort === 'pieces'
			? [...list].sort((a, b) => b.pieces - a.pieces || a.part_id.localeCompare(b.part_id))
			: [...list].sort((a, b) => b.volume - a.volume || b.pieces - a.pieces);
	});
	const rows = $derived(found.slice(0, shown));

	function whole(n: number) {
		return Math.round(n).toLocaleString('en-US');
	}

	const picked = $derived((plan?.shapes ?? []).filter((s) => chosen[s.part_id]));
	const withoutBin = $derived(picked.filter((s) => !binOf[s.part_id]).length);
	const pickedPieces = $derived(picked.reduce((sum, s) => sum + s.pieces, 0));
	const pickedVolume = $derived(picked.reduce((sum, s) => sum + s.volume, 0));
	const totalVolume = $derived((plan?.shapes ?? []).reduce((sum, s) => sum + s.volume, 0));
	const binsUsed = $derived(occupants.size);
	const sharedBins = $derived([...occupants.values()].filter((list) => list.length > 1).length);

	function tickShown(on: boolean) {
		for (const shape of rows) {
			chosen[shape.part_id] = on;
			if (on) ticked(shape);
		}
	}

	// The same bin for every part that is ticked (a large part cannot go to a
	// small bin: those keep what they have).
	function giveBulkBin() {
		if (!bulkBin) return;
		let moved = 0;
		let kept = 0;
		for (const shape of picked) {
			if (fits(sizeOf[shape.part_id], bulkBin)) {
				binOf[shape.part_id] = bulkBin;
				moved += 1;
			} else {
				kept += 1;
			}
		}
		notice =
			`${whole(moved)} ${moved === 1 ? 'part was' : 'parts were'} given ${plan?.bins.find((b) => key(b.address) === bulkBin)?.bin}.` +
			(kept > 0 ? ` ${whole(kept)} large ${kept === 1 ? 'part does' : 'parts do'} not fit a small bin and kept their own.` : '');
	}

	async function make() {
		if (!plan || picked.length === 0 || withoutBin > 0) return;
		creating = true;
		error = null;
		try {
			result = await createResortProfile(
				baseUrl(),
				picked.map((s) => ({
					part_id: s.part_id,
					address: binOf[s.part_id].split(',').map(Number) as [number, number, number]
				})),
				'bin'
			);
		} catch (e: unknown) {
			error = e instanceof Error ? e.message : 'Could not make the profile.';
		} finally {
			creating = false;
		}
	}
</script>

<svelte:head><title>Exit Bin - Sorter</title></svelte:head>

<AppShell>
	<div class="mx-auto flex w-full max-w-[1500px] flex-col gap-(--gap-panels) px-4 py-6 sm:px-6">
		<PageHeader
			title="Exit Bin"
			description="Everything the exit bin holds now, by part shape (colour and mold version do not matter). Tick what to sort out, choose a bin, and make a profile for it."
		>
			{#snippet actions()}
				<Button onclick={() => void load()} loading={loading}>Refresh</Button>
				<Button
					variant="primary"
					loading={creating}
					disabled={!plan?.can_make_profile || picked.length === 0 || withoutBin > 0 || result !== null}
					onclick={() => void make()}
				>
					Create Resort profile
				</Button>
			{/snippet}
		</PageHeader>

		{#if error}<Alert tone="danger">{error}</Alert>{/if}

		{#if result}
			<Alert tone="success">
				Using {result.profile_name}: {whole(result.shape_count)} part shapes in {whole(result.assigned_bins)}
				bins, {whole(result.pieces_with_a_bin)} of {whole(result.identified_pieces)} pieces. Put what is in
				the exit bin back in the feeder.
				{#if result.web_url}
					<a href={result.web_url} class="text-primary-ink hover:underline" target="_blank" rel="noreferrer">
						Open it on Hive
					</a>
				{/if}
				<a href="/profiles" class="text-primary-ink hover:underline">Back to the profiles</a>
			</Alert>
		{/if}

		{#if loading && !plan}
			<div class="flex items-center gap-2 text-ink-muted">
				<Spinner /> Reading the exit bin and looking up the part sizes
			</div>
		{:else if plan}
			{#if !plan.can_make_profile}
				<Alert tone="warning">
					{plan.cannot_make_profile_because}
					<a href="/settings/hive" class="text-primary-ink hover:underline">Hive settings</a>
				</Alert>
			{/if}

			<div class="grid grid-cols-2 divide-x divide-line bg-well sm:grid-cols-4">
				<Stat
					label="In the exit bin"
					value={whole(plan.exited_pieces)}
					hint="{whole(plan.shapes.length)} shapes, {whole(plan.identified_pieces)} identified"
				/>
				<Stat label="Parts chosen" value={whole(picked.length)} hint="{whole(pickedPieces)} pieces" />
				<Stat
					label="Bins used"
					value="{whole(binsUsed)} of {whole(plan.bins.length)}"
					hint={sharedBins > 0 ? `${sharedBins} shared` : 'none shared'}
				/>
				<Stat
					label="Volume sorted out"
					value={totalVolume > 0 ? `${Math.round((pickedVolume / totalVolume) * 100)} %` : '-'}
					hint="of the exit bin, by size of the parts"
				/>
			</div>

			{#if withoutBin > 0}
				<Alert tone="warning">
					{whole(withoutBin)} chosen {withoutBin === 1 ? 'part has' : 'parts have'} no bin yet. Give
					{withoutBin === 1 ? 'it' : 'them'} one, or take the tick off.
				</Alert>
			{/if}
			{#if notice}<Alert tone="info">{notice}</Alert>{/if}
			{#if plan.unidentified_pieces > 0}
				<Alert tone="info">
					{whole(plan.unidentified_pieces)} pieces had no part number and stay in the exit bin.
				</Alert>
			{/if}

			<div class="flex flex-wrap items-center gap-3 border border-line bg-surface px-4 py-3">
				<Input
					type="search"
					aria-label="Search the exit bin"
					placeholder="Part number or name"
					class="w-56 max-w-full"
					bind:value={search}
					oninput={() => (shown = PAGE)}
				/>
				<SegmentedControl
					label="Which parts"
					size="sm"
					bind:value={show}
					onchange={() => (shown = PAGE)}
					options={[
						{ value: 'all', label: 'All' },
						{ value: 'small', label: 'Small' },
						{ value: 'large', label: 'Large' }
					]}
				/>
				<SegmentedControl
					label="Order"
					size="sm"
					bind:value={sort}
					options={[
						{ value: 'pieces', label: 'Most pieces' },
						{ value: 'volume', label: 'Most volume' }
					]}
				/>
				<Checkbox bind:checked={onlyChosen} onchange={() => (shown = PAGE)}>Only chosen</Checkbox>
				<span class="text-sm text-ink-muted">{whole(found.length)} of {whole(plan.shapes.length)} shapes</span>
				<div class="ml-auto flex flex-wrap items-center gap-2">
					<Button size="sm" onclick={() => tickShown(true)}>Choose the shown</Button>
					<Button size="sm" variant="ghost" onclick={() => tickShown(false)}>Choose none of them</Button>
				</div>
			</div>

			<div class="flex flex-wrap items-center gap-3 border border-line bg-surface px-4 py-3">
				<span class="text-sm text-ink">Put all {whole(picked.length)} chosen parts into one bin:</span>
				<Select
					size="sm"
					class="w-56"
					label="One bin for all chosen parts"
					bind:value={bulkBin}
					options={allBinOptions}
				/>
				<Button size="sm" disabled={!bulkBin || picked.length === 0} onclick={giveBulkBin}>
					Give them this bin
				</Button>
				<span class="text-xs text-ink-muted">
					Large parts only fit the large bins; small parts take the small bins first. Parts with fewer than
					{plan.min_pieces} pieces are not chosen at first. Using the profile empties the bins' assignments.
				</span>
			</div>

			{#if rows.length === 0}
				<p class="px-1 py-6 text-sm text-ink-muted">No parts here.</p>
			{:else}
				<ul class="grid grid-cols-[repeat(auto-fill,minmax(200px,1fr))] gap-2">
					{#each rows as shape (shape.part_id)}
						<li
							class="flex flex-col gap-2 border bg-surface p-3 {chosen[shape.part_id]
								? 'border-primary'
								: 'border-line'}"
						>
							<div class="flex items-start justify-between gap-2">
								<Checkbox
									bind:checked={chosen[shape.part_id]}
									onchange={() => ticked(shape)}
									aria-label="Sort out {shape.part_id}"
								/>
								<span class="num text-xl font-semibold text-ink">{whole(shape.pieces)}</span>
							</div>
							<PartImage src={shape.preview_url} class="aspect-square w-full max-h-28" />
							<div class="min-w-0">
								<div class="truncate text-sm">
									<span class="font-semibold text-ink">{shape.part_id}</span>
									{#if shape.variants.length > 1}
										<span
											class="text-xs text-ink-muted"
											title={shape.variants.map((v) => `${v.part_id} (${v.pieces})`).join(', ')}
										>
											+{shape.variants.length - 1} variants
										</span>
									{/if}
								</div>
								<div class="truncate text-xs text-ink-muted" title={shape.part_name ?? ''}>
									{shape.part_name ?? ''}
								</div>
								<div
									class="num text-xs text-ink-muted"
									title={shape.box_source === 'measured'
										? 'Size from Hive'
										: shape.box_source === 'estimated'
											? 'Size guessed from the part name'
											: 'Size unknown'}
								>
									{shape.box_source === 'measured' ? '' : '~'}{whole(shape.volume)} mm³
								</div>
							</div>
							<SegmentedControl
								label="Bin size for {shape.part_id}"
								size="sm"
								full
								bind:value={sizeOf[shape.part_id]}
								onchange={() => resized(shape)}
								options={[
									{ value: 'small', label: 'Small' },
									{ value: 'large', label: 'Large' }
								]}
							/>
							<Select
								size="sm"
								label="Bin for {shape.part_id}"
								disabled={!chosen[shape.part_id]}
								bind:value={binOf[shape.part_id]}
								options={options[sizeOf[shape.part_id]]}
							/>
						</li>
					{/each}
				</ul>
				{#if found.length > rows.length}
					<div>
						<Button size="sm" variant="ghost" onclick={() => (shown += PAGE)}>
							Show {Math.min(PAGE, found.length - rows.length)} more
						</Button>
					</div>
				{/if}
			{/if}
		{/if}
	</div>
</AppShell>
