import { useState, useEffect, useCallback, useRef } from 'react';
import { DEFAULT_RADIUS_KM } from '../utils/alertMatching';
import {
  fetchVapidPublicKey,
  subscribeToPush,
  syncPushSubscription,
  patchPushLocation,
  unsubscribeFromPush,
} from '../utils/pushClient';
import { getUserPosition, watchUserPosition, isGeolocationSupported } from '../utils/userLocation';
import { effectiveScope, geoErrorReason, scopeNeedsLocation } from '../utils/locationStatus';
import { withTimeout } from '../utils/withTimeout';
import { DEFAULT_MAP_ZOOM_LEVELS } from '../utils/mapZoomLevels';
import {
  loadMergedPrefs,
  schedulePersistPrefs,
  flushPersistPrefs,
  disposePersistPrefs,
  partitionsForPatch,
  patchIncludesLocation,
  readUiFromOtherTab,
  dropPendingUiWrite,
  loadConfirmedPush,
  saveConfirmedPush,
  STORAGE_KEYS,
} from '../utils/alertPrefsStorage';

/** Longest one push registration may hold up the next. */
const PUSH_RUN_MS = 45_000;

export const DEFAULT_PREFS = {
  complete: false,
  notifyPermission: 'default',
  geoPermission: 'denied',
  /** Why the last location request failed (see locationStatus.js). Not saved. */
  geoError: null,
  scope: 'all',
  /** The app, not the person, set the scope to "all", because location is off. */
  scopeReset: false,
  radiusKm: DEFAULT_RADIUS_KM,
  location: null,
  locationUpdatedAt: null,
  pushEndpoint: null,
  pushClientToken: null,
  /** The push server did not take the latest settings. Not saved. */
  pushOutOfDate: false,
  wizardDismissed: false,
  showUserLocationOnMap: true,
  mapZoomLevels: { ...DEFAULT_MAP_ZOOM_LEVELS },
};

/** "Near me" and "Exact" never match without location access, so they may not outlive it. */
function withUsableScope(prefs) {
  const scope = effectiveScope(prefs.scope, prefs.geoPermission === 'granted');
  return scope === prefs.scope ? prefs : { ...prefs, scope, scopeReset: true };
}

/**
 * The browser can take a saved "granted" away, or clear an old "denied", but it cannot turn
 * notifications on for someone who did not ask for them here.
 */
function currentNotifyPermission(saved) {
  const live = typeof Notification === 'undefined' ? 'default' : Notification.permission;
  return live === 'granted' && saved !== 'granted' ? 'default' : live;
}

function loadPrefs() {
  const saved = loadMergedPrefs({ ...DEFAULT_PREFS });
  return withUsableScope({ ...saved, notifyPermission: currentNotifyPermission(saved.notifyPermission) });
}

/** What the push server should hold. Until a position is known, ask for every alert. */
function pushSettings({ scope, radiusKm, location }) {
  return { scope: effectiveScope(scope, Boolean(location)), radiusKm, location: location ?? null };
}

function sameLocation(a, b) {
  return a === b || Boolean(a && b && a[0] === b[0] && a[1] === b[1]);
}

function samePushSettings(a, b) {
  return a.scope === b.scope && a.radiusKm === b.radiusKm && sameLocation(a.location, b.location);
}

/** True when the server is known to hold the saved settings. */
function serverIsUpToDate(prefs) {
  const confirmed = loadConfirmedPush();
  if (!confirmed || confirmed.endpoint !== prefs.pushEndpoint) return false;
  return samePushSettings(confirmed, pushSettings(prefs));
}

