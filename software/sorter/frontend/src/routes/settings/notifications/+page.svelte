<script lang="ts">
	import NotificationsSection from '$lib/components/settings/NotificationsSection.svelte';
	import PageHeader from '$lib/components/ui/PageHeader.svelte';
</script>

<svelte:head><title>Sorter - Notifications</title></svelte:head>

<PageHeader
	title="Notifications"
	description="Get told on your computer or phone when the machine needs you."
/>
<NotificationsSection />
