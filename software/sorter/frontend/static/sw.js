// Service worker for push notifications. It caches nothing: the UI is always
// loaded from the machine.

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('push', (event) => {
	let message = {};
	try {
		message = event.data?.json() ?? {};
	} catch {
		message = { body: event.data?.text() };
	}
	// Every push must show something, or the browser drops the subscription.
	event.waitUntil(
		self.registration.showNotification(message.title ?? 'Sorter', {
			body: message.body,
			tag: message.tag,
			renotify: Boolean(message.tag),
			icon: '/favicon-192.png'
		})
	);
});

self.addEventListener('notificationclick', (event) => {
	event.notification.close();
	event.waitUntil(
		self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((windows) => {
			const open = windows[0];
			return open ? open.focus() : self.clients.openWindow('/');
		})
	);
});
