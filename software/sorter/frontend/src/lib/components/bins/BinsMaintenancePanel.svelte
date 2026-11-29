<script lang="ts">
	import ArchiveX from '@lucide/svelte/icons/archive-x';
	import Download from '@lucide/svelte/icons/download';
	import FolderOutput from '@lucide/svelte/icons/folder-output';
	import History from '@lucide/svelte/icons/rotate-ccw-clock';
	import House from '@lucide/svelte/icons/house';
	import Button from '$lib/components/ui/Button.svelte';
	import Panel from '$lib/components/ui/Panel.svelte';
	import SettingRow from '$lib/components/ui/SettingRow.svelte';

	let {
		csvUrl,
		homing,
		emptyBusy,
		resetBusy,
		disabled,
		onSnapshots,
		onHome,
		onEmptyAll,
		onResetAll
	}: {
		csvUrl: string;
		homing: boolean;
		emptyBusy: boolean;
		resetBusy: boolean;
		disabled: boolean;
		onSnapshots: () => void;
		onHome: () => void;
		onEmptyAll: () => void;
		onResetAll: () => void;
	} = $props();
</script>

<!-- What used to sit in the Bins page's header: the actions that touch every bin or the chute. -->
<Panel
	flush
	title="Chute and bins"
	description="Actions that touch the chute or every bin at once."
>
	<div class="divide-y divide-line">
		<SettingRow label="Home the chute" help="Runs the chute's homing so every bin is aimed from a known position.">
			<Button icon={House} loading={homing} {disabled} onclick={onHome}>
				{homing ? 'Homing…' : 'Home the chute'}
			</Button>
		</SettingRow>
		<SettingRow
			label="Empty all bins"
			help="Marks every bin as emptied, but keeps the profile-to-bin assignments."
		>
			<Button icon={FolderOutput} loading={emptyBusy} {disabled} onclick={onEmptyAll}>
				{emptyBusy ? 'Emptying…' : 'Empty all bins'}
			</Button>
		</SettingRow>
		<SettingRow
			label="Reset all bins"
			help="Removes every learned bin assignment and marks all bins as empty."
		>
			<Button icon={ArchiveX} loading={resetBusy} {disabled} onclick={onResetAll}>
				{resetBusy ? 'Resetting…' : 'Reset all bins'}
			</Button>
		</SettingRow>
		<SettingRow
			label="Contents and history"
			help="Export what every bin holds as a CSV file, or look at the saved snapshots of the bins."
		>
			<Button href={csvUrl} download icon={Download}>Export CSV</Button>
			<Button icon={History} onclick={onSnapshots}>Snapshots</Button>
		</SettingRow>
	</div>
</Panel>
