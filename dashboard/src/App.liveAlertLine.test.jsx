/** The live alert line and the setup wizard on a phone: the whole dashboard (without the map) fed by a fake WebSocket. */
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { HelmetProvider } from 'react-helmet-async';
import { resetWsFailStreak } from './utils/wsReconnect';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// jsdom is set up by hand: the jsdom test environment cannot resolve the leaflet icon aliases.
await vi.hoisted(async () => {
  const { JSDOM } = await import('jsdom');
  const { window } = new JSDOM('<body></body>', { url: 'http://localhost/', pretendToBeVisual: true });
  globalThis.window = window;
  [
    'document', 'navigator', 'localStorage', 'sessionStorage', 'Event', 'Node', 'Element',
    'HTMLElement', 'SVGElement', 'MutationObserver', 'getComputedStyle',
    'requestAnimationFrame', 'cancelAnimationFrame',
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
  title: 'Gaza Salvo',
  category: 'missiles',
  time: '2027-01-02T13:57:00', // Israel time, 3 minutes before the test clock
  all_cities: [{ name: 'Sderot', area: 'Gaza Envelope', coords: [31.5, 34.6] }],
  clusters: [{ cities: ['Sderot'] }],
};
const DRONE = {
  ...ALERT,
  id: 'b1',
  title: 'Hostile Aircraft Intrusion',
  category: 'hostileAircraftIntrusion',
  time: '2027-01-02T13:50:00',
  all_cities: [{ name: 'Metula', area: 'North' }, { name: 'Margaliot', area: 'North' }],
};
const HISTORY = { type: 'history_sync', data: [{ ...ALERT, id: 'h1' }], has_more: false };
const list = (...events) => ({ type: 'multi_alert', events });
const health = (status = 'OPERATIONAL') => ({ type: 'health_status', status, upstream_source: 'LIVE' });

let root;
let isPhone;
const line = () => document.querySelector('.live-alert-line');
const wizard = () => {
  const dialog = document.querySelector('[aria-labelledby="alert-prefs-title"]');
  return dialog && !dialog.closest('[hidden]') ? dialog : null;
};
const button = (label) => [...document.querySelectorAll('button')]
  .find((b) => b.textContent.trim() === label || b.getAttribute('aria-label') === label);
const click = (element) => act(async () => element.click());
const sheetOpen = () => Boolean(document.querySelector('.sidebar-expanded'));
const socket = () => sockets[sockets.length - 1];
const receive = (...messages) => act(async () => messages.forEach((m) => socket().receive(m)));
const wait = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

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
  resetWsFailStreak();
  sessionStorage.clear();
  localStorage.clear();
  vi.stubGlobal('WebSocket', FakeWebSocket);
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [], has_more: false }) })));
  vi.stubGlobal('Audio', class { play() { return Promise.resolve(); } pause() {} addEventListener() {} });
  window.Element.prototype.scrollTo = () => {};
  window.matchMedia = (query) => ({ matches: isPhone && query.includes('max-width: 1024px'), addEventListener() {}, removeEventListener() {} });
});

async function openPage({ firstVisit = false, phone = true } = {}) {
  isPhone = phone;
  if (!firstVisit) {
    localStorage.setItem('iron-sight-cookie-consent', 'essential');
    localStorage.setItem('iron_sight_prefs_ui', JSON.stringify({ wizardDismissed: true }));
  }
  const host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  const { default: App } = await import('./App');
  await act(async () => root.render(<HelmetProvider><App /></HelmetProvider>));
}

