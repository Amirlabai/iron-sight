/** An alert arrives while the page is in the background, as on Chrome for Android. */
import React, { act, useLayoutEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useTactical } from './TacticalContext';
import { TacticalProvider } from './TacticalProvider';

// jsdom is set up by hand: the jsdom test environment cannot resolve the leaflet icon aliases.
await vi.hoisted(async () => {
  const { JSDOM } = await import('jsdom');
  const { window } = new JSDOM('<body></body>', { url: 'http://localhost/' });
  globalThis.window = window;
  ['document', 'navigator', 'localStorage', 'sessionStorage'].forEach((name) => {
    Object.defineProperty(globalThis, name, { value: window[name], configurable: true, writable: true });
  });
});

const alertEvent = (id) => ({
  id,
  title: 'Missiles',
  category: 'missiles',
  time: '2027-01-02T12:00:00',
  all_cities: [{ name: 'Sderot', coords: [31.5, 34.6] }],
  clusters: [],
});

let tactical;
function AlertList() {
  const value = useTactical();
  useLayoutEffect(() => { tactical = value; });
  return value.liveEvents.map((e) => <p key={e.id}>{e.id}</p>);
}

let now = Date.UTC(2027, 0, 2, 12, 0, 0);
let root;
let socket;
let played;
let notificationCtor;
let show;

const mount = () => {
  root = createRoot(document.body.appendChild(document.createElement('div')));
  return act(async () => root.render(<TacticalProvider><AlertList /></TacticalProvider>));
};
const receiveEvents = (...events) => act(async () => {
  socket.onmessage({ data: JSON.stringify({ type: 'multi_alert', events }) });
});
const receiveAlerts = (...ids) => receiveEvents(...ids.map(alertEvent));
const setHidden = (hidden) => Object.defineProperty(document, 'hidden', { value: hidden, configurable: true });
const setWorker = (container) => Object.defineProperty(navigator, 'serviceWorker', {
  value: container, configurable: true,
});

beforeEach(async () => {
  vi.useFakeTimers({ now });
  now += 60_000; // the time of the last sound is kept between tests
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  globalThis.React = React;
  played = 0;
  vi.stubGlobal('WebSocket', class {
    static CONNECTING = 0;
    static OPEN = 1;
    readyState = 1;
    constructor() { socket = this; }
    close() {}
  });
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [] }) })));
  vi.stubGlobal('Audio', class { play() { played += 1; return Promise.resolve(); } pause() {} });
  notificationCtor = vi.fn(function Notification() { throw new TypeError('Illegal constructor'); });
  notificationCtor.permission = 'granted';
  vi.stubGlobal('Notification', notificationCtor);
  vi.spyOn(console, 'warn').mockImplementation(() => {});
  window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
  show = vi.fn(async () => {});
  setWorker({
    getRegistration: async () => ({ active: {}, showNotification: show }),
    ready: new Promise(() => {}),
    addEventListener() {},
    removeEventListener() {},
  });
  setHidden(true);
  localStorage.clear();
  await mount();
});

