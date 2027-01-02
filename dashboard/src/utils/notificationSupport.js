/** iPhone or iPad. iPadOS reports itself as a Mac, so a Mac with a touch screen is an iPad. */
export function isIosDevice(nav = globalThis.navigator) {
  const ua = nav?.userAgent || '';
  if (/iPhone|iPad|iPod/.test(ua)) return true;
  return /Macintosh/.test(ua) && (nav?.maxTouchPoints ?? 0) > 1;
}

/** True when the app was opened from its Home Screen icon. */
export function isStandaloneApp(win = globalThis.window) {
  return (
    win?.navigator?.standalone === true ||
    win?.matchMedia?.('(display-mode: standalone)')?.matches === true
  );
}

/**
 * Whether this page can ask for notification permission at all.
 * iOS only exposes `Notification` to an app opened from the Home Screen.
 *
 * @returns {'supported' | 'ios-install' | 'unsupported'}
 */
export function getNotificationSupport(win = globalThis.window) {
  if (win && 'Notification' in win) return 'supported';
  if (isIosDevice(win?.navigator) && !isStandaloneApp(win)) return 'ios-install';
  return 'unsupported';
}

export const NOTIFICATION_SUPPORT_TEXT = {
  'ios-install':
    'On iPhone and iPad (iOS 16.4 or later), notifications only work from the Home Screen. Open this page in Safari, tap Share, then Add to Home Screen. Open Iron Sight from there and turn notifications on.',
  unsupported:
    'This browser does not support notifications, so Iron Sight can only warn you while it is open.',
};
