/* Plain markup on purpose: no context, router, map or icon library, which may be what broke. */
import React from 'react';
import '../LiveData/NoLiveDataBanner.css';
import './ErrorNotices.css';

function ReloadButton() {
  return (
    <button type="button" className="return-live-btn error-reload-btn" onClick={() => window.location.reload()}>
      RELOAD
    </button>
  );
}

/** Last resort, when nothing else is left on the screen. */
export function AppStoppedScreen() {
  return (
    <div className="app-stopped" role="alert">
      <h1 className="app-stopped__title">IRON SIGHT STOPPED WORKING</h1>
      <p>Alerts are not being shown. Reload the page.</p>
      <ReloadButton />
    </div>
  );
}

/** Strip under the header, like the no live data strip. `parts`: names of what stopped. */
export function PartsStoppedBanner({ parts }) {
  if (parts.length === 0) return null;
  return (
    <div className="no-data-banner" role="alert">
      <span className="no-data-banner__title">PART OF THE APP STOPPED</span>
      <span className="no-data-banner__detail">{`Not working: ${parts.join(', ')}`}</span>
      <span className="no-data-banner__detail">Alerts may be missing until you reload</span>
      <ReloadButton />
    </div>
  );
}

/** In place of the map, so that an empty area is not read as "no alerts". */
export function MapStoppedNotice() {
  return (
    <div className="map-wrapper part-stopped">
      <p className="part-stopped__title">MAP STOPPED</p>
      <p>Alerts are not drawn here</p>
    </div>
  );
}

/** In place of the alert list: the side panel, or the open sheet on a phone. */
export function AlertListStoppedNotice() {
  return (
    <aside className="sidebar part-stopped list-stopped">
      <p className="part-stopped__title">ALERT LIST STOPPED</p>
      <p>Alerts may be missing. Reload the page.</p>
      <ReloadButton />
    </aside>
  );
}
