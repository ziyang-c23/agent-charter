const shell = 'work-switch-shell-6';
const assets = ['/', '/app.js', '/app.css', '/manifest.webmanifest', '/icon.svg'];
self.addEventListener('install', (e) => e.waitUntil(caches.open(shell).then((c) => c.addAll(assets))));
self.addEventListener('activate', (e) =>
  e.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((k) => k.startsWith('work-switch-shell-') && k !== shell)
            .map((k) => caches.delete(k)),
        ),
      ),
  ),
);
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (
    e.request.method === 'GET' &&
    url.origin === location.origin &&
    assets.includes(url.pathname) &&
    !url.search
  )
    e.respondWith(fetch(e.request).catch(() => caches.open(shell).then((c) => c.match(e.request))));
});
