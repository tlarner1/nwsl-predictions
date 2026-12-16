#!/usr/bin/env bash
set -euo pipefail

# Portable NWSL model update pipeline (runs locally or in any container/scheduler).
# Usage:
#   ./scripts/run_update.sh [--season=2027] [--push] [--skip-scrape]

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

SEASON="${SEASON:-2027}"
PUSH=false
SKIP_SCRAPE=false

usage() {
  cat <<'EOF'
Usage: scripts/run_update.sh [OPTIONS]

Options:
  --season=YYYY   Target NWSL season year (default: 2027, or $SEASON)
  --push          Commit and push updated outputs to $GIT_BRANCH (default: false)
  --skip-scrape   Skip the Python offseason moves scraper step
  -h, --help      Show this help message and exit

Optional environment variables:
  PYTHON_BIN        Python executable (default: python3)
  RSCRIPT_BIN       Rscript executable (default: Rscript)
  GIT_BRANCH        Target branch when pushing (default: main)
  GIT_AUTHOR_NAME   Git commit author name (default: NWSL Model Bot)
  GIT_AUTHOR_EMAIL  Git commit author email
  MOVES_XLSX_URL    Google Drive export URL for offseason moves workbook
  DEPTH_CHART_URL   Google Drive export URL for depth chart overrides workbook
  GITHUB_TOKEN      GitHub token used via GIT_ASKPASS when pushing
EOF
}

for arg in "$@"; do
  case "$arg" in
    --season=*)
      SEASON="${arg#--season=}"
      ;;
    --push)
      PUSH=true
      ;;
    --skip-scrape)
      SKIP_SCRAPE=true
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $arg" >&2
      usage >&2
      exit 2
      ;;
  esac
done

PYTHON_BIN="${PYTHON_BIN:-python3}"
RSCRIPT_BIN="${RSCRIPT_BIN:-Rscript}"
GIT_BRANCH="${GIT_BRANCH:-main}"
GIT_AUTHOR_NAME="${GIT_AUTHOR_NAME:-NWSL Model Bot}"
GIT_AUTHOR_EMAIL="${GIT_AUTHOR_EMAIL:-nwsl-model-bot@users.noreply.github.com}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

SYNCED_DEPTH_CHART=false
MOVES_XLSX="model/${SEASON}_offseason_moves.xlsx"
MOVES_CSV="model/${SEASON}_offseason_moves.csv"
DEPTH_CHART_XLSX="model/${SEASON}_Projected_Depth_Charts.xlsx"

PREV_MOVES_ARGS=()
if [[ -f "$MOVES_XLSX" ]]; then
  cp "$MOVES_XLSX" "$TMP_DIR/committed_moves.xlsx"
  PREV_MOVES_ARGS=(--prev-xlsx "$TMP_DIR/committed_moves.xlsx")
fi

# 1. Optional — Sync latest offseason moves workbook from Google Drive
if [[ -n "${MOVES_XLSX_URL:-}" ]]; then
  if curl -fsSL "$MOVES_XLSX_URL" -o "$TMP_DIR/moves_dl.xlsx" && \
     "$PYTHON_BIN" -c "import sys, zipfile; assert zipfile.is_zipfile(sys.argv[1])" "$TMP_DIR/moves_dl.xlsx" 2>/dev/null; then
    mv "$TMP_DIR/moves_dl.xlsx" "$MOVES_XLSX"
    echo "Synced live ${MOVES_XLSX} from MOVES_XLSX_URL."
  else
    echo "Warning: MOVES_XLSX_URL did not return a valid .xlsx (ensure Drive sharing is 'Anyone with the link: Viewer'). Using committed file." >&2
  fi
else
  echo "MOVES_XLSX_URL not set; using committed ${MOVES_XLSX}."
fi

# 2. Optional — Sync latest depth chart overrides workbook from Google Drive
if [[ -n "${DEPTH_CHART_URL:-}" ]]; then
  if curl -fsSL "$DEPTH_CHART_URL" -o "$TMP_DIR/depth_charts_dl.xlsx" && \
     "$PYTHON_BIN" -c "import sys, zipfile; assert zipfile.is_zipfile(sys.argv[1])" "$TMP_DIR/depth_charts_dl.xlsx" 2>/dev/null; then
    mv "$TMP_DIR/depth_charts_dl.xlsx" "$DEPTH_CHART_XLSX"
    SYNCED_DEPTH_CHART=true
    echo "Synced live ${DEPTH_CHART_XLSX} from DEPTH_CHART_URL."
  else
    echo "Warning: DEPTH_CHART_URL did not return a valid .xlsx (ensure Drive sharing is 'Anyone with the link: Viewer'). Using committed file." >&2
  fi
