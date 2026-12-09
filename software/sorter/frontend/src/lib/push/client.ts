// This browser's side of push notifications: the service worker, the
// subscription with the browser's push service, and telling the machine of it.

export type PushEvent = 'incident' | 'bin_full' | 'stopped' | 'feeder_empty';

export type PushStatus = {
	subscribed: boolean;
	events: Record<PushEvent, boolean>;
};

// Why this browser cannot get notifications, or null when it can.
export function pushBlocker(): string | null {
	if (!window.isSecureContext) {
		return 'Notifications need an https:// address. Open the machine through its HTTPS address and turn them on there.';
	}
	if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
		return 'This browser cannot receive notifications. On an iPhone or iPad, add this page to the home screen and open it from there.';
	}
	if (Notification.permission === 'denied') {
		return "Notifications are blocked for this page. Allow them in the browser's site settings, then reload.";
	}
	return null;
}

async function call<T>(base: string, path: string, body?: unknown): Promise<T> {
	const res = await fetch(
		`${base}/api/push/${path}`,
		body === undefined
			? undefined
			: {
					method: 'POST',
					headers: { 'Content-Type': 'application/json' },
					body: JSON.stringify(body)
				}
	);
	if (!res.ok) {
		const detail = await res.json().catch(() => null);
		throw new Error(detail?.detail ?? `The machine answered ${res.status}.`);
	}
	return res.json();
}

function keyBytes(base64url: string): Uint8Array<ArrayBuffer> {
	const raw = atob(base64url.replace(/-/g, '+').replace(/_/g, '/'));
	return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

export async function currentSubscription(): Promise<PushSubscription | null> {
	const registration = await navigator.serviceWorker.getRegistration('/');
	return (await registration?.pushManager.getSubscription()) ?? null;
}

export async function loadStatus(base: string): Promise<PushStatus | null> {
	const subscription = await currentSubscription();
	if (!subscription) return null;
	return call<PushStatus>(base, 'status', { endpoint: subscription.endpoint });
}

// Asks for permission (so call it from a click), subscribes, and registers the
// device with the machine.
export async function enable(base: string, events: PushStatus['events']): Promise<PushStatus> {
	if ((await Notification.requestPermission()) !== 'granted') {
		throw new Error('The browser did not allow notifications.');
	}
	const { public_key } = await call<{ public_key: string }>(base, 'public-key');
	const key = keyBytes(public_key);
	await navigator.serviceWorker.register('/sw.js');
	const registration = await navigator.serviceWorker.ready;
	let subscription = await registration.pushManager.getSubscription();
	// A subscription is bound to one machine's key; another one has to go first.
	const bound = new Uint8Array(subscription?.options.applicationServerKey ?? new ArrayBuffer(0));
	if (subscription && bound.join() !== key.join()) {
		await subscription.unsubscribe();
		subscription = null;
	}
	subscription ??= await registration.pushManager.subscribe({
		userVisibleOnly: true,
		applicationServerKey: key
	});
	return call<PushStatus>(base, 'subscribe', { subscription: subscription.toJSON(), events });
}

export async function setEvents(base: string, events: PushStatus['events']): Promise<PushStatus> {
	const subscription = await currentSubscription();
	if (!subscription) throw new Error('This device is not subscribed.');
	return call<PushStatus>(base, 'subscribe', { subscription: subscription.toJSON(), events });
}

export async function disable(base: string): Promise<void> {
	const subscription = await currentSubscription();
	if (!subscription) return;
	await call(base, 'unsubscribe', { endpoint: subscription.endpoint });
	await subscription.unsubscribe();
}

export async function sendTest(base: string): Promise<void> {
	const subscription = await currentSubscription();
	if (!subscription) throw new Error('This device is not subscribed.');
	await call(base, 'test', { endpoint: subscription.endpoint });
}
