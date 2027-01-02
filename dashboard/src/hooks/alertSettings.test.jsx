// @vitest-environment jsdom
import React, { act, useLayoutEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

// The real file imports Leaflet images, which the test setup cannot load.
vi.mock('../utils/constants', () => ({ STRATEGIC_METADATA: {}, getDefaultZoom: () => 8 }));
vi.mock('../utils/pushClient', () => ({
  fetchVapidPublicKey: vi.fn(async () => 'key'),
  subscribeToPush: vi.fn(async () => ({ endpoint: 'https://push.test/1' })),
  syncPushSubscription: vi.fn(async () => ({ ok: true, clientToken: 'token' })),
  patchPushLocation: vi.fn(async () => ({ ok: true })),
  unsubscribeFromPush: vi.fn(),
}));

import { syncPushSubscription, patchPushLocation } from '../utils/pushClient';
import { STORAGE_KEYS, _resetPersistStateForTests } from '../utils/alertPrefsStorage';
import AlertPreferencesWizard from '../components/Onboarding/AlertPreferencesWizard';
import AlertPreferencesPanel from '../components/Settings/AlertPreferencesPanel';
import { useAlertPreferences } from './useAlertPreferences';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const HOME = [32.1, 34.8];
const IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1';

let root;
let host;
let api;
let geo;

function Harness({ view }) {
  const hook = useAlertPreferences();
  useLayoutEffect(() => { api = hook; });
  if (view === 'wizard') return <AlertPreferencesWizard {...hook} onSkip={hook.skipOnboarding} />;
  if (view === 'panel') return <AlertPreferencesPanel {...hook} onClose={hook.closePreferencesPanel} />;
  return null;
}

const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(0); });
const wait = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

async function render(view) {
  await act(async () => root.render(<Harness view={view} />));
  await flush();
}

const byText = (text) =>
  [...host.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith(text));

async function click(target) {
  const el = typeof target === 'string' ? byText(target) : target;
  if (!el) throw new Error(`No button: ${target}`);
  await act(async () => el.click());
  await flush();
}

/** Set a control the way a browser does, so React sees the change. */
function change(el, value) {
  const proto = el.tagName === 'SELECT' ? HTMLSelectElement : HTMLInputElement;
  Object.getOwnPropertyDescriptor(proto.prototype, 'value').set.call(el, String(value));
  el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
}

const setRadius = (km) => act(async () => change(host.querySelector('#pref-radius-km'), km));
const setScope = (scope) => act(async () => change(host.querySelector('#pref-scope'), scope));

const sentToServer = () => syncPushSubscription.mock.calls.map(([body]) => body);
const lastSent = () => sentToServer().at(-1);

function savePrefs(ui) {
  localStorage.setItem(STORAGE_KEYS.UI, JSON.stringify(ui));
}

function allowNotifications(permission = 'granted') {
  vi.stubGlobal('Notification', { permission, requestPermission: vi.fn(async () => permission) });
}

