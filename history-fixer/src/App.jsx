import React, { useState, useEffect, useMemo } from 'react';
import { MapContainer, TileLayer, Marker, Popup, Polyline, Polygon, useMap } from 'react-leaflet';
import { Shield, Clock, CheckCircle, SplitSquareVertical, Filter, RefreshCcw, Combine, Play } from 'lucide-react';
import OriginReplayView from './views/OriginReplayView';
import { fetchHistory, updateAlertOrigin, splitAlert, mergeAlerts, suggestOrigin, projectEntry, fetchTrainingExport } from './api/apiService';
import {
  ISRAEL_CENTER, DEFAULT_ZOOM, TACTICAL_RED, HIGHLIGHT_RED, ORIGINS_DATA,
  STRATEGIC_METADATA, TACTICAL_API_URL, API_PROXY_TARGET,
} from './utils/constants';
import { fetchHealth } from './api/apiService';
import { TACTICAL_BOUNDARIES } from './utils/tactical_geodata';
import {
  ORIGIN_FILTER_OPTIONS,
  filterHistoryByOrigin,
} from './utils/historyFilters';
import 'leaflet/dist/leaflet.css';
import './App.css';

// Fix Leaflet icons
import L from 'leaflet';
import icon from 'leaflet/dist/images/marker-icon.png';
import iconShadow from 'leaflet/dist/images/marker-shadow.png';
let DefaultIcon = L.icon({
    iconUrl: icon,
    shadowUrl: iconShadow,
    iconSize: [25, 41],
    iconAnchor: [12, 41]
});
L.Marker.prototype.options.icon = DefaultIcon;

function MapCenterer({ center, zoom }) {
  const map = useMap();
  useEffect(() => {
    if (center) map.setView(center, zoom || DEFAULT_ZOOM);
  }, [center, zoom, map]);
  return null;
}

function cityCount(ev) {
  return (ev.all_cities || []).length;
}

function passesCityCountFilter(ev, minCities, maxCities) {
  const n = cityCount(ev);
  const min = minCities === '' ? null : Number(minCities);
  const max = maxCities === '' ? null : Number(maxCities);
  if (min !== null && Number.isFinite(min) && n < min) return false;
  if (max !== null && Number.isFinite(max) && n > max) return false;
  return true;
}

function resolveEntryPin(origin, entryByOrigin, traj) {
  if (entryByOrigin?.[origin]?.length >= 2) {
    return entryByOrigin[origin];
  }
  if (traj?.origin_coords?.length >= 2) {
    return traj.origin_coords;
  }
  if (traj?.marker_coords?.length >= 2) {
    return traj.marker_coords;
  }
  return null;
}

async function projectPinForOrigin(event, originName, entryByOrigin) {
  const cached = resolveEntryPin(originName, entryByOrigin, null);
  if (cached) return cached;
  if (!event?.all_cities?.length) return null;
  try {
    const resp = await projectEntry({
      id: event.id,
      category: event.category,
      origin_name: originName,
    });
    return resp.origin_coords || null;
  } catch (err) {
    console.warn('PROJECT_ENTRY_FAILED', err);
    return null;
  }
}

