// @vitest-environment jsdom
/** The real hook, panel, wizard and pushClient against a fake push server on a bad network. */
import React, { act, useLayoutEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

// The real file imports Leaflet images, which the test setup cannot load.
vi.mock('../utils/constants', () => ({
  TACTICAL_API_URL: '',
  STRATEGIC_METADATA: {},
  getDefaultZoom: () => 8,
}));

import { STORAGE_KEYS, _resetPersistStateForTests } from '../utils/alertPrefsStorage';
import { matchesAlertScope } from '../utils/alertMatching';
import AlertPreferencesWizard from '../components/Onboarding/AlertPreferencesWizard';
import AlertPreferencesPanel from '../components/Settings/AlertPreferencesPanel';
import { useAlertPreferences } from './useAlertPreferences';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const HOME = [32, 34.8];
const NOT_UPDATED = 'Background alerts were not updated';
const near = {
  complete: true,
  wizardDismissed: true,
  geoPermission: 'granted',
  notifyPermission: 'granted',
  scope: 'radius',
  radiusKm: 5,
  location: HOME,
};
const { location: _home, ...nearNoPosition } = near;
const everywhere = { ...near, scope: 'all' };

let root;
let host;
let api;
let watch;
let registration;
let sw;
/** `next`: how the coming POSTs behave; `holds`: the settings the server has now. */
let server;

function Harness({ view }) {
  const hook = useAlertPreferences();
  useLayoutEffect(() => { api = hook; });
  if (view === 'wizard') return <AlertPreferencesWizard {...hook} onSkip={hook.skipOnboarding} />;
  if (view === 'panel') return <AlertPreferencesPanel {...hook} onClose={hook.closePreferencesPanel} />;
  return null;
}

const wait = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

function mount() {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
}

async function render(view) {
  await act(async () => root.render(<Harness view={view} />));
  await wait(0);
}

/** Reload like a browser does: `pagehide`, then nothing of the old page runs any more. */
async function reload(view) {
  window.dispatchEvent(new Event('pagehide'));
  const saved = [localStorage, sessionStorage].map((s) => ({ ...s }));
  const { online } = server;
  server.online = false;
  await act(async () => root.unmount());
  await wait(1000);
  [localStorage, sessionStorage].forEach((s, i) => {
    s.clear();
    Object.entries(saved[i]).forEach(([key, value]) => s.setItem(key, value));
  });
  server.online = online;
  _resetPersistStateForTests();
  host.remove();
  mount();
  await render(view);
}

async function click(text) {
  const el = [...host.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith(text));
  if (!el) throw new Error(`No button: ${text}`);
  await act(async () => el.click());
  await wait(0);
}

async function change(selector, value) {
  const el = host.querySelector(selector);
  const isSelect = el.tagName === 'SELECT';
  const proto = isSelect ? HTMLSelectElement : HTMLInputElement;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto.prototype, 'value').set.call(el, String(value));
    el.dispatchEvent(new Event(isSelect ? 'change' : 'input', { bubbles: true }));
  });
}

async function pickScope(scope) {
  await change('#pref-scope', scope);
  await wait(0);
}

const goOnline = () => act(async () => { window.dispatchEvent(new Event('online')); });
const save = (ui) => localStorage.setItem(STORAGE_KEYS.UI, JSON.stringify(ui));

