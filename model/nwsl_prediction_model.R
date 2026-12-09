#!/usr/bin/env Rscript
# ==============================================================================
# NWSL Automated Elo Rating, Strength of Schedule & Season/Playoff Simulator
# ==============================================================================
# Unified, automated replacement for:
#   1. Updated ELO Ratings.R
#   1B. Optimal K.R
#   1C. Strength of Schedule.R
#   2. Simulation.R
#   3. SF Code.R
#
# What is automated:
#   - Historical matches & xG pulled directly from the ASA public REST API
#   - Full current-season schedule, live scores, and playoff results pulled
#     automatically from the ESPN NWSL API (no manual FBref copy-pasting!)
#   - Official team logos fetched from ESPN CDN and cached locally in logos/
#     (no more broken Wikipedia or Google thumbnail URLs!)
#   - Subtitle dates, output filenames, and prior-week comparison file auto-
#     detected from match dates and output history (no manual date edits!)
#   - Vectorized 10,000-run Monte Carlo engine (~100x faster than nested loops)
#   - Automatically switches between Regular Season mode, Playoff Bracket mode,
#     and End-of-Season summary mode based on remaining fixtures
#   - Optional AS_OF_DATE parameter lets you replay any historical date
#   - Optional OFFSEASON_ADJUSTMENTS hook ready for 2027 offseason priors
# ==============================================================================

suppressPackageStartupMessages({
  library(tidyverse)
  library(httr2)
  library(jsonlite)
  library(openxlsx)
  library(readxl)
  library(gt)
  library(gtExtras)
  library(ggplot2)
  library(ggrepel)
  library(scales)
})

# ==============================================================================
# 0. CONFIGURATION (Edit only here when starting a new season or tuning params)
# ==============================================================================

CONFIG <- list(
  # Season & date controls
  season               = 2026L,
  history_start_season = 2021L,
  as_of_date           = NULL,          # NULL = today (Sys.Date()); or "YYYY-MM-DD" to replay past week

  # Model parameters (empirically validated via 2022-2026 5-fold LOSO-CV)
  home_field           = 30.0,          # Symmetric Home Field Advantage (+HFA/2 home, -HFA/2 away)
  avg_goals            = 1.35,          # Baseline NWSL goals per team per match
  k_factor_xg          = 10,            # Elo update multiplier for xG track
  k_factor_real        = 5,             # Elo update multiplier for actual-goals track
  resid_cap            = 2.0,           # Blowout cap on (goals - expected) update residuals
  season_reversion     = 0.25,          # Calibrated base offseason reversion (2022-2026 CV)
  xg_weight            = 0.90,          # Weight on xG Elo in blended rating
  real_weight          = 0.10,          # Weight on actual-goals Elo in blended rating
  dc_rho               = 0.08,          # Dixon-Coles low-score correlation (matches 22.8% NWSL draw rate)

  # Simulation settings
  n_sims               = 10000L,        # Monte Carlo iterations
  seed                 = 2026L,         # Reproducible RNG seed (set NULL for random)
  n_playoff_teams      = 8L,            # NWSL 8-team playoff format
  championship_host    = "Washington Spirit", # Set NULL or NA for neutral site

  # Expansion teams by inaugural season (initialized at expansion_init_elo)
  expansion_teams      = list(
    "2026" = c("Boston Legacy FC", "Denver Summit FC")
    # Example for future expansion:
    # "2028" = c("Atlanta NWSL")
  ),
  expansion_init_elo   = 975,

  # Automated Offseason Roster & Depth-Chart Model (nwsl_offseason_module.R)
  # When TRUE, auto-loads `<season>_offseason_moves.csv` (or `offseason_moves_file`),
  # computes 3-year ASA g+ depth-chart ratings & continuity-weighted reversion,
  # and exports `<season>_Projected_Depth_Charts.xlsx`.
  use_offseason_model        = TRUE,
  offseason_moves_file       = NULL,        # NULL = auto-detect "<season>_offseason_moves.xlsx/.csv"
  depth_chart_overrides_file = NULL,        # NULL = auto-detect "model/<season>_Projected_Depth_Charts.xlsx"
  use_soccerdonna_bridge     = TRUE,        # Fit MV bridge for external/international transfers
  offseason_adjustments      = NULL,        # Optional manual tibble override (Team, d_O_Elo, d_D_Elo, reversion_rate)

  # Optional features
  run_k_optimization   = FALSE,         # Set TRUE to run K-factor MAE optimization plot
  skip_png             = FALSE,         # Set TRUE (or pass --skip-png) to skip headless Chrome gt PNG exports
  show_eliminated_playoff_teams = TRUE, # Show eliminated QF/SF teams below cutline
  fbref_fallback_file  = NULL,          # Optional path to FBRef Schedule.xlsx if offline

  # Directories (resolved relative to script/working directory automatically)
  output_dir           = NULL           # NULL = auto-detect script directory or getwd()
)

# Optional CLI overrides:
#   Rscript nwsl_prediction_model.R [--season=2027] [--as-of=2026-10-26]
#     [--output-dir=out] [--moves=2027_offseason_moves.xlsx]
#     [--overrides=2027_Projected_Depth_Charts.xlsx] [--no-offseason] [--optimize-k] [--skip-png]
parse_cli_args <- function(cfg) {
  args <- commandArgs(trailingOnly = TRUE)
  for (arg in args) {
    if (startsWith(arg, "--season=")) {
      cfg$season <- as.integer(sub("^--season=", "", arg))
    } else if (startsWith(arg, "--as-of=")) {
      cfg$as_of_date <- sub("^--as-of=", "", arg)
    } else if (startsWith(arg, "--output-dir=")) {
      cfg$output_dir <- sub("^--output-dir=", "", arg)
    } else if (startsWith(arg, "--n-sims=")) {
      cfg$n_sims <- as.integer(sub("^--n-sims=", "", arg))
    } else if (startsWith(arg, "--fbref=")) {
      cfg$fbref_fallback_file <- sub("^--fbref=", "", arg)
    } else if (startsWith(arg, "--moves=")) {
      cfg$offseason_moves_file <- sub("^--moves=", "", arg)
    } else if (startsWith(arg, "--overrides=")) {
      cfg$depth_chart_overrides_file <- sub("^--overrides=", "", arg)
    } else if (arg == "--no-offseason") {
      cfg$use_offseason_model <- FALSE
    } else if (arg == "--optimize-k") {
      cfg$run_k_optimization <- TRUE
    } else if (arg == "--skip-png") {
      cfg$skip_png <- TRUE
    }
  }
  cfg
}

resolve_base_dir <- function(output_dir = NULL) {
  if (!is.null(output_dir) && nzchar(output_dir)) {
    dir.create(output_dir, recursive = TRUE, showWarnings = FALSE)
    return(normalizePath(output_dir, mustWork = FALSE))
  }
  # Detect script path if run via Rscript
  cmd_args <- commandArgs(trailingOnly = FALSE)
  file_arg <- grep("^--file=", cmd_args, value = TRUE)
  if (length(file_arg) > 0) {
    return(dirname(normalizePath(sub("^--file=", "", file_arg[1]), mustWork = FALSE)))
  }
  getwd()
}

# ==============================================================================
# 1. TEAM NAME STANDARDIZATION & HTTP HELPERS
# ==============================================================================

# Canonical club names follow American Soccer Analysis (ASA) naming so all
# data sources (ASA, ESPN, FBref) join cleanly with zero manual cleanup.
standardize_team_name <- function(x) {
  x <- trimws(as.character(x))
  alias_map <- c(
    # ESPN aliases
    "Gotham FC"         = "NJ/NY Gotham FC",
    "Utah Royals"       = "Utah Royals FC",
    # FBref / shorthand aliases
    "Portland Thorns"   = "Portland Thorns FC",
    "NC Courage"        = "North Carolina Courage",
    "Racing Louisville" = "Racing Louisville FC",
    "SD Wave"           = "San Diego Wave FC",
    "Current"           = "Kansas City Current",
    "Reign"             = "Seattle Reign FC",
    "OL Reign"          = "Seattle Reign FC",
    "Chicago Stars"     = "Chicago Stars FC",
    "Chicago Red Stars" = "Chicago Stars FC",
    "Royals"            = "Utah Royals FC",
    "Houston"           = "Houston Dash",
    "Boston Legacy"     = "Boston Legacy FC",
    "Denver Summit"     = "Denver Summit FC",
    "Angel City"        = "Angel City FC",
    "Orlando"           = "Orlando Pride",
    "Washington"        = "Washington Spirit"
  )
  mapped <- unname(alias_map[x])
  ifelse(is.na(mapped), x, mapped)
}

fetch_json_api <- function(url, retries = 3L, timeout_sec = 20) {
  req <- request(url) |>
    req_user_agent("NWSL-Prediction-Model/2.0 (R httr2)") |>
    req_timeout(timeout_sec) |>
    req_retry(max_tries = retries, backoff = ~ 1.5 ^ .x)
  resp <- req_perform(req)
  resp_body_json(resp, simplifyVector = TRUE)
}

format_human_date <- function(d) {
  d <- as.Date(d)
  day_num <- as.integer(format(d, "%d"))
  suffix <- if (day_num %in% c(11L, 12L, 13L)) {
    "th"
  } else {
    c("th", "st", "nd", "rd", rep("th", 6L))[(day_num %% 10L) + 1L]
  }
  paste0(format(d, "%B "), day_num, suffix, format(d, ", %Y"))
}

prob_to_american <- function(p) {
  p <- pmax(0.001, pmin(0.999, p))
  odds <- round(ifelse(p >= 0.50, (p / (1 - p)) * -100, ((1 - p) / p) * 100))
  ifelse(odds > 0, paste0("+", odds), as.character(odds))
}

# ==============================================================================
# 2. DATA INGESTION: ASA (HISTORICAL GAMES + xG) & ESPN (SCHEDULE + LOGOS)
# ==============================================================================

fetch_asa_data <- function(start_season, end_season, as_of_date) {
  message(sprintf("[1/6] Fetching ASA NWSL games & xG (%d-%d)...", start_season, end_season))
  base_url <- "https://app.americansocceranalysis.com/api/v1/nwsl"

  teams_raw <- as_tibble(fetch_json_api(paste0(base_url, "/teams"))) |>
    select(team_id, team_name) |>
    mutate(team_name = standardize_team_name(team_name))

  seasons <- seq.int(start_season, end_season)

  # Fetch season-by-season to avoid ever hitting API row limits as history grows
  games_list <- map(seasons, function(yr) {
    res <- fetch_json_api(sprintf("%s/games?season_name=%d", base_url, yr))
    if (length(res) == 0) return(tibble())
    as_tibble(res)
  })
  xg_list <- map(seasons, function(yr) {
    res <- fetch_json_api(sprintf("%s/teams/xgoals?season_name=%d&split_by_games=true", base_url, yr))
    if (length(res) == 0) return(tibble())
    as_tibble(res)
  })

  games_raw <- bind_rows(games_list)
  xg_raw <- bind_rows(xg_list) |>
    select(game_id, team_id, xgoals_for)

  games_xg <- games_raw |>
    filter(!is.na(home_score), !is.na(away_score)) |>
    mutate(
      game_date = as.Date(substr(date_time_utc, 1, 10)),
      season_num = as.integer(season_name),
      knockout_game = if ("knockout_game" %in% names(games_raw)) as.logical(knockout_game) else FALSE
    ) |>
    filter(game_date <= as_of_date) |>
    select(game_id, date_time_utc, game_date, GH = home_score, GA = away_score,
           home_team_id, away_team_id, season_name, season_num, matchday, knockout_game) |>
    left_join(xg_raw, by = c("home_team_id" = "team_id", "game_id")) |>
    rename(xGH = xgoals_for) |>
    left_join(xg_raw, by = c("away_team_id" = "team_id", "game_id")) |>
    rename(xGA = xgoals_for) |>
    left_join(teams_raw, by = c("home_team_id" = "team_id")) |>
    rename(Home = team_name) |>
    left_join(teams_raw, by = c("away_team_id" = "team_id")) |>
    rename(Away = team_name) |>
    filter(!is.na(xGH), !is.na(xGA), !is.na(Home), !is.na(Away)) |>
    arrange(date_time_utc, game_id) |>
    mutate(game_goals = GH + GA)

  # Identify true Championship Finals (last knockout game in November of a season)
  # rather than max(matchday), which wrongly treated the latest regular-season
  # matchday as neutral-site mid-season.
  champ_game_ids <- games_xg |>
    filter(knockout_game, as.integer(format(game_date, "%m")) >= 11L) |>
    group_by(season_num) |>
    filter(matchday == max(matchday, na.rm = TRUE)) |>
    slice_tail(n = 1) |>
    ungroup() |>
    pull(game_id)

  games_xg <- games_xg |>
    mutate(is_championship = game_id %in% champ_game_ids)

  message(sprintf("      Loaded %d completed ASA games with xG through %s.",
                  nrow(games_xg), as.character(max(games_xg$game_date))))
  games_xg
}

