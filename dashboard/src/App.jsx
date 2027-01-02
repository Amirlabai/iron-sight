import React from 'react';
import { BrowserRouter, Routes, Route } from 'react-router-dom';
import { Activity, Zap, Volume2, VolumeX, Radio, RotateCcw, Terminal, Shield, Sun, Moon, ChevronUp } from 'lucide-react';
import HeaderSettingsControl from './components/HeaderSettingsControl';
import { Analytics } from '@vercel/analytics/react';
import AlertPreferencesWizard from './components/Onboarding/AlertPreferencesWizard';
import AlertPreferencesPanel from './components/Settings/AlertPreferencesPanel';
import { shouldShowAlertWizard } from './hooks/useAlertPreferences';
import SEO from './components/SEO';
import SiteFooter from './components/SiteFooter';
import CookieNotice from './components/CookieNotice';
import AccessibilityToolbar from './components/AccessibilityToolbar';
import { TacticalProvider } from './context/TacticalProvider';
import { useTactical } from './context/TacticalContext';
import MapViewer from './components/Map/MapViewer';
import Sidebar from './components/Sidebar/Sidebar';
import NoLiveDataBanner from './components/LiveData/NoLiveDataBanner';
import LiveAlertLine from './components/LiveData/LiveAlertLine';
import ErrorBoundary from './components/ErrorBoundary/ErrorBoundary';
import {
  AlertListStoppedNotice, AppStoppedScreen, MapStoppedNotice, PartsStoppedBanner,
} from './components/ErrorBoundary/ErrorNotices';
import TacticalClock from './components/Header/TacticalClock';
import { useMobileLayout } from './hooks/useMobileLayout';
import { useCookieConsent } from './hooks/useCookieConsent';
import { agentDebugLogThrottled } from './utils/agentDebugLog';
import { isWizardAllowed } from './utils/liveAlertLine';
import { FEED_NO_DATA } from './utils/liveFeed';
import {
  getLiveStatusPillAriaLabel,
  getLiveStatusPillClass,
  getLiveStatusPillLabel,
} from './utils/statusLabels';
import About from './pages/About';
import Accessibility from './pages/Accessibility';
import Privacy from './pages/Privacy';
import Terms from './pages/Terms';
import NotFound from './pages/NotFound';
import './styles/layout.css';
import './styles/animations.css';
import './styles/a11y-high-contrast.css';
import './App.css';

function SplashScreen({ progress }) {
  return (
    <div className="splash-screen" role="status" aria-live="polite" aria-busy="true">
      <div className="radar-scanner">
        <div className="sweep" />
        <img src="/logo-splash.svg" className="splash-logo-img" alt="IRON SIGHT LOGO" />
      </div>
      <div className="boot-sequence">
        <div className="terminal-line"><Terminal size={14} /> ESTABLISHING SECURE UPLINK...</div>
        <div className="terminal-line"><Shield size={14} /> LOADING GEOGRAPHIC DATA...</div>
        {progress > 50 && <div className="terminal-line"><Activity size={14} /> CALIBRATING TRAJECTORY ENGINE...</div>}
        {progress > 80 && <div className="terminal-line"><Zap size={14} /> SYSTEM READY. STANDING BY.</div>}
      </div>
      <div className="progress-bar-container">
        <div className="progress-bar" style={{ transform: `scaleX(${Math.min(100, Math.max(0, progress)) / 100})` }} />
      </div>
      <h2 className="splash-title">IRON SIGHT <span>{__APP_VERSION__}</span></h2>
    </div>
  );
}

/** Escape on hidden settings must not close them. */
const ignoreClose = () => {};

