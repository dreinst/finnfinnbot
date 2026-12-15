const targets = new Set(['/gufinn', '/gufinn#arus-kas', '/gufinn#piutang']);

self.addEventListener('push', (event) => {
  let data = {};
  try { data = event.data?.json() || {}; } catch { /* Generic notification for invalid payloads. */ }
  const target = targets.has(data.target) ? data.target : '/gufinn';
  event.waitUntil(self.registration.showNotification(data.title || 'Gufinn', {
    body: data.body || 'Buka Gufinn untuk melihat detail.',
    icon: '/static/gufinn-icon-192.png',
    data: { target }
  }));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const path = event.notification.data?.target;
  const target = new URL(targets.has(path) ? path : '/gufinn', self.location.origin);
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const existing = windows.find((client) => new URL(client.url).pathname === '/gufinn');
    if (existing) {
      try {
        const next = await existing.navigate(target.href);
        if (next) return await next.focus();
      } catch { /* Open a new window if the existing one cannot navigate. */ }
    }
    return self.clients.openWindow(target.href);
  })());
});
