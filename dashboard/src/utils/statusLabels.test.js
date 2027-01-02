import { describe, expect, it } from 'vitest';
import {
  getEmptyStateLabel,
  getLastUpdateLabel,
  getLiveStatusPillAriaLabel,
  getLiveStatusPillClass,
  getLiveStatusPillLabel,
  getSandboxStatusPillLabel,
  isThreatCountUnknown,
} from './statusLabels';

describe('statusLabels', () => {
  it('uses short mobile copy', () => {
    expect(getLiveStatusPillLabel(true, { status: 'OPERATIONAL', source: 'LIVE' }, { compact: true })).toBe('LIVE');
    expect(getLiveStatusPillLabel(false, {}, { compact: true })).toBe('RECONNECTING');
    expect(getLiveStatusPillLabel(true, { status: 'DEGRADED', source: 'X' }, { compact: true })).toBe('DEGRADED');
    expect(getSandboxStatusPillLabel({ compact: true })).toBe('SANDBOX');
  });

  it('uses full desktop copy', () => {
    expect(getLiveStatusPillLabel(true, { status: 'OPERATIONAL', source: 'PIKUD' }, { compact: false })).toBe(
      'LIVE INTERCEPT: PIKUD',
    );
    expect(getLiveStatusPillAriaLabel(true, { status: 'OPERATIONAL', source: 'PIKUD' })).toBe('LIVE INTERCEPT: PIKUD');
  });

  it('never says LIVE or MONITORING without a live feed', () => {
    const health = { status: 'OPERATIONAL', source: 'LIVE' };
    const pill = (state, cause) => getLiveStatusPillLabel(true, health, { liveFeed: { state, cause } });
    expect(pill('pending', null)).toBe('CONNECTING...');
    expect(pill('no-data', 'silent')).toBe('NO LIVE DATA');
    expect(pill('no-data', 'offline')).toBe('RECONNECTING...');
    expect(pill('no-data', 'degraded')).toBe('UPLINK DEGRADED');
    expect(getLiveStatusPillClass('no-data')).toBe('degraded');
    expect(getLiveStatusPillClass('pending')).toBe('offline');
    expect(getEmptyStateLabel('live')).toBe('MONITORING AIRSPACE');
    expect(getEmptyStateLabel('pending')).toBe('CONNECTING...');
    expect(getEmptyStateLabel('no-data')).toBe('NO LIVE DATA');
  });

  it('shows a zero only when the feed is live', () => {
    expect(isThreatCountUnknown(0, 'live')).toBe(false);
    expect(isThreatCountUnknown(0, 'pending')).toBe(true);
    expect(isThreatCountUnknown(0, 'no-data')).toBe(true);
    expect(isThreatCountUnknown(2, 'no-data')).toBe(false);
  });

  it('shows the last update in Israel time with the date', () => {
    expect(getLastUpdateLabel(Date.UTC(2027, 0, 1, 22, 5, 9))).toBe('Last update 02.01 | 00:05:09');
    expect(getLastUpdateLabel(null)).toBe('No update received yet');
  });
});