function fakeFetch(url, options = {}) {
  const reply = (status, data) => ({ ok: status < 400, status, json: async () => data });
  if (!server.online) return Promise.reject(new Error('offline'));
  if (url.endsWith('/vapid-public-key')) return Promise.resolve(reply(200, { publicKey: 'AAAA' }));
  const body = JSON.parse(options.body);
  if (url.endsWith('/location')) {
    server.holds.location = body.location;
    return Promise.resolve(reply(200, {}));
  }

  server.posts.push(body.scope);
  const land = () => {
    server.holds = { scope: body.scope, radius_km: body.radius_km, location: body.location };
  };
  const behaviour = server.next.shift() ?? server.always;
  if (behaviour === 'never') return new Promise(() => {});
  if (behaviour === 'slow-504') {
    return new Promise((resolve) => setTimeout(() => resolve(reply(504, {})), 16_000));
  }
  if (behaviour?.startsWith('late')) {
    return new Promise((resolve, reject) => {
      setTimeout(() => {
        land();
        if (behaviour === 'late-lost-reply') reject(new Error('connection lost'));
        else resolve(reply(201, { client_token: 't' }));
      }, 20_000);
    });
  }
  land();
  if (behaviour === 'body-hang') return Promise.resolve({ ...reply(201), json: () => new Promise(() => {}) });
  return Promise.resolve(reply(201, { client_token: 't' }));
}

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  sessionStorage.clear();
  _resetPersistStateForTests();
  vi.spyOn(console, 'warn').mockImplementation(() => {});
  server = { online: true, next: [], posts: [], holds: null };
  vi.stubGlobal('fetch', vi.fn(fakeFetch));
  vi.stubGlobal('Notification', { permission: 'granted', requestPermission: async () => 'granted' });
  vi.stubGlobal('PushManager', function PushManager() {});

  const subscription = { toJSON: () => ({ endpoint: 'https://push.test/1', keys: {} }) };
  registration = {
    active: {},
    update: async () => {},
    pushManager: { getSubscription: async () => subscription },
  };
  sw = new EventTarget();
  sw.getRegistration = async () => registration;
  Object.defineProperty(navigator, 'serviceWorker', { value: sw, configurable: true });
  Object.defineProperty(navigator, 'geolocation', {
    configurable: true,
    value: {
      watchPosition: (ok, fail) => {
        watch = {
          ok: ([latitude, longitude]) => act(async () => ok({ coords: { latitude, longitude } })),
          fail: (code) => act(async () => fail({ code })),
        };
        return 1;
      },
      clearWatch() {},
      getCurrentPosition() {},
    },
  });
  mount();
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  delete navigator.serviceWorker;
  delete navigator.geolocation;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('a request that arrives after it was given up', () => {
  it.each(['late', 'late-lost-reply'])('should not leave an old narrow scope on the server (%s)', async (kind) => {
    save(everywhere);
    await render('panel');
    server.next = [kind];
    await pickScope('radius');
    await wait(1000);
    await pickScope('all');
    await wait(14_500);
    expect(server.holds.scope).toBe('all');
    await wait(4000);
    expect(server.posts).toEqual(['all', 'radius', 'all']);
    await wait(2000);
    expect(server.posts).toEqual(['all', 'radius', 'all', 'all']);
    expect(server.holds.scope).toBe('all');
    expect(host.textContent).not.toContain(NOT_UPDATED);
  });

  it('should send again after a reload that happens before the old request ends', async () => {
    save(everywhere);
    await render('panel');
    server.next = ['late'];
    await pickScope('radius');
    await pickScope('all');
    await wait(16_000);
    const sent = server.posts.length;
    await reload(null);
    expect(server.posts.slice(sent)).toContain('all');
  });

  it('should accept a late reply that is still right, without sending again', async () => {
    save(everywhere);
    await render('panel');
    server.next = ['late'];
    await pickScope('radius');
    await wait(16_000);
    expect(host.textContent).toContain(NOT_UPDATED);
    await wait(10_000);
    expect(host.textContent).not.toContain(NOT_UPDATED);
    expect(server.posts).toEqual(['all', 'radius']);
  });
});

