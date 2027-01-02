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
  feedHealth,
  feedOpened,
  msUntilFeedTimeout,
} from './liveFeed';

const T0 = 1_800_000_000_000;

const liveSince = (now) => feedHealth(feedOpened(createLiveFeed(now)), 'OPERATIONAL', now);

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
    const feed = feedHealth(liveSince(T0), 'DEGRADED', T0 + 3000);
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
    expect(describeFeed(feedHealth(reopened, 'OPERATIONAL', T0 + 4000), T0 + 4000).state).toBe(FEED_LIVE);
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
