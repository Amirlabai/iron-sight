import React from 'react';
import { TriangleAlert } from 'lucide-react';
import { FEED_NO_DATA } from '../../utils/liveFeed';
import { NO_DATA_TITLE, NO_DATA_WARNING, getLastUpdateLabel } from '../../utils/statusLabels';
import './NoLiveDataBanner.css';

/** Shown in every view mode (live, archive, timeframe) while there is no live data. */
export default function NoLiveDataBanner({ liveFeed }) {
  if (liveFeed.state !== FEED_NO_DATA) return null;
  return (
    <div className="no-data-banner" role="alert">
      <span className="no-data-banner__title">
        <TriangleAlert size={18} aria-hidden="true" />
        {NO_DATA_TITLE}
      </span>
      <span className="no-data-banner__detail">{getLastUpdateLabel(liveFeed.lastUpdateAt)}</span>
      <span className="no-data-banner__detail">{NO_DATA_WARNING}</span>
    </div>
  );
}
