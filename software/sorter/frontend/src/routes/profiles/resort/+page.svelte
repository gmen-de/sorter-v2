<script lang="ts">
	// Sort the leftovers: a new profile on Hive from what is in the exit bin
	// since the running profile was put in place. Every part shape in the exit
	// bin is listed, small shapes in the left column and large ones in the right
	// one, the most volume first. The plan has chosen the shapes and their bins
	// already (large into the large bins, small into the small ones, small ones
	// also into large bins that stay free); each can be changed. Shapes given
	// the same bin go into it together.
	import { getBackendHttpBase, machineHttpBaseUrlFromWsUrl } from '$lib/backend';
	import AppShell from '$lib/components/AppShell.svelte';
	import Alert from '$lib/components/ui/Alert.svelte';
	import Button from '$lib/components/ui/Button.svelte';
	import Checkbox from '$lib/components/ui/Checkbox.svelte';
	import Input from '$lib/components/ui/Input.svelte';
	import PageHeader from '$lib/components/ui/PageHeader.svelte';
	import Panel from '$lib/components/ui/Panel.svelte';
	import PartImage from '$lib/components/ui/PartImage.svelte';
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
	import { formatRelativeTime } from '$lib/sorting-profiles/format';
	import ArrowLeft from '@lucide/svelte/icons/arrow-left';

	type Column = 'small' | 'large';

	const manager = getMachinesContext();
	const PAGE = 60;

	let plan = $state<ResortPlan | null>(null);
	let loading = $state(true);
	let error = $state<string | null>(null);
	let creating = $state(false);
	let result = $state<ResortResult | null>(null);
	// Shape part number -> in the profile.
	let chosen = $state<Record<string, boolean>>({});
	// Shape part number -> its bin ("layer,section,bin"), '' for none.
	let binOf = $state<Record<string, string>>({});
	let search = $state<Record<Column, string>>({ small: '', large: '' });
	let onlyChosen = $state<Record<Column, boolean>>({ small: false, large: false });
	let shown = $state<Record<Column, number>>({ small: PAGE, large: PAGE });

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
			const next = await fetchResortPlan(baseUrl());
			chosen = Object.fromEntries(next.shapes.map((s) => [s.part_id, s.included]));
			binOf = Object.fromEntries(next.shapes.map((s) => [s.part_id, s.address ? key(s.address) : '']));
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
	const binName = $derived(new Map((plan?.bins ?? []).map((b) => [key(b.address), b.bin])));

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

	// The bins a column offers: large shapes only large bins; small shapes the
	// small bins, and the large ones after them.
	function optionsFor(column: Column) {
		const bins = plan?.bins ?? [];
		const wanted = column === 'large' ? bins.filter((b) => b.bin_class === 'large') : [
			...bins.filter((b) => b.bin_class === 'small'),
			...bins.filter((b) => b.bin_class === 'large')
		];
		return [
			{ value: '', label: 'No bin' },
			...wanted.map((b) => {
				const n = occupants.get(key(b.address))?.length ?? 0;
				return {
					value: key(b.address),
					label: b.bin,
					hint: n === 0 ? 'free' : n === 1 ? '1 part' : `${n} parts`
				};
			})
		];
	}
	const options = $derived({ small: optionsFor('small'), large: optionsFor('large') });

	// A shape just chosen without a bin gets the first free one it may use.
	function toggled(shape: ResortShape) {
		if (!chosen[shape.part_id] || binOf[shape.part_id]) return;
		const order = shape.large
			? (plan?.bins ?? []).filter((b) => b.bin_class === 'large')
			: [
					...(plan?.bins ?? []).filter((b) => b.bin_class === 'small'),
					...(plan?.bins ?? []).filter((b) => b.bin_class === 'large')
				];
		const free = order.find((b) => !occupants.has(key(b.address)));
		if (free) binOf[shape.part_id] = key(free.address);
	}

	function matches(shape: ResortShape, column: Column) {
		if (onlyChosen[column] && !chosen[shape.part_id]) return false;
		const q = search[column].trim().toLowerCase();
		if (!q) return true;
		return (
			shape.part_id.toLowerCase().includes(q) ||
			(shape.part_name ?? '').toLowerCase().includes(q) ||
			shape.variants.some((v) => v.part_id.toLowerCase().includes(q))
		);
	}

	const columns = $derived.by(() => {
		const all = plan?.shapes ?? [];
		const pick = (large: boolean, column: Column) => {
			const own = all.filter((s) => s.large === large);
			const found = own.filter((s) => matches(s, column));
			return { total: own.length, found: found.length, rows: found.slice(0, shown[column]) };
		};
		return { small: pick(false, 'small'), large: pick(true, 'large') };
	});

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
				}))
			);
		} catch (e: unknown) {
			error = e instanceof Error ? e.message : 'Could not make the profile.';
		} finally {
			creating = false;
		}
	}