else
  echo "DEPTH_CHART_URL not set; using committed ${DEPTH_CHART_XLSX}."
fi

# 3. Scrape latest NWSL offseason moves (FA Tracker + Soccerdonna + 16 Club Pages)
if [[ "$SKIP_SCRAPE" == "false" ]] && [[ -f "$MOVES_XLSX" ]] && [[ -f "model/scrape_offseason_moves.py" ]]; then
  "$PYTHON_BIN" model/scrape_offseason_moves.py \
    --out "$TMP_DIR/scraped_moves.json" \
    --asa model/asa_player_lookup.csv \
    --report "$TMP_DIR/scraper_report.md"
  "$PYTHON_BIN" model/update_moves_sheet.py \
    --xlsx "$MOVES_XLSX" \
    --json "$TMP_DIR/scraped_moves.json" \
    --asa model/asa_player_lookup.csv \
    --csv "$MOVES_CSV" \
    "${PREV_MOVES_ARGS[@]}"
  if [[ -f "$TMP_DIR/scraper_report.md" ]]; then
    echo "=== Scraper Report ==="
    cat "$TMP_DIR/scraper_report.md"
  fi
elif [[ "$SKIP_SCRAPE" == "true" ]]; then
  echo "Skipping offseason moves scraper (--skip-scrape)."
fi

# 4. Verify depth-chart overrides, minute normalization & allocation
"$RSCRIPT_BIN" model/test_depth_chart_overrides.R

# 5. Run NWSL Prediction Model
OVERRIDES_ARGS=()
if [[ -f "$DEPTH_CHART_XLSX" ]]; then
  OVERRIDES_ARGS+=("--overrides=${DEPTH_CHART_XLSX}")
fi

"$RSCRIPT_BIN" model/nwsl_prediction_model.R \
  --season="${SEASON}" \
  --output-dir="$TMP_DIR/outputs_latest" \
  --skip-png \
  "${OVERRIDES_ARGS[@]}"

# 6. Export JSON & Logos for GitHub Pages (docs/)
"$RSCRIPT_BIN" model/export_web_json.R \
  --season="${SEASON}" \
  --model-dir="$TMP_DIR/outputs_latest" \
  --out-json=docs/data/model_data.json \
  --logos-dest=docs/assets/logos

# 7. Commit & push updated website data & scraped moves (only when --push is passed)
if [[ "$PUSH" == "true" ]]; then
  if [[ "$SYNCED_DEPTH_CHART" == "true" ]]; then
    git checkout -- "$DEPTH_CHART_XLSX" 2>/dev/null || true
  fi

  git config user.name "$GIT_AUTHOR_NAME"
  git config user.email "$GIT_AUTHOR_EMAIL"

  STAGE_PATHS=("docs/data/model_data.json")
  for p in "docs/assets/logos" "$MOVES_XLSX" "$MOVES_CSV"; do
    if [[ -e "$p" ]]; then
      STAGE_PATHS+=("$p")
    fi
  done
  git add "${STAGE_PATHS[@]}"

  if git diff --cached --quiet; then
    echo "No website or moves changes to commit."
  else
    git commit -m "chore: refresh NWSL model projections ($(date -u +'%Y-%m-%d %H:%M UTC'))"

    if [[ -n "${GITHUB_TOKEN:-}" ]] && [[ -z "${GIT_ASKPASS:-}" ]]; then
      cat > "$TMP_DIR/git-askpass.sh" <<'EOF'
#!/usr/bin/env sh
case "${1:-}" in
  [Uu]sername*) printf '%s\n' "x-access-token" ;;
  *) printf '%s\n' "${GITHUB_TOKEN:-}" ;;
esac
EOF
      chmod 0700 "$TMP_DIR/git-askpass.sh"
      export GIT_ASKPASS="$TMP_DIR/git-askpass.sh"
      export GIT_TERMINAL_PROMPT=0
    fi

    if ! git push origin "HEAD:${GIT_BRANCH}"; then
      echo "Push rejected; pulling with rebase from origin/${GIT_BRANCH} and retrying..." >&2
      git pull --rebase origin "${GIT_BRANCH}"
      git push origin "HEAD:${GIT_BRANCH}"
    fi
  fi
else
  echo "Dry run complete (--push not specified); updated files left in working tree."
fi
