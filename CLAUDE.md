# COGS Dashboard

Interactive COGS model dashboard. Indigo/green theme. Computes full 23-month COGS model → JSON → self-contained HTML (React 18 + Chart.js 4 + Babel).

## Pipeline

`fetch-cogs-data.py` loads `unified-financial-config.json` (36 voice contracts) + `actual_monthly_volumes.json` (Supabase) + OpenAI billing JSONs → runs COGS computation → `data/cogs-data.json` → `generate-cogs.js` injects JSON into `template.html` → `output/HOAi_COGS_Dashboard.html`.

## Commands

```bash
# Full refresh:
npm run cogs
# Or step by step:
python cogs-dashboard/fetch-cogs-data.py
node cogs-dashboard/generate-cogs.js
# Export per-customer Excel:
python cogs-dashboard/export-customer-excel.py
# Open in browser:
start cogs-dashboard/output/HOAi_COGS_Dashboard.html
```

## Key Files

| File | Role |
|------|------|
| `fetch-cogs-data.py` | Computes Voice (per-customer contracts, actual vs contracted, OpenAI LLM actuals), SMS (conversations, broadcasts, variable/fixed COGS), Webchat (projected), CX staffing, unit economics. Output: ~256 KB JSON |
| `generate-cogs.js` | Reads JSON + template, replaces `COGS_DATA = {}`, writes self-contained HTML |
| `template.html` | 7-tab React app: Executive Summary, Voice Deep Dive, SMS Deep Dive, Webchat Deep Dive, Per-Customer P&L, What-If Engine, Variance & Forecast |
| `cogs-config.json` | Design tokens, benchmarks, margin thresholds, scenario definitions, slider ranges |
| `export-customer-excel.py` | Reads `cogs-data.json`, exports 2-sheet Excel (Per-Customer P&L + Billing Validation) |

## Config

`cogs-config.json` — Design tokens, benchmarks, margin thresholds, scenario definitions, slider ranges.

## Data Paths

| Path | Contents |
|------|----------|
| `data/cogs-data.json` | Generated payload (~256 KB, gitignored) |
| `output/HOAi_COGS_Dashboard.html` | Generated dashboard (gitignored) |

## Dependencies

- `unified-financial-model/unified-financial-config.json` — 36 voice contracts
- `scripts/generate-cogs-model.py` — preserved unchanged, outputs static `HOAi_COGS_Model_v2.xlsx` for offline sharing (same computation logic)
