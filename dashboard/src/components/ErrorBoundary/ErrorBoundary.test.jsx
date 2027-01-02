// @vitest-environment jsdom
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ErrorBoundary from './ErrorBoundary';
import { AppStoppedScreen, MapStoppedNotice, PartsStoppedBanner } from './ErrorNotices';

const Broken = () => { throw new Error('bad data'); };

let root;
let host;
let errors;
const render = (ui) => act(async () => root.render(ui));

beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  globalThis.React = React; // vitest compiles JSX to React.createElement
  errors = vi.spyOn(console, 'error').mockImplementation(() => {});
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  document.body.innerHTML = '';
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('ErrorBoundary', () => {
  it('shows its children while nothing is wrong', async () => {
    await render(<ErrorBoundary name="map" fallback="stopped"><p>map</p></ErrorBoundary>);
    expect(host.textContent).toBe('map');
  });

  it('replaces only the broken part, keeps the sibling mounted and logs the error', async () => {
    const unmounted = vi.fn();
    const onStoppedChange = vi.fn();
    function Sibling() {
      React.useEffect(() => unmounted, []);
      return <p>alert list</p>;
    }
    const page = (map) => (
      <>
        <ErrorBoundary name="map" fallback={<MapStoppedNotice />} onStoppedChange={onStoppedChange}>{map}</ErrorBoundary>
        <Sibling />
      </>
    );
    await render(page(<p>map</p>));
    await render(page(<Broken />));
    expect(host.textContent).toContain('Alerts are not drawn here');
    expect(host.textContent).toContain('alert list');
    expect(unmounted).not.toHaveBeenCalled();
    expect(onStoppedChange).toHaveBeenCalledExactlyOnceWith('map', true);
    expect(errors.mock.calls.some(([m, e]) => m === 'UI_PART_STOPPED: map' && e.message === 'bad data')).toBe(true);
  });

  it('tries again once per change of a reset key, without a loop, and reports when it is back', async () => {
    const onStoppedChange = vi.fn();
    const tries = vi.fn();
    const Part = ({ bad }) => {
      tries();
      if (bad) throw new Error('bad data');
      return 'good';
    };
    const page = (key, bad) => (
      <ErrorBoundary name="list" fallback="stopped" resetKeys={[key]} onStoppedChange={onStoppedChange}>
        <Part bad={bad} />
      </ErrorBoundary>
    );
    await render(page(1, true));
    const perTry = tries.mock.calls.length; // React itself renders a broken part twice
    await render(page(1, true));
    expect(tries).toHaveBeenCalledTimes(perTry);
    await render(page(2, true));
    expect(tries).toHaveBeenCalledTimes(2 * perTry);
    expect(host.textContent).toBe('stopped');
    expect(onStoppedChange.mock.calls).toEqual([['list', true]]);
    await render(page(3, false));
    expect(host.textContent).toBe('good');
    expect(onStoppedChange.mock.calls).toEqual([['list', true], ['list', false]]);
  });

  it('a stopped part that is taken off the page no longer counts as stopped', async () => {
    const onStoppedChange = vi.fn();
    await render(<ErrorBoundary name="line" onStoppedChange={onStoppedChange}><Broken /></ErrorBoundary>);
    await render(null);
    expect(onStoppedChange.mock.calls).toEqual([['line', true], ['line', false]]);
  });
});

describe('error notices', () => {
  it('whole app down: says so without any provider, and reloads only on a tap', async () => {
    const reload = vi.fn();
    vi.stubGlobal('location', { reload });
    await render(<ErrorBoundary name="app" fallback={<AppStoppedScreen />}><Broken /></ErrorBoundary>);
    expect(host.querySelector('[role="alert"]').textContent).toContain('Alerts are not being shown');
    expect(reload).not.toHaveBeenCalled();
    await act(async () => host.querySelector('button').click());
    expect(reload).toHaveBeenCalledOnce();
  });

  it('the strip names the stopped parts and is absent when there are none', async () => {
    await render(<PartsStoppedBanner parts={[]} />);
    expect(host.innerHTML).toBe('');
    await render(<PartsStoppedBanner parts={['map', 'settings']} />);
    expect(host.textContent).toContain('Not working: map, settings');
    expect(host.textContent).toContain('Alerts may be missing until you reload');
    expect(host.querySelector('button').textContent).toBe('RELOAD');
  });
});
