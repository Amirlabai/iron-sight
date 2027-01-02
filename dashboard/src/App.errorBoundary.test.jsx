/** One part of the dashboard breaks during a live alert: the other parts stay. Phone layout. */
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

const { broken, breakable } = vi.hoisted(() => {
  /** Names of the parts that throw while rendering. */
  const names = new Set();
  return {
    broken: names,
    breakable: (name) => async (importOriginal) => {
      const { default: Real } = await importOriginal();
      return {
        default: (props) => {
          if (names.has(name)) throw new Error(name);
          return <Real {...props} />;
        },
      };
    },
  };
});

vi.mock('./components/Map/MapViewer', () => ({
  default: () => {
    if (broken.has('map')) throw new Error('map');
    return 'THE MAP';
  },
}));
vi.mock('./components/Header/TacticalClock', () => ({
  default: () => {
    if (broken.has('top bar')) throw new Error('top bar');
    return null;
  },
}));
vi.mock('./components/Sidebar/Sidebar', breakable('alert list'));
vi.mock('./components/LiveData/LiveAlertLine', breakable('live alert line'));
vi.mock('./components/Onboarding/AlertPreferencesWizard', breakable('alert setup'));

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
  time: '2027-01-02T13:57:00',
  all_cities: [{ name: 'Sderot', area: 'Gaza Envelope', coords: [31.5, 34.6] }],
  clusters: [],
};
const HEALTH = { type: 'health_status', status: 'OPERATIONAL', upstream_source: 'LIVE' };

let root;
let played;
const text = (selector) => document.querySelector(selector)?.textContent ?? '';
const shown = {
  map: () => text('#main-content').includes('THE MAP'),
  'alert list': () => text('.sidebar').includes('GAZA SALVO'),
  'live alert line': () => text('.live-alert-line').includes('GAZA SALVO'),
  'top bar': () => Boolean(document.querySelector('.header-bar')),
};
const strips = () => [...document.querySelectorAll('.no-data-banner')].map((e) => e.textContent).join(' ');
const receive = (...messages) => act(async () => messages.forEach((m) => sockets.at(-1).receive(m)));
const alerts = (...events) => ({ type: 'multi_alert', events });

async function openPage(prefs = { wizardDismissed: true }) {
  localStorage.setItem('iron_sight_prefs_ui', JSON.stringify(prefs));
  root = createRoot(document.body.appendChild(document.createElement('div')));
  const { default: App } = await import('./App');
  await act(async () => root.render(<HelmetProvider><App /></HelmetProvider>));
  await act(async () => sockets.at(-1).open());
  await receive(alerts(), { type: 'history_sync', data: [], has_more: false }, HEALTH);
}

beforeEach(() => {
  vi.useFakeTimers({ now: Date.UTC(2027, 0, 2, 12, 0, 0) });
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  globalThis.React = React; // vitest compiles JSX to React.createElement
  globalThis.__APP_VERSION__ = 'test';
  sockets.length = 0;
  played = 0;
  resetWsFailStreak();
  sessionStorage.clear();
  localStorage.clear();
  localStorage.setItem('iron-sight-cookie-consent', 'essential');
  vi.stubGlobal('WebSocket', FakeWebSocket);
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [], has_more: false }) })));
  vi.stubGlobal('Audio', class { play() { played += 1; return Promise.resolve(); } pause() {} });
  vi.spyOn(console, 'error').mockImplementation(() => {});
  window.Element.prototype.scrollTo = () => {};
  window.matchMedia = (query) => ({ matches: query.includes('max-width: 1024px'), addEventListener() {}, removeEventListener() {} });
});

afterEach(async () => {
  await act(async () => root.unmount());
  broken.clear();
  document.body.innerHTML = '';
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('one part breaks during a live alert', () => {
  it.each(Object.keys(shown))('%s: the other parts stay and the strip names it', async (name) => {
    await openPage();
    expect(strips()).toBe('');
    broken.add(name);
    await receive(alerts({ ...ALERT, id: `broken-${name}` }));
    const expected = Object.fromEntries(Object.keys(shown).map((part) => [part, part !== name]));
    expect(Object.fromEntries(Object.entries(shown).map(([part, isShown]) => [part, isShown()]))).toEqual(expected);
    expect(strips()).toContain(`Not working: ${name}`);
    expect(text('#main-content').includes('Alerts are not drawn here')).toBe(name === 'map');
  });

  it('the connection and the sound go on, and the no live data strip still shows', async () => {
    await openPage();
    broken.add('map').add('top bar');
    await receive(alerts(ALERT));
    vi.setSystemTime(Date.now() + 10_000);
    const before = played;
    await receive(alerts(ALERT, { ...ALERT, id: 'a2', title: 'Lebanon Salvo' }));
    expect(played).toBe(before + 1);
    expect(text('.sidebar')).toContain('LEBANON SALVO');
    await act(async () => sockets.at(-1).drop());
    expect(strips()).toContain('NO LIVE DATA');
    expect(strips()).toContain('Not working: top bar, map');
  });

  const ODD = { ...ALERT, id: 'odd', title: { he: 'x' } }; // an object as title breaks the list
  const openSheet = () => act(async () => document.querySelector('.live-alert-line').click());

  it('the alert list comes back with the next good alert', async () => {
    await openPage();
    await receive(alerts(ODD));
    expect(strips()).toContain('Not working: alert list');
    await receive(alerts());
    expect(strips()).toBe('');
    await receive(alerts({ ...ALERT, id: 'good' }));
    expect(shown['alert list']()).toBe(true);
    expect(strips()).toBe('');
  });

  it('the map comes back with the next list of alerts', async () => {
    await openPage();
    broken.add('map');
    await receive(alerts(ALERT));
    expect(shown.map()).toBe(false);
    broken.delete('map');
    await receive(alerts(ALERT));
    expect(shown.map()).toBe(true);
    expect(strips()).toBe('');
  });

  it('a list that keeps failing is tried once per update', async () => {
    await openPage();
    await receive(alerts(ODD));
    const caught = () => console.error.mock.calls.filter(([m]) => m === 'UI_PART_STOPPED: alert list').length;
    const before = caught();
    await receive(alerts(ODD));
    expect(caught()).toBe(before + 1);
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(caught()).toBe(before + 1);
    expect(strips()).toContain('Not working: alert list');
  });

  it('a tap on the live alert line with a stopped list says what happened', async () => {
    await openPage();
    await receive(alerts(ODD));
    expect(document.querySelector('.sidebar')).toBeNull();
    await openSheet();
    expect(text('.sidebar')).toContain('ALERT LIST STOPPEDAlerts may be missing');
    expect(document.querySelector('.sidebar button').textContent).toBe('RELOAD');
  });

  it('a broken history row does not keep live alerts off the list', async () => {
    await openPage();
    await receive(alerts(ALERT), {
      type: 'history_sync', data: [{ ...ALERT, id: 'h1', category: 5 }], has_more: false,
    });
    await act(async () => document.querySelectorAll('.tab-btn')[1].click());
    expect(shown['alert list']()).toBe(true);
    expect(strips()).toBe('');
  });

  it('a broken setup wizard does not take the map away', async () => {
    broken.add('alert setup');
    await openPage({});
    expect(shown.map()).toBe(true);
    expect(strips()).toContain('Not working: alert setup');
  });
});
