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
    const onStopped = vi.fn();
    function Sibling() {
      React.useEffect(() => unmounted, []);
      return <p>alert list</p>;
    }
    const page = (map) => (
      <>
        <ErrorBoundary name="map" fallback={<MapStoppedNotice />} onStopped={onStopped}>{map}</ErrorBoundary>
        <Sibling />
      </>
    );
    await render(page(<p>map</p>));
    await render(page(<Broken />));
    expect(host.textContent).toContain('Alerts are not drawn here');
    expect(host.textContent).toContain('alert list');
    expect(unmounted).not.toHaveBeenCalled();
    expect(onStopped).toHaveBeenCalledExactlyOnceWith('map');
    expect(errors.mock.calls.some(([m, e]) => m === 'UI_PART_STOPPED: map' && e.message === 'bad data')).toBe(true);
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
