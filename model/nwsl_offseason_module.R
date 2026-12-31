#!/usr/bin/env Rscript
# ==============================================================================
# NWSL Offseason Roster, Position-Scaled g+, Soccerdonna Bridge & Depth-Chart Module
# ==============================================================================
# Empirically calibrated & nested LOSO cross-validated on 2022-2026 NWSL seasons (n = 940 reg):
#   - Pre_O_Elo_i = (1 - r_O_i) * End_O_Elo_i + r_O_i * Prior_O_Elo_i + Inc_O_Elo_i
#   - Pre_D_Elo_i = (1 - r_D_i) * End_D_Elo_i + r_D_i * Prior_D_Elo_i + Inc_D_Elo_i
#   - Prior_O_Elo_i = 1000 + 7.0 * centered(Squad_O_i)
#   - Prior_D_Elo_i = 1000 + 4.5 * centered(Squad_D_i)
#   - Inc_O_Elo_i   = 2.5 * centered(IncCF_O_i)
#   - Inc_D_Elo_i   = 1.5 * centered(IncCF_D_i)
#     where IncCF measures counterfactual incremental g+ strictly from new signings,
#     SEI returns, and returning players with projected minute increases over an
#     unmodified matched-allocator prior-season baseline (strictly 0 if unchanged).
#   - r_O_i = clamp(0.50 + 0.75 * (mean_aligned_cont - aligned_cont_i), 0.10, 0.65)
#   - r_D_i = clamp(0.30 + 0.75 * (mean_aligned_cont - aligned_cont_i), 0.10, 0.65)
#     where aligned_cont_i uses positive-talent retention (g+/96 > -0.025) for clubs
#     ending >= 1000 Elo and negative-drag retention (g+/96 < +0.025) for clubs < 1000
#   - Equivalently, d_O_Elo_i = r_O_i * (Prior_O_Elo_i - 1000) + Inc_O_Elo_i
#                   d_D_Elo_i = r_D_i * (Prior_D_Elo_i - 1000) + Inc_D_Elo_i
#   - Expansion clubs: 975 + 2.0 * Squad_O_i / Squad_D_i
#
# Player valuation sources:
#   1. All NWSL players (returning, intra-league transfers, departures, SEI returns):
#      100% 3-year recency-weighted ASA outfield + GK g+ (position-equalized &
#      Empirical-Bayes minutes-shrunk).
#   2. External / international transfers (no recent NWSL g+):
#      Soccerdonna Market Value -> NWSL g+ bridge (fit on non-CB NWSL players so
#      CB g+ noise does not flatten the curve), with transfer fee & league/role/NT
#      rubric fallback.
#   3. College / U-18 signings:
#      3-tier empirical Year-1 rookie priors (Blue-Chip / Power-4 Starter / Depth).
#   4. Position-group minute budgets (GK 2700, CB 5400, FB 5400, MID 8100, FWD 8100):
#      Prior-season ASA minutes are normalized per club to the 29,700-minute budget
#      (eliminating stoppage-time and playoff/extra-time inflation) before computing
#      allocator priority and talent continuity, while raw minutes_played is retained
#      for g+/96 rates, Empirical-Bayes shrinkage, and depth-chart display.
#      Unreplaced departures scale up bench/replacement minutes automatically;
#      low-rated backup signings sit behind incumbents; uncertain battles split smoothly.
# ==============================================================================

suppressPackageStartupMessages({
  library(tidyverse)
  library(httr2)
  library(jsonlite)
  library(rvest)
  library(xml2)
  library(openxlsx)
})

# ==============================================================================
# 0. CALIBRATED OFFSEASON MODEL CONSTANTS & POSITION MAPS
# ==============================================================================

OFFSEASON_DEFAULTS <- list(
  # 3-year recency weights (most recent season first)
  season_weights = c(0.55, 0.30, 0.15),

  # Empirical Bayes shrinkage pseudo-minutes by ASA general_position
  # Calibrated to 2023-2026 YoY stability (GK r=0.19, DEF r=0.40, MID r=0.50, ATT r=0.57)
  shrinkage_m0 = c(
    GK = 2800,
    CB = 1300,
    FB = 1300,
    DM = 1000,
    CM = 1000,
    AM = 800,
    W  = 800,
    ST = 800
  ),

  # Target per-96 impact SD when pos_scale_mode == "equalized"
  pos_target_sd = c(
    GK = 0.085,
    CB = 0.080,
    FB = 0.075,
    DM = 0.080,
    CM = 0.080,
    AM = 0.085,
    W  = 0.095,
    ST = 0.095
  ),

  # Position-aware split of total player impact into Offensive vs Defensive Elo
  pos_off_share = c(
    GK = 0.05,
    CB = 0.25,
    FB = 0.45,
    DM = 0.40,
    CM = 0.60,
    AM = 0.85,
    W  = 0.85,
    ST = 0.90
  ),

  # Position-group 30-match regular-season minute budgets (total = 29,700 min)
  group_budgets = c(
    GK  = 2700,
    CB  = 5400,
    FB  = 5400,
    MID = 8100,
    FWD = 8100
  ),
  group_max_min = c(
    GK  = 2700,
    CB  = 2600,
    FB  = 2600,
    MID = 2600,
    FWD = 2600
  ),

  # Replacement-level player rating (scaled g+ per 96) for unfilled minutes
  replacement_g96 = -0.025,

  # Default zero-leakage newcomer rating when no MV/tier is provided
  default_newcomer_g96 = -0.015,

  # Empirical Year-1 rookie tier priors (scaled g+ per 96; 2022-2026 backtest, n = 264 signed rookies)
  rookie_tier_g96 = c(
    "1" = -0.002,  # Blue-Chip (MAC Hermann / 1st-Team AA / Top-15 TDS / 3-4 yr deal)
    "2" = -0.015,  # Power-4 Starter (All-Conference / Top-50 TDS)
    "3" = -0.028   # Depth / Mid-Major / 1-year deal
  ),

  # Tiered Year-1 rookie minute-priority discount multipliers (adaptation / playing-time uncertainty)
  # Backtested on 2022-2026 signed NWSL rookies (n = 233 on returning clubs)
  rookie_min_mult = c(
    "1" = 0.80,
    "2" = 0.55,
    "3" = 0.45
  ),

  # Empirically calibrated Bayesian Talent-Anchor + IncCF parameters (2022-2026 nested LOSO-CV)
  base_reversion_O  = 0.50,  # Base offensive reversion toward talent anchor (offense is noisier YoY)
  base_reversion_D  = 0.30,  # Base defensive reversion toward talent anchor
  base_reversion    = 0.40,  # Mean fallback reversion (average of O/D)
  cont_slope        = 0.75,  # Elo-aligned continuity slope: rev_i = base_rev + slope * (mean_c - c_i)
  rev_min           = 0.10,  # Minimum reversion clamp
  rev_max           = 0.65,  # Maximum reversion clamp
  cont_talent_band  = 0.025, # Talent band around 0 g+/96 (matches |replacement_g96|):
                             #   pos weight = max(0, rating_g96 + band); neg weight = max(0, band - rating_g96)
  anchor_O          = 7.00,  # Offensive talent-anchor Elo scale per 1.0 centered Squad_O (convex blend, no double-count)
  anchor_D          = 4.50,  # Defensive talent-anchor Elo scale per 1.0 centered Squad_D (convex blend, no double-count)
  elo_per_inc_O     = 2.50,  # Offensive Elo per 1.0 centered counterfactual incremental g+ (new + increased-min players)
  elo_per_inc_D     = 1.50,  # Defensive Elo per 1.0 centered counterfactual incremental g+ (new + increased-min players)
  exp_elo_per_squad = 2.00,  # Expansion club Elo per 1.0 projected Squad_O / Squad_D

  # Keep NWSL players 100% ASA g+ for consistency (MV bridge used only for external transfers)
  def_mv_blend   = 0.0,
  pos_scale_mode = "equalized",
  alloc_gamma    = 1.6
)

map_pos_to_group <- function(pos) {
  pos <- toupper(trimws(as.character(pos)))
  case_when(
    pos == "GK"                                  ~ "GK",
    pos == "CB"                                  ~ "CB",
    pos %in% c("FB", "LB", "RB", "WB")           ~ "FB",
    pos %in% c("DM", "CM", "AM", "MF", "MID")    ~ "MID",
    pos %in% c("W", "ST", "LW", "RW", "FW", "FWD") ~ "FWD",
    TRUE                                         ~ "MID"
  )
}

