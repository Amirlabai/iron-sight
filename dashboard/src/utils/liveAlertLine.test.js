import { describe, expect, it } from 'vitest';
import { describeLiveAlerts, eventStartMs, isWizardAllowed } from './liveAlertLine';

const NOW = Date.UTC(2027, 0, 2, 12, 0, 0); // 14:00 in Israel
const towns = (...names) => names.map((name) => ({ name }));
const salvo = { category: 'missiles', title: 'Gaza Salvo', time: '2027-01-02T13:57:00', all_cities: towns('A', 'B') };
const drone = {
  category: 'hostileAircraftIntrusion', title: 'Hostile Aircraft Intrusion',
  time: '2027-01-02T13:48:00', all_cities: towns('B', 'C', 'D'),
};
const warning = {
  category: 'newsFlash', title: 'Potential Threat Warning', time: '2027-01-02T13:59:30', all_cities: towns('E'),
};

describe('describeLiveAlerts', () => {
  it('says nothing only when there is no event', () => {
    expect(describeLiveAlerts([], NOW)).toBeNull();
    expect(describeLiveAlerts([{}], NOW)).toEqual({
      title: 'ALERT', category: undefined, detail: 'towns not listed | start time unknown',
    });
  });

  it('describes one alert', () => {
    expect(describeLiveAlerts([salvo], NOW)).toEqual({
      title: 'GAZA SALVO', category: 'missiles', detail: '2 towns | started 3 min ago',
    });
  });

  it('names every type, most dangerous first, in any input order', () => {
    const expected = {
      title: 'GAZA SALVO + HOSTILE AIRCRAFT INTRUSION + POTENTIAL THREAT WARNING',
      category: 'missiles',
      detail: '3 alerts | 5 towns | latest just now, first 12 min ago',
    };
    expect(describeLiveAlerts([warning, drone, salvo], NOW)).toEqual(expected);
    expect(describeLiveAlerts([salvo, warning, drone], NOW)).toEqual(expected);
  });

  it('ranks an unknown type above a warning', () => {
    expect(describeLiveAlerts([warning, { ...salvo, category: 'new', title: 'New' }], NOW).category).toBe('new');
  });

  it('names a repeated type once but counts both alerts', () => {
    const line = describeLiveAlerts([salvo, { ...salvo, all_cities: towns('X') }], NOW);
    expect(line.title).toBe('GAZA SALVO');
    expect(line.detail).toBe('2 alerts | 3 towns | started 3 min ago');
  });

  it('never counts too few towns', () => {
    const detail = (...events) => describeLiveAlerts(events, NOW).detail;
    // Names as plain text, entries without a name, and a list that is only in the clusters.
    expect(detail({ ...salvo, all_cities: ['A', 'B', 'C'] })).toContain('3 towns');
    expect(detail({ ...salvo, all_cities: [{}, {}] })).toContain('2 towns');
    expect(detail({ ...salvo, all_cities: undefined, clusters: [{ cities: ['A'] }, { cities: ['B'] }] })).toContain('2 towns');
    expect(detail(warning, { ...salvo, all_cities: [] })).toContain('1+ towns');
  });

  it('counts minutes from the event start and never below zero', () => {
    const at = (ms) => describeLiveAlerts([salvo], ms).detail;
    expect(at(NOW + 60_000)).toContain('started 4 min ago');
    expect(at(NOW + 87 * 60_000)).toContain('started 90 min ago');
    expect(at(NOW - 10 * 60_000)).toContain('started just now');
  });
});

describe('eventStartMs', () => {
  it('reads a time without offset as Israel time, in winter and in summer', () => {
    expect(eventStartMs('2027-01-02T14:00:00')).toBe(NOW);
    expect(eventStartMs('2027-01-02 14:00:00')).toBe(NOW);
    expect(eventStartMs('2027-07-02T14:00:00')).toBe(Date.UTC(2027, 6, 2, 11));
    // The night of the change to summer time (26.03.2027, 02:00).
    expect(eventStartMs('2027-03-26T01:30:00')).toBe(Date.UTC(2027, 2, 25, 23, 30));
    expect(eventStartMs('2027-03-26T03:30:00')).toBe(Date.UTC(2027, 2, 26, 0, 30));
  });

  it('uses the offset when there is one and returns null for no time', () => {
    expect(eventStartMs('2027-01-02T14:00:00.123456+02:00')).toBe(NOW + 123);
    expect(eventStartMs('2027-01-02T12:00:00Z')).toBe(NOW);
    expect(eventStartMs('bad')).toBeNull();
    expect(eventStartMs(undefined)).toBeNull();
  });
});

describe('isWizardAllowed', () => {
  it('waits for any live event, also an early warning', () => {
    expect(isWizardAllowed([])).toBe(true);
    expect(isWizardAllowed([warning])).toBe(false);
    expect(isWizardAllowed([salvo])).toBe(false);
  });
});
