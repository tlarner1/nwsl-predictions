# NWSL Elo Projections — Automated Model & Public Website

Public web dashboard and automated R modeling pipeline for National Women's Soccer League (NWSL) team strength, 10,000-run Monte Carlo season & playoff simulations, Dixon-Coles match odds, and 3-year ASA `g+` projected offseason depth charts.

## Features
- **Auto-Adaptive Public Site (`docs/`):** Zero-build static HTML/CSS/JS site ready for **GitHub Pages** (`Settings → Pages → Branch: main / Folder: /docs`):
  - **Rankings & Projections:** Sortable Preseason, Regular Season, and Playoff tables with inline heat coloring and click-any-club **Projected Depth Chart & Offseason Moves Drawer**.
  - **Elo Landscape:** Interactive SVG Offensive vs. Defensive Elo quadrant plot with club crests and hover breakdowns.
  - **Live Matchup Simulator:** Exact Dixon-Coles (`rho = +0.08`) 90-minute + Knockout (ET/PK) calculator with fair American moneylines and 5×5 exact scoreline probability heatmaps.
  - **Offseason Tracker:** Searchable, club- and move-type-filterable ledger of verified 2026–27 NWSL transactions.
  - **Methodology & Backtest:** Full model documentation and 2022–2026 5-fold LOSO-CV benchmark results (`n = 940` matches).
- **Automated Updates (`.github/workflows/update-model.yml`):** Re-runs the R pipeline twice daily (or whenever `model/2027_offseason_moves.xlsx` is updated), exports `docs/data/model_data.json`, and publishes automatically to GitHub Pages.

## Repository Layout
```
nwsl-predictions/
├── .github/workflows/update-model.yml   # Automated R run + GitHub Pages refresh
├── docs/                                # GitHub Pages site root
│   ├── index.html
│   ├── styles.css
│   ├── app.js
│   ├── assets/logos/                    # Official cached ESPN NWSL club crests
│   └── data/model_data.json             # Auto-generated model payload
└── model/
    ├── nwsl_prediction_model.R          # Core Elo + Dixon-Coles + 10k Monte Carlo engine
    ├── nwsl_offseason_module.R          # 3-yr ASA g+ depth-chart & Soccerdonna MV bridge
    ├── export_web_json.R                # Exports model outputs -> docs/data/model_data.json
    ├── apply_scraped_moves.R            # Safe idempotent moves updater (R)
    ├── update_moves_sheet.py            # Safe idempotent moves updater (Python)
    ├── 2027_offseason_moves.xlsx        # Offseason tracker (Moves + Guide tabs)
    ├── 2027_offseason_moves.csv         # CSV mirror
    ├── 2027_Projected_Depth_Charts.xlsx # Interactive depth-chart status & minute overrides
    ├── test_depth_chart_overrides.R     # Automated verification test for status overrides
    └── asa_player_lookup.csv            # Canonical 2024–2026 ASA spelling & position lookup
```

## Publishing to GitHub Pages (2 Minutes)
1. Create a new public GitHub repository (e.g. `nwsl-predictions`) and push this repo:
   ```bash
   git remote add origin https://github.com/<your-username>/nwsl-predictions.git
   git branch -M main
   git push -u origin main
   ```
2. In GitHub, open **Settings → Pages**:
   - **Source:** `Deploy from a branch`
   - **Branch:** `main` · **Folder:** `/docs` → click **Save**.
3. Your site will be live at `https://<your-username>.github.io/nwsl-predictions/` within ~60 seconds.
4. *(Optional — Live Google Drive Sync):*
   - **Depth-Chart Player Statuses (`DEPTH_CHART_URL`):** Share `2027_Projected_Depth_Charts.xlsx` on Google Drive as *"Anyone with the link (Viewer)"* and save its export URL (`https://docs.google.com/spreadsheets/d/15RmRM0F6_N7muFCh8tl6_33DgsJ3dV1O/export?format=xlsx`) as a GitHub Actions secret named `DEPTH_CHART_URL`. Any `role` (`Main Starter`, `Starter`, `Backup`, `SEI / Out`, etc.) or `min_override` edits you make on Drive will automatically sync to the model and live site on every run!
   - **Offseason Moves (`MOVES_XLSX_URL`):** Share `2027_offseason_moves.xlsx` as *"Anyone with the link (Viewer)"* and save its export URL (`https://docs.google.com/spreadsheets/d/1pdYAXnP3ghaFvERn-5LIz1OdFKLGuSqJ/export?format=xlsx`) as a GitHub Actions secret named `MOVES_XLSX_URL`.

## Running Locally
```bash
# Refresh model outputs + web JSON
Rscript model/nwsl_prediction_model.R --season=2027 --output-dir=outputs_latest
Rscript model/export_web_json.R --season=2027 --model-dir=outputs_latest \
  --out-json=docs/data/model_data.json --logos-dest=docs/assets/logos

# Preview the site locally
python3 -m http.server 8000 --directory docs
```
