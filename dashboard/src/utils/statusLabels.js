/** Short header pill copy on mobile; full labels on desktop (MOBILE_SHELL_SPEC). */
import { CAUSE_DEGRADED, CAUSE_OFFLINE, CAUSE_SILENT, FEED_LIVE, FEED_PENDING } from './liveFeed';

export const NO_DATA_TITLE = 'NO LIVE DATA';
export const NO_DATA_WARNING = 'Alerts may be missing or out of date';

/** Israel time, like the header clock. Has the date, so an old update cannot look recent. */
export function getLastUpdateLabel(lastUpdateAt) {
  if (lastUpdateAt === null) return 'No update received yet';
  const date = new Date(lastUpdateAt);
  const day = date.toLocaleDateString('en-GB', {
    timeZone: 'Asia/Jerusalem', day: '2-digit', month: '2-digit',
  }).replace('/', '.');
  const time = date.toLocaleTimeString('en-GB', { timeZone: 'Asia/Jerusalem', hour12: false });
  return `Last update ${day} | ${time}`;
}

/** Text under the counters when there are no events. Only a live feed may say "monitoring". */
export function getEmptyStateLabel(feedState) {
  if (feedState === FEED_LIVE) return 'MONITORING AIRSPACE';
  return feedState === FEED_PENDING ? 'CONNECTING...' : NO_DATA_TITLE;
}

/** A zero is shown only when the feed is live; otherwise the count is unknown. */
export function getThreatCountLabel(count, eventCount, feedState) {
  return eventCount === 0 && feedState !== FEED_LIVE ? '–' : count;
}

export function getLiveStatusPillClass(feedState) {
  if (feedState === FEED_LIVE) return 'online';
  return feedState === FEED_PENDING ? 'offline' : 'degraded';
}

export function getLiveStatusPillLabel(isConnected, tacticalHealth, { compact = false, liveFeed = null } = {}) {
  if (liveFeed?.state === FEED_PENDING) {
    return compact ? 'CONNECTING' : 'CONNECTING...';
  }
  if (liveFeed?.cause === CAUSE_SILENT) {
    return compact ? 'NO DATA' : NO_DATA_TITLE;
  }
  if (!isConnected || liveFeed?.cause === CAUSE_OFFLINE) {
    return compact ? 'RECONNECTING' : 'RECONNECTING...';
  }
  if (tacticalHealth.status === 'DEGRADED' || liveFeed?.cause === CAUSE_DEGRADED) {
    return compact ? 'DEGRADED' : 'UPLINK DEGRADED';
  }
  if (compact) {
    return 'LIVE';
  }
  return `LIVE INTERCEPT: ${tacticalHealth.source}`;
}

export function getLiveStatusPillAriaLabel(isConnected, tacticalHealth, { liveFeed = null } = {}) {
  return getLiveStatusPillLabel(isConnected, tacticalHealth, { compact: false, liveFeed });
}

export function getSandboxStatusPillLabel({ compact = false } = {}) {
  return compact ? 'SANDBOX' : 'TACTICAL SANDBOX ACTIVE';
}