fetch_espn_teams_and_logos <- function(logos_dir) {
  message("[2/6] Fetching official ESPN NWSL teams & caching local logos...")
  dir.create(logos_dir, recursive = TRUE, showWarnings = FALSE)

  url <- "https://site.api.espn.com/apis/site/v2/sports/soccer/usa.nwsl/teams"
  raw <- fetch_json_api(url)
  teams_df <- raw$sports$leagues[[1]]$teams[[1]]$team

  team_info <- tibble(
    espn_id   = as.character(teams_df$id),
    espn_name = as.character(teams_df$displayName),
    abbr      = as.character(teams_df$abbreviation),
    logo_url  = map_chr(teams_df$logos, function(lg) {
      if (is.data.frame(lg) && nrow(lg) > 0 && "href" %in% names(lg)) {
        as.character(lg$href[1])
      } else {
        NA_character_
      }
    })
  ) |>
    mutate(
      team      = standardize_team_name(espn_name),
      logo_slug = gsub("[^a-z0-9]+", "_", tolower(team)),
      logo_path = file.path(logos_dir, paste0(logo_slug, ".png"))
    )

  # Download & cache each logo PNG locally so gt tables never fail on broken URLs
  for (i in seq_len(nrow(team_info))) {
    dest <- team_info$logo_path[i]
    src  <- team_info$logo_url[i]
    if (!file.exists(dest) || file.info(dest)$size < 100) {
      if (!is.na(src) && nzchar(src)) {
        tryCatch(
          {
            request(src) |>
              req_user_agent("NWSL-Prediction-Model/2.0") |>
              req_timeout(15) |>
              req_perform(path = dest)
          },
          error = function(e) {
            warning(sprintf("Could not download logo for %s: %s", team_info$team[i], e$message))
          }
        )
      }
    }
  }

  team_info <- team_info |>
    mutate(
      logo_local = ifelse(file.exists(logo_path) & file.info(logo_path)$size >= 100, logo_path, NA_character_)
    )

  message(sprintf("      Cached %d/%d team logos in %s",
                  sum(!is.na(team_info$logo_local)), nrow(team_info), logos_dir))
  team_info
}

fetch_espn_schedule <- function(season, team_info, as_of_date) {
  message(sprintf("[3/6] Fetching full %d NWSL schedule & results from ESPN API...", season))

  # Pulling per-team schedules and deduplicating by event_id captures 100% of
  # regular-season and playoff fixtures (both played and upcoming) reliably.
  all_events <- list()
  for (tid in team_info$espn_id) {
    url <- sprintf(
      "https://site.api.espn.com/apis/site/v2/sports/soccer/usa.nwsl/teams/%s/schedule?season=%d",
      tid, season
    )
    res <- tryCatch(fetch_json_api(url), error = function(e) NULL)
    if (is.null(res) || is.null(res$events) || length(res$events) == 0) next

    evs <- res$events
    n_ev <- nrow(evs)
    for (j in seq_len(n_ev)) {
      ev_id <- as.character(evs$id[j])
      if (ev_id %in% names(all_events)) next

      comp <- evs$competitions[[j]]
      if (is.null(comp) || nrow(comp) == 0) next
      comps <- comp$competitors[[1]]
      if (is.null(comps) || nrow(comps) < 2) next

      h_row <- which(comps$homeAway == "home")[1]
      a_row <- which(comps$homeAway == "away")[1]
      if (is.na(h_row) || is.na(a_row)) next

      # Extract score safely (ESPN returns data.frame or list depending on status)
      get_score <- function(score_obj, idx) {
        if (is.null(score_obj)) return(NA_integer_)
        if (is.data.frame(score_obj)) {
          val <- score_obj$value[idx]
          if (is.null(val) || is.na(val)) val <- score_obj$displayValue[idx]
          return(suppressWarnings(as.integer(val)))
        }
        suppressWarnings(as.integer(score_obj[idx]))
      }

      get_winner <- function(win_vec, idx) {
        if (is.null(win_vec)) return(NA)
        isTRUE(win_vec[idx])
      }

      st_type <- comp$status$type
      completed <- isTRUE(st_type$completed[1])
      state_str <- as.character(st_type$state[1])
      detail_str <- if ("shortDetail" %in% names(st_type)) as.character(st_type$shortDetail[1]) else ""

      season_type_name <- if (!is.null(evs$seasonType) && "name" %in% names(evs$seasonType)) {
        as.character(evs$seasonType$name[j])
      } else {
        "Regular Season"
      }

      dt_utc <- as.character(evs$date[j])
      g_date <- as.Date(substr(dt_utc, 1, 10))

      # Respect as_of_date for historical replay
      is_played <- completed && (g_date <= as_of_date)

      hg <- if (is_played) get_score(comps$score, h_row) else NA_integer_
      ag <- if (is_played) get_score(comps$score, a_row) else NA_integer_
      h_win <- if (is_played) get_winner(comps$winner, h_row) else NA
      a_win <- if (is_played) get_winner(comps$winner, a_row) else NA

      all_events[[ev_id]] <- tibble(
        event_id    = ev_id,
        date_utc    = dt_utc,
        game_date   = g_date,
        season_type = season_type_name,
        Home        = standardize_team_name(comps$team$displayName[h_row]),
        Away        = standardize_team_name(comps$team$displayName[a_row]),
        HG          = hg,
        AG          = ag,
        home_winner = h_win,
        away_winner = a_win,
        status_note = detail_str,
        played      = is_played && !is.na(hg) && !is.na(ag),
        state       = state_str
      )
    }
  }

  if (length(all_events) == 0) {
    message(sprintf("      No %d fixtures published on ESPN yet (Preseason mode).", season))
    return(tibble(
      event_id = character(), date_utc = character(), game_date = as.Date(character()),
      season_type = character(), Home = character(), Away = character(),
      HG = integer(), AG = integer(), home_winner = logical(), away_winner = logical(),
      status_note = character(), played = logical(), state = character(),
      is_playoff = logical(), playoff_round = character(), matchday = integer()
    ))
  }

  schedule <- bind_rows(all_events) |>
    arrange(date_utc, event_id) |>
    mutate(
      is_playoff = grepl("Playoff|Quarterfinal|Semifinal|Championship|Final", season_type, ignore.case = TRUE),
      playoff_round = case_when(
        grepl("Quarterfinal", season_type, ignore.case = TRUE) ~ "QF",
        grepl("Semifinal",    season_type, ignore.case = TRUE) ~ "SF",
        grepl("Championship|Final", season_type, ignore.case = TRUE) ~ "Final",
        TRUE ~ NA_character_
      )
    )

  # Assign sequential matchweek numbers for regular-season matches (approx weekly buckets)
  reg_dates <- schedule |> filter(!is_playoff) |> pull(game_date)
  if (length(reg_dates) > 0) {
    start_dt <- min(reg_dates, na.rm = TRUE)
    schedule <- schedule |>
      mutate(
        matchday = if_else(
          !is_playoff,
          as.integer(floor(as.numeric(game_date - start_dt) / 7)) + 1L,
          NA_integer_
        )
      )
  } else {
    schedule$matchday <- NA_integer_
  }

  n_reg <- sum(!schedule$is_playoff)
  n_reg_played <- sum(!schedule$is_playoff & schedule$played)
  n_po <- sum(schedule$is_playoff)
  message(sprintf("      Found %d regular-season games (%d played, %d remaining) and %d playoff games.",
                  n_reg, n_reg_played, n_reg - n_reg_played, n_po))
  schedule
}

load_fbref_fallback_schedule <- function(filepath, as_of_date) {
  message(sprintf("[3/6] Loading fallback FBref schedule from %s...", filepath))
  raw <- read.xlsx(filepath)
  raw |>
    filter(!is.na(Wk), Wk != "", Home != "Home") |>
    mutate(
      matchday  = as.integer(Wk),
      game_date = suppressWarnings(as.Date(as.numeric(Date), origin = "1899-12-30")),
      Home      = standardize_team_name(Home),
      Away      = standardize_team_name(Away),
      has_score = !is.na(Score) & Score != "" & Score != "Score"
    ) |>
    separate(Score, into = c("HG", "AG"), sep = "[-–]", convert = TRUE, extra = "drop", fill = "right") |>
    mutate(
      played        = has_score & !is.na(HG) & !is.na(AG) & (is.na(game_date) | game_date <= as_of_date),
      HG            = if_else(played, as.integer(HG), NA_integer_),
      AG            = if_else(played, as.integer(AG), NA_integer_),
      home_winner   = if_else(played, HG > AG, NA),
      away_winner   = if_else(played, AG > HG, NA),
      event_id      = paste0("fbref_", row_number()),
      date_utc      = as.character(game_date),
      season_type   = "Regular Season",
      status_note   = "",
      state         = if_else(played, "post", "pre"),
      is_playoff    = FALSE,
      playoff_round = NA_character_
    ) |>
    select(event_id, date_utc, game_date, season_type, Home, Away, HG, AG,
           home_winner, away_winner, status_note, played, state, is_playoff,
           playoff_round, matchday)
}

# ==============================================================================
# 3. ELO RATING ENGINE & OPTIONAL K-FACTOR OPTIMIZER
# ==============================================================================

