import React from 'react';
import { ChevronUp, ShieldAlert, TriangleAlert } from 'lucide-react';
import { useTactical } from '../../context/TacticalContext';
import { useMobileLayout } from '../../hooks/useMobileLayout';
import { CATEGORY_COLORS } from '../../utils/constants';
import { describeLiveAlerts } from '../../utils/liveAlertLine';
import { FEED_NO_DATA } from '../../utils/liveFeed';
import './LiveAlertLine.css';

const CLOCK_TICK_MS = 5_000;
const HEIGHT_VAR = '--live-alert-line-h';

/** Current time, refreshed while mounted and as soon as the page is visible again. */
function useNow() {
  const [now, setNow] = React.useState(() => Date.now());
  React.useEffect(() => {
    const tick = () => setNow(Date.now());
    const id = setInterval(tick, CLOCK_TICK_MS);
    document.addEventListener('visibilitychange', tick);
    return () => {
      clearInterval(id);
      document.removeEventListener('visibilitychange', tick);
    };
  }, []);
  return now;
}

/**
 * Phones only, at the bottom edge, mounted while there is a live event (App.jsx).
 * The measured height goes to a CSS variable; layout.css lifts the fixed map controls with it.
 * Not a live region on purpose: the minutes change all the time.
 */
export default function LiveAlertLine({ onOpen }) {
  const { liveEvents, liveFeed, isSidebarExpanded } = useTactical();
  const { title, category, detail } = describeLiveAlerts(liveEvents, useNow());
  const isStale = liveFeed.state === FEED_NO_DATA;
  const lineRef = React.useRef(null);

  React.useLayoutEffect(() => {
    const line = lineRef.current;
    const rootStyle = document.documentElement.style;
    const measure = () => rootStyle.setProperty(HEIGHT_VAR, `${line.offsetHeight}px`);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(line);
    return () => {
      observer.disconnect();
      rootStyle.removeProperty(HEIGHT_VAR);
    };
  }, []);

  return (
    <button
      ref={lineRef}
      type="button"
      className={`live-alert-line${isStale ? ' stale' : ''}`}
      data-category={category}
      style={{ '--line-color': CATEGORY_COLORS[category] || '#ff944d' }}
      onClick={onOpen}
      aria-label={`${title}. ${isStale ? 'Not live, last known state. ' : ''}${detail}. Open the alert list`}
    >
      <ShieldAlert className="live-alert-line__icon" size={22} aria-hidden="true" />
      <span className="live-alert-line__text">
        <span className="live-alert-line__title">{title}</span>
        <span className="live-alert-line__detail">{detail}</span>
        {isStale && (
          <span className="live-alert-line__stale">
            <TriangleAlert size={14} aria-hidden="true" /> NOT LIVE: LAST KNOWN STATE
          </span>
        )}
      </span>
      {!isSidebarExpanded && <ChevronUp size={22} aria-hidden="true" />}
    </button>
  );
}