afterEach(async () => {
  await act(async () => root.unmount());
  document.body.innerHTML = '';
  delete navigator.serviceWorker;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

// Every test uses its own alert ids: an id that was sounded or shown once is not repeated.
describe('alert while the page is hidden', () => {
  it('keeps the app up and the sound on when the constructor throws', async () => {
    setWorker(undefined);
    await receiveAlerts('android-1');
    expect(document.body.textContent).toBe('android-1');
    expect(played).toBe(1);
    vi.setSystemTime(now + 10_000);
    await receiveAlerts('android-1', 'android-2');
    expect(document.body.textContent).toContain('android-2');
    expect(played).toBe(2);
    expect(notificationCtor).toHaveBeenCalledTimes(2);
  });

  it('shows one notification per alert through the service worker', async () => {
    await receiveAlerts('sw-1');
    await receiveAlerts('sw-1');
    expect(show).toHaveBeenCalledExactlyOnceWith('IRON SIGHT — Missiles', expect.objectContaining({
      body: 'Sderot', tag: 'sw-1',
    }));
    expect(notificationCtor).not.toHaveBeenCalled();
  });

  it('shows the alert list at once while the service worker does not answer', async () => {
    setWorker({ ...navigator.serviceWorker, getRegistration: () => new Promise(() => {}) });
    await receiveAlerts('slow-1');
    expect(document.body.textContent).toBe('slow-1');
    expect(played).toBe(1);
  });

  it('shows nothing when the page is visible or permission is missing', async () => {
    setHidden(false);
    await receiveAlerts('visible-1');
    setHidden(true);
    notificationCtor.permission = 'denied';
    await receiveAlerts('denied-1');
    expect(show).not.toHaveBeenCalled();
    expect(notificationCtor).not.toHaveBeenCalled();
  });

  it('shows nothing for an alert outside the chosen area', async () => {
    await act(async () => root.unmount());
    localStorage.setItem('iron_sight_prefs_ui', JSON.stringify({
      scope: 'radius', radiusKm: 10, geoPermission: 'granted', location: [33.2, 35.6],
    }));
    await mount();
    await receiveAlerts('far-1');
    expect(document.body.textContent).toBe('far-1');
    expect(show).not.toHaveBeenCalled();
  });

  it.each(['all', 'radius', 'exact'])('alerts for an event with unreadable coordinates, scope %s', async (scope) => {
    await act(async () => root.unmount());
    localStorage.setItem('iron_sight_prefs_ui', JSON.stringify({
      scope, radiusKm: 10, geoPermission: 'granted', location: [33.2, 35.6],
    }));
    await mount();
    await receiveEvents({
      ...alertEvent(`odd-${scope}`),
      all_cities: [{ name: 'Sderot', coords: ['x', 'y'] }],
      clusters: [{ hull: [['x', 'y'], [null, null], null], centroid: 'x' }],
      trajectories: [{ origin: 'Gaza', origin_coords: null, target_coords: ['x', 'y'] }],
    });
    expect(document.body.textContent).toBe(`odd-${scope}`);
    expect(played).toBe(1);
    expect(show).toHaveBeenCalledOnce();
  });
});

describe('malformed events do not stop the app', () => {
  it.each([
    ['a null cluster', { clusters: [null] }],
    ['clusters that are not a list', { clusters: 7 }],
    ['towns that are not a list', { clusters: [{ cities: 7 }] }],
  ])('%s', async (name, fields) => {
    await receiveEvents({ ...alertEvent(name), ...fields });
    expect(document.body.textContent).toBe(name);
    expect(played).toBe(1);
  });

  it('a null event next to a good one', async () => {
    await receiveEvents(null, alertEvent('beside-null'), null);
    expect(document.body.textContent).toBe('beside-null');
    expect(played).toBe(1);
  });

  it('counts only what is readable', async () => {
    await receiveEvents({ ...alertEvent('count-1'), clusters: [null, { cities: ['A', 'B'] }, { cities: 7 }] });
    expect([tactical.totalClusters, tactical.totalTargets]).toEqual([2, 2]);
  });

  const point = (n) => ({ cities: [{ name: `T${n}`, coords: [31 + n, 34] }], centroid: [31 + n, 34] });
  it.each([
    ['merged, a null point in an outline: shown unmerged', true, [{ ...point(1), hull: [null, [1, 2], [3, 4]] }], ['h1']],
    ['unmerged, a null cluster: live events', false, [null], ['live-history-0']],
    ['merged, a null cluster: live events', true, [null], ['live-history-1']],
  ])('timeframe view, %s', async (_, isMerged, clusters, expected) => {
    const liveId = `live-history-${Number(isMerged)}`;
    await receiveEvents(alertEvent(liveId));
    await act(async () => {
      socket.onmessage({ data: JSON.stringify({
        type: 'history_sync', data: [{ ...alertEvent('h1'), clusters }], has_more: false,
      }) });
    });
    await act(async () => {
      tactical.setMergeTimeFrameClusters(isMerged);
      tactical.setViewMode('timeframe');
    });
    expect(tactical.renderableEvents.map((e) => e.id)).toEqual(expected);
    expect(document.body.textContent).toBe(liveId);
  });
});
