#!/usr/bin/env Rscript
# ==============================================================================
# Export NWSL Prediction Model Outputs -> docs/data/model_data.json
# ==============================================================================
# Converts the latest outputs from nwsl_prediction_model.R (Preseason, Regular
# Season, or Playoffs) into a single clean JSON file powering the static web app.
#
# Usage:
#   Rscript model/export_web_json.R --season=2027 --model-dir=outputs_2027 \
#     --out-json=docs/data/model_data.json --logos-dest=docs/assets/logos
# ==============================================================================

suppressPackageStartupMessages({
  library(tidyverse)
  library(readxl)
  library(jsonlite)
})

parse_args <- function() {
  args <- commandArgs(trailingOnly = TRUE)
  res <- list(
    season          = 2027L,
    model_dir       = "outputs_2027",
    out_json        = "docs/data/model_data.json",
    logos_dest      = "docs/assets/logos",
    archive_reg_dir = NULL,
    archive_json    = NULL
  )
  for (a in args) {
    if (startsWith(a, "--season="))          res$season          <- as.integer(sub("^--season=", "", a))
    if (startsWith(a, "--model-dir="))       res$model_dir       <- sub("^--model-dir=", "", a)
    if (startsWith(a, "--out-json="))        res$out_json        <- sub("^--out-json=", "", a)
    if (startsWith(a, "--logos-dest="))      res$logos_dest      <- sub("^--logos-dest=", "", a)
    if (startsWith(a, "--archive-reg-dir=")) res$archive_reg_dir <- sub("^--archive-reg-dir=", "", a)
    if (startsWith(a, "--archive-json="))    res$archive_json    <- sub("^--archive-json=", "", a)
  }
  res
}

slugify_team <- function(x) {
  gsub("[^a-z0-9]+", "_", tolower(trimws(as.character(x))))
}

latest_matching_file <- function(dir_path, regex) {
  fs <- list.files(dir_path, pattern = regex, full.names = TRUE)
  if (length(fs) == 0) return(NULL)
  dates <- sub(".*(\\d{4}-\\d{2}-\\d{2})\\.xlsx$", "\\1", basename(fs))
  ord <- order(dates, decreasing = TRUE)
  fs[ord[1]]
}

round_num <- function(x, d = 4) {
  if (is.numeric(x)) round(x, d) else x
}

normalize_move_date <- function(date_vec, notes_vec = NULL) {
  n <- length(date_vec)
  if (n == 0L) return(character(0))

  parse_one <- function(val) {
    if (is.null(val) || length(val) == 0L || is.na(val)) return(NA_character_)
    if (inherits(val, "Date")) return(format(val, "%Y-%m-%d"))
    if (inherits(val, "POSIXt")) return(format(as.Date(val), "%Y-%m-%d"))
    if (is.numeric(val)) {
      if (val >= 40000 && val <= 60000) {
        return(format(as.Date(round(val), origin = "1899-12-30"), "%Y-%m-%d"))
      }
      return(NA_character_)
    }
    s <- trimws(as.character(val))
    if (!nzchar(s) || tolower(s) %in% c("na", "nan", "null", "none")) return(NA_character_)
    if (grepl("^\\d+(\\.\\d+)?$", s)) {
      num <- suppressWarnings(as.numeric(s))
      if (!is.na(num) && num >= 40000 && num <= 60000) {
        return(format(as.Date(round(num), origin = "1899-12-30"), "%Y-%m-%d"))
      }
    }
    if (grepl("^\\d{4}-\\d{2}-\\d{2}", s)) {
      d <- suppressWarnings(as.Date(substr(s, 1, 10), format = "%Y-%m-%d"))
      if (!is.na(d)) return(format(d, "%Y-%m-%d"))
    }
    if (grepl("^\\d{1,2}/\\d{1,2}/\\d{2,4}$", s)) {
      fmt <- if (nchar(sub(".*/", "", s)) == 2L) "%m/%d/%y" else "%m/%d/%Y"
      d <- suppressWarnings(as.Date(s, format = fmt))
      if (!is.na(d)) return(format(d, "%Y-%m-%d"))
    }
    NA_character_
  }

  out <- vapply(seq_len(n), function(i) parse_one(date_vec[i]), character(1))

  if (!is.null(notes_vec) && length(notes_vec) == n) {
    miss <- is.na(out)
    if (any(miss)) {
      notes_chr <- trimws(as.character(notes_vec[miss]))
      has_pref  <- !is.na(notes_chr) & grepl("^\\d{4}-\\d{2}-\\d{2}\\s*\\|", notes_chr)
      if (any(has_pref)) {
        cand      <- sub("^(\\d{4}-\\d{2}-\\d{2})\\s*\\|.*$", "\\1", notes_chr[has_pref])
        d_cand    <- suppressWarnings(as.Date(cand, format = "%Y-%m-%d"))
        valid_idx <- which(miss)[has_pref][!is.na(d_cand)]
        out[valid_idx] <- format(d_cand[!is.na(d_cand)], "%Y-%m-%d")
      }
    }
  }
  out
}