const nearMe = {
  complete: true,
  wizardDismissed: true,
  geoPermission: 'granted',
  notifyPermission: 'granted',
  scope: 'radius',
  radiusKm: 10,
  location: HOME,
};

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  sessionStorage.clear();
  _resetPersistStateForTests();
  vi.clearAllMocks();
  syncPushSubscription.mockImplementation(async () => ({ ok: true, clientToken: 'token' }));
  vi.spyOn(console, 'warn').mockImplementation(() => {});

  geo = {
    result: HOME,
    watch: null,
    getCurrentPosition: (ok, fail) =>
      Array.isArray(geo.result)
        ? ok({ coords: { latitude: geo.result[0], longitude: geo.result[1] } })
        : fail({ code: geo.result, message: 'test' }),
    watchPosition: (ok, fail) => {
      geo.watch = { ok: ([latitude, longitude]) => ok({ coords: { latitude, longitude } }), fail };
      return 1;
    },
    clearWatch: () => {},
  };
  Object.defineProperty(navigator, 'geolocation', { value: geo, configurable: true });
  Object.defineProperty(navigator, 'serviceWorker', { value: new EventTarget(), configurable: true });

  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  delete navigator.geolocation;
  delete navigator.serviceWorker;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('location that could not be read', () => {
  beforeEach(() => allowNotifications('default'));

  it.each([
    ['denied', 1, 'Location is blocked'],
    ['unavailable', 2, 'could not find your location'],
    ['timeout', 3, 'took too long'],
  ])('should show %s in the wizard and keep every alert on', async (_name, code, text) => {
    geo.result = code;
    await render('wizard');
    await click('Not now');
    await click('Enable location');
    expect(host.textContent).toContain(text);
    expect(host.textContent).toContain('Your alert scope is All alerts.');

    await click('Continue with All alerts');
    expect(host.textContent).toContain(text);
    expect(host.querySelector('input[value=radius]').disabled).toBe(true);
    expect(host.querySelector('input[value=exact]').disabled).toBe(true);

    await click('Continue');
    expect(host.textContent).toContain('Location: Off');
    await click('Save preferences');
    expect(api.prefs).toMatchObject({ scope: 'all', geoPermission: 'denied', complete: true });
  });

  it('should say so when the browser has no geolocation', async () => {
    delete navigator.geolocation;
    await render('wizard');
    await click('Not now');
    await click('Enable location');
    expect(host.textContent).toContain('does not support location');
    expect(byText('Try again')).toBeUndefined();
  });

  it('should let the person retry in the wizard and then pick Near me', async () => {
    geo.result = 1;
    await render('wizard');
    await click('Not now');
    await click('Enable location');
    geo.result = HOME;
    await click('Try again');
    expect(host.querySelector('input[value=radius]').disabled).toBe(false);
    expect(host.querySelector('.alert-prefs-error')).toBeNull();
  });

  it('should save All alerts and say so when the location is lost at the last step', async () => {
    allowNotifications();
    savePrefs({ notifyPermission: 'granted', geoPermission: 'granted', scope: 'radius', radiusKm: 10 });
    geo.result = 2;
    await render('wizard');
    await click('Not now');
    await click('Skip for now');
    await click('Continue');
    await click('Save preferences');
    expect(host.textContent).toContain('your scope was saved as All alerts');
    expect(lastSent()).toMatchObject({ scope: 'all', location: null });
  });

  it('should show the failure in the panel, then allow Near me once location is granted', async () => {
    allowNotifications();
    savePrefs({ ...nearMe, geoPermission: 'denied', scope: 'all', location: null });
    geo.result = 1;
    await render('panel');
    await click(host.querySelector('#pref-geo'));
    expect(host.textContent).toContain('Location is blocked');
    expect(host.querySelector('#pref-geo').getAttribute('aria-checked')).toBe('false');

    geo.result = HOME;
    await click(host.querySelector('#pref-geo'));
    expect(host.textContent).not.toContain('Location is blocked');
    await setScope('radius');
    await flush();
    expect(api.prefs.scope).toBe('radius');
    expect(lastSent()).toMatchObject({ scope: 'radius', location: HOME });
  });

  it('should go back to All alerts, on screen and on the server, when location is turned off', async () => {
    allowNotifications();
    savePrefs(nearMe);
    await render('panel');
    await click(host.querySelector('#pref-geo'));
    expect(host.textContent).toContain('your alert scope is now All alerts');
    expect(host.querySelector('#pref-scope').value).toBe('all');
    expect(lastSent()).toMatchObject({ scope: 'all', location: null });
  });

  it('should go back to All alerts when permission is withdrawn later', async () => {
    allowNotifications();
    savePrefs(nearMe);
    await render('panel');
    await act(async () => geo.watch.fail({ code: 3 }));
    expect(api.prefs.scope).toBe('radius');
    await act(async () => geo.watch.fail({ code: 1 }));
    await flush();
    expect(api.prefs.scope).toBe('all');
    expect(lastSent()).toMatchObject({ scope: 'all', location: null });
  });

  it('should repair a saved Near me scope that has no location access', async () => {
    allowNotifications();
    savePrefs({ ...nearMe, geoPermission: 'denied', location: null });
    sessionStorage.setItem(
      STORAGE_KEYS.PUSH,
      JSON.stringify({ pushEndpoint: 'https://push.test/1', pushClientToken: 'token' }),
    );
    await render(null);
    expect(api.prefs.scope).toBe('all');
    expect(lastSent()).toMatchObject({ scope: 'all' });
  });

  it('should push every alert until the first position arrives, then the chosen scope', async () => {
    allowNotifications();
    savePrefs({ ...nearMe, location: null });
    await render(null);
    expect(lastSent()).toMatchObject({ scope: 'all', location: null });
    await act(async () => geo.watch.ok(HOME));
    await flush();
    expect(lastSent()).toMatchObject({ scope: 'radius', location: HOME });
    expect(patchPushLocation).not.toHaveBeenCalled();
  });
});