compute_elo_ratings <- function(games_xg, active_teams, cfg) {
  message("[4/6] Computing parallel Real-Goals & xG Elo ratings...")

  all_teams <- sort(unique(c(games_xg$Home, games_xg$Away, active_teams)))
  n_teams <- length(all_teams)

  # Fast named numeric vectors instead of O(N^2) dataframe rotation
  rO <- setNames(rep(1000, n_teams), all_teams)
  rD <- setNames(rep(1000, n_teams), all_teams)
  xO <- setNames(rep(1000, n_teams), all_teams)
  xD <- setNames(rep(1000, n_teams), all_teams)

  # Initialize expansion teams at their configured starting Elo
  for (yr_key in names(cfg$expansion_teams)) {
    exp_list <- intersect(cfg$expansion_teams[[yr_key]], all_teams)
    rO[exp_list] <- cfg$expansion_init_elo
    rD[exp_list] <- cfg$expansion_init_elo
    xO[exp_list] <- cfg$expansion_init_elo
    xD[exp_list] <- cfg$expansion_init_elo
  }

  K_xg       <- cfg$k_factor_xg
  K_real     <- cfg$k_factor_real
  cap        <- cfg$resid_cap
  avg_goals  <- cfg$avg_goals
  half_hfa   <- cfg$home_field / 2
  rev_w      <- cfg$season_reversion
  keep_w     <- 1 - rev_w

  # Helper for applying a season transition (with optional Talent-Anchor + IncCF reversion & roster adjustments)
  apply_season_transition <- function(target_s) {
    resolved_adj <- NULL
    if (target_s == cfg$season && !is.null(cfg$offseason_adjustments) && nrow(cfg$offseason_adjustments) > 0) {
      adj <- cfg$offseason_adjustments
      # Snapshot end-of-(season-1) blended Elo right before offseason reversion & roster adjustments
      end_prev_snap <<- tibble(
        Team     = all_teams,
        end_bO   = cfg$xg_weight * as.numeric(xO) + cfg$real_weight * as.numeric(rO),
        end_bD   = cfg$xg_weight * as.numeric(xD) + cfg$real_weight * as.numeric(rD),
        end_bElo = 0.5 * (end_bO + end_bD)
      )

      # Resolve Elo-Aligned Talent Continuity, O/D reversion rates & Talent-Anchor + IncCF d_O_Elo/d_D_Elo
      if (all(c("pos_continuity_pct", "neg_continuity_pct", "raw_continuity_pct") %in% names(adj))) {
        if (exists("apply_aligned_reversion", mode = "function")) {
          off_params <- if (exists("OFFSEASON_DEFAULTS")) OFFSEASON_DEFAULTS else list(base_reversion_O = 0.50, base_reversion_D = 0.30, cont_slope = 0.75)
          adj <- apply_aligned_reversion(adj, end_prev_elo = end_prev_snap, params = off_params)
        }
      }
      resolved_adj <- adj

      # Per-team O/D continuity-weighted reversion if provided; fallback to reversion_rate or cfg$season_reversion
      rev_O_vec <- setNames(rep(rev_w, length(all_teams)), all_teams)
      rev_D_vec <- setNames(rep(rev_w, length(all_teams)), all_teams)
      has_rev_O <- "reversion_rate_O" %in% names(adj)
      has_rev_D <- "reversion_rate_D" %in% names(adj)
      has_rev   <- "reversion_rate" %in% names(adj)

      if (has_rev_O || has_rev_D || has_rev) {
        for (r in seq_len(nrow(adj))) {
          tm <- standardize_team_name(adj$Team[r])
          if (tm %in% all_teams) {
            rvO <- if (has_rev_O && !is.na(adj$reversion_rate_O[r])) adj$reversion_rate_O[r] else if (has_rev && !is.na(adj$reversion_rate[r])) adj$reversion_rate[r] else NA_real_
            rvD <- if (has_rev_D && !is.na(adj$reversion_rate_D[r])) adj$reversion_rate_D[r] else if (has_rev && !is.na(adj$reversion_rate[r])) adj$reversion_rate[r] else NA_real_
            if (!is.na(rvO)) rev_O_vec[tm] <- rvO
            if (!is.na(rvD)) rev_D_vec[tm] <- rvD
          }
        }
      }
      rO <<- rO * (1 - rev_O_vec) + 1000 * rev_O_vec
      xO <<- xO * (1 - rev_O_vec) + 1000 * rev_O_vec
      rD <<- rD * (1 - rev_D_vec) + 1000 * rev_D_vec
      xD <<- xD * (1 - rev_D_vec) + 1000 * rev_D_vec
    } else {
      if (target_s == cfg$season) {
        end_prev_snap <<- tibble(
          Team     = all_teams,
          end_bO   = cfg$xg_weight * as.numeric(xO) + cfg$real_weight * as.numeric(rO),
          end_bD   = cfg$xg_weight * as.numeric(xD) + cfg$real_weight * as.numeric(rD),
          end_bElo = 0.5 * (end_bO + end_bD)
        )
      }
      rO <<- rO * keep_w + 1000 * rev_w
      rD <<- rD * keep_w + 1000 * rev_w
      xO <<- xO * keep_w + 1000 * rev_w
      xD <<- xD * keep_w + 1000 * rev_w
    }

    # Re-anchor expansion clubs at expansion_init_elo up through their inaugural season
    for (yr_key in names(cfg$expansion_teams)) {
      if (target_s <= as.integer(yr_key)) {
        exp_list <- intersect(cfg$expansion_teams[[yr_key]], all_teams)
        rO[exp_list] <<- cfg$expansion_init_elo
        rD[exp_list] <<- cfg$expansion_init_elo
        xO[exp_list] <<- cfg$expansion_init_elo
        xD[exp_list] <<- cfg$expansion_init_elo
      }
    }

    # Apply resolved offseason roster adjustments (Talent-Anchor lift + IncCF) when entering target season
    if (target_s == cfg$season && !is.null(resolved_adj) && nrow(resolved_adj) > 0) {
      for (r in seq_len(nrow(resolved_adj))) {
        tm <- standardize_team_name(resolved_adj$Team[r])
        if (tm %in% all_teams) {
          dO <- if ("d_O_Elo" %in% names(resolved_adj) && !is.na(resolved_adj$d_O_Elo[r])) resolved_adj$d_O_Elo[r] else 0
          dD <- if ("d_D_Elo" %in% names(resolved_adj) && !is.na(resolved_adj$d_D_Elo[r])) resolved_adj$d_D_Elo[r] else 0
          rO[tm] <<- rO[tm] + dO; xO[tm] <<- xO[tm] + dO
          rD[tm] <<- rD[tm] + dD; xD[tm] <<- xD[tm] + dD
        }
      }
    }
  }

  end_prev_snap <- NULL

  if (nrow(games_xg) > 0) {
    current_season <- games_xg$season_num[1]

    for (i in seq_len(nrow(games_xg))) {
      s_i <- games_xg$season_num[i]

      if (s_i != current_season) {
        apply_season_transition(s_i)
        current_season <- s_i
      }

      h <- games_xg$Home[i]
      a <- games_xg$Away[i]

      # Symmetric HFA (+HFA/2 home, -HFA/2 away); neutral site for Championship Finals unless hosted
      is_champ <- isTRUE(games_xg$is_championship[i])
      if (is_champ) {
        if (!is.null(cfg$championship_host) && !is.na(cfg$championship_host) && s_i == cfg$season) {
          if (h == cfg$championship_host) {
            hf_H <- half_hfa;  hf_A <- -half_hfa
          } else if (a == cfg$championship_host) {
            hf_H <- -half_hfa; hf_A <- half_hfa
          } else {
            hf_H <- 0; hf_A <- 0
          }
        } else {
          hf_H <- 0; hf_A <- 0
        }
      } else {
        hf_H <- half_hfa; hf_A <- -half_hfa
      }

      # Expected Goals (Real & xG tracks)
      E_rGH <- avg_goals * 10^((rO[h] - rD[a] + hf_H) / 400)
      E_rGA <- avg_goals * 10^((rO[a] - rD[h] + hf_A) / 400)
      E_xGH <- avg_goals * 10^((xO[h] - xD[a] + hf_H) / 400)
      E_xGA <- avg_goals * 10^((xO[a] - xD[h] + hf_A) / 400)

      # Observed Goals & xG with blowout residual capping
      GH  <- games_xg$GH[i];  GA  <- games_xg$GA[i]
      xGH <- games_xg$xGH[i]; xGA <- games_xg$xGA[i]

      d_rH <- max(-cap, min(cap, GH  - E_rGH))
      d_rA <- max(-cap, min(cap, GA  - E_rGA))
      d_xH <- max(-cap, min(cap, xGH - E_xGH))
      d_xA <- max(-cap, min(cap, xGA - E_xGA))

      # Update ratings with separate K_real and K_xg
      rO[h] <- rO[h] + K_real * d_rH
      rD[h] <- rD[h] - K_real * d_rA
      rO[a] <- rO[a] + K_real * d_rA
      rD[a] <- rD[a] - K_real * d_rH

      xO[h] <- xO[h] + K_xg * d_xH
      xD[h] <- xD[h] - K_xg * d_xA
      xO[a] <- xO[a] + K_xg * d_xA
      xD[a] <- xD[a] - K_xg * d_xH
    }

    # If target season hasn't started yet (preseason), apply offseason transition once
    if (current_season < cfg$season) {
      apply_season_transition(cfg$season)
    }
  }

  rnk <- tibble(
    Team   = all_teams,
    rO_Elo = as.numeric(rO),
    rD_Elo = as.numeric(rD),
    xO_Elo = as.numeric(xO),
    xD_Elo = as.numeric(xD)
  ) |>
    filter(Team %in% active_teams) |>
    mutate(
      bO_Elo     = cfg$xg_weight * xO_Elo + cfg$real_weight * rO_Elo,
      bD_Elo     = cfg$xg_weight * xD_Elo + cfg$real_weight * rD_Elo,
      b_Elo      = 0.5 * bO_Elo + 0.5 * bD_Elo,
      # Centered display ratings (mean = 100.0 for table/charts)
      O_Elo_Disp = (bO_Elo / mean(bO_Elo)) * 100,
      D_Elo_Disp = (bD_Elo / mean(bD_Elo)) * 100
    ) |>
    arrange(desc(b_Elo))

  attr(rnk, "end_prev_elo") <- end_prev_snap
  rnk
}

run_k_optimization <- function(games_xg, cfg, out_dir) {
  message("      Running K_xG MAE optimization (K_xG = 1..30, holding K_real = ", cfg$k_factor_real, ")...")
  all_teams <- sort(unique(c(games_xg$Home, games_xg$Away)))
  burn_in_season <- min(games_xg$season_num)
  half_hfa <- cfg$home_field / 2
  cap <- cfg$resid_cap
  K_real <- cfg$k_factor_real

  eval_k <- function(test_K_xg) {
    rO <- setNames(rep(1000, length(all_teams)), all_teams)
    rD <- setNames(rep(1000, length(all_teams)), all_teams)
    xO <- setNames(rep(1000, length(all_teams)), all_teams)
    xD <- setNames(rep(1000, length(all_teams)), all_teams)
    errs <- rep(NA_real_, nrow(games_xg))
    curr_s <- games_xg$season_num[1]

    for (i in seq_len(nrow(games_xg))) {
      s_i <- games_xg$season_num[i]
      if (s_i != curr_s) {
        rO <- rO * (1 - cfg$season_reversion) + 1000 * cfg$season_reversion
        rD <- rD * (1 - cfg$season_reversion) + 1000 * cfg$season_reversion
        xO <- xO * (1 - cfg$season_reversion) + 1000 * cfg$season_reversion
        xD <- xD * (1 - cfg$season_reversion) + 1000 * cfg$season_reversion
        curr_s <- s_i
      }
      h <- games_xg$Home[i]; a <- games_xg$Away[i]
      if (isTRUE(games_xg$is_championship[i])) {
        hf_H <- 0; hf_A <- 0
      } else {
        hf_H <- half_hfa; hf_A <- -half_hfa
      }

      # Evaluate blended Elo predictions against actual goals
      bO_h <- cfg$xg_weight * xO[h] + cfg$real_weight * rO[h]
      bD_h <- cfg$xg_weight * xD[h] + cfg$real_weight * rD[h]
      bO_a <- cfg$xg_weight * xO[a] + cfg$real_weight * rO[a]
      bD_a <- cfg$xg_weight * xD[a] + cfg$real_weight * rD[a]

      E_bGH <- cfg$avg_goals * 10^((bO_h - bD_a + hf_H) / 400)
      E_bGA <- cfg$avg_goals * 10^((bO_a - bD_h + hf_A) / 400)

      if (s_i > burn_in_season) {
        errs[i] <- abs(games_xg$GH[i] - E_bGH) + abs(games_xg$GA[i] - E_bGA)
      }

      E_rGH <- cfg$avg_goals * 10^((rO[h] - rD[a] + hf_H) / 400)
      E_rGA <- cfg$avg_goals * 10^((rO[a] - rD[h] + hf_A) / 400)
      E_xGH <- cfg$avg_goals * 10^((xO[h] - xD[a] + hf_H) / 400)
      E_xGA <- cfg$avg_goals * 10^((xO[a] - xD[h] + hf_A) / 400)

      d_rH <- max(-cap, min(cap, games_xg$GH[i]  - E_rGH))
      d_rA <- max(-cap, min(cap, games_xg$GA[i]  - E_rGA))
      d_xH <- max(-cap, min(cap, games_xg$xGH[i] - E_xGH))
      d_xA <- max(-cap, min(cap, games_xg$xGA[i] - E_xGA))

      rO[h] <- rO[h] + K_real * d_rH;    rD[h] <- rD[h] - K_real * d_rA
      rO[a] <- rO[a] + K_real * d_rA;    rD[a] <- rD[a] - K_real * d_rH
      xO[h] <- xO[h] + test_K_xg * d_xH; xD[h] <- xD[h] - test_K_xg * d_xA
      xO[a] <- xO[a] + test_K_xg * d_xA; xD[a] <- xD[a] - test_K_xg * d_xH
    }
    mean(errs, na.rm = TRUE)
  }

  res_df <- tibble(K_xG = 1:30, MAE = map_dbl(1:30, eval_k))
  best_k <- res_df |> slice_min(MAE, n = 1, with_ties = FALSE) |> pull(K_xG)
  message(sprintf("      Optimal K_xG (blended goal MAE): K_xG = %d (MAE = %.4f)", best_k, min(res_df$MAE)))

  p <- ggplot(res_df, aes(x = K_xG, y = MAE)) +
    geom_line(color = "steelblue", linewidth = 1.2) +
    geom_point(color = "steelblue", size = 2) +
    geom_vline(xintercept = best_k, linetype = "dashed", color = "firebrick") +
    annotate("text", x = best_k + 1, y = max(res_df$MAE),
             label = paste("Optimal K_xG:", best_k), color = "firebrick", hjust = 0) +
    theme_minimal() +
    labs(
      title = sprintf("%d NWSL Elo K_xG Optimization", cfg$season),
      subtitle = sprintf("Blended (%.0f%% xG / %.0f%% Real) Goal MAE | Symmetric HFA = %.1f | Cap = %.1f | K_real = %d",
                         cfg$xg_weight * 100, cfg$real_weight * 100, cfg$home_field, cfg$resid_cap, cfg$k_factor_real),
      x = "K_xG Factor", y = "Mean Absolute Goal Error per Match"
    ) +
    theme(plot.background = element_rect(fill = "white", color = NA))

  ggsave(file.path(out_dir, sprintf("%d_Optimal_K.png", cfg$season)), p,
         width = 8, height = 5, dpi = 300, bg = "white")
  res_df
}

# ==============================================================================
# 4. STRENGTH OF SCHEDULE (SOS)
# ==============================================================================

