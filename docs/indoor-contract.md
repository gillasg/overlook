# Indoor replay contract (Security console)

Author: Angad Gill

The Security console (`web/js/indoor.js`) renders outside MapLibre from one
replay payload served by `GET /api/indoor`. The loader prefers the real replay
artifact at `data/indoor_demo/indoor.json`; when it is absent it serves the
bundled synthetic demo `web/indoor-demo.json` (regenerate both with
`python tools/generate_indoor_demo.py`). **All translation between the payload
and the UI happens in one module, `web/js/indoor_adapter.js`** — if the real
contract differs from the shape below, adapt there only.

## Assumed shape

```jsonc
{
  "synthetic": true,               // false/absent for real replays
  "label": "Synthetic demo replay — generated fixtures, not live cameras",
  "floor": {"id": "floor-1", "name": "Level 1", "width_m": 36, "height_m": 24},
  "timeline": {"duration_s": 3600, "start_label": "09:00"},
  "cameras": [
    {"id": "cam-entry", "name": "Entrance", "x": 2, "y": 12,
     "fov_deg": 80, "heading_deg": 90, "range_m": 16, "thumbnail_url": null}
  ],
  "zones": [
    {"id": "zone-lobby", "name": "Lobby",
     "polygon": [[0, 8], [12, 8], [12, 16], [0, 16]], "measured": true},
    {"id": "zone-service", "name": "Service corridor",
     "polygon": [[26, 18], [36, 18], [36, 24], [26, 24]], "measured": false}
  ],
  "detections": [                  // metre positions, t = seconds from start
    {"track_id": "p1", "camera_id": "cam-entry", "t": 120, "x": 4.2, "y": 12.0,
     "zone_id": "zone-lobby", "label": "person"}
  ],
  // trajectories are accepted too: [{track_id, camera_id, points: [{t, x, y}]}]
  "headcounts": {                  // per-zone counts over time
    "zone-lobby": [{"t": 0, "count": 2}]
  },
  "searchIndex": [                 // plain-English footage search entries
    {"id": "s1", "track_id": "p1", "camera_id": "cam-entry", "t": 600,
     "zone_id": "zone-lobby", "label": "person",
     "description": "person in red jacket walking east", "score": 0.91}
  ],
  "reid": {                        // calibrated: below threshold => abstained
    "threshold": 0.72,
    "candidates": [
      {"from_track": "p1", "to_track": "p2", "similarity": 0.58,
       "decision": "abstained", "reason": "below the calibrated threshold"}
    ]
  },
  "opsReport15m": {
    "window_label": "09:45–10:00",
    "zones": [{"zone_id": "zone-lobby", "name": "Lobby", "peak": 3, "mean": 1.8}],
    "highlights": ["…"]
  }
}
```

Accepted spelling variants (normalised in the adapter): `trajectories[].points`
or `.samples`, `headcounts` as a map, a `[{zone_id, series}]` list, or flat
`[{t, zone_id, count}]` rows; per-zone `headcount_series` inline in `zones[]`;
`reidCandidates` at the top level; `ops_report_15m`.

## Semantics that must not change

- **Coordinates are metres** on a floor plan whose origin is the top-left.
  `heading_deg` is a compass heading (0 = north / −y, clockwise), so a cone
  edge at heading *h* and range *r* lands at `(x + r·sin h, y − r·cos h)`.
- **`measured: false` means "Not measured"**, never zero. The adapter forces
  such zones' counts to `null`; the UI renders them amber/hatched with an
  explicit label and excludes them from the live headcount.
- **Re-ID abstention is calibrated, not decorative.** A candidate is
  `matched` only at similarity ≥ threshold; anything else stays `abstained`
  and is displayed as "not a match".
- **Thumbnails stay blurred** and there is no face recognition anywhere in
  this console; the Live Wall applies a blur filter to any `thumbnail_url`.

## Status

Written against the agreed shape above (worker 2A's contract doc had not
landed when this UI was built, 2026-12-12). The bundled payload is synthetic
(`"synthetic": true`) and labelled as such in the UI. When real artifacts land
at `data/indoor_demo/indoor.json` they are served automatically; only
`web/js/indoor_adapter.js` should need edits if field names differ.
