import { describe, expect, it } from 'vitest';
import { describeLiveAlerts, eventTimeMs, isWizardAllowed } from './liveAlertLine';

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
      title: 'ALERT', category: undefined, detail: 'towns not listed | time unknown',
    });
  });

  it('describes one alert', () => {
    expect(describeLiveAlerts([salvo], NOW)).toEqual({
      title: 'GAZA SALVO', category: 'missiles', detail: '2 towns | 13:57 (3 min ago)',
    });
  });

  it('names every type, most dangerous first, in any input order', () => {
    const expected = {
      title: 'GAZA SALVO + HOSTILE AIRCRAFT INTRUSION + POTENTIAL THREAT WARNING',
      category: 'missiles',
      detail: '3 alerts | 5 towns | 13:59 (just now)',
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
    expect(line.detail).toBe('2 alerts | 3 towns | 13:57 (3 min ago)');
  });

  it('never counts too few towns', () => {
    const detail = (...events) => describeLiveAlerts(events, NOW).detail;
    // Names as plain text, entries without a name, and a list that is only in the clusters.
    expect(detail({ ...salvo, all_cities: ['A', 'B', 'C'] })).toContain('3 towns');
    expect(detail({ ...salvo, all_cities: [{}, {}] })).toContain('2 towns');
    expect(detail({ ...salvo, all_cities: undefined, clusters: [{ cities: ['A'] }, { cities: ['B'] }] })).toContain('2 towns');
    expect(detail(warning, { ...salvo, all_cities: [] })).toContain('1+ towns');
  });

  it('shows the event clock time and never claims a start, first or latest time', () => {
    const { detail } = describeLiveAlerts([drone, salvo], NOW);
    expect(detail).toBe('2 alerts | 4 towns | 13:57 (3 min ago)');
    expect(detail).not.toMatch(/start|first|latest/i);
    expect(describeLiveAlerts([{ ...salvo, time: '2027-01-02T11:57:00Z' }], NOW).detail).toContain('13:57 (3 min ago)');
  });

  it('drops the minutes when the phone clock is wrong, and keeps the clock time', () => {
    const at = (ms) => describeLiveAlerts([salvo], NOW + ms).detail;
    const MIN = 60_000;
    expect(at(MIN)).toBe('2 towns | 13:57 (4 min ago)');
    expect(at(-3.5 * MIN)).toBe('2 towns | 13:57 (just now)');
    expect(at(-5 * MIN)).toBe('2 towns | 13:57');
    expect(at(87 * MIN)).toBe('2 towns | 13:57 (90 min ago)');
    expect(at(4 * 60 * MIN)).toBe('2 towns | 13:57');
    expect(at(8 * 24 * 60 * MIN)).toBe('2 towns | 13:57');
  });

  it('marks a simulated alert, and only that', () => {
    const drill = { ...salvo, title: 'Iran Salvo', is_simulation: true, time: '2027-01-02T13:59:00' };
    expect(describeLiveAlerts([drill], NOW).title).toBe('IRAN SALVO (SIMULATION EXERCISE)');
    [undefined, false, null, 0, 'false'].forEach((flag) => {
      expect(describeLiveAlerts([{ ...salvo, is_simulation: flag }], NOW).title).toBe('GAZA SALVO');
    });
  });

  it('puts a real alert first and unmarked next to a simulated one', () => {
    const drill = { ...salvo, is_simulation: true, time: '2027-01-02T13:59:00' };
    // The simulated one is the more dangerous type and the newer one.
    expect(describeLiveAlerts([drill, drone], NOW)).toEqual({
      title: 'HOSTILE AIRCRAFT INTRUSION + GAZA SALVO (SIMULATION EXERCISE)',
      category: 'hostileAircraftIntrusion',
      detail: '2 alerts | 4 towns | 13:48 (12 min ago)',
    });
    // Same name, real and simulated: both are named.
    expect(describeLiveAlerts([drill, salvo], NOW).title).toBe('GAZA SALVO + GAZA SALVO (SIMULATION EXERCISE)');
  });

  it('never throws and never goes blank on odd events', () => {
    expect(describeLiveAlerts([null], NOW).title).toBe('ALERT');
    expect(describeLiveAlerts([null, salvo], NOW)).toEqual({
      title: 'GAZA SALVO + ALERT', category: 'missiles', detail: '2 alerts | 2+ towns | 13:57 (3 min ago)',
    });
    expect(describeLiveAlerts([{ ...salvo, title: 7 }], NOW).title).toBe('MISSILES');
    expect(describeLiveAlerts([{ title: {}, category: [] }], NOW).title).toBe('ALERT');
    expect(describeLiveAlerts([{ ...salvo, all_cities: 'A', clusters: { cities: 1 }, time: 5 }], NOW).detail)
      .toBe('towns not listed | time unknown');
    expect(describeLiveAlerts([{ ...salvo, all_cities: [null, { name: 'A' }], clusters: [null] }], NOW).detail)
      .toContain('2 towns');
    // Anything unforeseen.
    const broken = { get title() { throw new Error('odd'); } };
    expect(describeLiveAlerts([broken, salvo], NOW)).toEqual({ title: 'ALERT', category: undefined, detail: '2 alerts' });
  });
});

describe('eventTimeMs', () => {
  it('reads a time without offset as Israel time, in winter and in summer', () => {
    expect(eventTimeMs('2027-01-02T14:00:00')).toBe(NOW);
    expect(eventTimeMs('2027-01-02 14:00:00')).toBe(NOW);
    expect(eventTimeMs('2027-07-02T14:00:00')).toBe(Date.UTC(2027, 6, 2, 11));
    // The night of the change to summer time (26.03.2027, 02:00).
    expect(eventTimeMs('2027-03-26T01:30:00')).toBe(Date.UTC(2027, 2, 25, 23, 30));
    expect(eventTimeMs('2027-03-26T03:30:00')).toBe(Date.UTC(2027, 2, 26, 0, 30));
  });

  it('uses the offset when there is one and returns null for no time', () => {
    expect(eventTimeMs('2027-01-02T14:00:00.123456+02:00')).toBe(NOW + 123);
    expect(eventTimeMs('2027-01-02T12:00:00Z')).toBe(NOW);
    expect(eventTimeMs('bad')).toBeNull();
    expect(eventTimeMs(undefined)).toBeNull();
  });
});

describe('isWizardAllowed', () => {
  it('waits for any live event, also an early warning', () => {
    expect(isWizardAllowed([])).toBe(true);
    expect(isWizardAllowed([warning])).toBe(false);
    expect(isWizardAllowed([salvo])).toBe(false);
  });

  it('waits for an open sheet on a phone', () => {
    expect(isWizardAllowed([], true)).toBe(false);
    expect(isWizardAllowed([salvo], true)).toBe(false);
    expect(isWizardAllowed([], false)).toBe(true);
  });
});