standardize_club_name <- function(x) {
  x <- trimws(as.character(x))
  alias_map <- c(
    "Gotham FC"              = "NJ/NY Gotham FC",
    "NJ/NY Gotham"           = "NJ/NY Gotham FC",
    "Utah Royals"            = "Utah Royals FC",
    "Portland Thorns"        = "Portland Thorns FC",
    "NC Courage"             = "North Carolina Courage",
    "Racing Louisville"      = "Racing Louisville FC",
    "SD Wave"                = "San Diego Wave FC",
    "San Diego Wave"         = "San Diego Wave FC",
    "Current"                = "Kansas City Current",
    "Reign"                  = "Seattle Reign FC",
    "OL Reign"               = "Seattle Reign FC",
    "Chicago Stars"          = "Chicago Stars FC",
    "Chicago Red Stars"      = "Chicago Stars FC",
    "Royals"                 = "Utah Royals FC",
    "Houston"                = "Houston Dash",
    "Boston Legacy"          = "Boston Legacy FC",
    "Denver Summit"          = "Denver Summit FC",
    "Angel City"             = "Angel City FC",
    "Orlando"                = "Orlando Pride",
    "Washington"             = "Washington Spirit"
  )
  mapped <- unname(alias_map[x])
  ifelse(is.na(mapped), x, mapped)
}

normalize_player_key <- function(name) {
  x <- tolower(trimws(as.character(name)))
  x <- iconv(x, from = "UTF-8", to = "ASCII//TRANSLIT")
  x <- gsub("[^a-z0-9 ]", "", x)
  gsub("\\s+", " ", trimws(x))
}

asa_get_json <- function(path_query, retries = 3L, timeout_sec = 25) {
  url <- paste0("https://app.americansocceranalysis.com/api/v1/nwsl", path_query)
  req <- request(url) |>
    req_user_agent("NWSL-Offseason-Model/1.0 (R httr2)") |>
    req_timeout(timeout_sec) |>
    req_retry(max_tries = retries, backoff = ~ 1.5 ^ .x)
  resp <- req_perform(req)
  resp_body_json(resp, simplifyVector = FALSE)
}

# ==============================================================================
# 1. ASA MULTI-YEAR PLAYER & GOALKEEPER g+ INGESTION (WITH DISK CACHE)
# ==============================================================================

parse_asa_gplus_list <- function(raw_list, is_gk = FALSE, season_val = NA_integer_) {
  if (length(raw_list) == 0) return(tibble())

  map_dfr(raw_list, function(item) {
    mins <- as.numeric(item$minutes_played %||% 0)
    if (is.na(mins) || mins <= 0) return(NULL)

    tid <- item$team_id
    if (is.list(tid)) tid <- tid[[1]]
    pos <- if (is_gk) "GK" else as.character(item$general_position %||% "CM")

    dat <- item$data
    tot <- 0; off <- 0; dfn <- 0
    for (act in dat) {
      atype <- as.character(act$action_type %||% "")
      val   <- as.numeric(act$goals_added_above_avg %||% 0)
      if (is.na(val)) val <- 0
      tot <- tot + val
      if (is_gk) {
        if (atype == "Passing") off <- off + val else dfn <- dfn + val
      } else {
        if (atype %in% c("Shooting", "Passing", "Dribbling", "Receiving")) {
          off <- off + val
        } else {
          dfn <- dfn + val
        }
      }
    }

    tibble(
      player_id      = as.character(item$player_id),
      team_id        = as.character(tid),
      season         = as.integer(season_val),
      position       = pos,
      minutes_played = mins,
      gplus_total    = tot,
      gplus_off      = off,
      gplus_def      = dfn
    )
  })
}

fetch_asa_season_player_stats <- function(seasons, cache_dir = NULL) {
  if (!is.null(cache_dir)) dir.create(cache_dir, recursive = TRUE, showWarnings = FALSE)

  meta_cache <- if (!is.null(cache_dir)) file.path(cache_dir, "asa_meta.rds") else NULL
  if (!is.null(meta_cache) && file.exists(meta_cache)) {
    meta <- readRDS(meta_cache)
  } else {
    teams_raw <- asa_get_json("/teams")
    teams_df <- map_dfr(teams_raw, ~ tibble(
      team_id   = as.character(.x$team_id),
      team_name = standardize_club_name(.x$team_name)
    ))
    players_raw <- asa_get_json("/players")
    players_df <- map_dfr(players_raw, ~ tibble(
      player_id   = as.character(.x$player_id),
      player_name = as.character(.x$player_name %||% ""),
      birth_date  = as.character(.x$birth_date %||% NA_character_),
      nationality = as.character(.x$nationality %||% NA_character_),
      primary_pos = as.character(.x$primary_general_position %||% NA_character_)
    )) |> distinct(player_id, .keep_all = TRUE)

    meta <- list(teams = teams_df, players = players_df)
    if (!is.null(meta_cache)) saveRDS(meta, meta_cache)
  }

  all_stats <- map_dfr(seasons, function(yr) {
    cpath <- if (!is.null(cache_dir)) file.path(cache_dir, sprintf("asa_gplus_%d.rds", yr)) else NULL
    if (!is.null(cpath) && file.exists(cpath)) return(readRDS(cpath))

    message(sprintf("  [ASA] Fetching %d outfield + GK g+ (split_by_teams=true)...", yr))
    out_raw <- asa_get_json(sprintf("/players/goals-added?season_name=%d&split_by_teams=true", yr))
    gk_raw  <- asa_get_json(sprintf("/goalkeepers/goals-added?season_name=%d&split_by_teams=true", yr))

    df <- bind_rows(
      parse_asa_gplus_list(out_raw, is_gk = FALSE, season_val = yr),
      parse_asa_gplus_list(gk_raw,  is_gk = TRUE,  season_val = yr)
    ) |>
      left_join(meta$teams, by = "team_id") |>
      left_join(meta$players, by = "player_id")

    if (!is.null(cpath)) saveRDS(df, cpath)
    df
  })

  list(stats = all_stats, teams = meta$teams, players = meta$players)
}

fetch_asa_spring_rosters <- function(seasons, teams_df, players_df, cache_dir = NULL) {
  if (!is.null(cache_dir)) dir.create(cache_dir, recursive = TRUE, showWarnings = FALSE)

  map_dfr(seasons, function(yr) {
    cpath <- if (!is.null(cache_dir)) file.path(cache_dir, sprintf("asa_spring_%d.rds", yr)) else NULL
    if (!is.null(cpath) && file.exists(cpath)) return(readRDS(cpath))

    message(sprintf("  [ASA] Fetching %d spring roster window (%d-03-01 to %d-06-30)...", yr, yr, yr))
    out_raw <- asa_get_json(sprintf("/players/goals-added?start_date=%d-03-01&end_date=%d-06-30&split_by_teams=true", yr, yr))
    gk_raw  <- asa_get_json(sprintf("/goalkeepers/goals-added?start_date=%d-03-01&end_date=%d-06-30&split_by_teams=true", yr, yr))

    df <- bind_rows(
      parse_asa_gplus_list(out_raw, is_gk = FALSE, season_val = yr),
      parse_asa_gplus_list(gk_raw,  is_gk = TRUE,  season_val = yr)
    ) |>
      left_join(teams_df, by = "team_id") |>
      left_join(players_df, by = "player_id") |>
      group_by(season, team_name, player_id, player_name) |>
      summarise(
        position   = position[which.max(minutes_played)],
        spring_min = sum(minutes_played),
        .groups    = "drop"
      )

    if (!is.null(cpath)) saveRDS(df, cpath)
    df
  })
}

# ==============================================================================
# 2. MULTI-YEAR POSITION-SCALED PLAYER TALENT ENGINE (100% ASA g+ FOR NWSL)
# ==============================================================================

