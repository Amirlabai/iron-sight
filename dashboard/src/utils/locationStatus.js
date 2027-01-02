const LOCATION_SCOPES = ['radius', 'exact'];

const ERROR_TEXT = {
  denied: 'Location is blocked. Allow it for this site in your browser or phone settings, then try again.',
  timeout: 'Finding your location took too long. Try again.',
  unavailable: 'Your device could not find your location. Try again.',
  unsupported: 'This browser does not support location.',
};

/** Map a GeolocationPositionError to the reason stored in `prefs.geoError`. */
export function geoErrorReason(err) {
  if (err?.code === 1) return 'denied';
  if (err?.code === 3) return 'timeout';
  return 'unavailable';
}

/** What went wrong and what it means for the person's alerts. */
export function geoErrorText(reason) {
  if (!reason) return '';
  return `${ERROR_TEXT[reason] || ERROR_TEXT.unavailable} Your alert scope is All alerts.`;
}

export function scopeNeedsLocation(scope) {
  return LOCATION_SCOPES.includes(scope);
}

/** A location scope matches nothing without a location, so fall back to every alert. */
export function effectiveScope(scope, hasLocation) {
  return scopeNeedsLocation(scope) && !hasLocation ? 'all' : scope || 'all';
}