compute_sos <- function(reg_schedule, rnk, cfg) {
  elo_lookup <- rnk |> select(Team, b_Elo)

  full_long <- bind_rows(
    reg_schedule |> select(Team = Home, opponent = Away, played, game_date, matchday) |> mutate(location = "Home"),
    reg_schedule |> select(Team = Away, opponent = Home, played, game_date, matchday) |> mutate(location = "Away")
  ) |>
    inner_join(elo_lookup, by = c("opponent" = "Team")) |>
    arrange(Team, game_date, matchday) |>
    # Away opponents are harder (+HFA/2), Home opponents are easier (-HFA/2)
    mutate(adj_opp_elo = if_else(location == "Away", b_Elo + cfg$home_field / 2, b_Elo - cfg$home_field / 2))

  full_long |>
    group_by(Team) |>
    summarise(
      games_played        = sum(played),
      games_remaining     = sum(!played),
      avg_played          = if (any(played))  mean(adj_opp_elo[played], na.rm = TRUE) / 10 else NA_real_,
      avg_unplayed_all    = if (any(!played)) mean(adj_opp_elo[!played], na.rm = TRUE) / 10 else NA_real_,
      avg_unplayed_next5  = if (any(!played)) mean(head(adj_opp_elo[!played], 5), na.rm = TRUE) / 10 else NA_real_,
      .groups = "drop"
    ) |>
    mutate(
      rank_played         = if (all(is.na(avg_played))) NA_integer_ else rank(-avg_played, ties.method = "min", na.last = "keep"),
      rank_unplayed_all   = if (all(is.na(avg_unplayed_all))) NA_integer_ else rank(-avg_unplayed_all, ties.method = "min", na.last = "keep"),
      rank_unplayed_next5 = if (all(is.na(avg_unplayed_next5))) NA_integer_ else rank(-avg_unplayed_next5, ties.method = "min", na.last = "keep")
    ) |>
    arrange(desc(coalesce(avg_unplayed_all, avg_played)))
}

# ==============================================================================
# 5. DIXON-COLES MATCH ODDS & VECTORIZED PLAYOFF HELPER
# ==============================================================================

# Exact 90-minute scoreline probability matrix with Dixon-Coles low-score correlation
dc_scoreline_matrix <- function(e_gh, e_ga, rho = 0.08, max_g = 12L) {
  pm <- outer(dpois(0:max_g, e_gh), dpois(0:max_g, e_ga))
  if (abs(rho) > 1e-8) {
    pm[1L, 1L] <- pm[1L, 1L] * max(1e-6, 1 - e_gh * e_ga * rho)
    pm[2L, 1L] <- pm[2L, 1L] * max(1e-6, 1 + e_ga * rho)
    pm[1L, 2L] <- pm[1L, 2L] * max(1e-6, 1 + e_gh * rho)
    pm[2L, 2L] <- pm[2L, 2L] * max(1e-6, 1 - rho)
  }
  pm / sum(pm)
}

# Fast Monte Carlo scoreline sampler directly from the normalized Dixon-Coles matrix
sample_dc_scores <- function(e_gh, e_ga, n_draws, rho = 0.08, max_g = 8L) {
  pm <- dc_scoreline_matrix(e_gh, e_ga, rho = rho, max_g = max_g)
  n_g <- max_g + 1L
  idx <- sample.int(n_g * n_g, size = n_draws, replace = TRUE, prob = as.vector(pm))
  list(
    hg = (idx - 1L) %% n_g,
    ag = (idx - 1L) %/% n_g
  )
}

get_reg_moneylines <- function(e_gh, e_ga, rho = 0.08) {
  pm <- dc_scoreline_matrix(e_gh, e_ga, rho = rho, max_g = 12L)
  probs <- c(sum(pm[lower.tri(pm)]), sum(diag(pm)), sum(pm[upper.tri(pm)]))
  tibble(
    Prob_Home = probs[1], Prob_Draw = probs[2], Prob_Away = probs[3],
    ML_Home = prob_to_american(probs[1]),
    ML_Draw = prob_to_american(probs[2]),
    ML_Away = prob_to_american(probs[3])
  )
}

get_playoff_lines <- function(e_gh, e_ga, rho = 0.08) {
  pm90 <- dc_scoreline_matrix(e_gh, e_ga, rho = rho, max_g = 12L)
  p_hw_90   <- sum(pm90[lower.tri(pm90)])
  p_draw_90 <- sum(diag(pm90))
  p_aw_90   <- sum(pm90[upper.tri(pm90)])

  pmET <- outer(dpois(0:6, e_gh / 3), dpois(0:6, e_ga / 3))
  p_hw_ET   <- sum(pmET[lower.tri(pmET)])
  p_draw_ET <- sum(diag(pmET))
  p_aw_ET   <- sum(pmET[upper.tri(pmET)])

  p_home_adv <- p_hw_90 + p_draw_90 * (p_hw_ET + 0.5 * p_draw_ET)
  p_away_adv <- 1 - p_home_adv

  tibble(
    Home_90m_Win  = p_hw_90,
    Draw_90m_ET   = p_draw_90,
    Away_90m_Win  = p_aw_90,
    Home_Adv_Prob = p_home_adv,
    Away_Adv_Prob = p_away_adv,
    ML_Home_90m   = prob_to_american(p_hw_90),
    ML_Draw_90m   = prob_to_american(p_draw_90),
    ML_Away_90m   = prob_to_american(p_aw_90),
    ML_Home_Adv   = prob_to_american(p_home_adv),
    ML_Away_Adv   = prob_to_american(p_away_adv)
  )
}

# Vectorized single-elimination match simulator (Dixon-Coles 90m + 30m ET + PK shootout)
sim_knockout_vec <- function(home_idx, away_idx, O_vec, D_vec, cfg, is_final = FALSE, host_idx = NA_integer_) {
  n <- length(home_idx)
  half_hfa <- cfg$home_field / 2
  if (is_final) {
    if (!is.na(host_idx)) {
      hfa_h <- ifelse(home_idx == host_idx, half_hfa, ifelse(away_idx == host_idx, -half_hfa, 0))
      hfa_a <- ifelse(away_idx == host_idx, half_hfa, ifelse(home_idx == host_idx, -half_hfa, 0))
    } else {
      hfa_h <- rep(0, n)
      hfa_a <- rep(0, n)
    }
  } else {
    hfa_h <- rep(half_hfa, n)
    hfa_a <- rep(-half_hfa, n)
  }

  e_gh <- cfg$avg_goals * 10^((O_vec[home_idx] - D_vec[away_idx] + hfa_h) / 400)
  e_ga <- cfg$avg_goals * 10^((O_vec[away_idx] - D_vec[home_idx] + hfa_a) / 400)

  # Exact Dixon-Coles 90-minute 3-way probabilities computed once per unique pairing
  pair_key <- home_idx * 1000L + away_idx
  u_keys   <- unique(pair_key)
  u_first  <- match(u_keys, pair_key)
  u_probs  <- vapply(u_first, function(k) {
    pm <- dc_scoreline_matrix(e_gh[k], e_ga[k], rho = cfg$dc_rho, max_g = 12L)
    c(sum(pm[lower.tri(pm)]), sum(diag(pm)))
  }, numeric(2L))
  m_idx <- match(pair_key, u_keys)

  p_home_90 <- u_probs[1L, m_idx]
  p_draw_90 <- u_probs[2L, m_idx]

  u90    <- runif(n)
  win_90 <- ifelse(u90 < p_home_90, home_idx, ifelse(u90 < p_home_90 + p_draw_90, 0L, away_idx))

  ghET <- rpois(n, e_gh / 3); gaET <- rpois(n, e_ga / 3)
  pk_h <- runif(n) > 0.5

  winner <- ifelse(
    win_90 != 0L, win_90,
    ifelse(ghET > gaET, home_idx,
      ifelse(gaET > ghET, away_idx,
        ifelse(pk_h, home_idx, away_idx)
      )
    )
  )
  list(winner = winner, win_90 = win_90)
}

# Compute banked regular-season standings from played games
compute_current_standings <- function(reg_schedule, active_teams) {
  played <- reg_schedule |> filter(played)
  base <- tibble(team = active_teams)

  if (nrow(played) == 0) {
    return(base |> mutate(gp = 0L, wins = 0L, draws = 0L, losses = 0L,
                          banked_points = 0L, banked_GF = 0L, banked_GA = 0L, banked_GD = 0L))
  }

  long <- bind_rows(
    played |> transmute(
      team = Home, gf = HG, ga = AG,
      win = as.integer(HG > AG), draw = as.integer(HG == AG), loss = as.integer(HG < AG),
      pts = case_when(HG > AG ~ 3L, HG == AG ~ 1L, TRUE ~ 0L)
    ),
    played |> transmute(
      team = Away, gf = AG, ga = HG,
      win = as.integer(AG > HG), draw = as.integer(AG == HG), loss = as.integer(AG < HG),
      pts = case_when(AG > HG ~ 3L, AG == HG ~ 1L, TRUE ~ 0L)
    )
  ) |>
    group_by(team) |>
    summarise(
      gp = n(),
      wins = sum(win),
      draws = sum(draw),
      losses = sum(loss),
      banked_points = sum(pts),
      banked_GF = sum(gf),
      banked_GA = sum(ga),
      banked_GD = sum(gf) - sum(ga),
      .groups = "drop"
    )

  base |>
    left_join(long, by = "team") |>
    mutate(across(c(gp, wins, draws, losses, banked_points, banked_GF, banked_GA, banked_GD), ~ replace_na(.x, 0L))) |>
    arrange(desc(banked_points), desc(banked_GD), desc(wins), desc(banked_GF), team)
}

# Find the most recent prior simulation Excel file strictly earlier than current run date
find_previous_sim_file <- function(out_dir, pattern_regex, current_file) {
  candidates <- list.files(out_dir, pattern = pattern_regex, full.names = TRUE)
  candidates <- setdiff(normalizePath(candidates, mustWork = FALSE),
                        normalizePath(current_file, mustWork = FALSE))
  if (length(candidates) == 0) return(NULL)

  # Extract YYYY-MM-DD from filenames and pick the latest strictly earlier date
  dates <- sub(".*(\\d{4}-\\d{2}-\\d{2})\\.xlsx$", "\\1", basename(candidates))
  valid <- grepl("^\\d{4}-\\d{2}-\\d{2}$", dates)
  if (!any(valid)) return(NULL)

  curr_date <- sub(".*(\\d{4}-\\d{2}-\\d{2})\\.xlsx$", "\\1", basename(current_file))
  cand_df <- tibble(path = candidates[valid], dt = as.Date(dates[valid])) |>
    filter(dt < as.Date(curr_date)) |>
    arrange(desc(dt))

  if (nrow(cand_df) == 0) return(NULL)
  cand_df$path[1]
}

# ==============================================================================
# 6. VECTORIZED REGULAR-SEASON + PLAYOFF SIMULATOR (MODE A)
# ==============================================================================