build_player_talent_ratings <- function(asa_stats, target_season, params = OFFSEASON_DEFAULTS) {
  prior_seasons <- seq.int(target_season - 1L, target_season - length(params$season_weights), by = -1L)
  w_map <- setNames(params$season_weights, as.character(prior_seasons))

  hist <- asa_stats |>
    filter(season %in% prior_seasons, minutes_played > 0) |>
    group_by(player_id, player_name, season) |>
    summarise(
      position       = position[which.max(minutes_played)],
      minutes_played = sum(minutes_played),
      gplus_total    = sum(gplus_total),
      gplus_off      = sum(gplus_off),
      gplus_def      = sum(gplus_def),
      .groups        = "drop"
    ) |>
    mutate(
      g96_tot  = gplus_total * 96 / minutes_played,
      g96_off  = gplus_off   * 96 / minutes_played,
      g96_def  = gplus_def   * 96 / minutes_played,
      s_weight = unname(w_map[as.character(season)])
    )

  pos_sds <- hist |>
    filter(minutes_played >= 600) |>
    group_by(position) |>
    summarise(raw_sd = sd(g96_tot, na.rm = TRUE), .groups = "drop")

  hist |>
    arrange(player_id, desc(season)) |>
    group_by(player_id, player_name) |>
    summarise(
      position        = position[1],
      pos_group       = map_pos_to_group(position[1]),
      last_season     = max(season),
      last_season_min = sum(minutes_played[season == (target_season - 1L)]),
      eff_min         = sum(minutes_played * s_weight) / sum(params$season_weights),
      w_g96_tot       = sum(gplus_total * s_weight) * 96 / sum(minutes_played * s_weight),
      w_g96_off       = sum(gplus_off   * s_weight) * 96 / sum(minutes_played * s_weight),
      w_g96_def       = sum(gplus_def   * s_weight) * 96 / sum(minutes_played * s_weight),
      seasons_played  = n(),
      .groups         = "drop"
    ) |>
    left_join(pos_sds, by = "position") |>
    mutate(
      m0           = coalesce(unname(params$shrinkage_m0[position]), 1000),
      shrink_fac   = eff_min / (eff_min + m0),
      shrunk_tot   = w_g96_tot * shrink_fac,
      shrunk_off   = w_g96_off * shrink_fac,
      shrunk_def   = w_g96_def * shrink_fac,
      target_sd    = coalesce(unname(params$pos_target_sd[position]), 0.085),
      pos_mult     = if (params$pos_scale_mode == "equalized") {
        pmin(2.0, pmax(0.30, target_sd / coalesce(raw_sd, target_sd)))
      } else {
        1.0
      },
      rating_g96   = shrunk_tot * pos_mult,
      base_o_share = coalesce(unname(params$pos_off_share[position]), 0.50),
      off_g96      = if (params$pos_scale_mode == "equalized") {
        0.75 * (rating_g96 * base_o_share) + 0.25 * (shrunk_off * pos_mult)
      } else {
        shrunk_off
      },
      def_g96      = if (params$pos_scale_mode == "equalized") {
        0.75 * (rating_g96 * (1 - base_o_share)) + 0.25 * (shrunk_def * pos_mult)
      } else {
        shrunk_def
      },
      player_key   = normalize_player_key(player_name)
    )
}

# ==============================================================================
# 3. SOCCERDONNA MARKET VALUE SCRAPER & NON-CB BRIDGE (EXTERNAL TRANSFERS ONLY)
# ==============================================================================

fetch_soccerdonna_nwsl <- function(cache_file = NULL, force_refresh = FALSE) {
  if (!is.null(cache_file) && file.exists(cache_file) && !force_refresh) {
    return(read_csv(cache_file, show_col_types = FALSE))
  }

  message("  [Soccerdonna] Fetching NWSL club rosters & market values...")
  ua <- "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"

  league_url <- "https://www.soccerdonna.de/en/nwsl/startseite/wettbewerb_NWSL.html"
  pg <- read_html(request(league_url) |> req_user_agent(ua) |> req_timeout(20) |> req_perform() |> resp_body_string())

  links <- pg |> html_elements("a[href*='/startseite/verein_']") |> html_attr("href") |> unique()
  links <- links[!grepl("-ii/|without-club", links, ignore.case = TRUE)]

  all_players <- map_dfr(links, function(rel_url) {
    Sys.sleep(0.25)
    club_url <- paste0("https://www.soccerdonna.de", rel_url)
    tryCatch({
      cpg <- read_html(request(club_url) |> req_user_agent(ua) |> req_timeout(20) |> req_perform() |> resp_body_string())
      club_title <- cpg |> html_element("h1") |> html_text2() |> standardize_club_name()

      rows <- cpg |> html_elements("tr.hell, tr.dunkel")
      map_dfr(rows, function(tr) {
        a_node <- tr |> html_element("a[href*='/profil/spieler_']")
        if (inherits(a_node, "xml_missing")) return(NULL)
        pname <- a_node |> html_text2() |> trimws()

        mv_node <- tr |> html_element("td[data-sort]")
        mv_val <- if (!inherits(mv_node, "xml_missing")) suppressWarnings(as.numeric(html_attr(mv_node, "data-sort"))) else NA_real_

        tds <- tr |> html_elements("td.ac") |> html_text2()
        age_val <- suppressWarnings(as.integer(tds[grepl("^\\d{2}$", trimws(tds))][1]))

        nt_title <- tr |> html_element("td.ac img[title*='national team']") |> html_attr("title")
        nt_caps <- if (!is.na(nt_title) && grepl("(\\d+)\\s+Match", nt_title)) {
          as.integer(sub(".*?(\\d+)\\s+Match.*", "\\1", nt_title))
        } else {
          0L
        }

        pos_txt <- tr |> html_element("td.s10") |> html_text2()
        sd_pos <- case_when(
          grepl("Goalkeeper|Torwart", pos_txt, ignore.case = TRUE)      ~ "GK",
          grepl("IV|Centre-Back", pos_txt, ignore.case = TRUE)          ~ "CB",
          grepl("LV|RV|Full-Back|Defence", pos_txt, ignore.case = TRUE) ~ "FB",
          grepl("DM", pos_txt, ignore.case = TRUE)                      ~ "DM",
          grepl("Midfield|ZM|OM", pos_txt, ignore.case = TRUE)          ~ "CM",
          grepl("Attack|Forward|Striker|MS|LA|RA", pos_txt, ignore.case = TRUE) ~ "W",
          TRUE ~ "CM"
        )

        tibble(
          player_name = pname,
          player_key  = normalize_player_key(pname),
          sd_team     = club_title,
          sd_pos      = sd_pos,
          age         = age_val,
          nt_caps     = coalesce(nt_caps, 0L),
          mv_eur      = mv_val
        )
      })
    }, error = function(e) {
      warning(sprintf("Soccerdonna fetch failed for %s: %s", rel_url, e$message))
      tibble()
    })
  }) |>
    filter(!is.na(mv_eur), mv_eur > 0) |>
    distinct(player_key, .keep_all = TRUE)

  if (!is.null(cache_file) && nrow(all_players) > 0) {
    dir.create(dirname(cache_file), recursive = TRUE, showWarnings = FALSE)
    write_csv(all_players, cache_file)
  }
  message(sprintf("  [Soccerdonna] Loaded %d NWSL players with market values.", nrow(all_players)))
  all_players
}

# Fit bridge strictly on non-CBs (where MV correlates r=0.45-0.60 with ASA g+)
# so CB on-ball g+ noise does not flatten the international transfer valuation curve.
fit_soccerdonna_mv_bridge <- function(player_ratings, sd_df) {
  joined <- player_ratings |>
    filter(eff_min >= 500, pos_group != "CB") |>
    inner_join(sd_df, by = "player_key") |>
    mutate(
      log_mv = log10(mv_eur),
      has_nt = as.numeric(nt_caps >= 5L),
      age_c  = coalesce(age, 25) - 25
    )

  if (nrow(joined) < 30) {
    warning("Too few matched non-CB Soccerdonna players to fit bridge; using fallback.")
    return(NULL)
  }

  fit <- lm(rating_g96 ~ log_mv + has_nt + age_c, data = joined)
  r_val <- cor(joined$rating_g96, fitted(fit))
  message(sprintf("  [MV Bridge] Fit on %d non-CB NWSL players | r = %.3f | R^2 = %.3f | slope(log10 MV) = %+.4f",
                  nrow(joined), r_val, summary(fit)$r.squared, coef(fit)[["log_mv"]]))
  list(model = fit, data = joined, r = r_val, r2 = summary(fit)$r.squared)
}

fee_to_equiv_mv_eur <- function(transfer_fee_usd, age = 24, league_tier = 2L) {
  fee_eur <- transfer_fee_usd * 0.92
  # Power-law scaling calibrated on 2024-2026 Soccerdonna transfer history (n = 171)
  # and backtested on 2025-2026 international -> NWSL arrivals:
  #   - Sub-linear fee compression: anchor EUR 250k -> EUR 155k, exponent 0.55
  #   - Selling league-tier multiplier (aligned with scrape_offseason_moves.py):
  #       T1 (WSL / Liga F / Premiere Ligue / Frauen-Bundesliga): 1.10
  #       T2 (Serie A / Liga MX / Brasileirao / Damallsvenskan / Toppserien / Eredivisie / NSL): 0.85
  #       T3 (other / emerging leagues): 0.70
  #   - U23 youth-upside discount (~4.5%/yr below age 23; age 18 -> ~0.79x)
  tier_mult <- switch(as.character(coalesce(as.integer(league_tier), 2L)),
    "1" = 1.10,
    "2" = 0.85,
    "3" = 0.70,
    0.70
  )
  eff_age <- coalesce(as.numeric(age), 24)
  youth_mult <- 10^(0.020 * pmin(0, eff_age - 23))
  155000 * ((fee_eur / 250000)^0.55) * tier_mult * youth_mult
}

