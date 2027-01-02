import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { showAlertNotification } from './alertNotification';

const EVENT = {
  id: 'a1',
  title: 'Missiles',
  all_cities: [{ name: 'Sderot' }, 'Nir Am', { name: 'Ibim' }, { name: 'Netivot' }],
};
const TITLE = 'IRON SIGHT — Missiles';

const withWorker = (container) => vi.stubGlobal('navigator', container ? { serviceWorker: container } : {});
const activeWorker = (showNotification = vi.fn(async () => {})) => {
  withWorker({ getRegistration: async () => ({ active: {}, showNotification }) });
  return showNotification;
};
/** As on Chrome for Android: the class is there, the constructor throws. */
const androidNotification = () => {
  const ctor = vi.fn(function Notification() { throw new TypeError('Illegal constructor'); });
  vi.stubGlobal('Notification', ctor);
  return ctor;
};
const desktopNotification = () => {
  const ctor = vi.fn(function Notification() {});
  vi.stubGlobal('Notification', ctor);
  return ctor;
};

let warn;
beforeEach(() => { warn = vi.spyOn(console, 'warn').mockImplementation(() => {}); });
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('showAlertNotification', () => {
  it('uses the service worker and never the constructor', async () => {
    const ctor = desktopNotification();
    const show = activeWorker();
    await showAlertNotification(EVENT);
    expect(show).toHaveBeenCalledExactlyOnceWith(TITLE, {
      body: 'Sderot, Nir Am, Ibim, Netivot',
      icon: '/icon-192.png',
      badge: '/badge-96.png',
      vibrate: [100, 50, 100],
      tag: 'a1',
      data: { url: '/' },
    });
    expect(ctor).not.toHaveBeenCalled();
    expect(warn).not.toHaveBeenCalled();
  });

  // Expected texts: output of format_push_body (backend/src/utils/alert_matching.py).
  it.each([
    [['A', 'B', 'C', 'D', 'E', 'F'], 'A, B, C, D (+2)'],
    [[{ name: 'A' }, { x: 1 }, 'B'], 'A, B (+1)'],
    [['A'], 'A'],
    [[], 'Active threat detected'],
    [undefined, 'Active threat detected'],
    [7, 'Active threat detected'], // not a list: the push has no text for this
  ])('has the same text as the push: %j', async (towns, body) => {
    const show = activeWorker();
    await showAlertNotification({ ...EVENT, all_cities: towns });
    expect(show).toHaveBeenCalledExactlyOnceWith(TITLE, expect.objectContaining({ body }));
  });

  it('returns before the registration is known', async () => {
    androidNotification();
    let found;
    const show = vi.fn(async () => {});
    withWorker({ getRegistration: () => new Promise((resolve) => { found = resolve; }) });
    const done = showAlertNotification(EVENT);
    expect(show).not.toHaveBeenCalled();
    found({ active: {}, showNotification: show });
    await done;
    expect(show).toHaveBeenCalledOnce();
  });

  it('waits for a worker that is still installing', async () => {
    const ctor = androidNotification();
    const show = vi.fn(async () => {});
    withWorker({ getRegistration: async () => ({ active: null }), ready: Promise.resolve({ showNotification: show }) });
    await showAlertNotification(EVENT);
    expect(show).toHaveBeenCalledOnce();
    expect(ctor).not.toHaveBeenCalled();
  });

  it('does not wait for ever for a worker that never gets ready', async () => {
    vi.useFakeTimers();
    const ctor = desktopNotification();
    withWorker({ getRegistration: async () => ({ active: null }), ready: new Promise(() => {}) });
    const done = showAlertNotification(EVENT);
    await vi.advanceTimersByTimeAsync(3_000);
    await done;
    expect(ctor).toHaveBeenCalledOnce();
  });

  it('uses the constructor in a browser without a service worker', async () => {
    const ctor = desktopNotification();
    withWorker(null);
    await showAlertNotification(EVENT);
    expect(ctor).toHaveBeenCalledExactlyOnceWith(TITLE, expect.objectContaining({ tag: 'a1' }));
  });

  it.each([
    ['no service worker, constructor throws (Android)', () => { androidNotification(); withWorker(null); }],
    ['no registration, constructor throws', () => {
      androidNotification();
      withWorker({ getRegistration: async () => undefined });
    }],
    ['no service worker and no Notification', () => withWorker(null)],
    ['showNotification rejects', () => {
      androidNotification();
      activeWorker(vi.fn(async () => { throw new TypeError('denied'); }));
    }],
    ['getRegistration throws', () => {
      androidNotification();
      withWorker({ getRegistration: () => { throw new Error('insecure'); } });
    }],
  ])('never rejects: %s', async (_, setUp) => {
    setUp();
    await expect(showAlertNotification(EVENT)).resolves.toBeUndefined();
    expect(warn).toHaveBeenCalled();
  });
});