run_regular_season_mode <- function(reg_schedule, rnk, team_info, cfg, as_of_date, out_dir) {
  message(sprintf("[5/6] Running vectorized Regular Season + Playoff simulation (N = %s)...",
                  comma(cfg$n_sims)))

  teams <- rnk$Team
  n_teams <- length(teams)
  N <- cfg$n_sims
  O_vec <- rnk$bO_Elo
  D_vec <- rnk$bD_Elo
  host_idx <- if (!is.null(cfg$championship_host) && !is.na(cfg$championship_host)) {
    match(cfg$championship_host, teams)
  } else {
    NA_integer_
  }

  standings <- compute_current_standings(reg_schedule, teams)
  standings_aligned <- standings[match(teams, standings$team), ]

  half_hfa <- cfg$home_field / 2
  remaining <- reg_schedule |>
    filter(!played) |>
    left_join(rnk |> select(Home = Team, O_H = bO_Elo, D_H = bD_Elo), by = "Home") |>
    left_join(rnk |> select(Away = Team, O_A = bO_Elo, D_A = bD_Elo), by = "Away") |>
    mutate(
      E_GH = cfg$avg_goals * 10^((O_H - D_A + half_hfa) / 400),
      E_GA = cfg$avg_goals * 10^((O_A - D_H - half_hfa) / 400)
    )

  # Export upcoming regular-season match moneylines (Dixon-Coles 90m)
  betting_lines <- remaining |>
    rowwise() |>
    mutate(lines = list(get_reg_moneylines(E_GH, E_GA, rho = cfg$dc_rho))) |>
    unnest(lines) |>
    ungroup() |>
    select(matchday, game_date, Home, Away, E_GH, E_GA,
           Prob_Home, Prob_Draw, Prob_Away, ML_Home, ML_Draw, ML_Away)

  write.xlsx(betting_lines, file.path(out_dir, sprintf("%d_Match_Odds.xlsx", cfg$season)))

  # --- Vectorized Regular-Season Simulation (n_teams x N matrices) ---
  n_rem <- nrow(remaining)
  h_idx <- match(remaining$Home, teams)
  a_idx <- match(remaining$Away, teams)

  # Draw all remaining match scores from each fixture's normalized Dixon-Coles matrix
  sim_hg <- matrix(0L, nrow = n_rem, ncol = N)
  sim_ag <- matrix(0L, nrow = n_rem, ncol = N)
  for (g in seq_len(n_rem)) {
    draws <- sample_dc_scores(remaining$E_GH[g], remaining$E_GA[g], N, rho = cfg$dc_rho)
    sim_hg[g, ] <- draws$hg
    sim_ag[g, ] <- draws$ag
  }

  sim_hp <- ifelse(sim_hg > sim_ag, 3L, ifelse(sim_hg == sim_ag, 1L, 0L))
  sim_ap <- ifelse(sim_ag > sim_hg, 3L, ifelse(sim_hg == sim_ag, 1L, 0L))
  sim_gd_h <- sim_hg - sim_ag

  # Aggregate points and GD into (n_teams x N) matrices
  pts_mat <- matrix(rep(standings_aligned$banked_points, times = N), nrow = n_teams, ncol = N)
  gd_mat  <- matrix(rep(standings_aligned$banked_GD, times = N),     nrow = n_teams, ncol = N)

  for (g in seq_len(n_rem)) {
    hi <- h_idx[g]; ai <- a_idx[g]
    pts_mat[hi, ] <- pts_mat[hi, ] + sim_hp[g, ]
    pts_mat[ai, ] <- pts_mat[ai, ] + sim_ap[g, ]
    gd_mat[hi, ]  <- gd_mat[hi, ]  + sim_gd_h[g, ]
    gd_mat[ai, ]  <- gd_mat[ai, ]  - sim_gd_h[g, ]
  }

  # Rank teams per simulation: Points desc -> GD desc -> tiny random jitter for tiebreak
  score_mat <- pts_mat * 1e6 + gd_mat * 1e2 + matrix(runif(n_teams * N), nrow = n_teams, ncol = N)
  # rank_mat[rank, sim] = team index finishing in that place (1 = Shield winner)
  order_mat <- apply(score_mat, 2L, order, decreasing = TRUE)

  # Tally finishing position probabilities p1..p{n_teams}
  place_counts <- matrix(0L, nrow = n_teams, ncol = n_teams)
  for (p in seq_len(n_teams)) {
    place_counts[, p] <- tabulate(order_mat[p, ], nbins = n_teams)
  }
  place_probs <- place_counts / N
  colnames(place_probs) <- paste0("p", seq_len(n_teams))

  # --- Vectorized 8-Team NWSL Fixed-Bracket Playoffs ---
  # Side A: (#1 vs #8) vs (#4 vs #5); Side B: (#2 vs #7) vs (#3 vs #6)
  qf1 <- sim_knockout_vec(order_mat[1, ], order_mat[8, ], O_vec, D_vec, cfg)$winner
  qf2 <- sim_knockout_vec(order_mat[4, ], order_mat[5, ], O_vec, D_vec, cfg)$winner
  qf3 <- sim_knockout_vec(order_mat[2, ], order_mat[7, ], O_vec, D_vec, cfg)$winner
  qf4 <- sim_knockout_vec(order_mat[3, ], order_mat[6, ], O_vec, D_vec, cfg)$winner

  # Higher seed (lower rank) hosts the Semifinal (O(N) vectorized lookup)
  s_qf1 <- ifelse(qf1 == order_mat[1, ], 1L, 8L)
  s_qf2 <- ifelse(qf2 == order_mat[4, ], 4L, 5L)
  s_qf3 <- ifelse(qf3 == order_mat[2, ], 2L, 7L)
  s_qf4 <- ifelse(qf4 == order_mat[3, ], 3L, 6L)

  sfA_home <- ifelse(s_qf1 < s_qf2, qf1, qf2)
  sfA_away <- ifelse(s_qf1 < s_qf2, qf2, qf1)
  sfB_home <- ifelse(s_qf3 < s_qf4, qf3, qf4)
  sfB_away <- ifelse(s_qf3 < s_qf4, qf4, qf3)

  sfA_win <- sim_knockout_vec(sfA_home, sfA_away, O_vec, D_vec, cfg)$winner
  sfB_win <- sim_knockout_vec(sfB_home, sfB_away, O_vec, D_vec, cfg)$winner

  champ_win <- sim_knockout_vec(sfA_win, sfB_win, O_vec, D_vec, cfg,
                                is_final = TRUE, host_idx = host_idx)$winner

  semi_prob  <- (tabulate(qf1, n_teams) + tabulate(qf2, n_teams) +
                 tabulate(qf3, n_teams) + tabulate(qf4, n_teams)) / N
  final_prob <- (tabulate(sfA_win, n_teams) + tabulate(sfB_win, n_teams)) / N
  champ_prob <- tabulate(champ_win, n_teams) / N

  final_results <- tibble(
    team            = teams,
    bO_Elo          = rnk$O_Elo_Disp * 10,
    bD_Elo          = rnk$D_Elo_Disp * 10,
    points          = rowMeans(pts_mat),
    avg_GD          = rowMeans(gd_mat),
    playoff_prob    = rowSums(place_probs[, seq_len(cfg$n_playoff_teams), drop = FALSE]),
    home_field_prob = rowSums(place_probs[, 1:4, drop = FALSE]),
    shield          = place_probs[, 1],
    semi            = semi_prob,
    final           = final_prob,
    champion        = champ_prob
  ) |>
    bind_cols(as_tibble(place_probs)) |>
    arrange(desc(points), desc(playoff_prob), desc(avg_GD))

  sim_out_file <- file.path(out_dir, sprintf("%d_NWSL_Sim_Results_%s.xlsx", cfg$season, as_of_date))
  write.xlsx(final_results, sim_out_file)

  # Automatically compare to the most recent prior simulation file (no manual filename!)
  prev_file <- find_previous_sim_file(
    out_dir,
    sprintf("^%d_NWSL_Sim_Results_\\d{4}-\\d{2}-\\d{2}\\.xlsx$", cfg$season),
    sim_out_file
  )
  if (!is.null(prev_file)) {
    message(sprintf("      Comparing week-over-week against %s", basename(prev_file)))
    prev_df <- read.xlsx(prev_file) |> select(team, prev_points = points)
    final_results <- final_results |>
      left_join(prev_df, by = "team") |>
      mutate(pts_change = points - coalesce(prev_points, points))
  } else {
    final_results <- final_results |> mutate(pts_change = 0)
  }

  # Auto-generate subtitle from the latest completed match date
  played_dates <- reg_schedule |> filter(played) |> pull(game_date)
  subtitle_txt <- if (length(played_dates) > 0) {
    sprintf("Through %s games | %s simulations", format_human_date(max(played_dates)), comma(N))
  } else {
    sprintf("Preseason Projections | %s simulations", comma(N))
  }

  # --- Graphic 1: Predictions Table (with cached local ESPN logos!) ---
  message("[6/6] Rendering Regular Season Predictions Table & Elo Landscape PNGs...")
  render_predictions_table(final_results, team_info, cfg, subtitle_txt, out_dir)
  render_elo_landscape(final_results, cfg, subtitle_txt, out_dir)

  invisible(final_results)
}

# ==============================================================================
# 7. AUTOMATED PLAYOFF BRACKET SIMULATOR (MODE B: QF / SF / FINAL / POSTSEASON)
# ==============================================================================

run_playoff_mode <- function(reg_schedule, po_schedule, rnk, team_info, cfg, as_of_date, out_dir) {
  message("[5/6] Regular season complete — running automated Playoff Bracket engine...")

  teams <- rnk$Team
  N <- cfg$n_sims
  standings <- compute_current_standings(reg_schedule, teams)

  playoff_field <- standings |>
    slice_head(n = cfg$n_playoff_teams) |>
    mutate(seed = row_number()) |>
    select(seed, team, pts = banked_points, gd = banked_GD) |>
    left_join(rnk |> select(Team, bO_Elo, bD_Elo, O_Elo_Disp, D_Elo_Disp), by = c("team" = "Team"))

  # Helper to check if a specific playoff match between two seeds was already played
  find_completed_match <- function(round_code, teamA, teamB) {
    m <- po_schedule |>
      filter(played, playoff_round == round_code,
             (Home == teamA & Away == teamB) | (Home == teamB & Away == teamA))
    if (nrow(m) == 0) return(NULL)
    m[1, ]
  }

  O_seed <- playoff_field$bO_Elo
  D_seed <- playoff_field$bD_Elo
  T_seed <- playoff_field$team
  host_seed <- if (!is.null(cfg$championship_host) && !is.na(cfg$championship_host)) {
    match(cfg$championship_host, T_seed)
  } else {
    NA_integer_
  }

  # Simulate or lock in a bracket match given two vectors of candidate seeds (length N)
  resolve_round <- function(seedA_vec, seedB_vec, round_code, is_final = FALSE) {
    # If deterministic matchup (all N sims have the same pairing) and already played, lock it in!
    if (length(unique(seedA_vec)) == 1L && length(unique(seedB_vec)) == 1L) {
      sA <- seedA_vec[1]; sB <- seedB_vec[1]
      m <- find_completed_match(round_code, T_seed[sA], T_seed[sB])
      if (!is.null(m)) {
        win_team <- if (isTRUE(m$home_winner)) m$Home else if (isTRUE(m$away_winner)) m$Away else if (m$HG > m$AG) m$Home else m$Away
        w_seed <- match(win_team, T_seed)
        return(list(
          winner = rep(w_seed, N),
          win_90 = rep(if (m$HG != m$AG) w_seed else 0L, N),
          played = TRUE,
          match  = m
        ))
      }
    }

    home_s <- if (is_final) seedA_vec else pmin(seedA_vec, seedB_vec)
    away_s <- if (is_final) seedB_vec else pmax(seedA_vec, seedB_vec)
    sim <- sim_knockout_vec(home_s, away_s, O_seed, D_seed, cfg,
                            is_final = is_final, host_idx = host_seed)
    list(winner = sim$winner, win_90 = sim$win_90, played = FALSE, match = NULL)
  }

  # Quarterfinals (Fixed bracket: 1v8, 4v5 on Side A; 2v7, 3v6 on Side B)
  qf1 <- resolve_round(rep(1L, N), rep(8L, N), "QF")
  qf2 <- resolve_round(rep(4L, N), rep(5L, N), "QF")
  qf3 <- resolve_round(rep(2L, N), rep(7L, N), "QF")
  qf4 <- resolve_round(rep(3L, N), rep(6L, N), "QF")

  # Semifinals
  sfA <- resolve_round(qf1$winner, qf2$winner, "SF")
  sfB <- resolve_round(qf3$winner, qf4$winner, "SF")

  # Championship Final
  fin <- resolve_round(sfA$winner, sfB$winner, "Final", is_final = TRUE)

  # Determine current stage label automatically
  all_qf_done <- all(c(qf1$played, qf2$played, qf3$played, qf4$played))
  all_sf_done <- sfA$played && sfB$played
  stage_label <- if (fin$played) {
    "Final Results"
  } else if (all_sf_done) {
    "Championship"
  } else if (all_qf_done) {
    "Semifinals"
  } else {
    "Quarterfinals"
  }

  # Determine which teams are still alive
  alive_seeds <- if (fin$played) {
    unique(fin$winner)
  } else if (all_sf_done) {
    unique(c(sfA$winner, sfB$winner))
  } else if (all_qf_done) {
    unique(c(qf1$winner, qf2$winner, qf3$winner, qf4$winner))
  } else {
    1:8
  }

  playoff_results <- playoff_field |>
    rowwise() |>
    mutate(
      alive          = seed %in% alive_seeds,
      semi_prob      = mean(qf1$winner == seed | qf2$winner == seed | qf3$winner == seed | qf4$winner == seed),
      final_prob     = mean(sfA$winner == seed | sfB$winner == seed),
      champ_prob     = mean(fin$winner == seed),
      win_final_cond = ifelse(final_prob > 0,
                              mean(fin$winner[sfA$winner == seed | sfB$winner == seed] == seed), 0),
      champ_odds     = ifelse(champ_prob > 0 & champ_prob < 1, prob_to_american(champ_prob),
                              ifelse(champ_prob >= 1, "CHAMP", "ELIM"))
    ) |>
    ungroup()

  # Compare to most recent prior playoff or regular-season simulation file
  sim_out_file <- file.path(out_dir, sprintf("%d_NWSL_Playoff_Sim_Results_%s.xlsx", cfg$season, as_of_date))
  prev_file <- find_previous_sim_file(
    out_dir,
    sprintf("^%d_NWSL_(Playoff_|Semifinal_)?Sim_Results_\\d{4}-\\d{2}-\\d{2}\\.xlsx$", cfg$season),
    sim_out_file
  )
  if (!is.null(prev_file)) {
    prev_df <- read.xlsx(prev_file)
    pcol <- if ("champ_prob" %in% names(prev_df)) "champ_prob" else "champion"
    playoff_results <- playoff_results |>
      left_join(prev_df |> select(team, prev_champ = all_of(pcol)), by = "team") |>
      mutate(champ_change = champ_prob - replace_na(prev_champ, 0))
  } else {
    playoff_results <- playoff_results |> mutate(champ_change = 0)
  }

  playoff_results <- playoff_results |>
    arrange(desc(alive), desc(champ_prob), desc(final_prob), desc(semi_prob), seed)

  write.xlsx(playoff_results, sim_out_file)

  # Export upcoming playoff match odds for the active round only (prevents future-round leakage on historical replays)
  current_round <- switch(
    stage_label,
    "Quarterfinals" = "QF",
    "Semifinals"    = "SF",
    "Championship"  = "Final",
    NA_character_
  )
  half_hfa <- cfg$home_field / 2
  has_champ_host <- !is.null(cfg$championship_host) && !is.na(cfg$championship_host) && nzchar(cfg$championship_host)
  upcoming_po <- po_schedule |>
    filter(!played, !is.na(current_round), playoff_round == current_round,
           Home %in% teams, Away %in% teams) |>
    left_join(rnk |> select(Home = Team, O_H = bO_Elo, D_H = bD_Elo), by = "Home") |>
    left_join(rnk |> select(Away = Team, O_A = bO_Elo, D_A = bD_Elo), by = "Away") |>
    mutate(
      is_fin = playoff_round == "Final",
      hfa_h  = case_when(!is_fin ~ half_hfa,
                         has_champ_host & Home == cfg$championship_host ~ half_hfa,
                         has_champ_host & Away == cfg$championship_host ~ -half_hfa,
                         TRUE ~ 0),
      hfa_a  = case_when(!is_fin ~ -half_hfa,
                         has_champ_host & Away == cfg$championship_host ~ half_hfa,
                         has_champ_host & Home == cfg$championship_host ~ -half_hfa,
                         TRUE ~ 0),
      E_GH   = cfg$avg_goals * 10^((O_H - D_A + hfa_h) / 400),
      E_GA   = cfg$avg_goals * 10^((O_A - D_H + hfa_a) / 400)
    )

  if (nrow(upcoming_po) > 0) {
    po_odds <- upcoming_po |>
      rowwise() |>
      mutate(lines = list(get_playoff_lines(E_GH, E_GA, rho = cfg$dc_rho))) |>
      unnest(lines) |>
      ungroup() |>
      left_join(playoff_field |> select(Home = team, Home_Seed = seed), by = "Home") |>
      left_join(playoff_field |> select(Away = team, Away_Seed = seed), by = "Away")

    write.xlsx(
      po_odds |> select(playoff_round, game_date, Home, Away, E_GH, E_GA,
                        ML_Home_90m, ML_Draw_90m, ML_Away_90m, ML_Home_Adv, ML_Away_Adv),
      file.path(out_dir, sprintf("%d_Playoff_Match_Odds.xlsx", cfg$season))
    )
    render_playoff_scoreline_heatmaps(po_odds, cfg, stage_label, out_dir)
    render_playoff_outcome_breakdown(po_odds, cfg, stage_label, out_dir)
  }

  # Render Playoff Probabilities Table + Finals Matchup Matrix + Elo Landscape
  message(sprintf("[6/6] Rendering Playoff (%s) graphics...", stage_label))
  render_playoff_table(playoff_results, team_info, cfg, stage_label, as_of_date, out_dir)
  if (stage_label %in% c("Quarterfinals", "Semifinals")) {
    render_finals_matchup_matrix(playoff_field, sfA$winner, sfB$winner, fin$winner, cfg, stage_label, out_dir)
  }

  landscape_df <- rnk |>
    left_join(standings |> select(Team = team, points = banked_points), by = "Team") |>
    left_join(playoff_results |> select(Team = team, playoff_prob = champ_prob), by = "Team") |>
    mutate(
      team = Team,
      bO_Elo = O_Elo_Disp * 10,
      bD_Elo = D_Elo_Disp * 10,
      playoff_prob = if_else(Team %in% playoff_field$team, 1, 0)
    )
  render_elo_landscape(landscape_df, cfg, sprintf("%s | Through %s", stage_label, format_human_date(as_of_date)), out_dir)

  invisible(playoff_results)
}