predict_external_player_g96 <- function(mv_eur = NA_real_, transfer_fee_usd = NA_real_,
                                        age = 24, nt_caps = 0L, league_tier = 2L,
                                        role_hint = "Rotation", mv_bridge = NULL,
                                        params = OFFSEASON_DEFAULTS) {
  eff_mv <- mv_eur
  if (!is.na(transfer_fee_usd) && transfer_fee_usd > 0) {
    fee_equiv_mv <- fee_to_equiv_mv_eur(
      transfer_fee_usd = transfer_fee_usd,
      age              = age,
      league_tier      = league_tier
    )
    eff_mv <- if (is.na(eff_mv) || eff_mv <= 0) {
      fee_equiv_mv
    } else {
      max(eff_mv, 0.5 * eff_mv + 0.5 * fee_equiv_mv)
    }
  }

  if (!is.null(mv_bridge) && !is.na(eff_mv) && eff_mv > 0) {
    nd <- tibble(
      log_mv = log10(pmax(15000, pmin(2500000, eff_mv))),
      has_nt = as.numeric(coalesce(nt_caps, 0L) >= 5L),
      age_c  = coalesce(age, 24) - 25
    )
    pred <- as.numeric(predict(mv_bridge$model, newdata = nd))
    return(pmax(-0.04, pmin(0.09, pred)))
  }

  tier_base <- switch(as.character(coalesce(as.integer(league_tier), 2L)),
    "1" = -0.008, # WSL / Liga F / Premiere Ligue / Frauen-Bundesliga
    "2" = -0.022, # Serie A / Liga MX / Brasileirao / Damallsvenskan / Toppserien / Eredivisie / NSL
    "3" = -0.032, # Other / emerging leagues (USLS / Japan / Australia / CONMEBOL ex-BRA / CAF)
    -0.035
  )
  role_adj <- switch(tolower(coalesce(role_hint, "rotation")),
    "starter"  =  0.015,
    "rotation" =  0.000,
    "backup"   = -0.015,
    0.000
  )
  nt_adj <- if (coalesce(nt_caps, 0L) >= 10L) 0.012 else if (coalesce(nt_caps, 0L) >= 3L) 0.005 else 0
  pmax(-0.04, pmin(0.08, tier_base + role_adj + nt_adj))
}

# ==============================================================================
# 4. POSITION-GROUP MINUTE-BUDGET DEPTH CHART ALLOCATOR
# ==============================================================================

allocate_group_minutes <- function(group_df, budget, max_min, params = OFFSEASON_DEFAULTS) {
  if (nrow(group_df) == 0) {
    return(tibble(
      player_id      = "REPLACEMENT",
      player_name    = "Replacement Level",
      position       = "REPL",
      pos_group      = NA_character_,
      prior_team_min = 0,
      prior_min_norm = 0,
      rating_g96     = params$replacement_g96,
      off_g96        = params$replacement_g96 * 0.5,
      def_g96        = params$replacement_g96 * 0.5,
      proj_min       = budget,
      is_returning   = FALSE,
      role           = NA_character_,
      min_override   = NA_real_,
      rating_source  = "Replacement"
    ))
  }

  if (!("prior_min_norm" %in% names(group_df))) {
    group_df$prior_min_norm <- NA_real_
  }
  if (!("rating_source" %in% names(group_df))) {
    group_df$rating_source <- NA_character_
  }

  rm_vec <- params$rookie_min_mult %||% c("1" = 0.80, "2" = 0.55, "3" = 0.45)

  df <- group_df |>
    mutate(
      role_key         = tolower(trimws(coalesce(as.character(role), ""))),
      src_key          = trimws(coalesce(as.character(rating_source), "")),
      has_min_ov       = !is.na(min_override) & min_override >= 0,
      is_main_starter  = !has_min_ov & role_key == "main starter",
      is_locked        = has_min_ov | is_main_starter,
      raw_lock_min     = case_when(
        has_min_ov      ~ pmax(0, pmin(max_min, min_override)),
        is_main_starter ~ pmin(max_min, if_else(toupper(coalesce(as.character(pos_group), "")) == "GK", 2600, 2400)),
        TRUE            ~ 0
      ),
      prior_min_eff = if_else(
        !is.na(prior_min_norm),
        pmin(max_min, as.numeric(prior_min_norm)),
        prior_team_min
      ),
      talent_min_prior = pmax(250, pmin(max_min, 1250 + rating_g96 * 16000)),
      rookie_mult = case_when(
        src_key == "Rookie_Tier_1" ~ as.numeric(unname(rm_vec["1"])),
        src_key == "Rookie_Tier_2" ~ as.numeric(unname(rm_vec["2"])),
        src_key == "Rookie_Tier_3" ~ as.numeric(unname(rm_vec["3"])),
        TRUE                       ~ 1.0
      ),
      rookie_mult = coalesce(rookie_mult, 1.0),
      base_priority = case_when(
        has_min_ov                        ~ raw_lock_min,
        is_returning & prior_min_eff > 0  ~ 0.65 * prior_min_eff + 0.35 * talent_min_prior,
        TRUE                              ~ talent_min_prior * rookie_mult
      ),
      priority = case_when(
        is_locked                                    ~ 0,
        role_key %in% c("sei", "sei / out", "out")   ~ 0,
        role_key == "backup"                         ~ base_priority * 0.35,
        role_key == "starter"                        ~ pmax(base_priority * 1.45, 2200),
        TRUE                                         ~ base_priority
      ),
      indiv_cap = case_when(
        is_locked                                    ~ raw_lock_min,
        role_key %in% c("sei", "sei / out", "out")   ~ 0,
        role_key == "backup"                         ~ pmin(max_min, 800),
        TRUE                                         ~ max_min
      )
    )

  n <- nrow(df)
  alloc <- rep(0, n)
  locked <- df$is_locked
  total_raw_lock <- sum(df$raw_lock_min[locked])
  lock_scale <- if (total_raw_lock > budget && total_raw_lock > 0) budget / total_raw_lock else 1.0
  alloc[locked] <- df$raw_lock_min[locked] * lock_scale
  df$indiv_cap[locked] <- alloc[locked]

  rem_budget <- max(0, budget - sum(alloc))
  active <- which(!locked & df$indiv_cap > 0 & df$priority > 0)

  for (iter in 1:12) {
    if (rem_budget <= 1e-3 || length(active) == 0) break
    w <- (df$priority[active]) ^ params$alloc_gamma
    if (sum(w) <= 0) break
    proposed <- rem_budget * (w / sum(w))

    room <- df$indiv_cap[active] - alloc[active]
    over <- proposed > room
    if (!any(over)) {
      alloc[active] <- alloc[active] + proposed
      rem_budget <- 0
      break
    } else {
      hit <- active[over]
      alloc[hit] <- df$indiv_cap[hit]
      rem_budget <- max(0, budget - sum(alloc))
      active <- setdiff(active, hit)
    }
  }

  df$proj_min <- alloc

  unfilled <- budget - sum(df$proj_min)
  if (unfilled > 1) {
    grp_name <- df$pos_group[1]
    o_share <- switch(grp_name, GK = 0.05, CB = 0.25, FB = 0.45, MID = 0.55, FWD = 0.88, 0.50)
    repl_row <- tibble(
      player_id      = paste0("REPL_", grp_name),
      player_name    = paste0("Replacement (", grp_name, ")"),
      position       = grp_name,
      pos_group      = grp_name,
      prior_team_min = 0,
      prior_min_norm = 0,
      rating_g96     = params$replacement_g96,
      off_g96        = params$replacement_g96 * o_share,
      def_g96        = params$replacement_g96 * (1 - o_share),
      proj_min       = unfilled,
      is_returning   = FALSE,
      role           = "Replacement",
      min_override   = NA_real_,
      rating_source  = "Replacement"
    )
    df <- bind_rows(df, repl_row)
  }

  df
}

project_team_depth_chart <- function(team_roster_df, params = OFFSEASON_DEFAULTS) {
  groups <- names(params$group_budgets)
  band   <- params$cont_talent_band %||% 0.025

  allocated <- map_dfr(groups, function(g) {
    sub <- team_roster_df |> filter(pos_group == g)
    allocate_group_minutes(sub, params$group_budgets[[g]], params$group_max_min[[g]], params) |>
      mutate(pos_group = g)
  })
  allocated <- allocated |>
    mutate(
      prior_cap_min = if ("prior_min_norm" %in% names(allocated)) {
        coalesce(as.numeric(prior_min_norm), prior_team_min)
      } else {
        prior_team_min
      }
    )

  summary_df <- allocated |>
    summarise(
      squad_O            = sum((proj_min / 96) * off_g96, na.rm = TRUE),
      squad_D            = sum((proj_min / 96) * def_g96, na.rm = TRUE),
      squad_total        = squad_O + squad_D,
      total_min          = sum(proj_min, na.rm = TRUE),
      # Cap each returning player's continuity credit at their budget-normalized prior-year
      # minutes with the club (matching compute_actual_squad_strength()) so a 300-min backup
      # replacing a departed 2,700-min starter lowers continuity without ET/stoppage penalty.
      returning_min      = sum(pmin(proj_min[is_returning], prior_cap_min[is_returning]), na.rm = TRUE),
      raw_continuity_pct = returning_min / total_min,
      # Quality-weighted retention numerators (paired with normalized prior-season club denominators):
      #   pos_credit weights above-replacement talent: max(0, rating_g96 + band)
      #   neg_credit weights sub-par / drag minutes:   max(0, band - rating_g96)
      ret_pos_credit     = sum(
        pmin(proj_min[is_returning], prior_cap_min[is_returning]) *
          pmax(0, rating_g96[is_returning] + band),
        na.rm = TRUE
      ),
      ret_neg_credit     = sum(
        pmin(proj_min[is_returning], prior_cap_min[is_returning]) *
          pmax(0, band - rating_g96[is_returning]),
        na.rm = TRUE
      ),
      continuity_pct     = raw_continuity_pct
    )

  list(depth_chart = allocated, summary = summary_df)
}

