/** The whole dashboard (without the map) fed by a fake WebSocket. */
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { HelmetProvider } from 'react-helmet-async';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// jsdom is set up by hand: the jsdom test environment cannot resolve the leaflet icon aliases.
await vi.hoisted(async () => {
  const { JSDOM } = await import('jsdom');
  const { window } = new JSDOM('<body></body>', { url: 'http://localhost/', pretendToBeVisual: true });
  globalThis.window = window;
  [
    'document', 'navigator', 'localStorage', 'sessionStorage', 'Event', 'Node', 'Element',
    'HTMLElement', 'SVGElement', 'MutationObserver', 'getComputedStyle',
  ].forEach((name) => {
    Object.defineProperty(globalThis, name, { value: window[name], configurable: true, writable: true });
  });
});

vi.mock('./components/Map/MapViewer', () => ({ default: () => null }));

const sockets = [];

class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSED = 3;
  readyState = 0;
  constructor() { sockets.push(this); }
  close() { this.readyState = 3; }
  open() { this.readyState = 1; this.onopen(); }
  drop() { this.readyState = 3; this.onclose(); }
  receive(message) { this.onmessage({ data: JSON.stringify(message) }); }
}

const ALERT = {
  id: 'a1',
  title: 'Missiles',
  category: 'missiles',
  time: '2027-01-02T12:00:00',
  all_cities: [{ name: 'Sderot', area: 'Gaza Envelope', coords: [31.5, 34.6] }],
  clusters: [{ cities: ['Sderot'] }],
};
const list = (...events) => ({ type: 'multi_alert', events });
const health = (status = 'OPERATIONAL') => ({ type: 'health_status', status, upstream_source: 'LIVE' });

let root;
const text = () => document.body.textContent;
const banner = () => document.querySelector('[role="alert"]');
const counts = () => [...document.querySelectorAll('.stat-item .value')].map((e) => e.textContent);
const socket = () => sockets[sockets.length - 1];
const receive = (...messages) => act(async () => messages.forEach((m) => socket().receive(m)));
const wait = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

const expectWarning = () => {
  expect(banner()?.textContent).toContain('NO LIVE DATA');
  expect(text()).not.toContain('MONITORING AIRSPACE');
};

async function connect(...messages) {
  await act(async () => socket().open());
  await receive(...messages);
}

beforeEach(async () => {
  vi.useFakeTimers({ now: Date.UTC(2027, 0, 2, 12, 0, 0) });
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  globalThis.React = React; // vitest compiles JSX to React.createElement
  globalThis.__APP_VERSION__ = 'test';
  sockets.length = 0;
  localStorage.setItem('iron_sight_prefs_ui', JSON.stringify({ wizardDismissed: true }));
  vi.stubGlobal('WebSocket', FakeWebSocket);
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [], has_more: false }) })));
  vi.stubGlobal('Audio', class { play() { return Promise.resolve(); } pause() {} addEventListener() {} });
  window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
  const host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  const { default: App } = await import('./App');
  await act(async () => root.render(<HelmetProvider><App /></HelmetProvider>));
});

afterEach(async () => {
  await act(async () => root.unmount());
  document.body.innerHTML = '';
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('no live data on screen', () => {
  it('normal quiet state shows no warning', async () => {
    await connect(list(), health());
    expect(text()).toContain('MONITORING AIRSPACE');
    expect(counts()).toEqual(['0', '0', '0']);
    expect(banner()).toBeNull();
  });

  it('start-up is neutral, then warns if no health_status arrives', async () => {
    await connect(list());
    expect(text()).not.toContain('MONITORING AIRSPACE');
    expect(counts()).toEqual(['–', '–', '–']);
    expect(banner()).toBeNull();
    await wait(15_100);
    expectWarning();
  });

  it('warns when the socket is closed', async () => {
    await connect(list(), health());
    await act(async () => socket().drop());
    expectWarning();
    expect(text()).toContain('Last update 02.01 | 14:00:00');
    expect(counts()).toEqual(['–', '–', '–']);
  });

  it('warns when health is DEGRADED and recovers on OPERATIONAL', async () => {
    await connect(list(), health('DEGRADED'));
    expectWarning();
    await receive(health());
    expect(banner()).toBeNull();
  });

  it('warns when the heartbeat is silent for 15 s on an open socket', async () => {
    await connect(list(), health());
    await wait(14_000);
    expect(banner()).toBeNull();
    await wait(1_100);
    expectWarning();
  });

  it('is correct as soon as a phone wakes up, before any timer runs', async () => {
    await connect(list(), health());
    vi.setSystemTime(Date.now() + 3_600_000);
    await act(async () => document.dispatchEvent(new Event('visibilitychange')));
    expectWarning();
  });

  it('keeps the alerts on screen together with the warning', async () => {
    await connect(list(ALERT), health());
    await wait(15_100);
    expectWarning();
    expect(text()).toContain('Sderot');
    expect(counts()).toEqual(['1', '1', '1']);
  });
});

describe('reconnect', () => {
  async function dropAndReconnect() {
    await connect(list(ALERT), health());
    await act(async () => socket().drop());
    expect(text()).toContain('Sderot');
    await wait(5_000);
    expect(sockets.length).toBeGreaterThan(1);
  }

  it('clears an alert that ended while the client was away', async () => {
    await dropAndReconnect();
    await connect(list(), health());
    expect(text()).not.toContain('Sderot');
    expect(text()).toContain('MONITORING AIRSPACE');
  });

  it('keeps the alert and the warning while the server itself has no source', async () => {
    await dropAndReconnect();
    await connect(list(), health('DEGRADED'));
    expect(text()).toContain('Sderot');
    expectWarning();
  });

  it('removes an old alert that is missing from a non-empty first list', async () => {
    await dropAndReconnect();
    await connect(list({ ...ALERT, id: 'b2', is_simulation: true, all_cities: [{ name: 'Haifa', area: 'North' }] }));
    expect(text()).not.toContain('Sderot');
    expect(text()).toContain('Haifa');
  });
});
