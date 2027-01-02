import { useCallback, useEffect, useRef, useState } from 'react';
import {
  HEALTH_TIMEOUT_MS,
  createLiveFeed,
  describeFeed,
  isSameFeedStatus,
  msUntilFeedTimeout,
} from '../utils/liveFeed';

/**
 * Holds the feed record in a ref (it changes every few seconds) and re-renders
 * only when the derived status changes.
 */
export function useLiveFeed() {
  const [initialFeed] = useState(() => createLiveFeed(Date.now()));
  const feedRef = useRef(initialFeed);
  const timerRef = useRef(null);
  const [liveFeed, setLiveFeed] = useState(() => describeFeed(initialFeed, Date.now()));

  const refresh = useCallback(function check() {
    clearTimeout(timerRef.current);
    const now = Date.now();
    const next = describeFeed(feedRef.current, now);
    setLiveFeed((prev) => (isSameFeedStatus(prev, next) ? prev : next));
    const delayMs = msUntilFeedTimeout(feedRef.current, now);
    // Clamped: after a large clock correction the delay could pass setTimeout's limit and fire at once.
    if (delayMs > 0) timerRef.current = setTimeout(check, Math.min(delayMs, HEALTH_TIMEOUT_MS + 1));
  }, []);

  const updateFeed = useCallback((feed) => {
    feedRef.current = feed;
    refresh();
  }, [refresh]);

  useEffect(() => {
    // Timers freeze while a phone sleeps: check again as soon as the page is back.
    const targets = [
      [document, 'visibilitychange'],
      [window, 'pageshow'],
      [window, 'focus'],
      [window, 'online'],
    ];
    targets.forEach(([target, name]) => target.addEventListener(name, refresh));
    refresh();
    return () => {
      targets.forEach(([target, name]) => target.removeEventListener(name, refresh));
      clearTimeout(timerRef.current);
    };
  }, [refresh]);

  return { liveFeed, feedRef, updateFeed };
}
