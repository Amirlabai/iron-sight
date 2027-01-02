import { withTimeout } from './withTimeout';

const REGISTRATION_WAIT_MS = 3_000;

/** The registration, once it has an active worker. Nothing when none is registered. */
async function findRegistration() {
  const container = navigator.serviceWorker;
  const registration = await container?.getRegistration();
  if (!registration || registration.active) return registration;
  return container.ready; // still installing
}

/** Same options as the push handler in sw.js: the shared tag makes one notification of both. */
function describeAlert(event) {
  const cities = (event.all_cities || [])
    .slice(0, 3)
    .map((c) => (typeof c === 'object' ? c?.name : c))
    .filter(Boolean);
  return [`IRON SIGHT — ${event.title || 'Alert'}`, {
    body: cities.length ? cities.join(', ') : 'Active threat detected',
    icon: '/icon-192.png',
    badge: '/badge-96.png',
    vibrate: [100, 50, 100],
    tag: event.id || 'iron-sight-alert',
    data: { url: '/' },
  }];
}

/**
 * Show a system notification for a live alert. Never throws or rejects: do not await it.
 * Chrome for Android has `Notification` but throws on `new Notification()`, so the service
 * worker comes first and the constructor is only for when that way is not available.
 */
export async function showAlertNotification(event) {
  try {
    const [title, options] = describeAlert(event);
    try {
      const registration = await withTimeout(findRegistration(), REGISTRATION_WAIT_MS, 'sw_not_ready');
      if (registration) {
        await registration.showNotification(title, options);
        return;
      }
    } catch (err) {
      console.warn('Notification through the service worker failed:', err);
    }
    new Notification(title, options);
  } catch (err) {
    console.warn('Alert notification not shown:', err);
  }
}