describe('scope and radius changes', () => {
  beforeEach(async () => {
    allowNotifications();
    savePrefs(nearMe);
    await render('panel');
    syncPushSubscription.mockClear();
  });

  it('should send the new scope, not the one before it', async () => {
    await setScope('exact');
    await flush();
    expect(sentToServer().map((b) => b.scope)).toEqual(['exact']);
    expect(api.prefs.scope).toBe('exact');
    expect(host.querySelector('#pref-scope').value).toBe('exact');
  });

  it('should send only the last radius of a fast drag', async () => {
    for (const km of [12, 17, 23, 28]) {
      await setRadius(km);
      await wait(50);
    }
    expect(syncPushSubscription).not.toHaveBeenCalled();
    expect(api.prefs.radiusKm).toBe(28);
    await wait(500);
    expect(sentToServer().map((b) => b.radiusKm)).toEqual([28]);
    expect(api.prefs.radiusKm).toBe(28);
  });

  it('should send the radius at once when the slider is released', async () => {
    await setRadius(25);
    await act(async () =>
      host.querySelector('#pref-radius-km').dispatchEvent(new Event('pointerup', { bubbles: true })),
    );
    await flush();
    expect(sentToServer().map((b) => b.radiusKm)).toEqual([25]);
    await wait(1000);
    expect(syncPushSubscription).toHaveBeenCalledTimes(1);
  });

  it('should not drop the last radius when the panel is closed', async () => {
    await setRadius(21);
    await click(host.querySelector('.alert-prefs-close'));
    expect(lastSent()).toMatchObject({ radiusKm: 21 });
  });

  it('should not drop the last radius when the panel is unmounted', async () => {
    await setRadius(22);
    await render(null);
    expect(lastSent()).toMatchObject({ radiusKm: 22 });
  });

  it('should send both when radius and scope change one right after the other', async () => {
    await act(async () => {
      change(host.querySelector('#pref-radius-km'), 19);
      change(host.querySelector('#pref-scope'), 'exact');
    });
    await flush();
    expect(lastSent()).toMatchObject({ scope: 'exact', radiusKm: 19 });
    await wait(1000);
    expect(lastSent()).toMatchObject({ scope: 'exact', radiusKm: 19 });
    expect(api.prefs).toMatchObject({ scope: 'exact', radiusKm: 19 });
  });

  it('should keep a choice made while an earlier one is still being sent', async () => {
    const replies = [];
    syncPushSubscription.mockImplementation(
      () => new Promise((resolve) => replies.push(() => resolve({ ok: true, clientToken: 'token' }))),
    );
    await setScope('exact');
    await flush();
    await setScope('all');
    await flush();
    // One request at a time, so the older one cannot arrive last.
    expect(replies).toHaveLength(1);
    while (replies.length) {
      replies.shift()();
      await flush();
    }
    expect(lastSent().scope).toBe('all');
    expect(api.prefs.scope).toBe('all');
  });

  it('should say when the server was not updated and offer a retry', async () => {
    syncPushSubscription.mockRejectedValueOnce(new Error('offline'));
    await setScope('all');
    await flush();
    expect(host.textContent).toContain('Background alerts were not updated');
    await click('Try again');
    expect(lastSent().scope).toBe('all');
    expect(host.textContent).not.toContain('Background alerts were not updated');
  });
});

describe('iPhone without notification support', () => {
  beforeEach(() => {
    vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(IPHONE);
  });

  it('should show the Home Screen instruction in the wizard', async () => {
    await render('wizard');
    expect(host.textContent).toContain('iOS 16.4 or later');
    expect(host.textContent).toContain('Open this page in Safari');
    expect(host.textContent).toContain('Add to Home Screen');
    expect(byText('Enable notifications')).toBeUndefined();
    await click('Continue without notifications');
    expect(host.textContent).toContain('Your location');
  });

  it('should not record a refusal, and clear one recorded earlier', async () => {
    savePrefs({ notifyPermission: 'denied', wizardDismissed: true });
    await render('panel');
    expect(api.prefs.notifyPermission).toBe('default');
    expect(host.textContent).toContain('Add to Home Screen');
    expect(host.textContent).not.toContain('Blocked in browser settings');
    await act(async () => api.requestNotificationPermission());
    expect(api.prefs.notifyPermission).toBe('default');
  });

  it('should let the installed app turn notifications on from the panel', async () => {
    savePrefs({ notifyPermission: 'denied', wizardDismissed: true });
    allowNotifications('default');
    Notification.requestPermission = vi.fn(async () => 'granted');
    await render('panel');
    expect(host.textContent).not.toContain('Add to Home Screen');
    await click(host.querySelector('#pref-notify'));
    expect(api.prefs.notifyPermission).toBe('granted');
    expect(lastSent()).toMatchObject({ scope: 'all' });
  });
});