build_season_bundle <- function(season, dir_path) {
  elo_file  <- file.path(dir_path, sprintf("Current %d Elo Ratings.xlsx", season))
  pre_file  <- latest_matching_file(dir_path, sprintf("^%d_NWSL_Preseason_Rankings_\\d{4}-\\d{2}-\\d{2}\\.xlsx$", season))
  reg_file  <- latest_matching_file(dir_path, sprintf("^%d_NWSL_Sim_Results_\\d{4}-\\d{2}-\\d{2}\\.xlsx$", season))
  po_file   <- latest_matching_file(dir_path, sprintf("^%d_NWSL_Playoff_Sim_Results_\\d{4}-\\d{2}-\\d{2}\\.xlsx$", season))
  dc_file   <- file.path(dir_path, sprintf("%d_Projected_Depth_Charts.xlsx", season))
  odds_file <- file.path(dir_path, sprintf("%d_Match_Odds.xlsx", season))
  po_odds_f <- file.path(dir_path, sprintf("%d_Playoff_Match_Odds.xlsx", season))
  sos_file  <- file.path(dir_path, sprintf("%d_SOS_Sheet.xlsx", season))

  # Detect active mode
  mode <- if (!is.null(po_file)) {
    "playoffs"
  } else if (!is.null(reg_file)) {
    "regular_season"
  } else if (!is.null(pre_file)) {
    "preseason"
  } else {
    stop(sprintf("No model outputs found for season %d in %s", season, dir_path))
  }

  as_of_file <- switch(mode, playoffs = po_file, regular_season = reg_file, preseason = pre_file)
  as_of_date <- sub(".*(\\d{4}-\\d{2}-\\d{2})\\.xlsx$", "\\1", basename(as_of_file))

  elo_df <- if (file.exists(elo_file)) read_excel(elo_file) else tibble()

  teams_tbl <- tibble()
  if (mode == "preseason") {
    pre_raw <- read_excel(pre_file)
    if (!("raw_continuity_pct" %in% names(pre_raw))) pre_raw$raw_continuity_pct <- pre_raw$continuity_pct
    if (!("pos_continuity_pct" %in% names(pre_raw))) pre_raw$pos_continuity_pct <- pre_raw$continuity_pct
    if (!("neg_continuity_pct" %in% names(pre_raw))) pre_raw$neg_continuity_pct <- pre_raw$continuity_pct
    if (!("reversion_rate_O" %in% names(pre_raw)))   pre_raw$reversion_rate_O   <- pre_raw$reversion_rate
    if (!("reversion_rate_D" %in% names(pre_raw)))   pre_raw$reversion_rate_D   <- pre_raw$reversion_rate
    if (!("net_O_goals" %in% names(pre_raw)))        pre_raw$net_O_goals        <- NA_real_
    if (!("net_D_goals" %in% names(pre_raw)))        pre_raw$net_D_goals        <- NA_real_
    if (!("inc_cf_O" %in% names(pre_raw)))           pre_raw$inc_cf_O           <- NA_real_
    if (!("inc_cf_D" %in% names(pre_raw)))           pre_raw$inc_cf_D           <- NA_real_
    if (!("prior_O_Elo" %in% names(pre_raw)))        pre_raw$prior_O_Elo        <- NA_real_
    if (!("prior_D_Elo" %in% names(pre_raw)))        pre_raw$prior_D_Elo        <- NA_real_
    if (!("anchor_O_Elo" %in% names(pre_raw)))       pre_raw$anchor_O_Elo       <- NA_real_
    if (!("anchor_D_Elo" %in% names(pre_raw)))       pre_raw$anchor_D_Elo       <- NA_real_
    if (!("inc_O_Elo" %in% names(pre_raw)))          pre_raw$inc_O_Elo          <- NA_real_
    if (!("inc_D_Elo" %in% names(pre_raw)))          pre_raw$inc_D_Elo          <- NA_real_

    pre_df <- pre_raw |>
      arrange(desc(b_Elo)) |>
      mutate(
        rank        = row_number(),
        slug        = slugify_team(Team),
        logo        = paste0("assets/logos/", slug, ".png"),
        end_disp    = round(end_bElo / 10, 1),
        off_disp    = round(O_Elo_Disp, 1),
        def_disp    = round(D_Elo_Disp, 1),
        ovr_disp    = round(0.5 * (O_Elo_Disp + D_Elo_Disp), 1),
        elo_change  = round(ovr_disp - end_disp, 1),
        roster_adj  = round(0.5 * (coalesce(d_O_Elo, 0) + coalesce(d_D_Elo, 0)) / 10, 2),
        anchor_disp = round(0.5 * (coalesce(anchor_O_Elo, 0) + coalesce(anchor_D_Elo, 0)) / 10, 2),
        inc_disp    = round(0.5 * (coalesce(inc_O_Elo, 0) + coalesce(inc_D_Elo, 0)) / 10, 2),
        d_O_disp    = round(coalesce(d_O_Elo, 0) / 10, 2),
        d_D_disp    = round(coalesce(d_D_Elo, 0) / 10, 2),
        prior_O_disp = round(prior_O_Elo / 10, 1),
        prior_D_disp = round(prior_D_Elo / 10, 1),
        net_O_goals  = round(net_O_goals, 2),
        net_D_goals  = round(net_D_goals, 2),
        net_goals    = round(coalesce(net_O_goals, 0) + coalesce(net_D_goals, 0), 2),
        inc_cf_O     = round(inc_cf_O, 2),
        inc_cf_D     = round(inc_cf_D, 2),
        inc_cf_goals = round(coalesce(inc_cf_O, 0) + coalesce(inc_cf_D, 0), 2),
        bO_Elo      = round(bO_Elo, 2),
        bD_Elo      = round(bD_Elo, 2),
        b_Elo       = round(b_Elo, 2),
        xO_Elo      = round(xO_Elo, 2),
        xD_Elo      = round(xD_Elo, 2),
        rO_Elo      = round(rO_Elo, 2),
        rD_Elo      = round(rD_Elo, 2),
        continuity_pct     = round(continuity_pct, 4),
        raw_continuity_pct = round(raw_continuity_pct, 4),
        pos_continuity_pct = round(pos_continuity_pct, 4),
        neg_continuity_pct = round(neg_continuity_pct, 4),
        reversion_rate     = round(reversion_rate, 4),
        reversion_rate_O   = round(reversion_rate_O, 4),
        reversion_rate_D   = round(reversion_rate_D, 4)
      ) |>
      select(rank, team = Team, slug, logo, end_disp, continuity_pct, raw_continuity_pct,
             pos_continuity_pct, neg_continuity_pct, reversion_rate, reversion_rate_O, reversion_rate_D,
             roster_adj, anchor_disp, inc_disp, d_O_disp, d_D_disp,
             prior_O_disp, prior_D_disp, net_O_goals, net_D_goals, net_goals,
             inc_cf_O, inc_cf_D, inc_cf_goals,
             off_disp, def_disp, ovr_disp, elo_change,
             bO_Elo, bD_Elo, b_Elo, xO_Elo, xD_Elo, rO_Elo, rD_Elo)
    teams_tbl <- pre_df
  } else if (mode == "regular_season") {
    reg_df <- read_excel(reg_file)
    # Check previous sim file for week-over-week pts_change
    all_reg <- sort(list.files(dir_path, pattern = sprintf("^%d_NWSL_Sim_Results_\\d{4}-\\d{2}-\\d{2}\\.xlsx$", season), full.names = TRUE), decreasing = TRUE)
    if (length(all_reg) >= 2) {
      prev_df <- read_excel(all_reg[2]) |> select(team, prev_points = points)
      reg_df <- reg_df |> left_join(prev_df, by = "team") |> mutate(pts_change = round(points - coalesce(prev_points, points), 2))
    } else {
      reg_df <- reg_df |> mutate(pts_change = 0)
    }
    reg_df <- reg_df |>
      left_join(elo_df |> select(team = Team, raw_bO = bO_Elo, raw_bD = bD_Elo, raw_bElo = b_Elo, O_Elo_Disp, D_Elo_Disp), by = "team") |>
      arrange(desc(points), desc(playoff_prob), desc(avg_GD)) |>
      mutate(
        rank            = row_number(),
        slug            = slugify_team(team),
        logo            = paste0("assets/logos/", slug, ".png"),
        off_disp        = round(coalesce(O_Elo_Disp, bO_Elo / 10), 1),
        def_disp        = round(coalesce(D_Elo_Disp, bD_Elo / 10), 1),
        ovr_disp        = round(0.5 * (off_disp + def_disp), 1),
        bO_Elo          = round(coalesce(raw_bO, bO_Elo), 2),
        bD_Elo          = round(coalesce(raw_bD, bD_Elo), 2),
        b_Elo           = round(coalesce(raw_bElo, 0.5 * (bO_Elo + bD_Elo)), 2),
        points          = round(points, 1),
        avg_GD          = round(avg_GD, 1),
        playoff_prob    = round(playoff_prob, 4),
        home_field_prob = round(home_field_prob, 4),
        shield          = round(shield, 4),
        semi            = round(semi, 4),
        final           = round(final, 4),
        champion        = round(champion, 4)
      ) |>
      select(rank, team, slug, logo, off_disp, def_disp, ovr_disp, bO_Elo, bD_Elo, b_Elo,
             points, pts_change, avg_GD, playoff_prob, home_field_prob, shield, semi, final, champion)
    teams_tbl <- reg_df
  } else {
    po_df <- read_excel(po_file) |>
      left_join(elo_df |> select(team = Team, b_Elo), by = "team") |>
      mutate(
        rank           = row_number(),
        slug           = slugify_team(team),
        logo           = paste0("assets/logos/", slug, ".png"),
        off_disp       = round(O_Elo_Disp, 1),
        def_disp       = round(D_Elo_Disp, 1),
        ovr_disp       = round(0.5 * (O_Elo_Disp + D_Elo_Disp), 1),
        bO_Elo         = round(bO_Elo, 2),
        bD_Elo         = round(bD_Elo, 2),
        b_Elo          = round(coalesce(b_Elo, 0.5 * (bO_Elo + bD_Elo)), 2),
        semi_prob      = round(semi_prob, 4),
        final_prob     = round(final_prob, 4),
        win_final_cond = round(win_final_cond, 4),
        champ_prob     = round(champ_prob, 4),
        champ_change   = round(coalesce(champ_change, 0), 4)
      ) |>
      select(rank, seed, team, slug, logo, alive, off_disp, def_disp, ovr_disp,
             bO_Elo, bD_Elo, b_Elo, semi_prob, final_prob, win_final_cond, champ_prob, champ_change)
    teams_tbl <- po_df
  }

  # Optional depth charts & applied moves
  depth_charts <- list()
  moves_list   <- tibble()
  if (file.exists(dc_file)) {
    sh <- excel_sheets(dc_file)
    if ("Depth_Charts" %in% sh) {
      dc_df <- read_excel(dc_file, sheet = "Depth_Charts") |>
        mutate(
          prior_team_min = round(coalesce(as.numeric(prior_team_min), 0), 0),
          proj_min       = round(coalesce(as.numeric(proj_min), 0), 0),
          rating_g96     = round(coalesce(as.numeric(rating_g96), 0), 4),
          off_g96        = round(coalesce(as.numeric(off_g96), 0), 4),
          def_g96        = round(coalesce(as.numeric(def_g96), 0), 4),
          is_returning   = as.logical(is_returning)
        )
      for (tm in unique(dc_df$team_name)) {
        depth_charts[[tm]] <- dc_df |>
          filter(team_name == tm) |>
          select(pos_group, position, player_name, is_returning, prior_team_min, proj_min,
                 rating_g96, off_g96, def_g96, role, rating_source)
      }
    }
    if ("Applied_Moves" %in% sh) {
      raw_moves <- read_excel(dc_file, sheet = "Applied_Moves")
      if ("player_name" %in% names(raw_moves) && nrow(raw_moves) > 0) {
        if (!("move_date" %in% names(raw_moves))) raw_moves$move_date <- NA_character_
        if (!("notes" %in% names(raw_moves)))     raw_moves$notes     <- NA_character_
        moves_list <- raw_moves |>
          mutate(
            move_date      = normalize_move_date(move_date, notes),
            asa_last_min   = round(suppressWarnings(as.numeric(asa_last_min)), 0),
            asa_rating_g96 = round(suppressWarnings(as.numeric(asa_rating_g96)), 4)
          )
      }
    }
  }

  # Optional match odds
  match_odds <- tibble()
  if (mode == "regular_season" && file.exists(odds_file)) {
    match_odds <- read_excel(odds_file) |>
      mutate(
        game_date = as.character(game_date),
        E_GH      = round(E_GH, 2),
        E_GA      = round(E_GA, 2),
        Prob_Home = round(Prob_Home, 4),
        Prob_Draw = round(Prob_Draw, 4),
        Prob_Away = round(Prob_Away, 4)
      )
  } else if (mode == "playoffs" && file.exists(po_odds_f)) {
    match_odds <- read_excel(po_odds_f) |>
      mutate(
        game_date = as.character(game_date),
        E_GH      = round(E_GH, 2),
        E_GA      = round(E_GA, 2)
      )
  }

  # Optional SOS
  sos_tbl <- tibble()
  if (file.exists(sos_file)) {
    sos_tbl <- read_excel(sos_file) |>
      mutate(
        avg_played         = round(avg_played, 2),
        avg_unplayed_all   = round(avg_unplayed_all, 2),
        avg_unplayed_next5 = round(avg_unplayed_next5, 2)
      )
  }

  list(
    season       = season,
    mode         = mode,
    as_of_date   = as_of_date,
    teams        = teams_tbl,
    depth_charts = depth_charts,
    moves        = moves_list,
    match_odds   = match_odds,
    sos          = sos_tbl
  )
}

