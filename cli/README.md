# Overlook CLI

`overlook` is a stdlib-only command line interface over the same verified
data the web radar serves. It works against the running service when the
service is up and degrades honestly to the on-disk catalog (`config/` +
`data/`) when the service is stopped. Nothing in the CLI ever starts the
service.

## Install / run

```bash
.venv/bin/python -m cli --help        # from the repo root, no install needed
# or, after an editable install:
.venv/bin/python -m pip install -e .  # uv: uv pip install --python .venv/bin/python -e .
overlook --help
```

## Commands

| Command | What it does |
|---|---|
| `overlook cameras [--city --country --cluster --type --limit]` | List/query cameras (46 verified `config/` cameras plus the cached global snapshot catalog offline; service cameras when up). |
| `overlook cameras show <id>` (or `overlook cameras <id>`) | One camera: city/country, type, resolution, provenance. |
| `overlook cameras timeline <id>` | Replay tracks seen by one camera. |
| `overlook clusters [show <id>]` | Clusters/cities with camera counts; `show` adds the camera list. |
| `overlook search <words...>` (`find`) | Plain-English search, e.g. `overlook search red car`. Offline it ranks the search index by measured colour/class attributes; `--events` searches track events by class/camera text instead. |
| `overlook snapshot [--cluster]` (`snap`) | Radar track snapshot with counts (service `/api/tracks`, or the offline replay). |
| `overlook snapshot camera <id> --out frame.jpg` | One camera JPEG (service frame, or the cached sample offline). `--out -` streams bytes. |
| `overlook events list [--camera --provenance --class --since --limit]` | Track events (latest first). List rows are light: vector lengths, never vectors. |
| `overlook events show <id>` | One track event with bbox/pose/VLM note (`cam_id:track_id` also works). |
| `overlook events alerts` | Service alert events (in-memory on the service only; exit 3 offline, with a hint). |
| `overlook watch [--events\|--tracks\|--alerts] [--max-polls N] [--timeout S] [--interval S]` | Follow with bounded polling; prints only new items, `--json` emits JSON Lines. Without bounds it follows until Ctrl-C. |
| `overlook stats` | Service stats when up; offline: catalog totals by country/type/cluster, replay, search-index and track-event counts. |
| `overlook health` | `/api/health`; exit 3 with catalog counts when the service is down. |
| `overlook gpu-batch` | **Dry-run by default**: prints the burst plan + cost note, starts nothing, exits 5. |
| `overlook gpu-batch --dry-run` | Same plan, exit 0. |
| `overlook gpu-batch --confirm [--gpu L4\|T4] [--cams a,b] [--max-frames N] [--skip-qwen] [--account A]` | The only path that can allocate a GPU: one explicit POST to the running service. Refused (exit 3) when the service is down — no local fallback. |
| `overlook gpu-batch status` | Last/current burst state from the service. |

Global flags work before or after the subcommand: `--json` (machine output;
errors become `{"error": ..., "code": N}` on stdout),
`--api-url URL` / `OVERLOOK_API_URL`, `--root PATH` / `OVERLOOK_ROOT`
(repo root holding `config/clusters.json`), `--api-timeout SECONDS`,
`--offline` (force catalog), `--require-api` (fail exit 3 instead of
falling back to the catalog).

## Exit codes

`0` ok · `1` error · `2` usage · `3` service unavailable · `4` not found ·
`5` refused (GPU batch without `--confirm`).

## GPU cost honesty

The dry-run plan estimates frames/sessions and states that billing is in
Colab compute units for the single on-demand session only. The CU/hour rate
is quoted by Colab at session creation and is not known to this CLI, so the
plan carries `rate_cu_per_hour: null` rather than a fabricated price.
Passive burn before `--confirm` is 0 CU by construction.
