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
import { DEFAULT_MAP_ZOOM_LEVELS } from '../utils/mapZoomLevels';
import {
  loadMergedPrefs,
  schedulePersistPrefs,
  flushPersistPrefs,
  disposePersistPrefs,
  partitionsForPatch,
  patchIncludesLocation,
} from '../utils/alertPrefsStorage';

export const DEFAULT_PREFS = {
  complete: false,
  notifyPermission: 'default',
  geoPermission: 'denied',
  /** Why the last location request failed (see locationStatus.js). Not saved. */
  geoError: null,
  scope: 'all',
  radiusKm: DEFAULT_RADIUS_KM,
  location: null,
  locationUpdatedAt: null,
  pushEndpoint: null,
  pushClientToken: null,
  wizardDismissed: false,
  showUserLocationOnMap: true,
  mapZoomLevels: { ...DEFAULT_MAP_ZOOM_LEVELS },
};

/** "Near me" and "Exact" never match without location access, so they may not outlive it. */
function withUsableScope(prefs) {
  const scope = effectiveScope(prefs.scope, prefs.geoPermission === 'granted');
  return scope === prefs.scope ? prefs : { ...prefs, scope };
}

/** The browser's own answer wins over a saved one, which can be out of date. */
function liveNotifyPermission() {
  return typeof Notification === 'undefined' ? 'default' : Notification.permission;
}

function loadPrefs() {
  const saved = loadMergedPrefs({ ...DEFAULT_PREFS });
  const prefs = withUsableScope({ ...saved, notifyPermission: liveNotifyPermission() });
  return { prefs, scopeWidened: prefs.scope !== saved.scope };
}

/** What the push server should hold. Until a position is known, ask for every alert. */
function pushSettings({ scope, radiusKm, location }) {
  return { scope: effectiveScope(scope, Boolean(location)), radiusKm, location };
}

function samePushSettings(a, b) {
  return a.scope === b.scope && a.radiusKm === b.radiusKm && a.location === b.location;
}

