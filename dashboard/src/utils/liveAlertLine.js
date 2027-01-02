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
/** Older than this, or in the future: the phone clock is wrong, so no "min ago" is shown. */
const MAX_AGE_MS = 3 * 60 * MINUTE_MS;
const MAX_AHEAD_MS = MINUTE_MS;

const DEFAULT_NAME = 'ALERT';
/** Same words as the simulation note on the map (MapViewer.jsx). */
const SIMULATION_MARK = ' (SIMULATION EXERCISE)';

const isText = (value) => typeof value === 'string' && value.trim() !== '';
const asList = (value) => (Array.isArray(value) ? value : []);

/** Only an explicit `true` counts: a real alert must never get the simulation mark. */
const isSimulation = (event) => event?.is_simulation === true;

const rankOf = (event) => CATEGORY_RANK[event?.category] ?? UNKNOWN_RANK;

/** Same name as on the alert card in the sheet. */
function nameOf(event) {
  const name = [event?.title, event?.category].find(isText)?.toUpperCase() ?? DEFAULT_NAME;
  return isSimulation(event) ? name + SIMULATION_MARK : name;
}

function israelOffsetMs(utcMs) {
  const wall = new Date(utcMs).toLocaleString('sv-SE', { timeZone: 'Asia/Jerusalem' });
  return Date.parse(`${wall.replace(' ', 'T')}Z`) - Math.floor(utcMs / 1000) * 1000;
}

/** Event time in epoch ms, or null. A time without an offset is Israel time, wherever the phone is. */
export function eventTimeMs(time) {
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
    const listed = asList(event?.all_cities);
    const towns = listed.length
      ? listed
      : asList(event?.clusters).flatMap((cluster) => asList(cluster?.cities));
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

/**
 * "13:57 (3 min ago)": the newest event time, as on its card in the sheet (Israel time).
 * It does not say "started" or "latest": the server sets this time to the newest alert when
 * alerts merge, and keeps the old one when the same alert comes back with more towns.
 */
function describeTime(events, now) {
  const times = events.map((event) => eventTimeMs(event?.time)).filter((ms) => ms !== null);
  if (!times.length) return 'time unknown';
  const newest = Math.max(...times);
  const clock = new Date(newest).toLocaleTimeString('en-GB', {
    timeZone: 'Asia/Jerusalem', hour: '2-digit', minute: '2-digit',
  });
  const ageMs = now - newest;
  if (ageMs < -MAX_AHEAD_MS || ageMs > MAX_AGE_MS) return clock;
  const minutes = Math.max(0, Math.floor(ageMs / MINUTE_MS));
  return `${clock} (${minutes === 0 ? 'just now' : `${minutes} min ago`})`;
}

/**
 * @returns {{ title: string, category: string|undefined, detail: string }|null}
 *   null only when there is no live event. Never throws: an odd event must not hide the line.
 */
export function describeLiveAlerts(events, now) {
  if (!events?.length) return null;
  const countLabel = events.length > 1 ? `${events.length} alerts` : null;
  try {
    // Real alerts before simulated ones, then the most dangerous type.
    const ranked = [...events].sort((a, b) => (
      isSimulation(a) - isSimulation(b) || rankOf(a) - rankOf(b)
    ));
    const real = ranked.filter((event) => !isSimulation(event));
    return {
      title: [...new Set(ranked.map(nameOf))].join(' + '),
      category: ranked[0]?.category,
      detail: [
        countLabel,
        describeTowns(events),
        describeTime(real.length ? real : ranked, now),
      ].filter(Boolean).join(' | '),
    };
  } catch {
    return { title: DEFAULT_NAME, category: undefined, detail: countLabel ?? '1 alert' };
  }
}

/**
 * The setup wizard covers the screen, so it waits while an alert is live, and on a
 * phone also while the sheet is open (someone is reading it).
 */
export function isWizardAllowed(liveEvents, isPhoneSheetOpen = false) {
  return !liveEvents?.length && !isPhoneSheetOpen;
}