# ==============================================================================
# 8. VISUALIZATIONS (GT TABLES WITH LOCAL CACHED LOGOS + GGPLOT CHARTS)
# ==============================================================================

render_predictions_table <- function(final_results, team_info, cfg, subtitle_txt, out_dir) {
  logo_lookup <- team_info |> select(team, logo_local, logo_url)

  tbl_df <- final_results |>
    left_join(logo_lookup, by = "team") |>
    mutate(
      logo_src = coalesce(logo_local, logo_url),
      bO_Disp  = bO_Elo / 10,
      bD_Disp  = bD_Elo / 10
    ) |>
    select(logo_src, team, bO_Disp, bD_Disp, points, pts_change, avg_GD,
           playoff_prob, champion, p1, home_field_prob)

  use_local <- all(!is.na(tbl_df$logo_src) & file.exists(tbl_df$logo_src))

  gt_tbl <- tbl_df |>
    gt() |>
    tab_header(
      title    = md(sprintf("**%d NWSL Season Projections**", cfg$season)),
      subtitle = subtitle_txt
    ) |>
    gt_img_rows(columns = logo_src, img_source = if (use_local) "local" else "web", height = 25) |>
    fmt_number(columns = c(bO_Disp, bD_Disp, points), decimals = 1) |>
    fmt_number(columns = c(avg_GD, pts_change), decimals = 1, force_sign = TRUE) |>
    fmt_percent(columns = c(playoff_prob, champion, p1, home_field_prob), decimals = 1) |>
    data_color(
      columns = c(p1, home_field_prob),
      fn = scales::col_numeric(palette = c("#ffffff", "#bae4bc", "#7bccc4", "#43a2ca", "#0868ac"), domain = c(0, 1))
    ) |>
    data_color(
      columns = c(playoff_prob, champion),
      fn = scales::col_numeric(palette = c("#ffffff", "#fec44f", "#d95f0e"), domain = c(0, 1))
    ) |>
    tab_style(style = cell_text(color = "forestgreen", weight = "bold"),
              locations = cells_body(columns = pts_change, rows = pts_change > 0.05)) |>
    tab_style(style = cell_text(color = "firebrick", weight = "bold"),
              locations = cells_body(columns = pts_change, rows = pts_change < -0.05)) |>
    tab_style(style = cell_text(color = "gray50"),
              locations = cells_body(columns = pts_change, rows = abs(pts_change) <= 0.05)) |>
    cols_label(
      logo_src        = "",
      team            = "Team",
      bO_Disp         = "Off. Elo",
      bD_Disp         = "Def. Elo",
      points          = "Exp. Pts",
      pts_change      = "+/- Pts",
      avg_GD          = "Exp. GD",
      playoff_prob    = "Playoffs",
      champion        = "Champ",
      p1              = "Shield",
      home_field_prob = "Top-4"
    ) |>
    tab_style(
      style = cell_borders(sides = "bottom", color = "gray30", weight = px(2), style = "solid"),
      locations = cells_body(rows = min(cfg$n_playoff_teams, nrow(tbl_df)))
    ) |>
    gt_theme_538(quiet = TRUE)

  if (isTRUE(cfg$skip_png)) {
    message("      Skipping Predictions PNG table render (--skip-png).")
    return(invisible(NULL))
  }
  tryCatch(
    gtsave(gt_tbl, file.path(out_dir, sprintf("%d_Predictions_Table.png", cfg$season)), vwidth = 1100),
    error = function(e) warning(sprintf("Skipping Predictions PNG table render (Chrome/webshot2 error): %s", e$message))
  )
}

render_elo_landscape <- function(results_df, cfg, subtitle_txt, out_dir) {
  plot_df <- results_df |>
    mutate(bO_Disp = bO_Elo / 10, bD_Disp = bD_Elo / 10)

  avg_O <- mean(plot_df$bO_Disp)
  avg_D <- mean(plot_df$bD_Disp)

  p <- ggplot(plot_df, aes(x = bD_Disp, y = bO_Disp)) +
    annotate("rect", xmin = avg_D, xmax = Inf, ymin = avg_O, ymax = Inf, fill = "#e8f4f8", alpha = 0.5) +
    annotate("rect", xmin = -Inf, xmax = avg_D, ymin = -Inf, ymax = avg_O, fill = "#fcf3f3", alpha = 0.5) +
    geom_vline(xintercept = avg_D, linetype = "dashed", color = "gray50") +
    geom_hline(yintercept = avg_O, linetype = "dashed", color = "gray50") +
    geom_point(aes(size = playoff_prob, color = points), alpha = 0.85) +
    geom_text_repel(aes(label = team), fontface = "bold", size = 3.8, box.padding = 0.5, max.overlaps = 20) +
    scale_color_viridis_c(option = "magma", end = 0.9, direction = -1) +
    scale_size_continuous(labels = percent_format(accuracy = 1), range = c(2, 7)) +
    annotate("text", x = max(plot_df$bD_Disp), y = max(plot_df$bO_Disp),
             label = "Elite", hjust = 1, vjust = 1, fontface = "italic", color = "gray40") +
    annotate("text", x = min(plot_df$bD_Disp), y = min(plot_df$bO_Disp),
             label = "Rebuilding", hjust = 0, vjust = 0, fontface = "italic", color = "gray40") +
    theme_minimal() +
    labs(
      title    = sprintf("%d NWSL Team Strength Landscape", cfg$season),
      subtitle = subtitle_txt,
      x        = "Defensive Elo (Higher = Better Defense)",
      y        = "Offensive Elo (Higher = Better Offense)",
      color    = "Points",
      size     = "Playoff Prob."
    ) +
    theme(
      plot.title       = element_text(face = "bold", size = 16),
      legend.position  = "right",
      plot.background  = element_rect(fill = "white", color = NA),
      panel.background = element_rect(fill = "white", color = NA)
    )

  ggsave(file.path(out_dir, sprintf("%d_Elo_Landscape.png", cfg$season)),
         p, width = 10, height = 7, dpi = 300, bg = "white")
}

render_playoff_table <- function(playoff_results, team_info, cfg, stage_label, as_of_date, out_dir) {
  logo_lookup <- team_info |> select(team, logo_local, logo_url)

  tbl_df <- playoff_results |>
    filter(cfg$show_eliminated_playoff_teams | alive) |>
    left_join(logo_lookup, by = "team") |>
    mutate(
      seed_label = paste0("#", seed),
      logo_src   = coalesce(logo_local, logo_url)
    ) |>
    select(seed_label, logo_src, team, alive, O_Elo_Disp, D_Elo_Disp,
           semi_prob, final_prob, win_final_cond, champ_prob, champ_change)

  use_local <- all(!is.na(tbl_df$logo_src) & file.exists(tbl_df$logo_src))
  n_alive <- sum(tbl_df$alive)

  gt_tbl <- tbl_df |>
    gt() |>
    cols_hide(columns = alive) |>
    tab_header(
      title    = md(sprintf("**%d NWSL Playoffs: %s Projections**", cfg$season, stage_label)),
      subtitle = sprintf("%s Monte Carlo Simulations | As of %s", comma(cfg$n_sims), format_human_date(as_of_date))
    ) |>
    gt_img_rows(columns = logo_src, img_source = if (use_local) "local" else "web", height = 28) |>
    fmt_number(columns = c(O_Elo_Disp, D_Elo_Disp), decimals = 1) |>
    fmt_percent(columns = c(semi_prob, final_prob, win_final_cond, champ_prob), decimals = 1) |>
    fmt_percent(columns = champ_change, decimals = 1, force_sign = TRUE) |>
    data_color(
      columns = c(semi_prob, final_prob),
      fn = scales::col_numeric(palette = c("#ffffff", "#bae4bc", "#7bccc4", "#43a2ca", "#0868ac"), domain = c(0, 1))
    ) |>
    data_color(
      columns = c(win_final_cond, champ_prob),
      fn = scales::col_numeric(palette = c("#ffffff", "#fecc5c", "#fd8d3c", "#f03b20", "#bd0026"), domain = c(0, 1))
    ) |>
    tab_style(style = cell_text(color = "forestgreen", weight = "bold"),
              locations = cells_body(columns = champ_change, rows = champ_change > 0.001)) |>
    tab_style(style = cell_text(color = "firebrick", weight = "bold"),
              locations = cells_body(columns = champ_change, rows = champ_change < -0.001)) |>
    tab_style(style = cell_text(color = "gray50"),
              locations = cells_body(columns = champ_change, rows = abs(champ_change) <= 0.001)) |>
    tab_style(style = cell_text(weight = "bold"),
              locations = cells_body(columns = c(seed_label, team), rows = alive)) |>
    # Only mute eliminated teams (fixed bug from original 3. SF Code.R!)
    tab_style(style = cell_text(color = "gray55", style = "italic"),
              locations = cells_body(columns = c(seed_label, team, O_Elo_Disp, D_Elo_Disp), rows = !alive)) |>
    cols_label(
      seed_label     = "Seed",
      logo_src       = "",
      team           = "Club",
      O_Elo_Disp     = "Off. Elo",
      D_Elo_Disp     = "Def. Elo",
      semi_prob      = "Semifinals",
      final_prob     = "Reach Final",
      win_final_cond = "Win Final (If In)",
      champ_prob     = "Win Title",
      champ_change   = "+/- Title"
    ) |>
    gt_theme_538(quiet = TRUE)

  if (n_alive > 0 && n_alive < nrow(tbl_df)) {
    gt_tbl <- gt_tbl |>
      tab_style(
        style = cell_borders(sides = "bottom", color = "gray20", weight = px(2), style = "solid"),
        locations = cells_body(rows = n_alive)
      )
  }

  if (isTRUE(cfg$skip_png)) {
    message("      Skipping Playoff PNG table render (--skip-png).")
    return(invisible(NULL))
  }
  tryCatch(
    gtsave(gt_tbl, file.path(out_dir, sprintf("%d_Playoff_Probabilities_Table.png", cfg$season)), vwidth = 1200),
    error = function(e) warning(sprintf("Skipping Playoff PNG table render (Chrome/webshot2 error): %s", e$message))
  )
}

