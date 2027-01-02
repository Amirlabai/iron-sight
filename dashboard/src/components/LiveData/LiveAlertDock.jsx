import React from 'react';
import { ChevronUp, ShieldAlert, TriangleAlert } from 'lucide-react';
import { useTactical } from '../../context/TacticalContext';
import { useMobileLayout } from '../../hooks/useMobileLayout';
import { CATEGORY_COLORS } from '../../utils/constants';
import { describeLiveAlerts } from '../../utils/liveAlertLine';
import { FEED_NO_DATA } from '../../utils/liveFeed';
import './LiveAlertDock.css';

const CLOCK_TICK_MS = 5_000;
const DOCK_HEIGHT_VAR = '--live-alert-dock-h';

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

/** Not a live region on purpose: the minutes change all the time. */
function LiveAlertLine({ events, isStale, isSheetOpen, onOpen }) {
  const { title, category, detail } = describeLiveAlerts(events, useNow());
  const color = CATEGORY_COLORS[category] || events[0].visual_config?.color || '#ff944d';
  return (
    <button
      type="button"
      className={`live-alert-line${isStale ? ' stale' : ''}`}
      style={{ '--line-color': color }}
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
      {!isSheetOpen && <ChevronUp size={22} aria-hidden="true" />}
    </button>
  );
}

/**
 * Bottom edge of the screen: the live alert line (phones only) on top of `children`
 * (the cookie notice), so that neither can cover the other. The measured height goes
 * to a CSS variable; layout.css lifts the fixed map controls with it.
 */
export default function LiveAlertDock({ onOpen, children }) {
  const { liveEvents, liveFeed, isSidebarExpanded } = useTactical();
  const isMobile = useMobileLayout();
  const showLine = isMobile && liveEvents.length > 0;
  const dockRef = React.useRef(null);

  React.useLayoutEffect(() => {
    if (!showLine) return undefined;
    const dock = dockRef.current;
    const rootStyle = document.documentElement.style;
    const measure = () => rootStyle.setProperty(DOCK_HEIGHT_VAR, `${dock.offsetHeight}px`);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(dock);
    return () => {
      observer.disconnect();
      rootStyle.removeProperty(DOCK_HEIGHT_VAR);
    };
  }, [showLine]);

  return (
    <div ref={dockRef} className="live-alert-dock">
      {showLine && (
        <LiveAlertLine
          events={liveEvents}
          isStale={liveFeed.state === FEED_NO_DATA}
          isSheetOpen={isSidebarExpanded}
          onOpen={onOpen}
        />
      )}
      {children}
    </div>
  );
}
