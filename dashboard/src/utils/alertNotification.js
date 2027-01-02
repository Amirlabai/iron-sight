import { withTimeout } from './withTimeout';

const REGISTRATION_WAIT_MS = 3_000;

/** The registration, once it has an active worker. Nothing when none is registered. */
async function findRegistration() {
  const container = navigator.serviceWorker;
  const registration = await container?.getRegistration();
  if (!registration || registration.active) return registration;
  return container.ready; // still installing
}

const MAX_TOWNS = 4;

/** Same words as the push (`format_push_body` in the backend, alert_matching.py). */
function describeTowns(event) {
  const towns = Array.isArray(event.all_cities) ? event.all_cities : [];
  const names = towns
    .slice(0, MAX_TOWNS)
    .map((town) => (typeof town === 'string' ? town : town?.name))
    .filter(Boolean);
  const more = towns.length - names.length;
  return (names.join(', ') || 'Active threat detected') + (more > 0 ? ` (+${more})` : '');
}

/**
 * Same words and options as the push (push_manager.py, sw.js): with the shared tag only one
 * of the two stays, and it must not matter which.
 */
function describeAlert(event) {
  return [`IRON SIGHT — ${event.title || 'Alert'}`, {
    body: describeTowns(event),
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