is_valid_archive_bundle <- function(x) {
  if (!is.list(x) || is.null(x$season) || is.null(x$mode) || is.null(x$teams)) {
    return(FALSE)
  }
  if (is.data.frame(x$teams)) nrow(x$teams) > 0 else length(x$teams) > 0
}

main <- function() {
  opts <- parse_args()
  dir.create(dirname(opts$out_json), recursive = TRUE, showWarnings = FALSE)
  dir.create(opts$logos_dest, recursive = TRUE, showWarnings = FALSE)

  # Sync logo PNGs if present in model_dir/logos
  src_logos <- file.path(opts$model_dir, "logos")
  if (dir.exists(src_logos)) {
    pngs <- list.files(src_logos, pattern = "\\.png$", full.names = TRUE)
    if (length(pngs) > 0) file.copy(pngs, opts$logos_dest, overwrite = TRUE)
  }

  primary <- build_season_bundle(opts$season, opts$model_dir)

  archive <- NULL
  if (!is.null(opts$archive_reg_dir) && dir.exists(opts$archive_reg_dir)) {
    archive <- tryCatch(build_season_bundle(opts$season - 1L, opts$archive_reg_dir), error = function(e) NULL)
  }
  if (!is_valid_archive_bundle(archive)) {
    arch_json_path <- if (!is.null(opts$archive_json)) {
      opts$archive_json
    } else {
      file.path(dirname(opts$out_json), sprintf("archive_%d.json", opts$season - 1L))
    }
    if (file.exists(arch_json_path)) {
      cand <- tryCatch(read_json(arch_json_path, simplifyVector = FALSE), error = function(e) NULL)
      if (is_valid_archive_bundle(cand)) {
        archive <- cand
        message(sprintf("Loaded %d archive replay from %s", archive$season, arch_json_path))
      }
    }
  }
  if (!is_valid_archive_bundle(archive) && file.exists(opts$out_json)) {
    existing <- tryCatch(read_json(opts$out_json, simplifyVector = FALSE), error = function(e) NULL)
    if (is.list(existing) && is_valid_archive_bundle(existing$archive)) {
      archive <- existing$archive
      message(sprintf("Preserved existing %d archive replay from %s", archive$season, opts$out_json))
    }
  }
  if (!is_valid_archive_bundle(archive)) {
    archive <- NULL
  }

  payload <- list(
    generated_utc = format(Sys.time(), "%Y-%m-%dT%H:%M:%SZ", tz = "UTC"),
    model_params = list(
      home_field       = 30.0,
      avg_goals        = 1.35,
      k_factor_xg      = 10,
      k_factor_real    = 5,
      resid_cap        = 2.0,
      xg_weight        = 0.90,
      real_weight      = 0.10,
      dc_rho           = 0.08,
      base_reversion_O = 0.50,
      base_reversion_D = 0.30,
      season_reversion = 0.40,
      cont_slope       = 0.75,
      rev_min          = 0.10,
      rev_max          = 0.65,
      cont_talent_band = 0.025,
      anchor_O         = 7.00,
      anchor_D         = 4.50,
      elo_per_inc_O    = 2.50,
      elo_per_inc_D    = 1.50,
      # Legacy aliases retained so stale browser-cached app.js never throws on missing keys
      elo_per_squad_O  = 7.00,
      elo_per_squad_D  = 4.50,
      elo_per_net_O    = 2.50,
      elo_per_net_D    = 1.50,
      n_sims           = 10000L
    ),
    backtest_summary = list(
      seasons         = "2022–2026 (Nested 5-fold LOSO-CV)",
      n_matches       = 940L,
      folds_beaten    = "5 of 5 seasons",
      baseline_nll    = 2.8945,
      upgraded_nll    = 2.8913,
      baseline_rps    = 0.2160,
      upgraded_rps    = 0.2150,
      baseline_xg_mae = 0.5300,
      upgraded_xg_mae = 0.5285,
      actual_draw_pct = 0.228,
      model_draw_pct  = 0.229,
      actual_home_g   = 1.476,
      model_home_g    = 1.464,
      actual_away_g   = 1.231,
      model_away_g    = 1.235
    ),
    primary = primary,
    archive = archive
  )

  write_json(payload, opts$out_json, auto_unbox = TRUE, na = "null", null = "null", pretty = FALSE)
  sz <- round(file.info(opts$out_json)$size / 1024, 1)
  arch_info <- if (is_valid_archive_bundle(archive)) sprintf(", archive=%d", archive$season) else ", archive=none"
  message(sprintf("Exported %s (%.1f KB | season=%d, mode=%s, teams=%d, moves=%d%s)",
                  opts$out_json, sz, primary$season, primary$mode, nrow(primary$teams), nrow(primary$moves), arch_info))
}

main()
