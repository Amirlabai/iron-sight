import { describe, expect, it } from 'vitest';
import {
  CAUSE_DEGRADED,
  CAUSE_OFFLINE,
  CAUSE_SILENT,
  FEED_LIVE,
  FEED_NO_DATA,
  FEED_PENDING,
  HEALTH_TIMEOUT_MS,
  createLiveFeed,
  describeFeed,
  feedClosed,
  feedOpened,
  msUntilFeedTimeout,
  receiveAlertList,
  receiveHealth,
} from './liveFeed';

const T0 = 1_800_000_000_000;
const OLD_ALERT = [{ id: 'old' }];

const health = (feed, status, now, events = []) => receiveHealth(feed, events, status, now);
const liveSince = (now) => health(feedOpened(createLiveFeed(now)), 'OPERATIONAL', now).feed;

describe('describeFeed: no live data', () => {
  it('is live only after an OPERATIONAL health_status', () => {
    expect(describeFeed(liveSince(T0), T0 + 1000).state).toBe(FEED_LIVE);
  });

  it('cause 1: the socket closed', () => {
    const feed = feedClosed(liveSince(T0));
    expect(describeFeed(feed, T0 + 100)).toEqual({
      state: FEED_NO_DATA, cause: CAUSE_OFFLINE, lastUpdateAt: T0,
    });
  });

  it('cause 2: health is DEGRADED; the last update stays the last good one', () => {
    const { feed } = health(liveSince(T0), 'DEGRADED', T0 + 3000);
    expect(describeFeed(feed, T0 + 3100)).toEqual({
      state: FEED_NO_DATA, cause: CAUSE_DEGRADED, lastUpdateAt: T0,
    });
  });

  it('cause 3: no health_status for more than 15 s on an open socket', () => {
    const feed = liveSince(T0);
    expect(HEALTH_TIMEOUT_MS).toBe(15_000);
    expect(describeFeed(feed, T0 + 15_000).state).toBe(FEED_LIVE);
    expect(describeFeed(feed, T0 + 15_001)).toEqual({
      state: FEED_NO_DATA, cause: CAUSE_SILENT, lastUpdateAt: T0,
    });
    expect(describeFeed(feed, T0 + msUntilFeedTimeout(feed, T0)).state).toBe(FEED_NO_DATA);
  });

  it('does not look fresh when the device clock jumps backwards', () => {
    expect(describeFeed(liveSince(T0), T0 - 3_600_000).state).toBe(FEED_NO_DATA);
  });

  it('keeps the warning after a reconnect until the first health_status', () => {
    const reopened = feedOpened(feedClosed(liveSince(T0)));
    expect(describeFeed(reopened, T0 + 3000).cause).toBe(CAUSE_OFFLINE);
    expect(describeFeed(health(reopened, 'OPERATIONAL', T0 + 4000).feed, T0 + 4000).state).toBe(FEED_LIVE);
  });
});

describe('describeFeed: start-up', () => {
  it('is neutral while nothing has failed', () => {
    const feed = createLiveFeed(T0);
    expect(describeFeed(feed, T0 + 1000).state).toBe(FEED_PENDING);
    expect(describeFeed(feedOpened(feed), T0 + 8000).state).toBe(FEED_PENDING);
  });

  it('warns at once when the first connection fails', () => {
    expect(describeFeed(feedClosed(createLiveFeed(T0)), T0 + 50)).toEqual({
      state: FEED_NO_DATA, cause: CAUSE_OFFLINE, lastUpdateAt: null,
    });
  });

  it('warns when 15 s pass without any health_status', () => {
    const feed = createLiveFeed(T0);
    expect(describeFeed(feed, T0 + 15_001).cause).toBe(CAUSE_OFFLINE);
    expect(describeFeed(feedOpened(feed), T0 + 15_001).cause).toBe(CAUSE_SILENT);
  });
});

describe('alert list after a reconnect', () => {
  const reconnected = () => feedOpened(feedClosed(liveSince(T0)));

  it('removes an old event that is not in the first list', () => {
    const current = [{ id: 'new' }];
    expect(receiveAlertList(reconnected(), OLD_ALERT, current).events).toBe(current);
  });

  it('an empty first list clears the old event when the server reports OPERATIONAL', () => {
    const first = receiveAlertList(reconnected(), OLD_ALERT, []);
    expect(first.events).toBe(OLD_ALERT);
    expect(health(first.feed, 'OPERATIONAL', T0 + 4000, first.events).events).toEqual([]);
  });

  it('keeps the alert while a restarted server has not read its source yet', () => {
    const first = receiveAlertList(reconnected(), OLD_ALERT, []);
    const degraded = health(first.feed, 'DEGRADED', T0 + 4000, first.events);
    expect(degraded.events).toBe(OLD_ALERT);
    const restored = receiveAlertList(degraded.feed, degraded.events, [{ id: 'old' }, { id: 'b' }]);
    expect(health(restored.feed, 'OPERATIONAL', T0 + 7000, restored.events).events).toHaveLength(2);
  });

  it('an empty list during a live connection clears at once', () => {
    expect(receiveAlertList(liveSince(T0), OLD_ALERT, []).events).toEqual([]);
  });

  it('empty to empty is no change', () => {
    const events = [];
    expect(receiveAlertList(liveSince(T0), events, []).events).toBe(events);
  });
});