function App() {
  const [history, setHistory] = useState([]);
  const [selectedEvent, setSelectedEvent] = useState(null);
  const [selectedIds, setSelectedIds] = useState(new Set());
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState('all');
  const [hideVerified, setHideVerified] = useState(false);
  const [queueFilter, setQueueFilter] = useState('all');
  const [minCities, setMinCities] = useState('');
  const [maxCities, setMaxCities] = useState('');
  const [originFilter, setOriginFilter] = useState('all');
  const [originMarker, setOriginMarker] = useState(null);
  const [originName, setOriginName] = useState('Gaza');
  const [mlSuggestion, setMlSuggestion] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [apiOnline, setApiOnline] = useState(null);
  const [activeTool, setActiveTool] = useState('audit');

  useEffect(() => {
    loadHistory();
  }, [filter]);

  const loadHistory = async () => {
    setLoading(true);
    setLoadError(null);
    try {
      try {
        await fetchHealth();
        setApiOnline(true);
      } catch (healthErr) {
        setApiOnline(false);
        throw new Error(
          `Cannot reach API via ${TACTICAL_API_URL}/api (proxy → ${API_PROXY_TARGET}). ` +
          `Run .\\scripts\\run-operator.ps1 or python backend/operator_main.py, then restart Vite. ${healthErr.message}`,
        );
      }

      const rows = await fetchHistory(filter);
      setHistory(rows);
      if (rows.length > 0) {
        await selectEvent(rows[0]);
      } else {
        setSelectedEvent(null);
        setOriginMarker(null);
        setMlSuggestion(null);
      }
    } catch (err) {
      console.error('HISTORY_LOAD_FAILED:', err);
      setLoadError(err.message || String(err));
      setHistory([]);
      setSelectedEvent(null);
    } finally {
      setLoading(false);
    }
  };

  const selectEvent = async (event) => {
    setSelectedEvent(event);
    const traj = event.trajectories?.[0];
    if (traj) {
      setOriginMarker(traj.origin_coords || traj.marker_coords);
      setOriginName(traj.origin);
    }
    setMlSuggestion(null);
    if (event.category === 'missiles' && event.all_cities?.length) {
      try {
        const suggestion = await suggestOrigin({
          id: event.id,
          category: event.category,
          allow_strategic: true,
        });
        if (suggestion.suggested) {
          setMlSuggestion(suggestion);
          if (!event.verified && suggestion.suggested) {
            setOriginName(suggestion.suggested);
            const pin = resolveEntryPin(
              suggestion.suggested,
              suggestion.entry_by_origin,
              traj,
            );
            if (pin) setOriginMarker(pin);
          }
        }
      } catch (err) {
        console.warn('ML_SUGGEST_FAILED', err);
      }
    }
  };

  const toggleSelection = (id, e) => {
    e.stopPropagation();
    const newSelection = new Set(selectedIds);
    if (newSelection.has(id)) {
      newSelection.delete(id);
    } else {
      newSelection.add(id);
    }
    setSelectedIds(newSelection);
  };

  const handleMarkerDrag = (e) => {
    const latlng = e.target.getLatLng();
    setOriginMarker([latlng.lat, latlng.lng]);
  };

  const displayedHistory = useMemo(() => {
    const queueFiltered = history.filter((ev) => {
      if (hideVerified && ev.verified) return false;
      if (queueFilter === 'needs_review' && ev.verified) return false;
      if (queueFilter === 'newsFlash' && ev.category !== 'newsFlash') return false;
      if (queueFilter === 'multi_origin') {
        const cands = ev.origin_candidates || [];
        const trajCount = (ev.trajectories || []).length;
        if (!(cands.length >= 2 || trajCount >= 2)) return false;
      }
      if (queueFilter === 'low_confidence') {
        const conf = ev.origin_ml_confidence;
        if (!(conf !== undefined && conf !== null && conf < 0.5)) return false;
      }
      return passesCityCountFilter(ev, minCities, maxCities);
    });
    return filterHistoryByOrigin(queueFiltered, originFilter);
  }, [history, hideVerified, queueFilter, minCities, maxCities, originFilter]);

  const cityFilterActive = minCities !== '' || maxCities !== '';
  const originFilterActive = originFilter !== 'all';
  const sidebarFiltersActive = cityFilterActive || originFilterActive;

  useEffect(() => {
    if (loading || loadError) return;
    if (displayedHistory.length === 0) {
      setSelectedEvent(null);
      setOriginMarker(null);
      setMlSuggestion(null);
      return;
    }
    if (!selectedEvent || !displayedHistory.some((e) => e.id === selectedEvent.id)) {
      selectEvent(displayedHistory[0]);
    }
  }, [displayedHistory, loading, loadError, selectedEvent?.id]);

  const handleVerify = async () => {
    if (!selectedEvent || !originMarker) return;
    setLoading(true);
    try {
      const resp = await updateAlertOrigin(
        selectedEvent.id,
        selectedEvent.category,
        originName,
        originMarker,
        mlSuggestion?.scores || selectedEvent.origin_ml_scores || null
      );
      if (resp.status === 'SUCCESS') {
        const updatedEvent = resp.event;
        setHistory(prev => prev.map(h => 
          h.id === updatedEvent.id ? updatedEvent : h
        ));
        setSelectedEvent(updatedEvent);
        const traj = updatedEvent.trajectories?.[0];
        if (traj) {
          setOriginName(traj.origin);
          setOriginMarker(traj.origin_coords || traj.marker_coords);
        }
        
        // Auto-select next unverified if available
        if (hideVerified) {
          const nextIndex = history.findIndex(h => h.id === selectedEvent.id) + 1;
          const next = history.slice(nextIndex).find(h => !h.verified);
          if (next) selectEvent(next);
        }
      }
    } catch (err) {
      alert("Update failed: " + err);
    } finally {
      setLoading(false);
    }
  };

  const handleSplit = async () => {
    if (!selectedEvent) return;
    if (!confirm("Are you sure you want to remove this merged group? It will need to be re-processed or split manually in the DB.")) return;
    
    setLoading(true);
    try {
      const resp = await splitAlert(selectedEvent.id, selectedEvent.category);
      if (resp.status === 'SUCCESS') {
        alert("Event removed successfully.");
        setSelectedEvent(null);
        loadHistory();
      }
    } catch (err) {
      alert("Split failed: " + err);
    } finally {
      setLoading(false);
    }
  };

  const handleMerge = async () => {
    if (selectedIds.size < 2) return;
    
    const selectedEvents = history.filter(h => selectedIds.has(h.id));
    const categories = new Set(selectedEvents.map(e => e.category));
    
    if (categories.size > 1) {
      alert("Operational Conflict: Cannot merge different threat categories (e.g. Missiles and Drones).");
      return;
    }
    
    const category = Array.from(categories)[0];
    if (!confirm(`Merge ${selectedIds.size} ${category} records into a single tactical event? (Originals will be purged)`)) return;
    
    setLoading(true);
    try {
      const resp = await mergeAlerts(Array.from(selectedIds), category);
      if (resp.status === 'SUCCESS') {
        setSelectedIds(new Set());
        loadHistory();
      }
    } catch (err) {
      alert("Merge failed: " + err);
    } finally {
      setLoading(false);
    }
  };

  const handleOriginLabelChange = async (newOrigin) => {
    setOriginName(newOrigin);
    const pin = resolveEntryPin(newOrigin, mlSuggestion?.entry_by_origin, selectedEvent?.trajectories?.[0]);
    if (pin) {
      setOriginMarker(pin);
      return;
    }
    if (selectedEvent) {
      const projected = await projectPinForOrigin(selectedEvent, newOrigin, mlSuggestion?.entry_by_origin);
      if (projected) setOriginMarker(projected);
    }
  };

  const storedTraj = selectedEvent?.trajectories?.[0];
  const storedOrigin = storedTraj?.origin_coords || storedTraj?.marker_coords;
  const storedTarget = storedTraj?.target_coords || selectedEvent?.center;
  const editTarget = storedTraj?.target_coords || selectedEvent?.center;

  return (
    <div className="history-auditor">
      <header className="auditor-header">
        <div className="flex items-center gap-2">
          <Shield className="text-blue-500" />
          <h1>IRON SIGHT <span>HISTORY AUDITOR</span></h1>
        </div>
        <div className="header-controls">
          <div className="tool-tabs" role="group" aria-label="Operator tool">
            <button
              type="button"
              className={`tool-tab ${activeTool === 'audit' ? 'active' : ''}`}
              onClick={() => setActiveTool('audit')}
            >
              Audit
            </button>
            <button
              type="button"
              className={`tool-tab ${activeTool === 'replay' ? 'active' : ''}`}
              onClick={() => setActiveTool('replay')}
            >
              Pipeline Replay
            </button>
          </div>

          <button 
            className={`filter-toggle ${hideVerified ? 'active' : ''}`}
            onClick={() => setHideVerified(!hideVerified)}
          >
            {hideVerified ? <CheckCircle size={14} /> : <Filter size={14} />}
            {hideVerified ? 'HIDE VERIFIED: ON' : 'SHOW ALL'}
          </button>
          
          <button onClick={() => loadHistory()} className="icon-btn" title="Reload History">
            <RefreshCcw size={16} />
          </button>
          
          <select value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="all">All Threats</option>
            <option value="missiles">Missiles</option>
            <option value="newsFlash">News Flash</option>
            <option value="hostileAircraftIntrusion">Drones</option>
            <option value="terroristInfiltration">Infiltration</option>
            <option value="earthQuake">Earthquake</option>
          </select>

          <select value={queueFilter} onChange={(e) => setQueueFilter(e.target.value)} title="Training queue">
            <option value="all">Queue: All</option>
            <option value="needs_review">Needs review</option>
            <option value="multi_origin">Multi-origin</option>
            <option value="low_confidence">Low ML confidence</option>
            <option value="newsFlash">News flash only</option>
          </select>

          <button
            className="icon-btn"
            title="Export verified training JSON"
            onClick={async () => {
              try {
                const data = await fetchTrainingExport('missiles', 'json');
                const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
                const url = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = 'training_export.json';
                a.click();
                URL.revokeObjectURL(url);
              } catch (e) {
                alert('Export failed: ' + e);
              }
            }}
          >
            Export
          </button>

          {selectedIds.size >= 2 && (
            <button className="merge-btn active" onClick={handleMerge}>
              <Combine size={14} /> MERGE ({selectedIds.size})
            </button>
          )}
        </div>
      </header>

      <main className="auditor-main">
        <aside className="event-sidebar">
          <div className="sidebar-header">
            <Filter size={14} />
            <span>
              EVENTS {displayedHistory.length}
              {history.length !== displayedHistory.length && ` / ${history.length}`}
            </span>
          </div>
          <div className="sidebar-filters">
            <label className="sidebar-filter-label" htmlFor="min-cities">Cities</label>
            <input
              id="min-cities"
              type="number"
              min={0}
              className="city-filter-input"
              placeholder="Min"
              value={minCities}
              onChange={(e) => setMinCities(e.target.value)}
              title="Minimum number of cities"
            />
            <span className="city-filter-sep">–</span>
            <input
              id="max-cities"
              type="number"
              min={0}
              className="city-filter-input"
              placeholder="Max"
              value={maxCities}
              onChange={(e) => setMaxCities(e.target.value)}
              title="Maximum number of cities"
            />
          </div>
          <div className="sidebar-filters">
            <label className="sidebar-filter-label" htmlFor="origin-filter">Origin</label>
            <select
              id="origin-filter"
              className="origin-filter-select"
              value={originFilter}
              onChange={(e) => setOriginFilter(e.target.value)}
              title="Filter by launch origin"
            >
              <option value="all">All</option>
              {ORIGIN_FILTER_OPTIONS.map((origin) => (
                <option key={origin} value={origin}>{origin}</option>
              ))}
            </select>
            {sidebarFiltersActive && (
              <button
                type="button"
                className="city-filter-clear"
                onClick={() => {
                  setMinCities('');
                  setMaxCities('');
                  setOriginFilter('all');
                }}
                title="Clear sidebar filters"
              >
                Clear
              </button>
            )}
          </div>
          <div className="event-list">
            {loading && (
              <div className="sidebar-status">Loading archive…</div>
            )}
            {!loading && loadError && (
              <div className="sidebar-status sidebar-status-error">
                <p>{loadError}</p>
                <p className="sidebar-hint">
                  UI: {TACTICAL_API_URL}/api → backend {API_PROXY_TARGET}
                </p>
              </div>
            )}
            {!loading && !loadError && history.length === 0 && (
              <div className="sidebar-status">
                Archive returned no events. Check MongoDB and category filter.
              </div>
            )}
            {!loading && !loadError && history.length > 0 && displayedHistory.length === 0 && (
              <div className="sidebar-status">
                {history.length} loaded; none match the current filters
                {cityFilterActive && ` (cities ${minCities || '0'}–${maxCities || '∞'})`}
                {originFilterActive && ` (origin ${originFilter})`}.
              </div>
            )}
            {displayedHistory.map(ev => (
              <div 
                key={ev.id} 
                className={`event-card ${selectedEvent?.id === ev.id ? 'active' : ''} ${ev.verified ? 'verified' : ''} ${selectedIds.has(ev.id) ? 'selected' : ''}`}
                onClick={() => selectEvent(ev)}
              >
                <div className="selection-area" onClick={(e) => toggleSelection(ev.id, e)}>
                  <input 
                    type="checkbox" 
                    checked={selectedIds.has(ev.id)} 
                    onChange={() => {}} // Handled by onClick on parent
                  />
                </div>
                <div className="card-content">
                  <div className="event-meta">
                    <span className="event-time">{ev.time || '00:00:00'}</span>
                    <span className="event-id">#{ev.id}</span>
                  </div>
                  <div className="event-title">
                    {ev.title || ev.category}
                    {ev.verified && <CheckCircle size={14} className="text-green-500 ml-auto" />}
                  </div>
                  <div className="event-details">
                    {ev.all_cities?.length} Cities • {ev.manual_origin || ev.trajectories?.[0]?.origin || 'Unknown'}
                    {ev.lifecycle_status ? ` • ${ev.lifecycle_status}` : ''}
                  </div>
                </div>
              </div>
            ))}
          </div>
        </aside>

        {activeTool === 'replay' ? (
          <section className="replay-view">
            <OriginReplayView selectedEvent={selectedEvent} active={activeTool === 'replay'} />
          </section>
        ) : (
        <section className="map-view">
          <MapContainer center={ISRAEL_CENTER} zoom={DEFAULT_ZOOM} style={{ height: '100%', width: '100%' }}>
            {/* Esri has no dark tiles above zoom 16; Leaflet scales them up. */}
            <TileLayer
              attribution="Tiles &copy; Esri"
              url="https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}"
              maxNativeZoom={16}
            />
            <TileLayer
              url="https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}"
              maxNativeZoom={16}
            />
            <MapCenterer center={selectedEvent?.center} />
            
            {selectedEvent && (
              <>
                {/* Origin Highlights */}
                {selectedEvent.trajectories?.map((traj, idx) => {
                  const boundary = TACTICAL_BOUNDARIES[traj.origin];
                  if (!boundary) return null;
                  const color = STRATEGIC_METADATA[traj.origin]?.color || HIGHLIGHT_RED;
                  return (
                    <Polygon
                      key={`highlight-${idx}`}
                      positions={boundary}
                      pathOptions={{ fillColor: color, fillOpacity: 0.08, color, weight: 1 }}
                    />
                  );
                })}

                {/* Cluster Points (Safety Guarded) */}
                {selectedEvent.all_cities?.filter(c => c.coords).map((city, idx) => (
                  <Marker key={idx} position={city.coords} icon={L.divIcon({ className: 'city-dot' })}>
                    <Popup>{city.name}</Popup>
                  </Marker>
                ))}

                {/* Stored trajectory (archive geometry audit) */}
                {storedOrigin && storedTarget && (
                  <Polyline
                    positions={[storedOrigin, storedTarget]}
                    color="#888"
                    weight={2}
                    dashArray="4, 8"
                    opacity={0.7}
                  />
                )}

                {/* Current edit line */}
                {originMarker && editTarget && (
                  <Polyline 
                    positions={[originMarker, editTarget]} 
                    color={HIGHLIGHT_RED} 
                    weight={2} 
                    dashArray="5, 10" 
                  />
                )}

                {/* Draggable Origin Marker */}
                {originMarker && (
                  <Marker 
                    position={originMarker} 
                    draggable={true} 
                    eventHandlers={{ dragend: handleMarkerDrag }}
                  >
                    <Popup>
                      <div className="origin-popup">
                        <strong>ORIGIN: {originName}</strong>
                        <p>Drag to fix position</p>
                      </div>
                    </Popup>
                  </Marker>
                )}
              </>
            )}
          </MapContainer>
        </section>
        )}

        {activeTool === 'audit' && (
        <aside className="control-panel">
          {selectedEvent ? (
            <div className="control-content">
              <h3>TACTICAL AUDIT</h3>
              <div className="data-group">
                <label>EVENT ID</label>
                <div>{selectedEvent.id}</div>
              </div>
              <div className="data-group">
                <label>CATEGORY</label>
                <div className="capitalize">{selectedEvent.category}</div>
              </div>
              
              {mlSuggestion && Object.keys(mlSuggestion.scores || {}).length > 0 && (
                <div className="data-group ml-scores-panel">
                  <label>ML ORIGIN SCORES</label>
                  <div className="ml-scores-list">
                    {Object.entries(mlSuggestion.scores).map(([origin, score]) => (
                      <button
                        key={origin}
                        type="button"
                        className={`ml-score-row ${origin === mlSuggestion.suggested ? 'suggested' : ''}`}
                        onClick={() => {
                          setOriginName(origin);
                          const pin = resolveEntryPin(origin, mlSuggestion?.entry_by_origin, selectedEvent?.trajectories?.[0]);
                          if (pin) setOriginMarker(pin);
                        }}
                      >
                        <span>{origin}</span>
                        <span>{typeof score === 'number' ? score.toFixed(3) : score}</span>
                      </button>
                    ))}
                  </div>
                  <div className="mono-text">
                    Suggested: {mlSuggestion.suggested} ({mlSuggestion.resolved_by})
                    {mlSuggestion.confidence != null && ` conf=${Number(mlSuggestion.confidence).toFixed(2)}`}
                  </div>
                </div>
              )}

              <div className="data-group">
                <label>ORIGIN LABEL</label>
                <select 
                  value={originName} 
                  onChange={(e) => handleOriginLabelChange(e.target.value)}
                >
                  {Object.keys(ORIGINS_DATA).map(o => <option key={o} value={o}>{o}</option>)}
                  <option value="North Iran">North Iran</option>
                  <option value="Iraq">Iraq</option>
                  <option value="Other">Other</option>
                </select>
              </div>

              <div className="data-group">
                <label>COORDINATES</label>
                <div className="mono-text">
                  {originMarker ? `${originMarker[0].toFixed(4)}, ${originMarker[1].toFixed(4)}` : 'N/A'}
                </div>
              </div>

              <div className="action-buttons">
                <button 
                  className="verify-btn" 
                  onClick={handleVerify} 
                  disabled={loading}
                >
                  <CheckCircle size={18} /> COMMIT & VERIFY
                </button>

                {selectedEvent.category === 'missiles' && (
                  <button
                    type="button"
                    className="replay-btn"
                    onClick={() => setActiveTool('replay')}
                    disabled={loading}
                  >
                    <Play size={18} /> REPLAY PIPELINE
                  </button>
                )}
                
                <button 
                  className="split-btn" 
                  onClick={handleSplit}
                  disabled={loading}
                >
                  <SplitSquareVertical size={18} /> SPLIT / REMOVE
                </button>
              </div>

              <div className="cities-breakdown">
                <label>
                  CITIES ({selectedEvent.all_cities?.length})
                  <button
                    type="button"
                    className="copy-cities-btn"
                    onClick={() => {
                      const text = (selectedEvent.all_cities || []).map((c) => c.name).join(', ');
                      navigator.clipboard?.writeText(text);
                    }}
                  >
                    Copy
                  </button>
                </label>
                <div className="city-chips">
                  {selectedEvent.all_cities?.map((c, i) => (
                    <span key={i} className="city-chip">{c.name}</span>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            <div className="no-selection">
              <Clock size={48} />
              <p>Select an event to begin audit</p>
            </div>
          )}
        </aside>
        )}
      </main>
    </div>
  );
}

export default App;