describe('a server that is slow and failing', () => {
  async function showPage(state) {
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(state);
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
  }

  it('should try once each time the app returns to the foreground', async () => {
    save(near);
    await render('panel');
    server.always = 'slow-504';
    await pickScope('all');
    await render(null);
    await wait(60_000);
    expect(server.holds.scope).toBe('radius');

    server.posts = [];
    for (let returns = 1; returns <= 5; returns += 1) {
      await showPage('hidden');
      await wait(60_000);
      expect(server.posts).toHaveLength(returns - 1);
      await showPage('visible');
      await wait(60_000);
      expect(server.posts).toHaveLength(returns);
    }

    server.always = null;
    await showPage('hidden');
    await showPage('visible');
    await wait(1000);
    expect(server.holds.scope).toBe('all');
    server.posts = [];
    await showPage('hidden');
    await showPage('visible');
    await wait(1000);
    expect(server.posts).toEqual([]);
  });

  it('should not send the same settings over and over', async () => {
    save(everywhere);
    await render('panel');
    server.posts = [];
    server.always = 'slow-504';
    await pickScope('radius');
    await wait(3_600_000);
    expect(server.posts).toEqual(['radius']);
    expect(host.textContent).toContain(NOT_UPDATED);
    server.always = null;
    await goOnline();
    expect(server.holds.scope).toBe('radius');
    expect(host.textContent).not.toContain(NOT_UPDATED);
  });
});

describe('a wizard closed while it is saving', () => {
  const firstRun = { geoPermission: 'granted', notifyPermission: 'granted', scope: 'all', radiusKm: 5 };

  async function saveNearMeThenClose(firstStep = 'Not now') {
    await render('wizard');
    await click(firstStep);
    await click('Skip for now');
    await act(async () => host.querySelector('input[value=radius]').click());
    await click('Continue');
    await click('Save');
    await act(async () => host.querySelector('.alert-prefs-close').click());
  }

  async function saveNearMeThenPickAll() {
    await saveNearMeThenClose();
    await render('panel');
    await pickScope('all');
  }

  it('should still register for push when closed during the location search', async () => {
    let locate;
    navigator.geolocation.getCurrentPosition = (ok) => { locate = ok; };
    save({ ...firstRun, notifyPermission: 'default' });
    await saveNearMeThenClose('Enable notifications');
    expect(server.posts).toEqual([]);
    await act(async () => locate({ coords: { latitude: HOME[0], longitude: HOME[1] } }));
    await wait(1000);
    expect(server.holds).toMatchObject({ scope: 'all' });
  });

  it('should keep All alerts when the hung save times out', async () => {
    save({ ...firstRun, location: HOME });
    server.next = ['never'];
    await saveNearMeThenPickAll();
    await wait(60_000);
    expect(api.prefs.scope).toBe('all');
    expect(server.holds.scope).toBe('all');
  });

  it('should keep All alerts when the position arrives after that', async () => {
    let locate;
    navigator.geolocation.getCurrentPosition = (ok) => { locate = ok; };
    save(firstRun);
    await saveNearMeThenPickAll();
    await wait(1000);
    await act(async () => locate({ coords: { latitude: HOME[0], longitude: HOME[1] } }));
    await wait(2000);
    expect(api.prefs.scope).toBe('all');
    expect(server.holds.scope).toBe('all');
  });
});

describe('a step that never ends', () => {
  it('should not block a later change when the reply body stalls', async () => {
    save(everywhere);
    await render('panel');
    server.next = ['body-hang', 'body-hang'];
    await pickScope('radius');
    await pickScope('all');
    await wait(15_000);
    expect(host.textContent).toContain(NOT_UPDATED);
    expect(server.holds.scope).toBe('all');
    await wait(15_000);
    await click('Try again');
    expect(host.textContent).not.toContain(NOT_UPDATED);
  });

  it('should carry on without a service worker update that hangs', async () => {
    save(near);
    await render('panel');
    registration.update = () => new Promise(() => {});
    await pickScope('all');
    await wait(5000);
    expect(server.holds.scope).toBe('all');
  });

  it('should move on when the service worker lookup hangs', async () => {
    save(near);
    await render('panel');
    sw.getRegistration = () => new Promise(() => {});
    await pickScope('exact');
    await wait(1000);
    sw.getRegistration = async () => registration;
    await pickScope('all');
    await wait(43_000);
    expect(server.holds.scope).toBe('radius');
    await wait(2000);
    expect(server.holds.scope).toBe('all');
    expect(host.textContent).not.toContain(NOT_UPDATED);
  });

  it('should end "Saving…" in the wizard with an error', async () => {
    sw.getRegistration = () => new Promise(() => {});
    await render('wizard');
    await click('Enable notifications');
    await click('Skip for now');
    await click('Continue');
    await click('Save');
    expect(host.textContent).toContain('Saving…');
    await wait(45_000);
    expect(host.textContent).not.toContain('Saving…');
    expect(host.querySelector('.alert-prefs-error').textContent).toContain('timed out');
  });
});

