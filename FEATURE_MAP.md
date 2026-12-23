# Feature map

Single page (`index.html` → `src/main.jsx`). The Python server serves `dist/`, `/api/devices` (10 s snapshot), `/api/live` (1 s metrics), `/api/problems` (7-day problem history, polled every 60 s and when `problemsRevision` in `/api/devices` changes), and `/api/monitor` (off-site probe snapshot when `MISSION_CONTROL_MONITOR_STATE` is set).

## Header (`src/main.jsx`, `src/chrome.css`, `src/alerts.css`)
| Element | Selector | Notes |
|---|---|---|
| Summary | `.mc-summary` | `NETWORK UP` / `NETWORK DEGRADED` / `TELEMETRY STALE`; `.mc-warn` when not healthy |
| Refresh | `button[aria-label="Refresh telemetry"]` | Polls `/api/devices` now |
| Settings | `button[aria-label="Settings"]` → `#mc-settings-panel` | Layout, Style (look), Theme toggles, Thresholds (`localStorage['mc-thresholds']`), and Device order (`ol.mc-device-order`, Move up / Move down per device, saved in `localStorage['mc-device-order']`); Escape closes |
| Host incidents | `nav.mc-incidents[aria-label="Host incidents"]` | One `button.mc-incident` per down or stale host, in display order. `.mc-incident-down` / `.mc-incident-stale`. Expected-offline and degraded hosts are not listed |
| Telemetry failure | `.mc-incidents-global[role="status"]` | Replaces the host list while `/api/devices` fails and hosts were loaded |

Pressing an incident button sends a reveal request to the active layout: the target gets focus, scrolls into view and briefly carries `.mc-revealed`.

## What happened (`src/timeline/`)
Above the external monitor and both layouts. Wording, durations and day grouping are in `timeline.js`; `useProblems.js` polls.

| Element | Selector | Notes |
|---|---|---|
| Timeline | `section.mc-tl[aria-labelledby="mc-tl-title"]` | Up to 3 problems (ongoing ones, then ones from today and yesterday), grouped in `.mc-tl-day` |
| Entry | `li.mc-tl-entry` | Start, severity icon, `.mc-tl-what`, `.mc-tl-outcome` (`.mc-tl-open` when ongoing or unknown) |
| Show all | `button.mc-tl-more` | Expands to a scrolling `.mc-tl-all` region |
| Message | `.mc-tl-note[role="status"]` | Loading, no problems, nothing recorded while a host is unhealthy, failed, or a server without the endpoint |
| Host problems | `section.mc-tl-host` | Focus only, in `#host-panel` below the metrics |

## Layouts
Chosen in Settings, stored in `localStorage['mc-view']` (`overview` default, `focus`). Look in `localStorage['mc-look']` (`clean` default, `terminal`).

- **Overview** (`src/overview/`): `section.device-grid` of `article.device-card#device-card-<id>`. Incident → focuses that card.
- **Focus** (`src/focus/`): `.fleet[role="tablist"]` of `button.tile#host-tab-<index>`, panel `#host-panel`. Selection is `location.hash` = encoded host id. Keys: `←`/`→`, `1`–`9`. Incident → sets the hash and focuses that tab.

## Tests
- `node-tests/timeline.test.js`: problem wording, durations, unobserved ends, and day grouping across midnight and clock changes.
- `node-tests/incidents.test.js`: which hosts the header lists and the global-failure split.
- `node-tests/focus.test.js`: hash selection, host keys, alert counts.