function TacticalDashboard() {
  const {
    accepted: cookieAccepted,
    accept: acceptCookies,
    dismissEssential: dismissCookies,
    showBanner,
  } = useCookieConsent();

  const {
    isReady, loadingProgress, liveEvents, viewMode,
    isConnected, isMuted, setIsMuted, tacticalHealth,
    returnToLive, setViewMode,
    isSidebarExpanded,
    setIsSidebarExpanded,
    alertPrefs,
    alertPrefsApi,
    isLightMode,
    toggleThemeMode,
    liveFeed,
    handleTabChange,
    activeTab,
    renderableEvents,
    sidebarEvents,
  } = useTactical();

  const {
    showWizard,
    openWizard,
    showPreferencesPanel,
    openPreferencesPanel,
    closePreferencesPanel,
    skipOnboarding,
    requestNotificationPermission,
    requestGeolocation,
    completeOnboarding,
    setPrefs,
    syncPushFromPrefs,
    flushPersistPrefs,
  } = alertPrefsApi;

  const isMobile = useMobileLayout();
  const iconSize = isMobile ? 18 : 20;
  const statusCompact = isMobile;

  const hasLiveAlertLine = isMobile && liveEvents.length > 0;
  const wizardAllowed = isWizardAllowed(liveEvents, isMobile && isSidebarExpanded);

  React.useEffect(() => {
    if (wizardAllowed && shouldShowAlertWizard(isReady, alertPrefs)) {
      openWizard();
    }
  }, [wizardAllowed, isReady, alertPrefs.complete, alertPrefs.wizardDismissed, openWizard]);

  // A tap on the live alert line puts open settings aside (still mounted, nothing is lost)
  // until the sheet is closed again.
  const [settingsAside, setSettingsAside] = React.useState(false);

  const settingsHidden = settingsAside && isSidebarExpanded;

  const [settingsOpenCount, setSettingsOpenCount] = React.useState(0);

  const openSettings = () => {
    setSettingsAside(false);
    setSettingsOpenCount((n) => n + 1);
    openPreferencesPanel();
  };

  const openLiveAlerts = () => {
    setSettingsAside(true);
    // The map and the counters must show the live alert, not an old event.
    if (viewMode === 'archive' || viewMode === 'timeframe') returnToLive();
    handleTabChange('live');
    setIsSidebarExpanded(true);
  };

  React.useEffect(() => {
    if (typeof PerformanceObserver === 'undefined') return undefined;
    const obs = new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        if (entry.duration < 50) continue;
        agentDebugLogThrottled(
          'longtask',
          2000,
          'App.jsx:longtask',
          'main thread long task',
          { durationMs: Math.round(entry.duration), name: entry.name || 'unknown' },
          'D',
        );
      }
    });
    try {
      obs.observe({ entryTypes: ['longtask'] });
    } catch {
      return undefined;
    }
    return () => obs.disconnect();
  }, []);

  const [stoppedParts, setStoppedParts] = React.useState([]);
  const noteStopped = React.useCallback((name, stopped) => {
    setStoppedParts((prev) => {
      const others = prev.filter((part) => part !== name);
      return stopped ? [...others, name] : others;
    });
    // A broken history row must not keep live alerts off the list: try again on the live tab.
    if (stopped && name === 'alert list') handleTabChange('live');
  }, [handleTabChange]);
  /**
   * An error in one part must leave the other parts on the screen. A stopped part is tried
   * again when one of `resetKeys` changes.
   */
  const part = (name, element, { fallback = null, resetKeys } = {}) => (
    <ErrorBoundary name={name} fallback={fallback} resetKeys={resetKeys} onStoppedChange={noteStopped}>
      {element}
    </ErrorBoundary>
  );
  const hasHeaderStrip = liveFeed.state === FEED_NO_DATA || stoppedParts.length > 0;

  return (
    <>
      <ErrorBoundary name="page information">
        <SEO pathname="/" includeWebApp breadcrumbs={[{ name: 'Home', url: '/' }]} />
      </ErrorBoundary>
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>
      <div className={`dashboard-container ${viewMode} ${isSidebarExpanded ? 'sidebar-expanded' : 'sidebar-collapsed'}`}>
        <header className={`premium-header${hasHeaderStrip ? ' has-no-data' : ''}`} aria-hidden={!isReady}>
          {part('top bar', (
            <div className="header-bar">
              <div className="logo-section">
                <picture>
                  {/* 12 px mobile header needs the simplified micro cut */}
                  <source media="(max-width: 1024px)" srcSet="/logo-mark-micro.svg" />
                  <img
                    src="/logo-mark.svg"
                    className={`logo-img ${liveEvents.length > 0 ? 'alert-pulse' : ''}`}
                    alt="IRON SIGHT"
                  />
                </picture>
                <h1>IRON SIGHT</h1>
                <span className="version-badge">{viewMode === 'archive' ? 'ARCHIVE' : (viewMode === 'timeframe' ? 'TIMEFRAME' : __APP_VERSION__)}</span>
              </div>

              <TacticalClock />

              <div className="status-section">
                <HeaderSettingsControl
                  isMobile={isMobile}
                  iconSize={iconSize}
                  prefsActive={alertPrefs.scope !== 'all'}
                  onOpenPreferences={openSettings}
                  isLightMode={isLightMode}
                  onToggleThemeMode={toggleThemeMode}
                />
                {!isMobile ? (
                  <button
                    type="button"
                    className="icon-btn"
                    onClick={toggleThemeMode}
                    aria-label={isLightMode ? 'Switch to dark mode' : 'Switch to light mode'}
                  >
                    {isLightMode ? <Moon size={iconSize} /> : <Sun size={iconSize} />}
                  </button>
                ) : null}
                <button type="button" className="icon-btn" onClick={() => setIsMuted(!isMuted)} aria-label={isMuted ? 'Unmute Tactical Audio' : 'Mute Tactical Audio'}>
                  {isMuted ? <VolumeX size={iconSize} /> : <Volume2 size={iconSize} />}
                </button>

                {(viewMode === 'archive' || viewMode === 'timeframe') && (
                  <button type="button" className="return-live-btn header-return-live-btn" onClick={returnToLive} aria-label="Return to Live Tactical View">
                    <Radio size={16} /> RETURN TO LIVE
                  </button>
                )}

                {viewMode === 'live' && (
                  <div
                    className={`status-pill ${getLiveStatusPillClass(liveFeed.state)}`}
                    aria-label={getLiveStatusPillAriaLabel(isConnected, tacticalHealth, { liveFeed })}
                  >
                    <div className="pulse-dot"></div>
                    {getLiveStatusPillLabel(isConnected, tacticalHealth, { compact: statusCompact, liveFeed })}
                  </div>
                )}

              </div>
            </div>
          ))}
          {part('no live data warning', <NoLiveDataBanner liveFeed={liveFeed} />)}
          <PartsStoppedBanner parts={stoppedParts} />
        </header>

        <main id="main-content" className="main-content" aria-hidden={!isReady}>
          {part('map', <MapViewer />, {
            fallback: <MapStoppedNotice />,
            resetKeys: [renderableEvents],
          })}
          {part('alert list', <Sidebar />, {
            fallback: isMobile && !isSidebarExpanded ? null : <AlertListStoppedNotice />,
            resetKeys: [liveEvents, sidebarEvents, activeTab],
          })}
        </main>

        <ErrorBoundary name="page footer"><SiteFooter compact /></ErrorBoundary>

        {(viewMode === 'archive' || viewMode === 'timeframe') && isReady && (
          <button
            type="button"
            className="return-to-live-btn sidebar-return-live"
            onClick={returnToLive}
            aria-label="Return to Live Tactical View"
          >
            RETURN TO LIVE
          </button>
        )}

        {/* Hidden, not closed, while it has to wait: it comes back at the same step. */}
        {showWizard && (
          <div hidden={!wizardAllowed}>
            {part('alert setup', (
              <AlertPreferencesWizard
                prefs={alertPrefs}
                onSkip={wizardAllowed ? skipOnboarding : undefined}
                requestNotificationPermission={requestNotificationPermission}
                requestGeolocation={requestGeolocation}
                completeOnboarding={completeOnboarding}
              />
            ))}
          </div>
        )}

        {showPreferencesPanel && (
          <div hidden={settingsHidden}>
            {part('settings', (
              <AlertPreferencesPanel
                prefs={alertPrefs}
                onClose={settingsHidden ? ignoreClose : closePreferencesPanel}
                setPrefs={setPrefs}
                flushPersistPrefs={flushPersistPrefs}
                requestNotificationPermission={requestNotificationPermission}
                requestGeolocation={requestGeolocation}
                syncPushFromPrefs={syncPushFromPrefs}
              />
            ), { resetKeys: [settingsOpenCount] })}
          </div>
        )}

        {!isReady && <SplashScreen progress={loadingProgress} />}

        <svg style={{ position: 'absolute', width: 0, height: 0 }} aria-hidden="true">
          <defs>
            <filter id="organic-round">
              <feGaussianBlur in="SourceGraphic" stdDeviation="5" result="blur" />
              <feColorMatrix in="blur" mode="matrix" values="1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 18 -7" result="round" />
              <feComposite in="SourceGraphic" in2="round" operator="atop" />
            </filter>
          </defs>
        </svg>
      </div>


      {!isSidebarExpanded && isMobile && (
        <button
          type="button"
          className="sidebar-expand-btn"
          onClick={(e) => { e.stopPropagation(); setIsSidebarExpanded(true); }}
          onPointerDown={(e) => e.stopPropagation()}
          onMouseDown={(e) => e.stopPropagation()}
          onMouseUp={(e) => e.stopPropagation()}
          onTouchStart={(e) => e.stopPropagation()}
          onTouchEnd={(e) => e.stopPropagation()}
          aria-label="Expand Sidebar"
        >
          <ChevronUp size={24} />
        </button>
      )}
      {part('accessibility buttons', <AccessibilityToolbar />)}

      {hasLiveAlertLine && part('live alert line', <LiveAlertLine onOpen={openLiveAlerts} />, { resetKeys: [liveEvents] })}

      {/* On a phone it would take the room of the alert, so it waits. Nothing loads before Accept. */}
      <ErrorBoundary name="cookie notice">
        <CookieNotice
          show={showBanner && !hasLiveAlertLine}
          onAccept={acceptCookies}
          onEssentialOnly={dismissCookies}
        />
      </ErrorBoundary>
      {cookieAccepted ? <ErrorBoundary name="analytics"><Analytics /></ErrorBoundary> : null}
    </>
  );
}

function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route
          path="/"
          element={(
            <TacticalProvider>
              {/* Below the provider, so that the connection and the alert sound keep running. */}
              <ErrorBoundary name="dashboard" fallback={<AppStoppedScreen />}>
                <TacticalDashboard />
              </ErrorBoundary>
            </TacticalProvider>
          )}
        />
        <Route path="/about" element={<About />} />
        <Route path="/accessibility" element={<Accessibility />} />
        <Route path="/privacy" element={<Privacy />} />
        <Route path="/terms" element={<Terms />} />
        <Route path="*" element={<NotFound />} />
      </Routes>
    </BrowserRouter>
  );
}

export default App;
