# NWSL Elo Projections — Automated Model & Public Website

Public web dashboard and automated R modeling pipeline for National Women's Soccer League (NWSL) team strength, 10,000-run Monte Carlo season & playoff simulations, Dixon-Coles match odds, and 3-year ASA `g+` projected offseason depth charts.

## Features
- **Auto-Adaptive Public Site (`docs/`):** Zero-build static HTML/CSS/JS site ready for **GitHub Pages** (`Settings → Pages → Branch: main / Folder: /docs`):
  - **Rankings & Projections:** Sortable Preseason, Regular Season, and Playoff tables with inline heat coloring and click-any-club **Projected Depth Chart & Offseason Moves Drawer**.
  - **Elo Landscape:** Interactive SVG Offensive vs. Defensive Elo quadrant plot with club crests and hover breakdowns.
  - **Live Matchup Simulator:** Exact Dixon-Coles (`rho = +0.08`) 90-minute + Knockout (ET/PK) calculator with fair American moneylines and 5×5 exact scoreline probability heatmaps.
  - **Offseason Tracker:** Searchable, club- and move-type-filterable ledger of verified 2026–27 NWSL transactions.
  - **Methodology & Backtest:** Full model documentation and 2022–2026 5-fold LOSO-CV benchmark results (`n = 940` matches).
- **Automated Updates (`modal_pipeline.py` + `scripts/run_update.sh`):** Runs twice daily at 9:00 AM and 5:00 PM Pacific Time (`America/Los_Angeles`) on Modal (no GitHub Actions), scrapes offseason moves, executes the R pipeline, exports `docs/data/model_data.json`, and pushes updates back to `main` so GitHub Pages refreshes automatically.

## Repository Layout
```
nwsl-predictions/
├── modal_pipeline.py                    # Modal app & twice-daily Pacific Time cron schedule
├── scripts/
│   └── run_update.sh                    # Portable pipeline runner (Drive sync, scrape, R model, git push)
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
    ├── 2027_Projected_Depth_Charts.xlsx # Interactive 6-tab depth-chart workbook (auto-refreshed)
    ├── build_interactive_depth_charts.py # Rebuilds interactive 6-tab workbook from model output
    ├── sync_drive_file.py               # Google Drive Service Account download & in-place upload
    ├── test_depth_chart_overrides.R     # Automated verification test for status overrides
    ├── test_interactive_depth_charts.py # Formula, schema, and Drive sync unit tests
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

## Automated Updates with Modal (No GitHub Actions)
1. **Create a free Modal account:** Sign up at [modal.com](https://modal.com) (the Starter plan includes $30/month in free compute credits with no credit card required; twice-daily runs cost well under $0.10/month).
2. **Create a fine-grained GitHub Personal Access Token (PAT):**
   - Go to **GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens**.
   - Restrict repository access to `tlarner1/nwsl-predictions` and grant **Repository permissions → Contents: Read and write**.
3. **Install and authenticate the Modal CLI locally:**
   ```bash
   pip install modal
   modal setup
   ```
4. **Create (or update) the `nwsl-predictions` Modal Secret:**
   Save your GitHub PAT along with the optional Google Drive export URLs (`MOVES_XLSX_URL` and `DEPTH_CHART_URL`) and a Google Cloud Service Account JSON key (`GOOGLE_SERVICE_ACCOUNT_JSON`) so Modal both reads your edits and updates the Drive `.xlsx` files in-place after each run (share the Drive file(s) with the service account email as **Editor**):
   ```bash
   modal secret create --force nwsl-predictions \
     GITHUB_TOKEN="github_pat_..." \
     MOVES_XLSX_URL="https://docs.google.com/spreadsheets/d/1pdYAXnP3ghaFvERn-5LIz1OdFKLGuSqJ/export?format=xlsx" \
     DEPTH_CHART_URL="https://docs.google.com/spreadsheets/d/15RmRM0F6_N7muFCh8tl6_33DgsJ3dV1O/export?format=xlsx" \
     GOOGLE_SERVICE_ACCOUNT_JSON="$(cat service-account.json)"
   ```
   *(If you omit `GOOGLE_SERVICE_ACCOUNT_JSON`, Modal still rebuilds and commits `model/2027_Projected_Depth_Charts.xlsx` to GitHub and reads public Drive export URLs if set.)*
5. **Test and deploy the schedule:**
   ```bash
   # Dry run on Modal (skips git commit/push and Drive upload)
   modal run modal_pipeline.py --dry-run

   # Live manual run on Modal (commits & pushes changes to main + updates Drive)
   modal run modal_pipeline.py

   # Activate the twice-daily 9:00 AM & 5:00 PM America/Los_Angeles cron schedule
   modal deploy modal_pipeline.py
   ```
6. **Maintenance:** Each scheduled run performs a fresh `git clone` of `main`, so merging model or scraper PRs into `main` takes effect automatically on the next run. You only need to re-run `modal deploy modal_pipeline.py` if you change the schedule or R/Python dependencies.

## Running Locally
```bash
# Run the full pipeline locally without pushing (dry run)
./scripts/run_update.sh

# Run locally and commit + push updated outputs to main
./scripts/run_update.sh --push

# Or run individual R steps directly
Rscript model/nwsl_prediction_model.R --season=2027 --output-dir=outputs_latest
Rscript model/export_web_json.R --season=2027 --model-dir=outputs_latest \
  --out-json=docs/data/model_data.json --logos-dest=docs/assets/logos

# Preview the site locally
python3 -m http.server 8000 --directory docs
```