compute_actual_squad_strength <- function(asa_stats, player_ratings, prev_season, params = OFFSEASON_DEFAULTS) {
  band <- params$cont_talent_band %||% 0.025

  prev_mins <- asa_stats |>
    filter(season == prev_season, minutes_played > 0) |>
    group_by(team_name, player_id, player_name) |>
    summarise(
      position       = position[which.max(minutes_played)],
      minutes_played = sum(minutes_played),
      .groups        = "drop"
    ) |>
    left_join(player_ratings |> select(player_id, rating_g96, off_g96, def_g96), by = "player_id") |>
    mutate(
      pos_group  = map_pos_to_group(position),
      o_share    = coalesce(unname(params$pos_off_share[position]), 0.50),
      rating_g96 = coalesce(rating_g96, params$replacement_g96),
      off_g96    = coalesce(off_g96, rating_g96 * o_share),
      def_g96    = coalesce(def_g96, rating_g96 * (1 - o_share))
    )

  prev_mins |>
    group_by(team_name) |>
    mutate(norm_min = minutes_played * (sum(params$group_budgets) / sum(minutes_played))) |>
    summarise(
      prev_squad_O   = sum((norm_min / 96) * off_g96, na.rm = TRUE),
      prev_squad_D   = sum((norm_min / 96) * def_g96, na.rm = TRUE),
      prev_total     = prev_squad_O + prev_squad_D,
      prev_pos_denom = sum(norm_min * pmax(0, rating_g96 + band), na.rm = TRUE),
      prev_neg_denom = sum(norm_min * pmax(0, band - rating_g96), na.rm = TRUE),
      .groups        = "drop"
    )
}

# ==============================================================================
# 5. APPLY OFFSEASON MOVES CSV -> CALIBRATED REVERSION & ELO ADJUSTMENTS
# ==============================================================================