export function useAlertPreferences() {
  const [prefs, setPrefsState] = useState(loadPrefs);
  const [showWizard, setShowWizard] = useState(false);
  const [showPreferencesPanel, setShowPreferencesPanel] = useState(false);
  // Always the newest values: written together with the state, not after the next render.
  const prefsRef = useRef(prefs);
  const pushTailRef = useRef(Promise.resolve());
  const pushQueuedRef = useRef(null);
  const lastRequestRef = useRef(null);
  const wizardClosesRef = useRef(0);
  /** Requests we stopped waiting for that may still reach the server. */
  const abandonedCountRef = useRef(0);

  useEffect(() => () => disposePersistPrefs(), []);

  useEffect(() => {
    const onPageHide = () => {
      const p = prefsRef.current;
      if (p.geoPermission === 'granted' && p.location) {
        flushPersistPrefs(p, { partitions: ['ui'], includeLocation: true });
      } else {
        flushPersistPrefs(p);
      }
    };
    window.addEventListener('pagehide', onPageHide);
    return () => window.removeEventListener('pagehide', onPageHide);
  }, []);

  const setPrefs = useCallback((patch, options = {}) => {
    const prev = prefsRef.current;
    const next = withUsableScope(typeof patch === 'function' ? patch(prev) : { ...prev, ...patch });
    const patchObj = typeof patch === 'function' ? null : patch;
    prefsRef.current = next;
    setPrefsState(next);

    if (options.persist === false) return;

    const partitions = options.partitions ?? (patchObj ? partitionsForPatch(patchObj) : ['ui', 'map', 'push']);
    const includeLocation =
      options.includeLocation === true ||
      (patchObj && patchIncludesLocation(patchObj) && options.includeLocation !== false);

    schedulePersistPrefs(next, {
      persist: true,
      partitions,
      includeLocation,
    });
  }, []);

  const openWizard = useCallback(() => setShowWizard(true), []);
  const closeWizard = useCallback(() => {
    wizardClosesRef.current += 1;
    setShowWizard(false);
  }, []);
  const requestNotificationPermission = useCallback(async () => {
    if (!('Notification' in window)) {
      // Not a refusal: nobody was asked. Recording 'denied' would hide the real reason.
      return 'unsupported';
    }
    const result = await Notification.requestPermission();
    setPrefs({ notifyPermission: result });
    return result;
  }, [setPrefs]);

  const dropGeolocation = useCallback(
    (geoError) => {
      setPrefs(
        { geoPermission: 'denied', geoError, location: null, locationUpdatedAt: null },
        { includeLocation: true },
      );
    },
    [setPrefs],
  );

  /** @returns {Promise<[number, number] | null>} null on failure; the reason is in `prefs.geoError`. */
  const requestGeolocation = useCallback(async () => {
    if (!isGeolocationSupported()) {
      dropGeolocation('unsupported');
      return null;
    }
    try {
      const loc = await getUserPosition();
      setPrefs(
        {
          geoPermission: 'granted',
          geoError: null,
          scopeReset: false,
          location: loc,
          locationUpdatedAt: new Date().toISOString(),
        },
        { includeLocation: true },
      );
      return loc;
    } catch (err) {
      dropGeolocation(geoErrorReason(err));
      return null;
    }
  }, [setPrefs, dropGeolocation]);

  /**
   * All tabs share one subscription, so take over what another tab saved last. A save still waiting
   * in this tab counts as newer, unless `otherIsNewer`: then it is dropped.
   */
  const adoptOtherTab = useCallback(({ otherIsNewer = false } = {}) => {
    if (!otherIsNewer) flushPersistPrefs();
    const ui = readUiFromOtherTab();
    if (!ui) return;
    if (otherIsNewer) dropPendingUiWrite();
    const granted = ui.geoPermission === 'granted';
    setPrefs(
      {
        ...ui,
        notifyPermission: currentNotifyPermission(ui.notifyPermission),
        location: granted ? (prefsRef.current.location ?? ui.location ?? null) : null,
      },
      { persist: false },
    );
  }, [setPrefs]);

  const recordPushSuccess = useCallback(
    (endpoint, sent, clientToken) => {
      // While an abandoned request is out there, what the server ends up with is not known.
      if (abandonedCountRef.current === 0) saveConfirmedPush({ endpoint, ...sent });
      setPrefs(
        {
          pushEndpoint: endpoint,
          pushClientToken: clientToken ?? prefsRef.current.pushClientToken,
          pushOutOfDate: false,
          complete: true,
          wizardDismissed: true,
        },
        { includeLocation: false },
      );
    },
    [setPrefs],
  );

  /**
   * One registration. Settings are read right before each send, so a newer choice always wins.
   * Once `run.over` is set the queue has moved on, and this run may not send or save anything.
   */
  const sendPushRegistration = useCallback(
    async (run) => {
      const vapidKey = await fetchVapidPublicKey();
      const subscription = await subscribeToPush(vapidKey);
      const { endpoint } = subscription;
      let sent;
      let syncResult;
      do {
        if (run.over) return { ok: false };
        adoptOtherTab();
        sent = pushSettings(prefsRef.current);
        saveConfirmedPush(null);
        syncResult = await syncPushSubscription({
          subscription,
          ...sent,
          onRequest: (request) => {
            const open = { request, endpoint, sent };
            const settled = () => {
              if (run.open === open) run.open = null;
            };
            run.open = open;
            lastRequestRef.current = request;
            request.then(settled, settled);
          },
        });
        if (run.over) return { ok: false };
        if (!syncResult.ok) {
          setPrefs(
            { pushEndpoint: endpoint, pushOutOfDate: true, complete: false },
            { includeLocation: false },
          );
          return syncResult;
        }
      } while (!samePushSettings(sent, pushSettings(prefsRef.current)));

      recordPushSuccess(endpoint, sent, syncResult.clientToken);
      return syncResult;
    },
    [setPrefs, adoptOtherTab, recordPushSuccess],
  );

  /** Run one registration to its end or to the time limit, and report how it went. */
  const runPushRegistration = useCallback(
    async (run) => {
      try {
        return await withTimeout(
          sendPushRegistration(run),
          PUSH_RUN_MS,
          'Push registration timed out — check connection and try again',
        );
      } catch (err) {
        if (!import.meta.env.PROD) console.warn('Push registration failed:', err);
        const swNotReady =
          typeof err?.message === 'string' &&
          (err.message.includes('Service worker') ||
            err.message.includes('service worker') ||
            err.message.includes('Push subscribe timed out'));
        if (swNotReady) {
          setPrefs(
            { pushOutOfDate: true, complete: true, wizardDismissed: true },
            { includeLocation: false },
          );
          return {
            ok: false,
            reason: 'push_sw_pending',
            message: err.message,
          };
        }
        setPrefs({ pushOutOfDate: true, complete: false }, { includeLocation: false });
        return { ok: false, reason: err.message };
      } finally {
        run.over = true;
      }
    },
    [setPrefs, sendPushRegistration],
  );

  /**
   * Register for push with the given values, or the saved ones when left out.
   * Registrations run one at a time. One that had to be given up may still reach the server
   * late, so when it ends the current settings are sent again if they have changed since.
   */
  const registerPush = useCallback(
    async ({ scope, radiusKm, location } = {}) => {
      const current = prefsRef.current;
      if (current.notifyPermission !== 'granted') {
        return { ok: false, reason: 'notifications_denied' };
      }

      const values = Object.fromEntries(
        Object.entries({ scope, radiusKm, location }).filter(([, value]) => value != null),
      );
      if (Object.keys(values).length > 0) setPrefs(values, { includeLocation: false });

      const enqueue = () => {
        // One that has not started yet will pick up the values just saved.
        if (pushQueuedRef.current) return pushQueuedRef.current;
        const queued = pushTailRef.current.then(async () => {
          pushQueuedRef.current = null;
          const run = { over: false, open: null };
          const result = await runPushRegistration(run);
          if (run.open) resendAfter(run.open);
          return result;
        });
        pushQueuedRef.current = queued;
        pushTailRef.current = queued;
        return queued;
      };

      const resendAfter = async ({ request, endpoint, sent }) => {
        abandonedCountRef.current += 1;
        const late = await request.catch(() => null);
        abandonedCountRef.current -= 1;
        adoptOtherTab();
        const isLatest =
          lastRequestRef.current === request && samePushSettings(sent, pushSettings(prefsRef.current));
        if (!isLatest) enqueue();
        else if (late?.ok) recordPushSuccess(endpoint, sent, late.clientToken);
        // A failed latest request is not repeated here: that would loop on a struggling server.
        // The "not updated" note stays until `resyncPush` or the person tries again.
      };

      return enqueue();
    },
    [setPrefs, adoptOtherTab, runPushRegistration, recordPushSuccess],
  );

  const syncPushFromPrefs = useCallback(
    async (values) => {
      if (prefsRef.current.notifyPermission !== 'granted') return undefined;
      return registerPush(values);
    },
    [registerPush],
  );

  /** Send the saved settings if the server is not known to hold them. */
  const resyncPush = useCallback(() => {
    if (!('serviceWorker' in navigator)) return;
    adoptOtherTab();
    const p = prefsRef.current;
    if (p.notifyPermission !== 'granted' || (!p.complete && !p.wizardDismissed)) return;
    if (!serverIsUpToDate(p)) registerPush();
  }, [adoptOtherTab, registerPush]);

  const openPreferencesPanel = useCallback(() => {
    setShowPreferencesPanel(true);
    resyncPush();
  }, [resyncPush]);
  const closePreferencesPanel = useCallback(() => {
    flushPersistPrefs(prefsRef.current);
    setShowPreferencesPanel(false);
  }, []);

  const completeOnboarding = useCallback(
    async ({ scope, radiusKm, skipPush = false }) => {
      let loc = prefsRef.current.location;
      if (scopeNeedsLocation(scope) && !loc) {
        const closes = wizardClosesRef.current;
        loc = await requestGeolocation();
        // Closed while searching: a scope picked since then must not be replaced.
        if (wizardClosesRef.current !== closes) {
          syncPushFromPrefs();
          return { ok: true };
        }
      }
      const scopeFallback = effectiveScope(scope, Boolean(loc)) !== scope;

      const basePatch = {
        scope,
        radiusKm,
        location: loc,
        wizardDismissed: true,
      };

      if (!skipPush && prefsRef.current.notifyPermission === 'granted') {
        const result = await registerPush({ scope, radiusKm, location: loc });
        if (!result.ok) {
          if (result.reason === 'push_sw_pending') {
            if (scopeFallback) return { ok: true, scopeFallback: true };
            closeWizard();
            return { ok: true, pushDeferred: true };
          }
          // Not the scope: registerPush saved it, and the person may have picked another since.
          setPrefs({ wizardDismissed: true, complete: false });
          return result;
        }
      } else {
        setPrefs({ ...basePatch, complete: true }, { includeLocation: true });
      }
      // Saved with every alert on. Stay open so the wizard can say so.
      if (scopeFallback) return { ok: true, scopeFallback: true };
      closeWizard();
      return { ok: true };
    },
    [registerPush, syncPushFromPrefs, requestGeolocation, setPrefs, closeWizard],
  );

  const skipOnboarding = useCallback(() => {
    setPrefs({ wizardDismissed: true, complete: false });
    closeWizard();
  }, [setPrefs, closeWizard]);

  useEffect(() => {
    resyncPush();

    const onStorage = (event) => {
      if (event.key === STORAGE_KEYS.UI) adoptOtherTab({ otherIsNewer: true });
    };
    const onVisibility = () => {
      if (document.visibilityState === 'visible') resyncPush();
    };
    const sw = navigator.serviceWorker;
    sw?.addEventListener('controllerchange', resyncPush);
    window.addEventListener('online', resyncPush);
    window.addEventListener('storage', onStorage);
    document.addEventListener('visibilitychange', onVisibility);

    return () => {
      sw?.removeEventListener('controllerchange', resyncPush);
      window.removeEventListener('online', resyncPush);
      window.removeEventListener('storage', onStorage);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [resyncPush, adoptOtherTab]);

  useEffect(() => {
    if (!prefs.geoPermission || prefs.geoPermission === 'denied') return undefined;

    let lastPatchAt = 0;
    const PATCH_MIN_MS = 30_000;

    return watchUserPosition(
      (loc) => {
        if (prefsRef.current.geoPermission !== 'granted') return;
        setPrefs({ location: loc, locationUpdatedAt: new Date().toISOString() }, { persist: false });

        // Another tab may have changed the scope while this one waited for a position.
        adoptOtherTab();
        const { pushEndpoint, pushClientToken } = prefsRef.current;
        if (!pushEndpoint) return;

        // The server was told "all" while there was no position; now it can have the real scope.
        const wanted = pushSettings(prefsRef.current);
        const confirmed = loadConfirmedPush();
        if (confirmed && confirmed.scope !== wanted.scope) {
          syncPushFromPrefs();
          return;
        }

        const now = Date.now();
        if (now - lastPatchAt < PATCH_MIN_MS) return;
        lastPatchAt = now;

        if (!confirmed || !pushClientToken) {
          syncPushFromPrefs();
          return;
        }

        patchPushLocation(pushEndpoint, loc, pushClientToken)
          .catch(() => ({ ok: false }))
          .then((result) => {
            if (result.ok) {
              const latest = loadConfirmedPush();
              if (latest) saveConfirmedPush({ ...latest, location: loc });
            } else if (result.status === 401 || result.status === 404) {
              setPrefs({ pushEndpoint: null, pushClientToken: null });
            }
          });
      },
      {
        minDeltaM: 50,
        onError: (err) => {
          // Only a refusal is final; a timeout or a lost signal can recover by itself.
          if (geoErrorReason(err) !== 'denied') return;
          dropGeolocation('denied');
          syncPushFromPrefs();
        },
      },
    );
  }, [prefs.geoPermission, setPrefs, dropGeolocation, syncPushFromPrefs, adoptOtherTab]);

  return {
    prefs,
    setPrefs,
    showWizard,
    setShowWizard,
    openWizard,
    closeWizard,
    showPreferencesPanel,
    openPreferencesPanel,
    closePreferencesPanel,
    requestNotificationPermission,
    requestGeolocation,
    registerPush,
    syncPushFromPrefs,
    completeOnboarding,
    skipOnboarding,
    unsubscribeFromPush,
    flushPersistPrefs,
  };
}

export function shouldShowAlertWizard(isReady, prefs) {
  if (!isReady) return false;
  if (prefs.complete || prefs.wizardDismissed) return false;
  return true;
}