describe('a change the server did not get', () => {
  async function widenOffline() {
    save(near);
    await render('panel');
    expect(server.holds.scope).toBe('radius');
    server.online = false;
    await pickScope('all');
    expect(host.textContent).toContain(NOT_UPDATED);
    expect(server.holds.scope).toBe('radius');
  }

  it('should be sent after a reload', async () => {
    await widenOffline();
    server.online = true;
    await reload('panel');
    expect(server.holds.scope).toBe('all');
    expect(host.textContent).not.toContain(NOT_UPDATED);
  });

  it('should be sent when the browser is back online', async () => {
    await widenOffline();
    server.online = true;
    await goOnline();
    expect(server.holds.scope).toBe('all');
    expect(host.textContent).not.toContain(NOT_UPDATED);
  });

  it('should still be noted in a reopened panel, and sent when it opens', async () => {
    await widenOffline();
    await render(null);
    await act(async () => api.openPreferencesPanel());
    await render('panel');
    expect(host.textContent).toContain(NOT_UPDATED);
    await render(null);
    server.online = true;
    await act(async () => api.openPreferencesPanel());
    expect(server.holds.scope).toBe('all');
  });

  it('should note a failure of the send made while closing', async () => {
    save(near);
    await render('panel');
    await change('#pref-radius-km', 21);
    server.online = false;
    await render(null);
    await render('panel');
    expect(host.textContent).toContain(NOT_UPDATED);
  });

  it('should cover the fallback after location permission is withdrawn', async () => {
    save(near);
    await render('panel');
    server.online = false;
    await watch.fail(1);
    expect(api.prefs.scope).toBe('all');
    expect(host.textContent).toContain(NOT_UPDATED);
    server.online = true;
    await goOnline();
    expect(server.holds).toMatchObject({ scope: 'all', location: null });
  });

  it('should cover a radius saved just before a reload', async () => {
    save(near);
    await render('panel');
    await change('#pref-radius-km', 24);
    await reload(null);
    expect(server.holds.radius_km).toBe(24);
  });

  it('should ask for every alert again while the position is unknown, whatever the server has', async () => {
    save(nearNoPosition);
    sessionStorage.setItem(
      STORAGE_KEYS.PUSH,
      JSON.stringify({ pushEndpoint: 'https://push.test/1', pushClientToken: 't' }),
    );
    localStorage.setItem(
      STORAGE_KEYS.PUSH_CONFIRMED,
      JSON.stringify({ endpoint: 'https://push.test/1', scope: 'radius', radiusKm: 5, location: HOME }),
    );
    await render(null);
    expect(server.holds).toMatchObject({ scope: 'all', location: null });
  });

  it('should not send again on a reload when nothing differs', async () => {
    save(near);
    await render(null);
    expect(server.posts).toEqual(['radius']);
    await reload(null);
    await goOnline();
    expect(server.posts).toEqual(['radius']);
  });
});

