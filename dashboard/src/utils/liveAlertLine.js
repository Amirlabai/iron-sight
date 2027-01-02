/**
 * Words for the one-line live alert summary on phones. Pure functions, no React.
 * Rule: the line may say too much, never too little.
 */

/** Most dangerous first: it gives the first name and the colour. Unknown types rank above a warning. */
const CATEGORY_RANK = {
  missiles: 0,
  terroristInfiltration: 1,
  hostileAircraftIntrusion: 2,
  earthQuake: 3,
  newsFlash: 5,
};
const UNKNOWN_RANK = 4;
const MINUTE_MS = 60_000;

const rankOf = (event) => CATEGORY_RANK[event.category] ?? UNKNOWN_RANK;

/** Same name as on the alert card in the sheet. */
const nameOf = (event) => (event.title || event.category || 'Alert').toUpperCase();

function israelOffsetMs(utcMs) {
  const wall = new Date(utcMs).toLocaleString('sv-SE', { timeZone: 'Asia/Jerusalem' });
  return Date.parse(`${wall.replace(' ', 'T')}Z`) - Math.floor(utcMs / 1000) * 1000;
}

/** Event start in epoch ms, or null. A time without an offset is Israel time, wherever the phone is. */
export function eventStartMs(time) {
  if (typeof time !== 'string' || !time) return null;
  const iso = time.replace(' ', 'T');
  if (/(Z|[+-]\d{2}:?\d{2})$/i.test(iso)) {
    const ms = Date.parse(iso);
    return Number.isFinite(ms) ? ms : null;
  }
  const wallMs = Date.parse(`${iso}Z`);
  if (!Number.isFinite(wallMs)) return null;
  const firstGuess = wallMs - israelOffsetMs(wallMs);
  return wallMs - israelOffsetMs(firstGuess);
}

/** "3 towns". A town in two alerts counts once; "+" means that an alert came without a town list. */
function describeTowns(events) {
  const names = new Set();
  let unnamed = 0;
  let incomplete = false;
  events.forEach((event) => {
    const towns = event.all_cities?.length
      ? event.all_cities
      : (event.clusters || []).flatMap((cluster) => cluster.cities || []);
    if (!towns.length) incomplete = true;
    towns.forEach((town) => {
      const name = typeof town === 'string' ? town : town?.name;
      if (name) names.add(name);
      else unnamed += 1;
    });
  });
  const count = names.size + unnamed;
  if (count === 0) return 'towns not listed';
  return `${count}${incomplete ? '+' : ''} ${count === 1 && !incomplete ? 'town' : 'towns'}`;
}

const ago = (minutes) => (minutes === 0 ? 'just now' : `${minutes} min ago`);

/** The newest start comes first; with different start times the first one is added. */
function describeStart(events, now) {
  const minutes = events
    .map((event) => eventStartMs(event.time))
    .filter((ms) => ms !== null)
    .map((ms) => Math.max(0, Math.floor((now - ms) / MINUTE_MS)));
  if (!minutes.length) return 'start time unknown';
  const newest = Math.min(...minutes);
  const oldest = Math.max(...minutes);
  return newest === oldest
    ? `started ${ago(newest)}`
    : `latest ${ago(newest)}, first ${ago(oldest)}`;
}

/**
 * @returns {{ title: string, category: string|undefined, detail: string }|null}
 *   null only when there is no live event.
 */
export function describeLiveAlerts(events, now) {
  if (!events?.length) return null;
  const ranked = [...events].sort((a, b) => rankOf(a) - rankOf(b));
  return {
    title: [...new Set(ranked.map(nameOf))].join(' + '),
    category: ranked[0].category,
    detail: [
      events.length > 1 && `${events.length} alerts`,
      describeTowns(events),
      describeStart(events, now),
    ].filter(Boolean).join(' | '),
  };
}

/** The setup wizard covers the map, so it has to wait while an alert is live. */
export function isWizardAllowed(liveEvents) {
  return !liveEvents?.length;
}