render_playoff_scoreline_heatmaps <- function(po_odds, cfg, stage_label, out_dir) {
  grid_df <- po_odds |>
    rowwise() |>
    reframe(
      Match_ID = paste0(playoff_round, " | ", format(game_date, "%b %d")),
      Facet_Title = paste0(
        playoff_round, " (", format(game_date, "%b %d"), ")\n",
        "#", Home_Seed, " ", Home, " (", round(E_GH, 2), " xG) vs #", Away_Seed, " ", Away, " (", round(E_GA, 2), " xG)\n",
        "To Advance: ", Home, " ", percent(Home_Adv_Prob, 0.1), " | ", Away, " ", percent(Away_Adv_Prob, 0.1)
      ),
      {
        pm <- dc_scoreline_matrix(E_GH, E_GA, rho = cfg$dc_rho, max_g = 12L)
        expand_grid(HG = 0:4, AG = 0:4) |>
          mutate(
            prob = pm[cbind(HG + 1L, AG + 1L)],
            score_label = if_else(HG == AG, paste0(HG, "-", AG, "\n(ET)"), paste0(HG, "-", AG))
          )
      }
    ) |>
    group_by(Facet_Title) |>
    mutate(
      is_top3  = rank(-prob, ties.method = "first") <= 3,
      text_col = if_else(prob >= 0.085, "white", "gray15")
    ) |>
    ungroup()

  p <- ggplot(grid_df, aes(x = factor(AG), y = factor(HG, levels = 4:0))) +
    geom_tile(aes(fill = prob), color = "white", linewidth = 1.1) +
    geom_tile(data = grid_df |> filter(is_top3), fill = NA, color = "gray10", linewidth = 1.1) +
    geom_text(aes(label = paste0(score_label, "\n", percent(prob, 0.1)), color = text_col),
              fontface = "bold", size = 3.1) +
    facet_wrap(~ Facet_Title, ncol = min(2L, nrow(po_odds))) +
    scale_fill_gradientn(
      colors = c("#ffffff", "#fff7bc", "#fec44f", "#fd8d3c", "#e31a1c", "#800026"),
      labels = percent_format(accuracy = 1),
      limits = c(0, max(grid_df$prob) * 1.05),
      name   = "Score Prob."
    ) +
    scale_color_identity() +
    theme_minimal(base_size = 11) +
    labs(
      title    = sprintf("%d NWSL %s: Exact 90-Minute Scoreline Probabilities", cfg$season, stage_label),
      subtitle = "Bold borders highlight the Top 3 likeliest scorelines per match",
      x = "Away Goals (90m)", y = "Home Goals (90m)"
    ) +
    theme(
      plot.title       = element_text(face = "bold", size = 14),
      strip.text       = element_text(face = "bold", size = 9, lineheight = 1.15),
      strip.background = element_rect(fill = "#f0f4f8", color = NA),
      panel.grid       = element_blank(),
      plot.background  = element_rect(fill = "white", color = NA)
    )

  n_rows <- ceiling(nrow(po_odds) / 2)
  ggsave(file.path(out_dir, sprintf("%d_Playoff_Scoreline_Heatmaps.png", cfg$season)),
         p, width = 12, height = max(5.5, 4.8 * n_rows), dpi = 300, bg = "white")
}

render_playoff_outcome_breakdown <- function(po_odds, cfg, stage_label, out_dir) {
  method_df <- po_odds |>
    rowwise() |>
    reframe(
      Match_Label = paste0(playoff_round, " (", format(game_date, "%b %d"), ")\n#",
                           Home_Seed, " ", Home, " vs #", Away_Seed, " ", Away),
      {
        pmET <- outer(dpois(0:6, E_GH / 3), dpois(0:6, E_GA / 3))
        p_hw_ET <- Draw_90m_ET * sum(pmET[lower.tri(pmET)])
        p_aw_ET <- Draw_90m_ET * sum(pmET[upper.tri(pmET)])
        p_pk    <- Draw_90m_ET * sum(diag(pmET)) * 0.5
        lvls <- c("Home Wins in 90m", "Home Wins in ET", "Home Wins in PKs",
                  "Away Wins in PKs", "Away Wins in ET", "Away Wins in 90m")
        tibble(
          Outcome = factor(lvls, levels = lvls),
          Prob    = c(Home_90m_Win, p_hw_ET, p_pk, p_pk, p_aw_ET, Away_90m_Win)
        )
      }
    )

  p <- ggplot(method_df, aes(x = Prob, y = fct_rev(Match_Label), fill = fct_rev(Outcome))) +
    geom_col(width = 0.55, color = "white", linewidth = 0.8) +
    geom_vline(xintercept = 0.50, linetype = "dashed", color = "gray15", linewidth = 0.9) +
    geom_text(
      aes(label = ifelse(Prob >= 0.05, paste0(sub(" Wins in ", "\n", Outcome), "\n", percent(Prob, 0.1)), "")),
      position = position_stack(vjust = 0.5), fontface = "bold", size = 3.0,
      color = ifelse(method_df$Outcome %in% c("Home Wins in 90m", "Away Wins in 90m"), "white", "gray15")
    ) +
    scale_x_continuous(labels = percent_format(accuracy = 1), expand = c(0.01, 0.01)) +
    scale_fill_manual(
      values = c("Home Wins in 90m" = "#08519c", "Home Wins in ET" = "#4292c6",
                 "Home Wins in PKs" = "#9ecae1", "Away Wins in PKs" = "#fcbba1",
                 "Away Wins in ET" = "#fb6a4a", "Away Wins in 90m" = "#cb181d"),
      name = "Method of Victory"
    ) +
    theme_minimal(base_size = 11) +
    labs(
      title = sprintf("%d NWSL %s: Method of Victory Breakdown", cfg$season, stage_label),
      subtitle = "Blue = Home Team Advances | Red = Away Team Advances | Dashed line = 50%",
      x = "Cumulative Probability", y = NULL
    ) +
    theme(
      plot.title = element_text(face = "bold", size = 14),
      axis.text.y = element_text(face = "bold", size = 10.5),
      legend.position = "bottom",
      panel.grid.major.y = element_blank(),
      plot.background = element_rect(fill = "white", color = NA)
    )

  ggsave(file.path(out_dir, sprintf("%d_Playoff_Outcome_Breakdown.png", cfg$season)),
         p, width = 11.5, height = max(4.2, 1.8 * nrow(po_odds) + 1.5), dpi = 300, bg = "white")
}

render_finals_matchup_matrix <- function(playoff_field, sfA_winner, sfB_winner, fin_winner, cfg, stage_label, out_dir) {
  seeds_A <- sort(unique(sfA_winner))
  seeds_B <- sort(unique(sfB_winner))
  side_A <- playoff_field |> filter(seed %in% seeds_A) |> arrange(seed) |> mutate(label_A = paste0("#", seed, " ", team))
  side_B <- playoff_field |> filter(seed %in% seeds_B) |> arrange(seed) |> mutate(label_B = paste0("#", seed, " ", team))

  grid_df <- expand_grid(seed_A = side_A$seed, seed_B = side_B$seed) |>
    rowwise() |>
    mutate(
      mask         = list(sfA_winner == seed_A & sfB_winner == seed_B),
      matchup_prob = mean(mask),
      side_A_win   = if (any(mask)) mean(fin_winner[mask] == seed_A) else NA_real_,
      side_B_win   = if (any(mask)) 1 - side_A_win else NA_real_
    ) |>
    ungroup() |>
    select(-mask) |>
    left_join(side_A |> select(seed_A = seed, label_A, team_A = team), by = "seed_A") |>
    left_join(side_B |> select(seed_B = seed, label_B, team_B = team), by = "seed_B") |>
    mutate(
      label_A   = factor(label_A, levels = rev(side_A$label_A)),
      label_B   = factor(label_B, levels = side_B$label_B),
      cell_text = ifelse(
        matchup_prob > 0,
        paste0("Matchup: ", percent(matchup_prob, 0.1), "\n\n",
               team_A, ": ", percent(side_A_win, 0.1), "\n",
               team_B, ": ", percent(side_B_win, 0.1)),
        "0.0%"
      )
    )

  p <- ggplot(grid_df, aes(x = label_B, y = label_A, fill = matchup_prob)) +
    geom_tile(color = "white", linewidth = 2) +
    geom_text(aes(label = cell_text), fontface = "bold", size = if (nrow(side_A) <= 2) 4.0 else 2.8, color = "gray15") +
    scale_fill_gradientn(
      colors = c("#fff7bc", "#fec44f", "#fd8d3c", "#e31a1c"),
      labels = percent_format(accuracy = 1),
      limits = c(0, max(grid_df$matchup_prob, na.rm = TRUE) * 1.1),
      name   = "Finals Prob."
    ) +
    theme_minimal(base_size = 12) +
    labs(
      title    = sprintf("%d NWSL Championship: Possible Finals Matchups (%s)", cfg$season, stage_label),
      subtitle = "Joint probability of each pairing + conditional title win probabilities",
      x = "Side B Winner", y = "Side A Winner"
    ) +
    theme(
      plot.title      = element_text(face = "bold", size = 14),
      axis.text.x     = element_text(face = "bold", size = 10.5),
      axis.text.y     = element_text(face = "bold", size = 10.5),
      panel.grid      = element_blank(),
      plot.background = element_rect(fill = "white", color = NA)
    )

  ggsave(file.path(out_dir, sprintf("%d_Finals_Matchup_Matrix.png", cfg$season)),
         p, width = 9.5, height = 6, dpi = 300, bg = "white")
}