# Read user player-status / minute overrides directly from an interactive
# 2027_Projected_Depth_Charts.xlsx (Depth_Charts tab) or CSV file.
read_depth_chart_overrides <- function(path) {
  empty_ov <- tibble(
    team_name = character(), player_name = character(),
    pos_group = character(), position = character(),
    role = character(), min_override = numeric()
  )
  if (is.null(path) || is.na(path) || !nzchar(path) || !file.exists(path)) {
    return(empty_ov)
  }

  ext <- tolower(tools::file_ext(path))
  raw <- tryCatch({
    if (ext %in% c("xlsx", "xls")) {
      sh <- readxl::excel_sheets(path)
      target_sheet <- if ("Depth_Charts" %in% sh) "Depth_Charts" else sh[1]
      readxl::read_excel(path, sheet = target_sheet, col_types = "text")
    } else {
      read_csv(path, show_col_types = FALSE, col_types = cols(.default = col_character()))
    }
  }, error = function(e) {
    warning(sprintf("Could not read depth-chart overrides from %s: %s", path, e$message))
    return(tibble())
  })

  if (nrow(raw) == 0 || !all(c("team_name", "player_name") %in% names(raw))) {
    return(empty_ov)
  }

  if (!("pos_group" %in% names(raw)))     raw$pos_group     <- NA_character_
  if (!("position" %in% names(raw)))      raw$position      <- NA_character_
  if (!("role" %in% names(raw)))          raw$role          <- NA_character_
  if (!("min_override" %in% names(raw)))  raw$min_override  <- NA_character_
  if (!("rating_source" %in% names(raw))) raw$rating_source <- NA_character_

  raw |>
    filter(
      !is.na(team_name), nzchar(trimws(team_name)),
      !is.na(player_name), nzchar(trimws(player_name)),
      !startsWith(trimws(player_name), "#"),
      tolower(trimws(coalesce(rating_source, ""))) != "replacement"
    ) |>
    mutate(
      team_name    = standardize_club_name(team_name),
      player_name  = trimws(as.character(player_name)),
      pos_clean    = toupper(trimws(as.character(coalesce(position, "")))),
      pos_clean    = if_else(!nzchar(pos_clean) | startsWith(pos_clean, "="), NA_character_, pos_clean),
      grp_raw      = toupper(trimws(as.character(coalesce(pos_group, "")))),
      grp_raw      = if_else(!nzchar(grp_raw) | startsWith(grp_raw, "="), NA_character_, grp_raw),
      grp_clean    = case_when(
        !is.na(grp_raw) & grp_raw %in% c("GK", "CB", "FB", "MID", "FWD") ~ grp_raw,
        !is.na(pos_clean)                                                ~ map_pos_to_group(pos_clean),
        TRUE                                                             ~ NA_character_
      ),
      role_clean   = trimws(as.character(coalesce(role, ""))),
      # Ignore Google Sheets formula errors / =AI(...) placeholders and Replacement tags
      role_clean   = if_else(
        !nzchar(role_clean) | startsWith(role_clean, "=") | tolower(role_clean) == "replacement",
        NA_character_,
        role_clean
      ),
      min_ov_num   = suppressWarnings(as.numeric(min_override)),
      min_ov_num   = if_else(!is.na(min_ov_num) & min_ov_num >= 0, min_ov_num, NA_real_)
    ) |>
    filter(!is.na(role_clean) | !is.na(min_ov_num)) |>
    transmute(
      team_name    = team_name,
      player_name  = player_name,
      pos_group    = grp_clean,
      position     = pos_clean,
      role         = role_clean,
      min_override = min_ov_num
    )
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

compute_offseason_adjustments_from_moves <- function(asa_stats, target_season, moves_df = NULL,
                                                     sd_df = NULL, params = OFFSEASON_DEFAULTS,
                                                     depth_chart_overrides_df = NULL) {
  prev_season    <- target_season - 1L
  player_ratings <- build_player_talent_ratings(asa_stats, target_season, params)

  # Fit Soccerdonna MV bridge on non-CB NWSL players (used ONLY for external transfers)
  mv_bridge <- if (!is.null(sd_df) && nrow(sd_df) > 0) {
    fit_soccerdonna_mv_bridge(player_ratings, sd_df)
  } else {
    NULL
  }

  prev_strength <- compute_actual_squad_strength(asa_stats, player_ratings, prev_season, params)

  # Baseline returning rosters from prev_season (100% ASA g+)
  base_rosters <- asa_stats |>
    filter(season == prev_season, minutes_played > 0) |>
    group_by(team_name, player_id, player_name) |>
    summarise(
      position       = position[which.max(minutes_played)],
      prior_team_min = sum(minutes_played),
      .groups        = "drop"
    ) |>
    mutate(player_key = normalize_player_key(player_name)) |>
    left_join(player_ratings |> select(player_id, rating_g96, off_g96, def_g96), by = "player_id") |>
    group_by(team_name) |>
    mutate(
      .team_prior_min = sum(prior_team_min, na.rm = TRUE),
      prior_min_norm  = if_else(
        .team_prior_min > 0,
        prior_team_min * (sum(params$group_budgets) / .team_prior_min),
        0
      )
    ) |>
    ungroup() |>
    select(-.team_prior_min) |>
    mutate(
      pos_group     = map_pos_to_group(position),
      o_share       = coalesce(unname(params$pos_off_share[position]), 0.50),
      rating_g96    = coalesce(rating_g96, params$replacement_g96),
      off_g96       = coalesce(off_g96, rating_g96 * o_share),
      def_g96       = coalesce(def_g96, rating_g96 * (1 - o_share)),
      is_returning  = TRUE,
      role          = NA_character_,
      min_override  = NA_real_,
      rating_source = "ASA_3yr"
    )

  proj_rosters <- base_rosters
  applied_log  <- tibble()

  if (!is.null(moves_df) && nrow(moves_df) > 0) {
    if (!("move_date" %in% names(moves_df))) moves_df$move_date <- NA_character_
    raw_notes_vec <- if ("notes" %in% names(moves_df)) moves_df$notes else NULL

    moves <- moves_df |>
      mutate(
        move_date  = normalize_move_date(move_date, raw_notes_vec),
        player_key = normalize_player_key(player_name),
        move_type  = toupper(trimws(as.character(move_type))),
        from_team  = if_else(is.na(from_team) | !nzchar(trimws(as.character(from_team))), NA_character_, standardize_club_name(from_team)),
        to_team    = if_else(is.na(to_team)   | !nzchar(trimws(as.character(to_team))),   NA_character_, standardize_club_name(to_team))
      )

    # 1. Remove departures / transfers out / SEI-out from from_team
    removals <- moves |>
      filter(move_type %in% c("DEPARTURE", "NWSL_TRANSFER", "SEI_OUT", "LOAN_OUT"), !is.na(from_team)) |>
      select(team_name = from_team, player_key) |>
      distinct()

    proj_rosters <- proj_rosters |>
      anti_join(removals, by = c("team_name", "player_key"))

    # 2. Apply role/minute/position overrides for returning players
    ret_overrides <- moves |>
      filter(move_type == "ROLE_OVERRIDE", !is.na(to_team)) |>
      mutate(
        new_pos = if_else(
          is.na(position) | !nzchar(trimws(as.character(position))),
          NA_character_,
          toupper(trimws(as.character(position)))
        )
      ) |>
      select(team_name = to_team, player_key, new_pos, new_role = role, new_min = min_override)
    if (nrow(ret_overrides) > 0) {
      proj_rosters <- proj_rosters |>
        left_join(ret_overrides, by = c("team_name", "player_key")) |>
        mutate(
          position     = coalesce(new_pos, position),
          pos_group    = if_else(!is.na(new_pos), map_pos_to_group(new_pos), pos_group),
          role         = coalesce(as.character(new_role), role),
          min_override = coalesce(suppressWarnings(as.numeric(new_min)), min_override)
        ) |>
        select(-new_pos, -new_role, -new_min)
    }

    # 3. Add incoming players (NWSL transfers, SEI returns, international transfers, college rookies)
    additions <- moves |>
      filter(move_type %in% c("NWSL_TRANSFER", "INTL_TRANSFER", "COLLEGE", "SEI_RETURN", "LOAN_IN"), !is.na(to_team))

    if (nrow(additions) > 0) {
      add_rows <- pmap_dfr(additions, function(...) {
        row <- list(...)
        pkey <- row$player_key
        pos  <- toupper(trimws(as.character(row$position %||% "")))

        asa_hit <- player_ratings |> filter(player_key == pkey) |> slice_head(n = 1)

        if (nrow(asa_hit) == 1) {
          r96 <- asa_hit$rating_g96[1]
          o96 <- asa_hit$off_g96[1]
          d96 <- asa_hit$def_g96[1]
          pid <- asa_hit$player_id[1]
          if (is.na(pos) || !nzchar(pos)) pos <- asa_hit$position[1]
          grp <- map_pos_to_group(pos)
          src <- "ASA_3yr"
        } else if (row$move_type == "COLLEGE") {
          if (is.na(pos) || !nzchar(pos)) pos <- "CM"
          grp <- map_pos_to_group(pos)
          osh <- coalesce(unname(params$pos_off_share[pos]), 0.50)
          tier_str <- as.character(coalesce(suppressWarnings(as.integer(row$rookie_tier)), 2L))
          r96 <- coalesce(unname(params$rookie_tier_g96[tier_str]), params$default_newcomer_g96)
          o96 <- r96 * osh; d96 <- r96 * (1 - osh)
          pid <- paste0("NEW_", pkey)
          src <- paste0("Rookie_Tier_", tier_str)
        } else {
          if (is.na(pos) || !nzchar(pos)) pos <- "CM"
          grp <- map_pos_to_group(pos)
          osh <- coalesce(unname(params$pos_off_share[pos]), 0.50)
          mv_val  <- suppressWarnings(as.numeric(row$soccerdonna_mv_eur %||% NA_real_))
          fee_val <- suppressWarnings(as.numeric(row$transfer_fee_usd %||% NA_real_))
          r96 <- predict_external_player_g96(
            mv_eur           = mv_val,
            transfer_fee_usd = fee_val,
            age              = suppressWarnings(as.numeric(row$age %||% 24)),
            nt_caps          = suppressWarnings(as.integer(row$nt_caps %||% 0L)),
            league_tier      = suppressWarnings(as.integer(row$league_tier %||% 2L)),
            role_hint        = as.character(row$role %||% "Rotation"),
            mv_bridge        = mv_bridge,
            params           = params
          )
          o96 <- r96 * osh; d96 <- r96 * (1 - osh)
          pid <- paste0("EXT_", pkey)
          src <- if (!is.na(mv_val) && mv_val > 0) "MV_Bridge" else if (!is.na(fee_val) && fee_val > 0) "Fee_Bridge" else "Rubric_Fallback"
        }

        tibble(
          team_name      = row$to_team,
          player_id      = pid,
          player_name    = as.character(row$player_name),
          position       = pos,
          pos_group      = grp,
          player_key     = pkey,
          prior_team_min = 0,
          prior_min_norm = 0,
          rating_g96     = r96,
          off_g96        = o96,
          def_g96        = d96,
          is_returning   = row$move_type == "SEI_RETURN",
          role           = if (!is.null(row$role) && !is.na(row$role) && nzchar(trimws(as.character(row$role)))) as.character(row$role) else NA_character_,
          min_override   = suppressWarnings(as.numeric(row$min_override %||% NA_real_)),
          rating_source  = src
        )
      })

      proj_rosters <- proj_rosters |>
        anti_join(add_rows |> select(player_key) |> distinct(), by = "player_key") |>
        bind_rows(add_rows)
    }

    applied_log <- moves |>
      left_join(
        player_ratings |> select(player_key, asa_pos = position, asa_rating_g96 = rating_g96, asa_last_min = last_season_min),
        by = "player_key"
      ) |>
      select(any_of("move_date"), player_name, move_type, from_team, to_team, position, asa_pos, asa_last_min, asa_rating_g96,
             any_of(c("soccerdonna_mv_eur", "transfer_fee_usd", "rookie_tier", "role", "min_override", "notes")))
  }

  # Safeguard: warn if any player still appears on multiple teams (e.g., unrecorded mid-season transfer)
  dup_players <- proj_rosters |>
    group_by(player_key) |>
    filter(n_distinct(team_name) > 1) |>
    summarise(
      player_name = first(player_name),
      teams       = paste(sort(unique(team_name)), collapse = " / "),
      .groups     = "drop"
    )
  if (nrow(dup_players) > 0) {
    warning(sprintf(
      "Duplicate player(s) across multiple teams in proj_rosters (%d): %s",
      nrow(dup_players),
      paste(sprintf("%s [%s]", dup_players$player_name, dup_players$teams), collapse = "; ")
    ))
  }

  # 3b. Apply interactive depth-chart status / minute / position overrides (from 2027_Projected_Depth_Charts.xlsx)
  if (!is.null(depth_chart_overrides_df) && nrow(depth_chart_overrides_df) > 0) {
    dc_in <- depth_chart_overrides_df
    if (!("position" %in% names(dc_in)))  dc_in$position  <- NA_character_
    if (!("pos_group" %in% names(dc_in))) dc_in$pos_group <- NA_character_

    dc_ov <- dc_in |>
      mutate(
        team_name  = standardize_club_name(team_name),
        player_key = normalize_player_key(player_name),
        dc_pos     = if_else(is.na(position) | !nzchar(trimws(as.character(position))),
                             NA_character_, toupper(trimws(as.character(position)))),
        dc_grp_raw = if_else(is.na(pos_group) | !nzchar(trimws(as.character(pos_group))),
                             NA_character_, toupper(trimws(as.character(pos_group)))),
        dc_grp     = case_when(
          !is.na(dc_grp_raw) & dc_grp_raw %in% c("GK", "CB", "FB", "MID", "FWD") ~ dc_grp_raw,
          !is.na(dc_pos)                                                          ~ map_pos_to_group(dc_pos),
          TRUE                                                                    ~ NA_character_
        ),
        dc_role    = if_else(is.na(role) | !nzchar(trimws(as.character(role))), NA_character_, trimws(as.character(role))),
        dc_min     = suppressWarnings(as.numeric(min_override)),
        dc_min     = if_else(!is.na(dc_min) & dc_min >= 0, dc_min, NA_real_)
      ) |>
      filter(!is.na(dc_role) | !is.na(dc_min) | !is.na(dc_pos) | !is.na(dc_grp)) |>
      group_by(team_name, player_key) |>
      slice_tail(n = 1) |>
      ungroup() |>
      select(team_name, player_key, dc_pos, dc_grp, dc_role, dc_min)

    if (nrow(dc_ov) > 0) {
      matched_ov <- proj_rosters |>
        inner_join(dc_ov, by = c("team_name", "player_key"))
      if (nrow(matched_ov) > 0) {
        ov_desc <- pmap_chr(
          list(matched_ov$team_name, matched_ov$player_name, matched_ov$position,
               matched_ov$dc_pos, matched_ov$dc_role, matched_ov$dc_min),
          function(tm, pn, orig_ps, new_ps, rl, mn) {
            tag <- c(
              if (!is.na(new_ps) && new_ps != orig_ps) sprintf("%s->%s", orig_ps, new_ps) else NULL,
              if (!is.na(rl)) rl else NULL,
              if (!is.na(mn)) sprintf("min=%d", round(mn)) else NULL
            )
            sprintf("%s / %s [%s]", tm, pn, paste(tag, collapse = ", "))
          }
        )
        message(sprintf("  [Overrides] Applied %d depth-chart override(s): %s",
                        nrow(matched_ov), paste(ov_desc, collapse = "; ")))
      }

      proj_rosters <- proj_rosters |>
        left_join(dc_ov, by = c("team_name", "player_key")) |>
        mutate(
          position = coalesce(dc_pos, position),
          pos_group = case_when(
            !is.na(dc_grp) ~ dc_grp,
            !is.na(dc_pos) ~ map_pos_to_group(dc_pos),
            TRUE           ~ pos_group
          ),
          role = case_when(
            !is.na(dc_role) & tolower(dc_role) == "auto" ~ NA_character_,
            !is.na(dc_role)                              ~ dc_role,
            TRUE                                         ~ role
          ),
          min_override = coalesce(dc_min, min_override)
        ) |>
        select(-dc_pos, -dc_grp, -dc_role, -dc_min)
    }
  }

  # 4. Run matched-allocator counterfactual on unmodified prior-season rosters
  #    so net roster change & IncCF are strictly 0 when a club makes zero moves/overrides
  base_clubs <- sort(unique(base_rosters$team_name))
  prev_alloc_outputs <- map(base_clubs, function(cl) {
    res <- project_team_depth_chart(base_rosters |> filter(team_name == cl), params)
    res$depth_chart <- res$depth_chart |> mutate(team_name = cl)
    res$summary     <- res$summary |> mutate(team_name = cl)
    res
  })

  prev_alloc_summary <- map_dfr(prev_alloc_outputs, "summary") |>
    select(team_name, prev_alloc_O = squad_O, prev_alloc_D = squad_D)

  prev_alloc_mins <- map_dfr(prev_alloc_outputs, "depth_chart") |>
    filter(!startsWith(as.character(player_id), "REPL_")) |>
    group_by(team_name, player_id) |>
    summarise(prev_alloc_min = sum(proj_min, na.rm = TRUE), .groups = "drop")

  # 5. Run depth-chart minute allocation per club on projected post-moves rosters
  all_clubs <- sort(unique(proj_rosters$team_name))
  club_outputs <- map(all_clubs, function(cl) {
    res <- project_team_depth_chart(proj_rosters |> filter(team_name == cl), params)
    res$depth_chart <- res$depth_chart |> mutate(team_name = cl)
    res$summary     <- res$summary |> mutate(team_name = cl)
    res
  })

  raw_depth_charts <- map_dfr(club_outputs, "depth_chart")

  # Counterfactual Incremental g+ (IncCF): strictly from new signings, SEI returns
  # (prev_alloc_min = 0), and returning players with projected minute increases over
  # their unmodified prior-season matched-allocator baseline.
  inc_cf_by_team <- raw_depth_charts |>
    left_join(prev_alloc_mins, by = c("team_name", "player_id")) |>
    mutate(
      prev_alloc_min = coalesce(prev_alloc_min, 0),
      inc_min        = if_else(is_returning, pmax(0, proj_min - prev_alloc_min), proj_min)
    ) |>
    group_by(team_name) |>
    summarise(
      inc_cf_O = sum((inc_min / 96) * off_g96, na.rm = TRUE),
      inc_cf_D = sum((inc_min / 96) * def_g96, na.rm = TRUE),
      .groups  = "drop"
    )

  all_depth_charts <- raw_depth_charts |>
    left_join(prev_alloc_mins, by = c("team_name", "player_id")) |>
    mutate(
      prior_min_norm = coalesce(as.numeric(prior_min_norm), prior_team_min),
      prev_alloc_min = coalesce(as.numeric(prev_alloc_min), 0),
      min_override   = if ("min_override" %in% names(raw_depth_charts)) suppressWarnings(as.numeric(min_override)) else NA_real_
    ) |>
    select(team_name, pos_group, position, player_name, is_returning, prior_team_min,
           prior_min_norm, prev_alloc_min, proj_min, rating_g96, off_g96, def_g96,
           role, min_override, rating_source) |>
    arrange(team_name, factor(pos_group, levels = c("GK", "CB", "FB", "MID", "FWD")), desc(proj_min))

  team_proj <- map_dfr(club_outputs, "summary") |>
    left_join(prev_strength, by = "team_name") |>
    left_join(prev_alloc_summary, by = "team_name") |>
    left_join(inc_cf_by_team, by = "team_name") |>
    mutate(
      is_expansion       = is.na(prev_squad_O),
      inc_cf_O           = coalesce(inc_cf_O, 0),
      inc_cf_D           = coalesce(inc_cf_D, 0),
      # Counterfactual matched-allocator net roster change (strictly 0 if unchanged)
      net_O_goals        = if_else(is_expansion, squad_O, squad_O - coalesce(prev_alloc_O, prev_squad_O)),
      net_D_goals        = if_else(is_expansion, squad_D, squad_D - coalesce(prev_alloc_D, prev_squad_D)),
      pos_continuity_pct = if_else(
        !is_expansion & !is.na(prev_pos_denom) & prev_pos_denom > 1e-6,
        pmin(1.0, pmax(0.0, ret_pos_credit / prev_pos_denom)),
        raw_continuity_pct
      ),
      neg_continuity_pct = if_else(
        !is_expansion & !is.na(prev_neg_denom) & prev_neg_denom > 1e-6,
        pmin(1.0, pmax(0.0, ret_neg_credit / prev_neg_denom)),
        raw_continuity_pct
      )
    )

  # Zero-centered Talent-Anchor priors & Incremental (IncCF) Elo boosts across returning clubs
  anchor_O_val  <- params$anchor_O %||% 7.00
  anchor_D_val  <- params$anchor_D %||% 4.50
  elo_inc_O_val <- params$elo_per_inc_O %||% 2.50
  elo_inc_D_val <- params$elo_per_inc_D %||% 1.50

  ret_mask <- !team_proj$is_expansion
  m_sq_O   <- if (any(ret_mask)) mean(team_proj$squad_O[ret_mask],  na.rm = TRUE) else 0
  m_sq_D   <- if (any(ret_mask)) mean(team_proj$squad_D[ret_mask],  na.rm = TRUE) else 0
  m_inc_O  <- if (any(ret_mask)) mean(team_proj$inc_cf_O[ret_mask], na.rm = TRUE) else 0
  m_inc_D  <- if (any(ret_mask)) mean(team_proj$inc_cf_D[ret_mask], na.rm = TRUE) else 0
  if (is.na(m_sq_O))  m_sq_O  <- 0
  if (is.na(m_sq_D))  m_sq_D  <- 0
  if (is.na(m_inc_O)) m_inc_O <- 0
  if (is.na(m_inc_D)) m_inc_D <- 0

  team_proj <- team_proj |>
    mutate(
      prior_O_Elo = if_else(is_expansion, NA_real_, 1000 + anchor_O_val * (squad_O - m_sq_O)),
      prior_D_Elo = if_else(is_expansion, NA_real_, 1000 + anchor_D_val * (squad_D - m_sq_D)),
      inc_O_Elo   = if_else(is_expansion, 0, elo_inc_O_val * (inc_cf_O - m_inc_O)),
      inc_D_Elo   = if_else(is_expansion, 0, elo_inc_D_val * (inc_cf_D - m_inc_D)),
      # Expansion clubs keep 975 + exp_elo_per_squad * squad; returning clubs resolve
      # anchor_O_Elo / anchor_D_Elo / d_O_Elo / d_D_Elo inside apply_aligned_reversion().
      d_O_Elo     = if_else(is_expansion, params$exp_elo_per_squad * squad_O, inc_O_Elo),
      d_D_Elo     = if_else(is_expansion, params$exp_elo_per_squad * squad_D, inc_D_Elo)
    ) |>
    select(Team = team_name, is_expansion, continuity_pct, raw_continuity_pct,
           pos_continuity_pct, neg_continuity_pct, prev_pos_denom, prev_neg_denom,
           prev_squad_O, prev_squad_D, prev_alloc_O, prev_alloc_D,
           squad_O, squad_D, net_O_goals, net_D_goals, inc_cf_O, inc_cf_D,
           prior_O_Elo, prior_D_Elo, inc_O_Elo, inc_D_Elo, d_O_Elo, d_D_Elo)

  # Initial reversion fallback (raw continuity) until end-of-prior-season Elo resolves
  # Elo-aligned continuity via apply_aligned_reversion() inside compute_elo_ratings().
  team_proj <- apply_aligned_reversion(team_proj, end_prev_elo = NULL, params = params) |>
    arrange(desc(d_O_Elo + d_D_Elo))

  list(
    team_adjustments = team_proj,
    depth_charts     = all_depth_charts,
    applied_moves    = applied_log,
    player_ratings   = player_ratings,
    mv_bridge        = mv_bridge,
    params           = params
  )
}

# Resolve Elo-Aligned Talent Continuity, O/D Reversion Rates, and Talent-Anchor + IncCF
# effective Elo lifts once End-of-Prior-Season Elo is known:
#   - Clubs ending >= 1000 Elo use positive-talent retention (g+/96 > -0.025) so shedding
#     below-replacement players does not penalize them, while losing stars increases reversion.
#   - Clubs ending < 1000 Elo use sub-par/drag retention (g+/96 < +0.025) so dumping bad
#     players speeds up upward reversion toward 1000, while losing stars does not give a bounce.
#   - Reversion pulls End Elo toward the club's Talent-Anchor Prior (Prior_O_Elo / Prior_D_Elo)
#     rather than blindly toward 1000, eliminating double-counting of returning stars:
#       Pre_O = (1 - r_O) * End_O + r_O * Prior_O_Elo + Inc_O_Elo
#             = (1 - r_O) * End_O + r_O * 1000 + [r_O * (Prior_O_Elo - 1000) + Inc_O_Elo]
apply_aligned_reversion <- function(team_adj, end_prev_elo = NULL, params = OFFSEASON_DEFAULTS) {
  if (is.null(team_adj) || nrow(team_adj) == 0) return(team_adj)
  if (!all(c("pos_continuity_pct", "neg_continuity_pct", "raw_continuity_pct") %in% names(team_adj))) {
    return(team_adj)
  }

  df <- team_adj
  has_elo <- !is.null(end_prev_elo) && nrow(end_prev_elo) > 0 && "end_bElo" %in% names(end_prev_elo)

  if (has_elo) {
    elo_lk <- end_prev_elo |>
      mutate(Team = standardize_club_name(Team)) |>
      select(Team, .end_bElo = end_bElo) |>
      distinct(Team, .keep_all = TRUE)

    df <- df |>
      left_join(elo_lk, by = "Team") |>
      mutate(
        continuity_pct = case_when(
          is_expansion       ~ raw_continuity_pct,
          is.na(.end_bElo)   ~ raw_continuity_pct,
          .end_bElo >= 1000  ~ pos_continuity_pct,
          TRUE               ~ neg_continuity_pct
        )
      ) |>
      select(-.end_bElo)
  } else {
    df <- df |>
      mutate(continuity_pct = raw_continuity_pct)
  }

  mean_cont <- mean(df$continuity_pct[!df$is_expansion], na.rm = TRUE)
  if (is.na(mean_cont)) mean_cont <- 0.77

  base_rev_O <- params$base_reversion_O %||% params$base_reversion %||% 0.50
  base_rev_D <- params$base_reversion_D %||% params$base_reversion %||% 0.30
  c_slope    <- params$cont_slope %||% 0.75
  rev_min    <- params$rev_min %||% 0.10
  rev_max    <- params$rev_max %||% 0.65

  df <- df |>
    mutate(
      reversion_rate_O = if_else(
        is_expansion,
        NA_real_,
        pmin(rev_max, pmax(rev_min, base_rev_O + c_slope * (mean_cont - continuity_pct)))
      ),
      reversion_rate_D = if_else(
        is_expansion,
        NA_real_,
        pmin(rev_max, pmax(rev_min, base_rev_D + c_slope * (mean_cont - continuity_pct)))
      ),
      reversion_rate = if_else(
        is_expansion,
        NA_real_,
        0.5 * (reversion_rate_O + reversion_rate_D)
      )
    )

  # Reconcile Talent-Anchor lift + IncCF into d_O_Elo / d_D_Elo when prior columns are present
  if (all(c("prior_O_Elo", "prior_D_Elo", "inc_O_Elo", "inc_D_Elo") %in% names(df))) {
    df <- df |>
      mutate(
        anchor_O_Elo = if_else(is_expansion, 0, reversion_rate_O * (prior_O_Elo - 1000)),
        anchor_D_Elo = if_else(is_expansion, 0, reversion_rate_D * (prior_D_Elo - 1000)),
        d_O_Elo      = if_else(is_expansion, d_O_Elo, anchor_O_Elo + inc_O_Elo),
        d_D_Elo      = if_else(is_expansion, d_D_Elo, anchor_D_Elo + inc_D_Elo)
      )
  }

  df
}

# Export an inspectable 4-sheet workbook for preseason depth-chart auditing
export_offseason_workbook <- function(off_res, out_path, end_prev_elo = NULL) {
  team_sheet <- off_res$team_adjustments
  if (!is.null(end_prev_elo)) {
    team_sheet <- apply_aligned_reversion(team_sheet, end_prev_elo = end_prev_elo, params = off_res$params) |>
      left_join(end_prev_elo, by = "Team") |>
      mutate(
        .rev_O = coalesce(reversion_rate_O, reversion_rate),
        .rev_D = coalesce(reversion_rate_D, reversion_rate),
        proj_pre_bO = if_else(is_expansion, 975 + d_O_Elo, end_bO * (1 - .rev_O) + 1000 * .rev_O + d_O_Elo),
        proj_pre_bD = if_else(is_expansion, 975 + d_D_Elo, end_bD * (1 - .rev_D) + 1000 * .rev_D + d_D_Elo),
        proj_pre_bElo = 0.5 * (proj_pre_bO + proj_pre_bD)
      ) |>
      select(-.rev_O, -.rev_D) |>
      arrange(desc(proj_pre_bElo))
  }

  eff_O_mult <- (off_res$params$base_reversion_O %||% 0.50) * (off_res$params$anchor_O %||% 7.00) +
    (off_res$params$elo_per_inc_O %||% 2.50)
  eff_D_mult <- (off_res$params$base_reversion_D %||% 0.30) * (off_res$params$anchor_D %||% 4.50) +
    (off_res$params$elo_per_inc_D %||% 1.50)

  mv_ref <- tibble(
    Profile = c(
      "Global Superstar (500k EUR, 40 NT caps)",
      "Top WSL/Liga F Starter (250k EUR, 15 NT caps)",
      "Solid European Starter (120k EUR, 5 NT caps)",
      "Rotation / Mid-League Signing (60k EUR, 0 NT caps)",
      "Depth Signing (30k EUR, 0 NT caps)",
      "College Rookie Tier 1 (Blue-Chip / MAC Hermann)",
      "College Rookie Tier 2 (Power-4 Starter)",
      "College Rookie Tier 3 (Depth / Mid-Major)"
    ),
    Pred_g96 = c(
      predict_external_player_g96(500000, nt_caps = 40L, mv_bridge = off_res$mv_bridge, params = off_res$params),
      predict_external_player_g96(250000, nt_caps = 15L, mv_bridge = off_res$mv_bridge, params = off_res$params),
      predict_external_player_g96(120000, nt_caps =  5L, mv_bridge = off_res$mv_bridge, params = off_res$params),
      predict_external_player_g96( 60000, nt_caps =  0L, mv_bridge = off_res$mv_bridge, params = off_res$params),
      predict_external_player_g96( 30000, nt_caps =  0L, mv_bridge = off_res$mv_bridge, params = off_res$params),
      unname(off_res$params$rookie_tier_g96["1"]),
      unname(off_res$params$rookie_tier_g96["2"]),
      unname(off_res$params$rookie_tier_g96["3"])
    )
  ) |>
    mutate(
      Season_g_at_2200m  = round(Pred_g96 * (2200 / 96), 2),
      Est_FWD_Off_Elo    = round(Season_g_at_2200m * 0.85 * eff_O_mult, 1),
      Est_CB_Def_Elo     = round(Season_g_at_2200m * 0.75 * eff_D_mult, 1)
    )

  sheets <- list(
    Team_Summary  = team_sheet,
    Depth_Charts  = off_res$depth_charts,
    Applied_Moves = if (nrow(off_res$applied_moves) > 0) off_res$applied_moves else tibble(Note = "No moves applied"),
    MV_Bridge_Ref = mv_ref
  )
  write.xlsx(sheets, out_path)
  message(sprintf("      Exported offseason depth-chart workbook: %s", out_path))
}
