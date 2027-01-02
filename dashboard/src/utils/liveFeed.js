/**
 * Live feed trust: decides whether the screen may present itself as live.
 *
 * "No live data" = socket closed, or health not OPERATIONAL, or no health_status
 * for HEALTH_TIMEOUT_MS. All times are this device's clock at the moment a
 * message arrived; the server timestamp is not used, because phone clocks differ.
 * The state only adds a warning. It never removes an alert.
 */

export const HEALTH_TIMEOUT_MS = 15_000;
/** An open socket without a message of any kind for this long is treated as dead. */
export const SOCKET_SILENCE_MS = 45_000;

export const FEED_LIVE = 'live';
/** Page just opened, nothing failed yet: neutral, neither a warning nor "all quiet". */
export const FEED_PENDING = 'pending';
export const FEED_NO_DATA = 'no-data';

export const CAUSE_OFFLINE = 'offline';
export const CAUSE_DEGRADED = 'degraded';
export const CAUSE_SILENT = 'silent';

const OPERATIONAL = 'OPERATIONAL';

export function createLiveFeed(now) {
  return {
    startedAt: now,
    connected: false,
    /** The connection was lost and no health_status has arrived since. */
    dropped: false,
    /** Arrival time and status of the newest health_status on this connection. */
    healthAt: null,
    healthStatus: null,
    /** Arrival time of the newest OPERATIONAL health_status; kept across reconnects. */
    lastUpdateAt: null,
  };
}

const newConnection = { healthAt: null, healthStatus: null };

export function feedOpened(feed) {
  return { ...feed, ...newConnection, connected: true };
}

export function feedClosed(feed) {
  return { ...feed, ...newConnection, connected: false, dropped: true };
}

export function feedHealth(feed, status, now) {
  return {
    ...feed,
    dropped: false,
    healthAt: now,
    healthStatus: status,
    lastUpdateAt: status === OPERATIONAL ? now : feed.lastUpdateAt,
  };
}

/** Absolute difference, so a device clock that jumps backwards cannot look fresh for hours. */
function isRecent(at, now) {
  return Math.abs(now - at) <= HEALTH_TIMEOUT_MS;
}

/** @returns {{ state: string, cause: string|null, lastUpdateAt: number|null }} */
export function describeFeed(feed, now) {
  const noData = (cause) => ({ state: FEED_NO_DATA, cause, lastUpdateAt: feed.lastUpdateAt });

  if (!feed.connected || feed.healthAt === null) {
    if (feed.dropped) return noData(CAUSE_OFFLINE);
    if (isRecent(feed.startedAt, now)) {
      return { state: FEED_PENDING, cause: null, lastUpdateAt: null };
    }
    return noData(feed.connected ? CAUSE_SILENT : CAUSE_OFFLINE);
  }
  if (!isRecent(feed.healthAt, now)) return noData(CAUSE_SILENT);
  if (feed.healthStatus !== OPERATIONAL) return noData(CAUSE_DEGRADED);
  return { state: FEED_LIVE, cause: null, lastUpdateAt: null };
}

/** Delay until describeFeed can change without a new message; 0 or less when it already has. */
export function msUntilFeedTimeout(feed, now) {
  return (feed.healthAt ?? feed.startedAt) + HEALTH_TIMEOUT_MS + 1 - now;
}

export function isSameFeedStatus(a, b) {
  return a.state === b.state && a.cause === b.cause && a.lastUpdateAt === b.lastUpdateAt;
}
