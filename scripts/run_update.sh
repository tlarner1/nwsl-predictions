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
  MOVES_XLSX_URL               Google Drive export URL for offseason moves workbook
  DEPTH_CHART_URL              Google Drive export URL for depth chart overrides workbook
  MOVES_DRIVE_FILE_ID          Optional Drive file ID/URL override for moves sync
  DEPTH_CHART_DRIVE_FILE_ID    Optional Drive file ID/URL override for depth chart sync
  GOOGLE_SERVICE_ACCOUNT_JSON  Service account key JSON (enables Drive API download & upload)
  GITHUB_TOKEN                 GitHub token used via GIT_ASKPASS when pushing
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

MOVES_XLSX="model/${SEASON}_offseason_moves.xlsx"
MOVES_CSV="model/${SEASON}_offseason_moves.csv"
DEPTH_CHART_XLSX="model/${SEASON}_Projected_Depth_Charts.xlsx"
MOVES_DRIVE_TARGET="${MOVES_DRIVE_FILE_ID:-${MOVES_XLSX_URL:-}}"
DEPTH_CHART_DRIVE_TARGET="${DEPTH_CHART_DRIVE_FILE_ID:-${DEPTH_CHART_URL:-}}"

PREV_MOVES_ARGS=()
if [[ -f "$MOVES_XLSX" ]]; then
  cp "$MOVES_XLSX" "$TMP_DIR/committed_moves.xlsx"
  PREV_MOVES_ARGS=(--prev-xlsx "$TMP_DIR/committed_moves.xlsx")
fi
if [[ -f "$DEPTH_CHART_XLSX" ]]; then
  cp "$DEPTH_CHART_XLSX" "$TMP_DIR/committed_depth_charts.xlsx"
fi

sync_from_drive() {
  local label="$1"
  local target_ref="$2"
  local fallback_url="$3"
  local dest_path="$4"
  local snapshot_path="$5"
  local tmp_dl="$TMP_DIR/dl_${label}.xlsx"

  rm -f "$tmp_dl"
  if [[ -n "${GOOGLE_SERVICE_ACCOUNT_JSON:-}" ]] && [[ -n "$target_ref" ]]; then
    if "$PYTHON_BIN" model/sync_drive_file.py download --file "$target_ref" --out "$tmp_dl"; then
      cp "$tmp_dl" "$snapshot_path"
      mv "$tmp_dl" "$dest_path"
      echo "Synced live ${dest_path} from Google Drive API."
      return 0
    else
      echo "Warning: Google Drive API download failed for ${dest_path}." >&2
    fi
  fi

  if [[ -n "$fallback_url" ]]; then
    if curl -fsSL "$fallback_url" -o "$tmp_dl" && \
       "$PYTHON_BIN" -c "import sys, zipfile; assert zipfile.is_zipfile(sys.argv[1])" "$tmp_dl" 2>/dev/null; then
      cp "$tmp_dl" "$snapshot_path"
      mv "$tmp_dl" "$dest_path"
      echo "Synced live ${dest_path} from export URL."
      return 0
    else
      echo "Warning: Export URL did not return a valid .xlsx for ${dest_path} (ensure Drive sharing is 'Anyone with the link: Viewer'). Using committed file." >&2
    fi
  else
    echo "No Drive source configured for ${dest_path}; using committed file."
  fi
  return 0
}

# 1. Optional — Sync latest offseason moves workbook from Google Drive
sync_from_drive "moves" "$MOVES_DRIVE_TARGET" "${MOVES_XLSX_URL:-}" "$MOVES_XLSX" "$TMP_DIR/drive_moves.xlsx"

# 2. Optional — Sync latest depth chart overrides workbook from Google Drive
sync_from_drive "depth_charts" "$DEPTH_CHART_DRIVE_TARGET" "${DEPTH_CHART_URL:-}" "$DEPTH_CHART_XLSX" "$TMP_DIR/drive_depth_charts.xlsx"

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

