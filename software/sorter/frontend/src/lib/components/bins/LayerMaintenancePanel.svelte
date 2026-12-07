<script lang="ts">
	import ArchiveX from '@lucide/svelte/icons/archive-x';
	import FolderOutput from '@lucide/svelte/icons/folder-output';
	import Button from '$lib/components/ui/Button.svelte';
	import Panel from '$lib/components/ui/Panel.svelte';
	import SettingRow from '$lib/components/ui/SettingRow.svelte';
	import type { LayerInfo } from './types';

	let {
		layers,
		emptyBusyFor,
		resetBusyFor,
		niiBusyFor,
		clearDisabledFor,
		niiDisabled,
		onEmptyLayer,
		onResetLayer,
		onToggleNii
	}: {
		layers: LayerInfo[];
		emptyBusyFor: (layerIndex: number) => boolean;
		resetBusyFor: (layerIndex: number) => boolean;
		niiBusyFor: (layerIndex: number) => boolean;
		clearDisabledFor: (layerIndex: number) => boolean;
		niiDisabled: boolean;
		onEmptyLayer: (layerIndex: number) => void;
		onResetLayer: (layerIndex: number) => void;
		onToggleNii: (layerIndex: number, enabled: boolean) => void;
	} = $props();

	function layerNii(layer: LayerInfo): boolean {
		return layer.bins.length > 0 && layer.bins.every((b) => b.not_in_inventory);
	}
</script>

<!-- What used to sit at the top of each layer on the Bins page: emptying or resetting the layer, and its not-in-inventory mode. -->
<Panel
	flush
	title="Layers"
	description="Not-in-inventory mode sends pieces missing from the active BrickLink inventory (.bsx) to that layer."
>
	<div class="divide-y divide-line">
		{#each layers as layer (layer.layer_index)}
			{@const nii = layerNii(layer)}
			<SettingRow
				label="Layer {layer.layer_index + 1}"
				help="{layer.section_count} sections · {layer.bin_count} bins"
			>
				<Button
					icon={FolderOutput}
					loading={emptyBusyFor(layer.layer_index)}
					disabled={clearDisabledFor(layer.layer_index)}
					onclick={() => onEmptyLayer(layer.layer_index)}
				>
					{emptyBusyFor(layer.layer_index) ? 'Emptying…' : 'Empty the layer'}
				</Button>
				<Button
					icon={ArchiveX}
					loading={resetBusyFor(layer.layer_index)}
					disabled={clearDisabledFor(layer.layer_index)}
					onclick={() => onResetLayer(layer.layer_index)}
				>
					{resetBusyFor(layer.layer_index) ? 'Resetting…' : 'Reset the layer'}
				</Button>
				<Button
					variant={nii ? 'primary' : 'secondary'}
					loading={niiBusyFor(layer.layer_index)}
					disabled={niiDisabled}
					onclick={() => onToggleNii(layer.layer_index, !nii)}
				>
					{niiBusyFor(layer.layer_index)
						? 'Saving…'
						: nii
							? 'Not-in-inventory mode is on'
							: 'Not-in-inventory mode'}
				</Button>
			</SettingRow>
		{/each}
	</div>
</Panel>