</script>

<svelte:head><title>Sort the leftovers - Sorter</title></svelte:head>

{#snippet column(title: string, description: string, which: Column)}
	{@const data = columns[which]}
	<Panel {title} {description} flush>
		<div class="flex flex-wrap items-center gap-3 border-b border-line px-4 py-3">
			<Input
				type="search"
				aria-label="Search the {title.toLowerCase()}"
				placeholder="Part number or name"
				class="w-56 max-w-full"
				bind:value={search[which]}
				oninput={() => (shown[which] = PAGE)}
			/>
			<Checkbox bind:checked={onlyChosen[which]} onchange={() => (shown[which] = PAGE)}>
				Only chosen
			</Checkbox>
			<span class="ml-auto text-sm text-ink-muted">{whole(data.found)} of {whole(data.total)} parts</span>
		</div>
		{#if data.rows.length === 0}
			<p class="px-4 py-6 text-sm text-ink-muted">No parts here.</p>
		{:else}
			<ul class="flex flex-col">
				{#each data.rows as shape (shape.part_id)}
					<li class="flex items-center gap-3 border-b border-line px-4 py-2 last:border-b-0">
						<Checkbox
							bind:checked={chosen[shape.part_id]}
							onchange={() => toggled(shape)}
							aria-label="Put {shape.part_id} in the profile"
						/>
						<Select
							size="sm"
							class="w-32 shrink-0"
							label="Bin for {shape.part_id}"
							disabled={!chosen[shape.part_id]}
							bind:value={binOf[shape.part_id]}
							options={options[which]}
						/>
						<PartImage src={shape.preview_url} class="size-12 shrink-0" />
						<div class="min-w-0 flex-1">
							<div class="truncate text-sm">
								<span class="font-semibold text-ink">{shape.part_id}</span>
								{#if shape.variants.length > 1}
									<span class="text-xs text-ink-muted"> +{shape.variants.length - 1} variants</span>
								{/if}
							</div>
							<div class="truncate text-xs text-ink-muted">{shape.part_name ?? ''}</div>
						</div>
						<div class="shrink-0 text-right">
							<div class="num text-sm font-medium text-ink">{whole(shape.pieces)}</div>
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
					</li>
				{/each}
			</ul>
			{#if data.found > data.rows.length}
				<div class="border-t border-line px-4 py-3">
					<Button size="sm" variant="ghost" onclick={() => (shown[which] += PAGE)}>
						Show {Math.min(PAGE, data.found - data.rows.length)} more
					</Button>
				</div>
			{/if}
		{/if}
	</Panel>
{/snippet}

<AppShell>
	<div class="mx-auto flex w-full max-w-[1500px] flex-col gap-(--gap-panels) px-4 py-6 sm:px-6">
		<PageHeader
			title="Sort the leftovers"
			description={plan
				? `A new profile ${plan.new_profile_name} on Hive from the pieces in the exit bin since ${plan.profile_name ?? 'the running profile'} was put in place ${formatRelativeTime(plan.since) ?? ''}.`
				: 'A new profile on Hive from what is in the exit bin.'}
		>
			{#snippet actions()}
				<Button href="/profiles" icon={ArrowLeft}>Back</Button>
				<Button
					variant="primary"
					loading={creating}
					disabled={!plan?.can_make_profile || picked.length === 0 || withoutBin > 0 || result !== null}
					onclick={() => void make()}
				>
					Make it and start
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

		{#if loading}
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
				<Stat label="In the exit bin" value={whole(plan.exited_pieces)} hint="{whole(plan.identified_pieces)} identified" />
				<Stat
					label="Parts chosen"
					value={whole(picked.length)}
					hint="{whole(pickedPieces)} pieces"
				/>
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
			{#if plan.unidentified_pieces > 0}
				<Alert tone="info">
					{whole(plan.unidentified_pieces)} pieces had no part number and stay in the exit bin.
				</Alert>
			{/if}

			<p class="max-w-prose text-sm text-ink-muted">
				The most volume comes first (pieces times the size of one). Small parts go into the small bins, large
				parts into the large bins; small parts may also take a large bin that stays free. Parts with fewer
				than {plan.min_pieces} pieces are not chosen. Give several parts the same bin and they go into it together.
				Parts you leave out stay in the exit bin. A "~" before a size means it is a guess from the part name.
				Using the profile empties the bins' assignments.
			</p>

			<div class="grid items-start gap-(--gap-panels) lg:grid-cols-2">
				{@render column('Small bins', 'Small parts, the most volume first.', 'small')}
				{@render column('Large bins', 'Large parts, the most volume first.', 'large')}
			</div>
		{/if}
	</div>
</AppShell>