render_preseason_table <- function(pre_df, team_info, cfg, as_of_date, out_dir) {
  logo_lookup <- team_info |> select(Team = team, logo_local, logo_url)

  tbl_df <- pre_df |>
    left_join(logo_lookup, by = "Team") |>
    mutate(
      rank_num = row_number(),
      logo_src = coalesce(logo_local, logo_url),
      end_disp = end_bElo / 10,
      off_disp = O_Elo_Disp,
      def_disp = D_Elo_Disp,
      ovr_disp = 0.5 * (O_Elo_Disp + D_Elo_Disp),
      elo_change = round(ovr_disp, 1) - round(end_disp, 1),
      roster_adj = 0.5 * (coalesce(d_O_Elo, 0) + coalesce(d_D_Elo, 0)) / 10
    ) |>
    select(rank_num, logo_src, Team, end_disp, continuity_pct, roster_adj, off_disp, def_disp, ovr_disp, elo_change)

  use_local <- all(!is.na(tbl_df$logo_src) & file.exists(tbl_df$logo_src))

  gt_tbl <- tbl_df |>
    gt() |>
    tab_header(
      title    = md(sprintf("**%d NWSL Preseason Power Rankings**", cfg$season)),
      subtitle = sprintf("Bayesian Talent-Anchor Reversion + Counterfactual Incremental ASA g+ | As of %s", format_human_date(as_of_date))
    ) |>
    gt_img_rows(columns = logo_src, img_source = if (use_local) "local" else "web", height = 26) |>
    fmt_number(columns = c(end_disp, off_disp, def_disp, ovr_disp), decimals = 1) |>
    fmt_number(columns = c(roster_adj, elo_change), decimals = 1, force_sign = TRUE) |>
    fmt_percent(columns = continuity_pct, decimals = 0) |>
    data_color(
      columns = ovr_disp,
      fn = scales::col_numeric(palette = c("#f7fbff", "#c6dbef", "#6baed6", "#2171b5"),
                               domain = range(tbl_df$ovr_disp, na.rm = TRUE))
    ) |>
    tab_style(style = cell_text(color = "forestgreen", weight = "bold"),
              locations = cells_body(columns = roster_adj, rows = roster_adj > 0.05)) |>
    tab_style(style = cell_text(color = "firebrick", weight = "bold"),
              locations = cells_body(columns = roster_adj, rows = roster_adj < -0.05)) |>
    tab_style(style = cell_text(color = "gray50"),
              locations = cells_body(columns = roster_adj, rows = abs(roster_adj) <= 0.05)) |>
    tab_style(style = cell_text(color = "forestgreen", weight = "bold"),
              locations = cells_body(columns = elo_change, rows = elo_change > 0.05)) |>
    tab_style(style = cell_text(color = "firebrick", weight = "bold"),
              locations = cells_body(columns = elo_change, rows = elo_change < -0.05)) |>
    tab_style(style = cell_text(color = "gray50"),
              locations = cells_body(columns = elo_change, rows = abs(elo_change) <= 0.05)) |>
    tab_style(style = cell_text(weight = "bold"),
              locations = cells_body(columns = c(rank_num, Team, ovr_disp))) |>
    tab_style(
      style = cell_borders(sides = "bottom", color = "gray30", weight = px(2), style = "solid"),
      locations = cells_body(rows = min(cfg$n_playoff_teams, nrow(tbl_df)))
    ) |>
    cols_label(
      rank_num       = "#",
      logo_src       = "",
      Team           = "Club",
      end_disp       = sprintf("End %d", cfg$season - 1L),
      continuity_pct = "Talent Cont.",
      roster_adj     = "Roster Adj",
      off_disp       = "Off. Elo",
      def_disp       = "Def. Elo",
      ovr_disp       = sprintf("Proj %d", cfg$season),
      elo_change     = sprintf("+/- vs %d", cfg$season - 1L)
    ) |>
    gt_theme_538(quiet = TRUE)

  if (isTRUE(cfg$skip_png)) {
    message("      Skipping Preseason PNG table render (--skip-png).")
    return(invisible(NULL))
  }
  tryCatch(
    gtsave(gt_tbl, file.path(out_dir, sprintf("%d_Preseason_Rankings_Table.png", cfg$season)), vwidth = 1100),
    error = function(e) warning(sprintf("Skipping Preseason PNG table render (Chrome/webshot2 error): %s", e$message))
  )
}

run_preseason_mode <- function(rnk, off_res, team_info, cfg, as_of_date, out_dir) {
  message(sprintf("[5/6] No %d schedule published yet — running Preseason Power Rankings mode...", cfg$season))

  end_prev <- attr(rnk, "end_prev_elo")
  pre_df <- rnk |>
    left_join(if (!is.null(end_prev)) end_prev else tibble(Team = character(), end_bO = numeric(), end_bD = numeric(), end_bElo = numeric()),
              by = "Team")

  if (!is.null(off_res)) {
    pre_df <- pre_df |>
      left_join(
        off_res$team_adjustments |>
          select(Team, any_of(c("continuity_pct", "raw_continuity_pct", "pos_continuity_pct",
                                "neg_continuity_pct", "reversion_rate",
                                "reversion_rate_O", "reversion_rate_D",
                                "prev_squad_O", "prev_squad_D", "prev_alloc_O", "prev_alloc_D",
                                "squad_O", "squad_D", "net_O_goals", "net_D_goals",
                                "inc_cf_O", "inc_cf_D", "prior_O_Elo", "prior_D_Elo",
                                "anchor_O_Elo", "anchor_D_Elo", "inc_O_Elo", "inc_D_Elo",
                                "d_O_Elo", "d_D_Elo"))),
        by = "Team"
      )
  } else {
    pre_df <- pre_df |>
      mutate(continuity_pct = NA_real_, raw_continuity_pct = NA_real_,
             pos_continuity_pct = NA_real_, neg_continuity_pct = NA_real_,
             reversion_rate = cfg$season_reversion,
             reversion_rate_O = cfg$season_reversion, reversion_rate_D = cfg$season_reversion,
             squad_O = 0, squad_D = 0, net_O_goals = 0, net_D_goals = 0,
             inc_cf_O = 0, inc_cf_D = 0, prior_O_Elo = 1000, prior_D_Elo = 1000,
             anchor_O_Elo = 0, anchor_D_Elo = 0, inc_O_Elo = 0, inc_D_Elo = 0,
             d_O_Elo = 0, d_D_Elo = 0)
  }

  pre_df <- pre_df |> arrange(desc(b_Elo))
  write.xlsx(pre_df, file.path(out_dir, sprintf("%d_NWSL_Preseason_Rankings_%s.xlsx", cfg$season, as_of_date)))

  message("[6/6] Rendering Preseason Power Rankings Table & Elo Landscape PNGs...")
  render_preseason_table(pre_df, team_info, cfg, as_of_date, out_dir)

  landscape_df <- pre_df |>
    mutate(
      team = Team,
      bO_Elo = O_Elo_Disp * 10,
      bD_Elo = D_Elo_Disp * 10,
      points = b_Elo / 10,
      playoff_prob = if_else(row_number() <= cfg$n_playoff_teams, 0.75, 0.25)
    )
  render_elo_landscape(
    landscape_df, cfg,
    sprintf("Preseason Projections (Before Schedule Release) | As of %s", format_human_date(as_of_date)),
    out_dir
  )

  invisible(pre_df)
}

# ==============================================================================
# 9. MAIN PIPELINE ENTRYPOINT
# ==============================================================================

main <- function(cfg = CONFIG) {
  t0 <- proc.time()
  cfg <- parse_cli_args(cfg)
  if (!is.null(cfg$seed)) set.seed(cfg$seed)

  as_of_date <- if (is.null(cfg$as_of_date) || !nzchar(cfg$as_of_date)) Sys.Date() else as.Date(cfg$as_of_date)
  script_dir <- resolve_base_dir(NULL)
  out_dir    <- resolve_base_dir(cfg$output_dir)
  logos_dir  <- file.path(out_dir, "logos")
  cache_dir  <- file.path(script_dir, "cache")
  dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

  message("==================================================================")
  message(sprintf(" NWSL Prediction Model | Season: %d | As Of: %s", cfg$season, as_of_date))
  message(sprintf(" Output directory: %s", out_dir))
  message("==================================================================")

  # 0. Optional Automated Offseason Roster & Depth-Chart Model (.xlsx or .csv)
  read_offseason_moves_file <- function(path) {
    ext <- tolower(tools::file_ext(path))
    df <- if (ext %in% c("xlsx", "xls")) {
      sh <- readxl::excel_sheets(path)
      target_sheet <- if ("Moves" %in% sh) "Moves" else sh[1]
      readxl::read_excel(path, sheet = target_sheet)
    } else {
      read_csv(path, show_col_types = FALSE, comment = "#")
    }
    # Drop completely empty rows or comment rows starting with '#'
    df |>
      filter(!is.na(player_name), nzchar(trimws(as.character(player_name))),
             !startsWith(trimws(as.character(player_name)), "#"))
  }

  off_res <- NULL
  if (isTRUE(cfg$use_offseason_model) && is.null(cfg$offseason_adjustments)) {
    off_mod_path <- file.path(script_dir, "nwsl_offseason_module.R")
    moves_candidates <- unique(na.omit(c(
      cfg$offseason_moves_file,
      file.path(out_dir,    sprintf("%d_offseason_moves.xlsx", cfg$season)),
      file.path(script_dir, sprintf("%d_offseason_moves.xlsx", cfg$season)),
      file.path(out_dir,    sprintf("%d_offseason_moves.csv",  cfg$season)),
      file.path(script_dir, sprintf("%d_offseason_moves.csv",  cfg$season))
    )))
    moves_path <- moves_candidates[file.exists(moves_candidates)][1]

    if (file.exists(off_mod_path) && !is.na(moves_path)) {
      message(sprintf("[0/6] Running Offseason Depth-Chart Model using %s...", basename(moves_path)))
      source(off_mod_path, local = FALSE)
      prior_yrs <- seq.int(max(cfg$history_start_season, cfg$season - 3L), cfg$season - 1L)
      asa_pack  <- fetch_asa_season_player_stats(prior_yrs, cache_dir = cache_dir)
      moves_df  <- read_offseason_moves_file(moves_path)

      ov_candidates <- unique(na.omit(c(
        cfg$depth_chart_overrides_file,
        file.path(script_dir, sprintf("%d_Projected_Depth_Charts.xlsx", cfg$season)),
        file.path(script_dir, sprintf("%d_depth_chart_overrides.xlsx", cfg$season))
      )))
      ov_path <- ov_candidates[file.exists(ov_candidates)][1]
      dc_overrides_df <- if (!is.na(ov_path)) {
        message(sprintf("  [Overrides] Reading status/minute overrides from %s...", basename(ov_path)))
        read_depth_chart_overrides(ov_path)
      } else {
        NULL
      }

      sd_df <- NULL
      if (isTRUE(cfg$use_soccerdonna_bridge)) {
        sd_cache <- file.path(cache_dir, sprintf("soccerdonna_nwsl_%d.csv", cfg$season - 1L))
        sd_df <- tryCatch(fetch_soccerdonna_nwsl(cache_file = sd_cache), error = function(e) NULL)
      }

      off_res <- compute_offseason_adjustments_from_moves(
        asa_stats                = asa_pack$stats,
        target_season            = cfg$season,
        moves_df                 = moves_df,
        sd_df                    = sd_df,
        params                   = OFFSEASON_DEFAULTS,
        depth_chart_overrides_df = dc_overrides_df
      )
      cfg$offseason_adjustments <- off_res$team_adjustments
    }
  }

  # 1. Pull historical ASA games & xG
  games_xg <- fetch_asa_data(cfg$history_start_season, cfg$season, as_of_date)

  # 2. Pull ESPN active clubs & cache local logo PNGs
  team_info <- fetch_espn_teams_and_logos(logos_dir)

  # 3. Pull full season schedule & live scores (with optional FBref Excel fallback)
  schedule <- if (!is.null(cfg$fbref_fallback_file) && file.exists(cfg$fbref_fallback_file)) {
    load_fbref_fallback_schedule(cfg$fbref_fallback_file, as_of_date)
  } else {
    fetch_espn_schedule(cfg$season, team_info, as_of_date)
  }

  reg_schedule <- schedule |> filter(!is_playoff)
  po_schedule  <- schedule |> filter(is_playoff)

  active_teams <- sort(unique(c(reg_schedule$Home, reg_schedule$Away)))
  if (length(active_teams) == 0) active_teams <- sort(unique(team_info$team))

  # 4. Compute Elo Ratings & optional K optimization
  rnk <- compute_elo_ratings(games_xg, active_teams, cfg)
  write.xlsx(rnk, file.path(out_dir, sprintf("Current %d Elo Ratings.xlsx", cfg$season)))

  # Resolve Elo-Aligned Talent Continuity on off_res$team_adjustments using end-of-prior-season Elo
  if (!is.null(off_res) && exists("apply_aligned_reversion", mode = "function")) {
    off_res$team_adjustments <- apply_aligned_reversion(
      off_res$team_adjustments,
      end_prev_elo = attr(rnk, "end_prev_elo"),
      params       = off_res$params
    )
  }

  # Export inspectable offseason depth-chart workbook (with End-of-Prior vs Projected Elo)
  if (!is.null(off_res)) {
    export_offseason_workbook(
      off_res,
      file.path(out_dir, sprintf("%d_Projected_Depth_Charts.xlsx", cfg$season)),
      end_prev_elo = attr(rnk, "end_prev_elo")
    )
  }

  if (isTRUE(cfg$run_k_optimization)) {
    run_k_optimization(games_xg, cfg, out_dir)
  }

  # 5. Compute & export Strength of Schedule
  if (nrow(reg_schedule) > 0) {
    sos <- compute_sos(reg_schedule, rnk, cfg)
    write.xlsx(sos, file.path(out_dir, sprintf("%d_SOS_Sheet.xlsx", cfg$season)))
  }

  # 6. Auto-route between Preseason, Regular Season, and Playoff Bracket modes
  if (nrow(reg_schedule) == 0) {
    results <- run_preseason_mode(rnk, off_res, team_info, cfg, as_of_date, out_dir)
  } else if (sum(!reg_schedule$played) > 0) {
    results <- run_regular_season_mode(reg_schedule, rnk, team_info, cfg, as_of_date, out_dir)
  } else {
    results <- run_playoff_mode(reg_schedule, po_schedule, rnk, team_info, cfg, as_of_date, out_dir)
  }

  elapsed <- round((proc.time() - t0)[["elapsed"]], 2)
  message(sprintf("Done in %.2f seconds! All outputs saved to: %s", elapsed, out_dir))
  invisible(list(elo = rnk, schedule = schedule, offseason = off_res, results = results))
}

if (sys.nframe() == 0) {
  main()
}
