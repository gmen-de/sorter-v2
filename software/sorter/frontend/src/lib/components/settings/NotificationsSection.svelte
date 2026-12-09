<script lang="ts">
	import { onMount } from 'svelte';
	import { machineHttpBaseUrlFromWsUrl, getBackendHttpBase } from '$lib/backend';
	import { getMachineContext } from '$lib/machines/context';
	import Panel from '$lib/components/ui/Panel.svelte';
	import SettingRow from '$lib/components/ui/SettingRow.svelte';
	import Switch from '$lib/components/ui/Switch.svelte';
	import Button from '$lib/components/ui/Button.svelte';
	import Alert from '$lib/components/ui/Alert.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import * as push from '$lib/push/client';

	const machine = getMachineContext();

	const EVENTS: { key: push.PushEvent; label: string; help: string }[] = [
		{
			key: 'incident',
			label: 'Incident or jam',
			help: 'The machine is waiting for you: a stuck piece, a stalled motor, anything with a card on the dashboard.'
		},
		{
			key: 'bin_full',
			label: 'Bin full',
			help: 'A bin reached the maximum number of pieces set for its layer.'
		},
		{
			key: 'stopped',
			label: 'Run stopped',
			help: 'Sorting stopped without you pausing it, or the machine reports a hardware error.'
		},
		{
			key: 'feeder_empty',
			label: 'Hopper empty',
			help: 'No piece has come from C1 in 5 minutes.'
		}
	];

	let blocker = $state<string | null>(null);
	let loading = $state(true);
	let busy = $state(false);
	let testing = $state(false);
	let error = $state<string | null>(null);
	let testSent = $state(false);
	let subscribed = $state(false);
	let events = $state<push.PushStatus['events']>({
		incident: true,
		bin_full: true,
		stopped: true,
		feeder_empty: true
	});

	function httpBase(): string {
		return machineHttpBaseUrlFromWsUrl(machine.machine?.url) ?? getBackendHttpBase();
	}

	function apply(status: push.PushStatus | null) {
		subscribed = status?.subscribed ?? false;
		if (status?.subscribed) events = { ...status.events };
	}

	async function run(action: () => Promise<void>) {
		busy = true;
		error = null;
		testSent = false;
		try {
			await action();
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
			// Show what the machine really has, not what was just switched.
			await push
				.loadStatus(httpBase())
				.then(apply)
				.catch(() => {});
		} finally {
			busy = false;
			blocker = push.pushBlocker();
		}
	}

	function toggleDevice(on: boolean) {
		void run(async () => {
			if (on) {
				apply(await push.enable(httpBase(), events));
			} else {
				await push.disable(httpBase());
				subscribed = false;
			}
		});
	}

	function saveEvents() {
		void run(async () => apply(await push.setEvents(httpBase(), events)));
	}

	async function test() {
		testing = true;
		error = null;
		testSent = false;
		try {
			await push.sendTest(httpBase());
			testSent = true;
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		} finally {
			testing = false;
		}
	}

	onMount(async () => {
		blocker = push.pushBlocker();
		if (!blocker) {
			try {
				apply(await push.loadStatus(httpBase()));
			} catch (e) {
				error = e instanceof Error ? e.message : String(e);
			}
		}
		loading = false;
	});
</script>

<Panel title="This device" description="Each browser or phone is set up on its own." flush>
	<div class="divide-y divide-line">
		{#if loading}
			<div class="flex items-center gap-2 px-(--pad-panel) py-(--pad-panel) text-sm text-ink-muted">
				<Spinner size={14} /> Loading
			</div>
		{:else if blocker}
			<div class="px-(--pad-panel) py-(--pad-panel)"><Alert tone="warning">{blocker}</Alert></div>
		{:else}
			<SettingRow
				label="Notifications on this device"
				help="They arrive even when this page is closed. The machine needs internet access to send them."
			>
				<Switch
					checked={subscribed}
					disabled={busy}
					label="Notifications on this device"
					onchange={toggleDevice}
				/>
			</SettingRow>

			{#each EVENTS as event (event.key)}
				<SettingRow label={event.label} help={event.help}>
					<Switch
						bind:checked={events[event.key]}
						disabled={busy || !subscribed}
						label={event.label}
						onchange={saveEvents}
					/>
				</SettingRow>
			{/each}

			<div class="flex justify-end px-(--pad-panel) py-(--pad-row)">
				<Button variant="secondary" loading={testing} disabled={busy || !subscribed} onclick={test}>
					Send test notification
				</Button>
			</div>
		{/if}
		{#if testSent}
			<div class="px-(--pad-panel) py-(--pad-row)">
				<Alert tone="success">Sent. It should appear in a few seconds.</Alert>
			</div>
		{/if}
		{#if error}
			<div class="px-(--pad-panel) py-(--pad-row)"><Alert tone="danger">{error}</Alert></div>
		{/if}
	</div>
</Panel>