# 5b. Rebuild interactive 6-tab depth-chart workbook (preserving overrides) when changed
RAW_DEPTH_CHART_XLSX="$TMP_DIR/outputs_latest/${SEASON}_Projected_Depth_Charts.xlsx"
if [[ -f "$RAW_DEPTH_CHART_XLSX" ]] && [[ -f "model/build_interactive_depth_charts.py" ]]; then
  BUILD_ARGS=(
    --raw-xlsx "$RAW_DEPTH_CHART_XLSX"
    --out-xlsx "$TMP_DIR/interactive_depth_charts.xlsx"
    --season "$SEASON"
    --only-if-changed
  )
  if [[ -f "$DEPTH_CHART_XLSX" ]]; then
    BUILD_ARGS+=(--prev-xlsx "$DEPTH_CHART_XLSX")
  fi
  "$PYTHON_BIN" model/build_interactive_depth_charts.py "${BUILD_ARGS[@]}"
  if [[ -f "$TMP_DIR/interactive_depth_charts.xlsx" ]]; then
    mv "$TMP_DIR/interactive_depth_charts.xlsx" "$DEPTH_CHART_XLSX"
    echo "Re-running override verification on refreshed ${DEPTH_CHART_XLSX}..."
    "$RSCRIPT_BIN" model/test_depth_chart_overrides.R
  fi
fi

# 6. Export JSON & Logos for GitHub Pages (docs/)
"$RSCRIPT_BIN" model/export_web_json.R \
  --season="${SEASON}" \
  --model-dir="$TMP_DIR/outputs_latest" \
  --out-json=docs/data/model_data.json \
  --logos-dest=docs/assets/logos

# 7. Commit & push updated website data, moves & depth charts (and sync back to Drive)
if [[ "$PUSH" == "true" ]]; then
  git config user.name "$GIT_AUTHOR_NAME"
  git config user.email "$GIT_AUTHOR_EMAIL"

  STAGE_PATHS=("docs/data/model_data.json")
  for p in "docs/assets/logos" "$MOVES_XLSX" "$MOVES_CSV" "$DEPTH_CHART_XLSX"; do
    if [[ -e "$p" ]]; then
      STAGE_PATHS+=("$p")
    fi
  done
  git add "${STAGE_PATHS[@]}"

  if git diff --cached --quiet; then
    echo "No website, moves, or depth-chart changes to commit."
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

  # Sync refreshed workbooks back to Google Drive in-place (requires GOOGLE_SERVICE_ACCOUNT_JSON)
  if [[ -n "${GOOGLE_SERVICE_ACCOUNT_JSON:-}" ]]; then
    if [[ -n "$DEPTH_CHART_DRIVE_TARGET" ]] && [[ -f "$DEPTH_CHART_XLSX" ]]; then
      if [[ ! -f "$TMP_DIR/drive_depth_charts.xlsx" ]] || ! cmp -s "$DEPTH_CHART_XLSX" "$TMP_DIR/drive_depth_charts.xlsx"; then
        "$PYTHON_BIN" model/sync_drive_file.py upload --file "$DEPTH_CHART_DRIVE_TARGET" --src "$DEPTH_CHART_XLSX"
      else
        echo "Google Drive ${DEPTH_CHART_XLSX} is already up to date."
      fi
    fi

    if [[ -n "$MOVES_DRIVE_TARGET" ]] && [[ -f "$MOVES_XLSX" ]]; then
      if [[ ! -f "$TMP_DIR/drive_moves.xlsx" ]] || ! cmp -s "$MOVES_XLSX" "$TMP_DIR/drive_moves.xlsx"; then
        if ! "$PYTHON_BIN" model/sync_drive_file.py upload --file "$MOVES_DRIVE_TARGET" --src "$MOVES_XLSX"; then
          echo "Warning: Could not upload ${MOVES_XLSX} to Google Drive (share it with the service account as Editor to enable moves write-back)." >&2
        fi
      else
        echo "Google Drive ${MOVES_XLSX} is already up to date."
      fi
    fi
  fi
else
  echo "Dry run complete (--push not specified); updated files left in working tree."
fi