describe('notifications allowed in the browser but not asked for here', () => {
  it('should stay off after "Not now"', async () => {
    await render('wizard');
    await click('Not now');
    await click('Skip for now');
    await click('Continue');
    expect(host.textContent).toContain('Notifications: Off');
    await click('Save');
    expect(server.posts).toEqual([]);
  });

  it('should stay off after the wizard was closed, until the panel switch is used', async () => {
    save({ notifyPermission: 'default', wizardDismissed: true, scope: 'all' });
    await render('panel');
    expect(server.posts).toEqual([]);
    const toggle = host.querySelector('#pref-notify');
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    await act(async () => toggle.click());
    await wait(0);
    expect(toggle.getAttribute('aria-checked')).toBe('true');
    expect(server.posts).toEqual(['all']);
  });

  it('should drop a saved "granted" that the browser has since taken away', async () => {
    Notification.permission = 'denied';
    save(near);
    await render('panel');
    expect(api.prefs.notifyPermission).toBe('denied');
    expect(server.posts).toEqual([]);
  });
});

describe('scope that does not fit what is known', () => {
  it('should match every alert inside the app until there is a position', async () => {
    save(nearNoPosition);
    await render(null);
    const far = { id: 1, category: 'missiles', all_cities: [{ name: 'x', coords: [29.5, 34.9] }] };
    expect(matchesAlertScope(api.prefs.location, far, api.prefs)).toBe(true);
    await watch.ok(HOME);
    expect(matchesAlertScope(api.prefs.location, far, api.prefs)).toBe(false);
  });

  it('should say why a saved Near me became All alerts, also after a reload', async () => {
    save({ ...nearNoPosition, geoPermission: 'denied' });
    await render('panel');
    const reason = 'Location is off, so your alert scope is now All alerts.';
    expect(host.textContent).toContain(reason);
    expect(host.textContent).not.toContain('Location is blocked');
    await reload('panel');
    expect(host.textContent).toContain(reason);
  });
});

describe('two tabs', () => {
  const otherTabSaves = (patch) =>
    save({ ...JSON.parse(localStorage.getItem(STORAGE_KEYS.UI)), ...patch });

  it('should not narrow the scope again when a position arrives after the other tab chose All alerts', async () => {
    save(nearNoPosition);
    await render(null);
    await wait(1000);
    expect(server.posts).toEqual(['all']);
    otherTabSaves({ scope: 'all' });
    await watch.ok(HOME);
    await wait(1000);
    expect(server.posts).not.toContain('radius');
    expect(api.prefs.scope).toBe('all');
  });

  it('should not let a late narrow reply win before the storage event arrives', async () => {
    save(everywhere);
    await render('panel');
    await wait(1000);
    server.next = ['late'];
    await pickScope('radius');
    await wait(16_000);
    otherTabSaves({ scope: 'all' });
    await wait(5000);
    expect(server.holds.scope).toBe('all');
    expect(api.prefs.scope).toBe('all');
    expect(JSON.parse(localStorage.getItem(STORAGE_KEYS.UI)).scope).toBe('all');
  });

  it('should drop a save still waiting here when the other tab has saved', async () => {
    save(near);
    await render('panel');
    await wait(100); // The registration at load has left a save in its 300 ms delay.
    otherTabSaves({ scope: 'all' });
    await act(async () => window.dispatchEvent(new StorageEvent('storage', { key: STORAGE_KEYS.UI })));
    await wait(1000);
    expect(api.prefs.scope).toBe('all');
    expect(JSON.parse(localStorage.getItem(STORAGE_KEYS.UI)).scope).toBe('all');
  });

  it('should follow a change made in the other tab', async () => {
    save(near);
    await render('panel');
    await wait(1000);
    otherTabSaves({ scope: 'all', radiusKm: 12 });
    await act(async () => window.dispatchEvent(new StorageEvent('storage', { key: STORAGE_KEYS.UI })));
    expect(host.querySelector('#pref-scope').value).toBe('all');
    await wait(1000);
    await pickScope('radius');
    await wait(1000);
    expect(server.holds).toMatchObject({ scope: 'radius', radius_km: 12 });
    expect(JSON.parse(localStorage.getItem(STORAGE_KEYS.UI)).scope).toBe('radius');
  });
});