export function useAlertPreferences() {
  const [boot] = useState(loadPrefs);
  const [prefs, setPrefsState] = useState(boot.prefs);
  const [showWizard, setShowWizard] = useState(false);
  const [showPreferencesPanel, setShowPreferencesPanel] = useState(false);
  // Always the newest values: written together with the state, not after the next render.
  const prefsRef = useRef(prefs);
  const pushTailRef = useRef(Promise.resolve());
  const pushQueuedRef = useRef(null);
  const pushedSettingsRef = useRef(null);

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
  const closeWizard = useCallback(() => setShowWizard(false), []);
  const openPreferencesPanel = useCallback(() => setShowPreferencesPanel(true), []);
  const closePreferencesPanel = useCallback(() => {
    flushPersistPrefs(prefsRef.current);
    setShowPreferencesPanel(false);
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

  /** One registration. Settings are read right before each send, so a newer choice always wins. */
  const sendPushRegistration = useCallback(async () => {
    try {
      const vapidKey = await fetchVapidPublicKey();
      const subscription = await subscribeToPush(vapidKey);
      let sent;
      let syncResult;
      do {
        sent = pushSettings(prefsRef.current);
        syncResult = await syncPushSubscription({ subscription, ...sent });
        if (!syncResult.ok) {
          setPrefs({ pushEndpoint: subscription.endpoint, complete: false }, { includeLocation: false });
          return syncResult;
        }
        pushedSettingsRef.current = sent;
      } while (!samePushSettings(sent, pushSettings(prefsRef.current)));

      setPrefs(
        {
          pushEndpoint: subscription.endpoint,
          pushClientToken: syncResult.clientToken,
          complete: true,
          wizardDismissed: true,
        },
        { includeLocation: false },
      );

      return syncResult;
    } catch (err) {
      if (!import.meta.env.PROD) console.warn('Push registration failed:', err);
      const swNotReady =
        typeof err?.message === 'string' &&
        (err.message.includes('Service worker') ||
          err.message.includes('service worker') ||
          err.message.includes('Push subscribe timed out'));
      if (swNotReady) {
        setPrefs({ complete: true, wizardDismissed: true }, { includeLocation: false });
        return {
          ok: false,
          reason: 'push_sw_pending',
          message: err.message,
        };
      }
      setPrefs({ complete: false }, { includeLocation: false });
      return { ok: false, reason: err.message };
    }
  }, [setPrefs]);

  /**
   * Register for push with the given values, or the saved ones when left out.
   * Registrations run one at a time so an older one cannot reach the server last.
   */
  const registerPush = useCallback(
    async ({ scope, radiusKm, location } = {}) => {
      const current = prefsRef.current;
      if (current.notifyPermission !== 'granted') {
        return { ok: false, reason: 'notifications_denied' };
      }

      setPrefs(
        {
          scope: scope ?? current.scope,
          radiusKm: radiusKm ?? current.radiusKm,
          location: location ?? current.location,
        },
        { includeLocation: false },
      );

      // One that has not started yet will pick up the values just saved.
      if (!pushQueuedRef.current) {
        const run = pushTailRef.current.then(() => {
          pushQueuedRef.current = null;
          return sendPushRegistration();
        });
        pushQueuedRef.current = run;
        pushTailRef.current = run;
      }
      return pushQueuedRef.current;
    },
    [setPrefs, sendPushRegistration],
  );

  const syncPushFromPrefs = useCallback(
    async (values) => {
      if (prefsRef.current.notifyPermission !== 'granted') return undefined;
      return registerPush(values);
    },
    [registerPush],
  );

  const completeOnboarding = useCallback(
    async ({ scope, radiusKm, skipPush = false }) => {
      let loc = prefsRef.current.location;
      if (scopeNeedsLocation(scope) && !loc) {
        loc = await requestGeolocation();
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
          setPrefs({ ...basePatch, complete: false }, { includeLocation: true });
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
    [registerPush, requestGeolocation, setPrefs, closeWizard],
  );

  const skipOnboarding = useCallback(() => {
    setPrefs({ wizardDismissed: true, complete: false });
    closeWizard();
  }, [setPrefs, closeWizard]);

  useEffect(() => {
    if (!('serviceWorker' in navigator)) return undefined;

    const p = prefsRef.current;
    if (p.notifyPermission !== 'granted') return undefined;
    if (p.pushEndpoint && !boot.scopeWidened) return undefined;
    if (!p.complete && !p.wizardDismissed) return undefined;

    let cancelled = false;

    const retryDeferredPush = async ({ force = false } = {}) => {
      if (cancelled || (prefsRef.current.pushEndpoint && !force)) return;
      const result = await registerPush();
      if (!import.meta.env.PROD && !result.ok) {
        console.warn('Deferred push retry:', result.reason || result.message);
      }
    };

    // The server may still hold the scope that was just widened on load.
    retryDeferredPush({ force: boot.scopeWidened });

    const onControllerChange = () => {
      retryDeferredPush();
    };
    navigator.serviceWorker.addEventListener('controllerchange', onControllerChange);

    return () => {
      cancelled = true;
      navigator.serviceWorker.removeEventListener('controllerchange', onControllerChange);
    };
  }, [registerPush, boot]);

  useEffect(() => {
    if (!prefs.geoPermission || prefs.geoPermission === 'denied') return undefined;

    let lastPatchAt = 0;
    const PATCH_MIN_MS = 30_000;

    return watchUserPosition(
      (loc) => {
        if (prefsRef.current.geoPermission !== 'granted') return;
        setPrefs({ location: loc, locationUpdatedAt: new Date().toISOString() }, { persist: false });

        const { pushEndpoint, pushClientToken } = prefsRef.current;
        if (!pushEndpoint || !pushClientToken) return;

        // The server was told "all" while there was no position; now it can have the real scope.
        const pushed = pushedSettingsRef.current;
        if (pushed && pushed.scope !== pushSettings(prefsRef.current).scope) {
          syncPushFromPrefs();
          return;
        }

        const now = Date.now();
        if (now - lastPatchAt < PATCH_MIN_MS) return;
        lastPatchAt = now;

        patchPushLocation(pushEndpoint, loc, pushClientToken).then((result) => {
          if (result.ok) return;
          if (result.status === 401 || result.status === 404) {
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
  }, [prefs.geoPermission, setPrefs, dropGeolocation, syncPushFromPrefs]);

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