afterEach(async () => {
  await act(async () => root.unmount());
  document.body.innerHTML = '';
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('live alert line', () => {
  it('appears and disappears with the live events', async () => {
    await openPage();
    await connect(list(), HISTORY, health());
    expect(line()).toBeNull();
    await receive(list(ALERT));
    expect(line().textContent).toContain('GAZA SALVO');
    expect(line().textContent).toContain('1 town | 13:57 (3 min ago)');
    await receive(list(ALERT, DRONE));
    expect(line().textContent).toContain('GAZA SALVO + HOSTILE AIRCRAFT INTRUSION');
    expect(line().textContent).toContain('2 alerts | 3 towns');
    await receive(list(DRONE));
    expect(line().textContent).not.toContain('GAZA SALVO');
    await receive(list());
    expect(line()).toBeNull();
  });

  it('keeps counting the minutes and is not a live region', async () => {
    await openPage();
    await connect(list(ALERT), HISTORY, health());
    await wait(4 * 60_000);
    expect(line().textContent).toContain('13:57 (7 min ago)');
    expect(line().closest('[aria-live], [role="status"], [role="alert"]')).toBeNull();
    // A phone that slept for 10 minutes: right at once, before any timer runs.
    vi.setSystemTime(Date.now() + 10 * 60_000);
    await act(async () => document.dispatchEvent(new Event('visibilitychange')));
    expect(line().textContent).toContain('13:57 (17 min ago)');
  });

  it('stays when the data is stale, and says so', async () => {
    await openPage();
    await connect(list(ALERT), HISTORY, health());
    expect(line().textContent).not.toContain('NOT LIVE');
    await wait(15_100);
    expect(document.querySelector('.no-data-banner')).not.toBeNull();
    expect(line().textContent).toContain('GAZA SALVO');
    expect(line().textContent).toContain('NOT LIVE');
    expect(line().getAttribute('aria-label')).toContain('Not live');
  });

  it('a tap leaves the archive view and opens the sheet with the live alert and its counters', async () => {
    await openPage();
    const old = { ...ALERT, id: 'h1', clusters: [{ cities: ['A', 'B', 'C', 'D'] }] };
    await connect(list(ALERT), { ...HISTORY, data: [old] }, health());
    await click(button('HISTORY'));
    await wait(1_000);
    await click(document.querySelector('.history-card-header'));
    expect(document.querySelector('.version-badge').textContent).toBe('ARCHIVE');
    expect(sheetOpen()).toBe(false);
    expect(line().tagName).toBe('BUTTON');
    await click(line());
    await wait(1_000);
    expect(sheetOpen()).toBe(true);
    expect(document.querySelector('.version-badge').textContent).toBe('test');
    expect(document.querySelector('.alerts-list').textContent).toContain('Sderot');
    expect([...document.querySelectorAll('.stat-item .value')].map((e) => e.textContent)).toEqual(['1', '1', '1']);
    expect(line()).not.toBeNull();
  });

  it('is not shown on a desktop screen', async () => {
    await openPage({ phone: false });
    await connect(list(ALERT), HISTORY, health());
    expect(line()).toBeNull();
  });
});

describe('simulation', () => {
  it('is marked on the line, a real alert next to it is not', async () => {
    await openPage();
    await connect(list({ ...ALERT, is_simulation: true }), HISTORY, health());
    expect(line().querySelector('.live-alert-line__title').textContent).toBe('GAZA SALVO (SIMULATION EXERCISE)');
    await receive(list({ ...ALERT, is_simulation: true }, DRONE));
    expect(line().querySelector('.live-alert-line__title').textContent)
      .toBe('HOSTILE AIRCRAFT INTRUSION + GAZA SALVO (SIMULATION EXERCISE)');
  });
});

describe('windows that cover the map', () => {
  it('the wizard is not opened during an alert and opens after it', async () => {
    await openPage({ firstVisit: true });
    await connect(list(ALERT), HISTORY, health());
    await wait(5_000);
    expect(document.querySelector('.alert-prefs-modal')).toBeNull();
    expect(line()).not.toBeNull();
    await receive(list());
    expect(wizard()).not.toBeNull();
  });

  it('the cookie notice waits for the end of the alert on a phone, not on desktop', async () => {
    const notice = () => document.querySelector('.cookie-notice');
    await openPage({ firstVisit: true });
    await connect(list(ALERT), HISTORY, health());
    expect(notice()).toBeNull();
    await receive(list());
    expect(notice()).not.toBeNull();
    await receive(list(ALERT));
    expect(notice()).toBeNull();
    expect(localStorage.getItem('iron-sight-cookie-consent')).toBeNull();
    await act(async () => root.unmount());

    await openPage({ firstVisit: true, phone: false });
    await connect(list(ALERT), HISTORY, health());
    expect(notice()).not.toBeNull();
  });

  it('the wizard does not cover an open sheet when the alert ends', async () => {
    await openPage({ firstVisit: true });
    await connect(list(ALERT), HISTORY, health());
    await click(line());
    await receive(list());
    await wait(1_000);
    expect(sheetOpen()).toBe(true);
    expect(wizard()).toBeNull();
  });

  it('an open wizard steps aside for an alert and comes back at the same step', async () => {
    await openPage({ firstVisit: true });
    await connect(list(), HISTORY, health());
    await click(button('Not now'));
    expect(wizard().textContent).toContain('Your location');
    await receive(list(ALERT));
    expect(wizard()).toBeNull();
    // Escape must not dismiss a wizard that nobody can see.
    await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape' })));
    await receive(list());
    expect(wizard().textContent).toContain('Your location');
  });

  it('a wizard that is done does not open after an alert', async () => {
    await openPage();
    await connect(list(ALERT), HISTORY, health());
    await receive(list());
    expect(wizard()).toBeNull();
  });

  it('settings opened on purpose stay open; a tap on the line sets them aside with the typed text', async () => {
    const panel = () => document.querySelector('.alert-prefs-panel');
    const panelShown = () => Boolean(panel()) && !panel().closest('[hidden]');
    const openSettings = async () => {
      await click(button('Settings menu'));
      await click(document.querySelector('[role="menuitem"]'));
    };
    await openPage();
    await connect(list(), HISTORY, health());
    await openSettings();
    const input = panel().querySelector('.alert-prefs-panel__zoom-input');
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(input, '11');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await receive(list(ALERT));
    expect(panelShown()).toBe(true);
    await click(line());
    expect(sheetOpen()).toBe(true);
    expect(panelShown()).toBe(false);
    // Escape must not close settings that nobody can see.
    await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape' })));
    expect(panel()).not.toBeNull();
    await openSettings();
    expect(panelShown()).toBe(true);
    expect(panel().querySelector('.alert-prefs-panel__zoom-input').value).toBe('11');
  });
});
