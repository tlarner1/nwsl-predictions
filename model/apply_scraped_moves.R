#!/usr/bin/env Rscript
# ==============================================================================
# Safe, Idempotent Offseason Moves Updater (2027_offseason_moves.xlsx + .csv)
# ==============================================================================
# Merges verified scraped NWSL transactions (JSON) into the existing Excel
# tracker without ever clobbering manual Google Sheets edits (role, min_override,
# notes). Preserves the `Guide` tab, header styles, column widths, and dropdown
# data validations.
#
# Usage:
#   Rscript apply_scraped_moves.R --json=scraped_moves.json [--xlsx=2027_offseason_moves.xlsx]
#
# Each JSON object in the array may contain:
#   action             : "UPSERT" (default) or "REMOVE_DEPARTURE" (for re-signings)
#   player_name        : required
#   move_type          : NWSL_TRANSFER | INTL_TRANSFER | COLLEGE | DEPARTURE |
#                        SEI_RETURN | SEI_OUT | LOAN_IN | LOAN_OUT | ROLE_OVERRIDE
#   from_team          : canonical or alias club name (for departures/transfers/loans out)
#   to_team            : canonical or alias club name (for incoming/transfers/role overrides)
#   position           : GK | CB | FB | DM | CM | AM | W | ST (auto-filled from ASA if known)
#   soccerdonna_mv_eur : optional numeric EUR (INTL_TRANSFER)
#   transfer_fee_usd   : optional numeric USD (INTL_TRANSFER)
#   age                : optional numeric
#   nt_caps            : optional integer
#   league_tier        : optional integer (1..3)
#   rookie_tier        : optional integer (1..3, COLLEGE)
#   role               : optional Starter | Rotation | Split | Backup | SEI
#   min_override       : optional numeric 0..2700
#   notes              : source / date / contract details
# ==============================================================================

suppressPackageStartupMessages({
  library(tidyverse)
  library(jsonlite)
  library(readxl)
  library(openxlsx)
})

get_script_dir <- function() {
  cmd_args <- commandArgs(trailingOnly = FALSE)
  file_arg <- grep("^--file=", cmd_args, value = TRUE)
  if (length(file_arg) > 0) dirname(normalizePath(sub("^--file=", "", file_arg[1]), mustWork = FALSE)) else getwd()
}

SCRIPT_DIR <- get_script_dir()
source(file.path(SCRIPT_DIR, "nwsl_offseason_module.R"), local = FALSE)

VALID_CLUBS <- c(
  "Angel City FC", "Bay FC", "Boston Legacy FC", "Chicago Stars FC",
  "Denver Summit FC", "Houston Dash", "Kansas City Current", "NJ/NY Gotham FC",
  "North Carolina Courage", "Orlando Pride", "Portland Thorns FC",
  "Racing Louisville FC", "San Diego Wave FC", "Seattle Reign FC",
  "Utah Royals FC", "Washington Spirit"
)

VALID_MOVE_TYPES <- c(
  "NWSL_TRANSFER", "INTL_TRANSFER", "COLLEGE", "DEPARTURE",
  "SEI_RETURN", "SEI_OUT", "LOAN_IN", "LOAN_OUT", "ROLE_OVERRIDE"
)

VALID_POSITIONS <- c("GK", "CB", "FB", "DM", "CM", "AM", "W", "ST")
VALID_ROLES     <- c("Starter", "Rotation", "Split", "Backup", "SEI")

EXPECTED_COLS <- c(
  "move_date", "player_name", "move_type", "from_team", "to_team", "position",
  "soccerdonna_mv_eur", "transfer_fee_usd", "age", "nt_caps",
  "league_tier", "rookie_tier", "role", "min_override", "notes"
)

clean_str <- function(x) {
  if (is.null(x) || length(x) == 0 || is.na(x)) return(NA_character_)
  s <- trimws(as.character(x))
  if (!nzchar(s) || tolower(s) %in% c("na", "null", "none")) NA_character_ else s
}

clean_num <- function(x) {
  if (is.null(x) || length(x) == 0 || is.na(x)) return(NA_real_)
  suppressWarnings(as.numeric(x))
}

clean_date <- function(x) {
  if (is.null(x) || length(x) == 0 || is.na(x)) return(NA_character_)
  if (inherits(x, "Date")) return(format(x, "%Y-%m-%d"))
  if (inherits(x, "POSIXt")) return(format(as.Date(x), "%Y-%m-%d"))
  s <- clean_str(x)
  if (is.na(s)) return(NA_character_)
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

extract_date_from_notes <- function(x) {
  s <- clean_str(x)
  if (is.na(s)) return(NA_character_)
  if (grepl("^\\d{4}-\\d{2}-\\d{2}\\s*\\|", s)) {
    return(clean_date(sub("^(\\d{4}-\\d{2}-\\d{2})\\s*\\|.*$", "\\1", s)))
  }
  NA_character_
}

clean_club <- function(x) {
  s <- clean_str(x)
  if (is.na(s)) return(NA_character_)
  std <- standardize_club_name(s)
  # Extra common web aliases
  extra_map <- c(
    "Angel City"                = "Angel City FC",
    "Bay"                       = "Bay FC",
    "Boston"                    = "Boston Legacy FC",
    "Boston Legacy"             = "Boston Legacy FC",
    "Chicago"                   = "Chicago Stars FC",
    "Chicago Stars"             = "Chicago Stars FC",
    "Denver"                    = "Denver Summit FC",
    "Denver Summit"             = "Denver Summit FC",
    "Houston Dash"              = "Houston Dash",
    "KC Current"                = "Kansas City Current",
    "Kansas City"               = "Kansas City Current",
    "Gotham"                    = "NJ/NY Gotham FC",
    "Gotham FC"                 = "NJ/NY Gotham FC",
    "NJ/NY Gotham FC"           = "NJ/NY Gotham FC",
    "North Carolina"            = "North Carolina Courage",
    "NC Courage"                = "North Carolina Courage",
    "Orlando Pride"             = "Orlando Pride",
    "Portland"                  = "Portland Thorns FC",
    "Portland Thorns"           = "Portland Thorns FC",
    "Louisville"                = "Racing Louisville FC",
    "Racing Louisville"         = "Racing Louisville FC",
    "San Diego"                 = "San Diego Wave FC",
    "San Diego Wave"            = "San Diego Wave FC",
    "Seattle"                   = "Seattle Reign FC",
    "Seattle Reign"             = "Seattle Reign FC",
    "Utah"                      = "Utah Royals FC",
    "Utah Royals"               = "Utah Royals FC",
    "Washington Spirit"         = "Washington Spirit"
  )
  if (std %in% VALID_CLUBS) return(std)
  if (std %in% names(extra_map)) return(unname(extra_map[std]))
  NA_character_
}

normalize_pos <- function(x) {
  s <- clean_str(x)
  if (is.na(s)) return(NA_character_)
  u <- toupper(s)
  pos_map <- c(
    "GK" = "GK", "GOALKEEPER" = "GK",
    "CB" = "CB", "CENTER BACK" = "CB", "CENTRE BACK" = "CB", "DF" = "CB", "DEFENDER" = "CB",
    "FB" = "FB", "LB" = "FB", "RB" = "FB", "WB" = "FB", "LWB" = "FB", "RWB" = "FB", "FULLBACK" = "FB", "OUTSIDE BACK" = "FB",
    "DM" = "DM", "CDM" = "DM", "DEFENSIVE MIDFIELDER" = "DM",
    "CM" = "CM", "MF" = "CM", "MID" = "CM", "MIDFIELDER" = "CM",
    "AM" = "AM", "CAM" = "AM", "ATTACKING MIDFIELDER" = "AM",
    "W"  = "W",  "LW" = "W",  "RW" = "W",  "WINGER" = "W",
    "ST" = "ST", "FW" = "ST", "FWD" = "ST", "CF" = "ST", "FORWARD" = "ST", "STRIKER" = "ST"
  )
  if (u %in% VALID_POSITIONS) return(u)
  if (u %in% names(pos_map)) return(unname(pos_map[u]))
  NA_character_
}

build_asa_player_lookup <- function(cache_dir) {
  asa_pack <- tryCatch(
    fetch_asa_season_player_stats(2024:2026, cache_dir = cache_dir),
    error = function(e) NULL
  )
  if (is.null(asa_pack) || nrow(asa_pack$stats) == 0) {
    return(tibble(player_key = character(), asa_name = character(), asa_pos = character(),
                  last_season = integer(), last_team = character(), last_min = numeric()))
  }
  asa_pack$stats |>
    group_by(player_id, player_name, season, team_name) |>
    summarise(
      pos = position[which.max(minutes_played)],
      mins = sum(minutes_played),
      .groups = "drop"
    ) |>
    arrange(desc(season), desc(mins)) |>
    mutate(player_key = normalize_player_key(player_name)) |>
    group_by(player_key) |>
    slice_head(n = 1) |>
    ungroup() |>
    transmute(
      player_key  = player_key,
      asa_name    = player_name,
      asa_pos     = pos,
      last_season = season,
      last_team   = team_name,
      last_min    = mins
    )
}

write_styled_moves_xlsx <- function(moves_df, guide_df, out_xlsx) {
  wb <- createWorkbook()
  addWorksheet(wb, "Moves")
  addWorksheet(wb, "Guide")

  # Write Moves
  writeData(wb, "Moves", moves_df, startRow = 1, startCol = 1, keepNA = FALSE)
  hdr_style <- createStyle(
    fontName = "Calibri", fontSize = 11, fontColour = "#FFFFFF",
    fgFill = "#1B365D", textDecoration = "bold", halign = "center",
    border = "Bottom", borderColour = "#000000"
  )
  addStyle(wb, "Moves", hdr_style, rows = 1, cols = seq_len(ncol(moves_df)), gridExpand = TRUE)
  freezePane(wb, "Moves", firstRow = TRUE)

  col_widths <- c(13, 22, 16, 24, 24, 10, 18, 17, 7, 9, 12, 12, 12, 14, 48)
  setColWidths(wb, "Moves", cols = seq_len(ncol(moves_df)), widths = col_widths)

  # Data validations on Moves rows 2..400
  col_move <- match("move_type", EXPECTED_COLS)
  col_pos  <- match("position", EXPECTED_COLS)
  col_role <- match("role", EXPECTED_COLS)
  dataValidation(wb, "Moves", cols = col_move, rows = 2:400, type = "list",
                 value = paste0('"', paste(VALID_MOVE_TYPES, collapse = ","), '"'))
  dataValidation(wb, "Moves", cols = col_pos, rows = 2:400, type = "list",
                 value = paste0('"', paste(VALID_POSITIONS, collapse = ","), '"'))
  dataValidation(wb, "Moves", cols = col_role, rows = 2:400, type = "list",
                 value = paste0('"', paste(VALID_ROLES, collapse = ","), '"'))

  if (ncol(guide_df) >= 3 && !any(tolower(trimws(as.character(guide_df[[1]]))) == "move_date", na.rm = TRUE)) {
    guide_row <- tibble(
      Column = "move_date",
      Required_For = "Recommended for all rows",
      Allowed_Values_or_Examples = "ISO date YYYY-MM-DD of official announcement or roster update (e.g., 2026-12-09)"
    )
    names(guide_row) <- names(guide_df)[1:3]
    guide_df <- bind_rows(guide_row, guide_df)
  }

  # Write Guide
  writeData(wb, "Guide", guide_df, startRow = 1, startCol = 1, keepNA = FALSE)
  addStyle(wb, "Guide", hdr_style, rows = 1, cols = seq_len(ncol(guide_df)), gridExpand = TRUE)
  freezePane(wb, "Guide", firstRow = TRUE)
  setColWidths(wb, "Guide", cols = seq_len(ncol(guide_df)), widths = c(22, 34, 72))

  saveWorkbook(wb, out_xlsx, overwrite = TRUE)
}

main <- function() {
  args <- commandArgs(trailingOnly = TRUE)
  json_path <- NULL
  xlsx_path <- file.path(SCRIPT_DIR, "2027_offseason_moves.xlsx")
  csv_path  <- file.path(SCRIPT_DIR, "2027_offseason_moves.csv")

  for (a in args) {
    if (startsWith(a, "--json=")) json_path <- sub("^--json=", "", a)
    if (startsWith(a, "--xlsx=")) xlsx_path <- sub("^--xlsx=", "", a)
    if (startsWith(a, "--csv="))  csv_path  <- sub("^--csv=",  "", a)
  }

  if (is.null(json_path) || !file.exists(json_path)) {
    stop("Must provide --json=<path_to_scraped_moves.json>")
  }
  if (!file.exists(xlsx_path)) {
    stop(sprintf("Existing workbook not found: %s", xlsx_path))
  }

  # Read existing workbook (Moves + Guide)
  existing_raw <- read_excel(xlsx_path, sheet = "Moves", col_types = "text")
  guide_df     <- read_excel(xlsx_path, sheet = "Guide")

  # Ensure all expected columns exist with proper types
  for (col in EXPECTED_COLS) {
    if (!(col %in% names(existing_raw))) existing_raw[[col]] <- NA_character_
  }
  existing <- existing_raw |>
    select(all_of(EXPECTED_COLS)) |>
    filter(!is.na(player_name), nzchar(trimws(player_name))) |>
    mutate(
      player_name        = trimws(player_name),
      move_type          = toupper(trimws(move_type)),
      from_team          = map_chr(from_team, clean_club),
      to_team            = map_chr(to_team, clean_club),
      position           = map_chr(position, normalize_pos),
      soccerdonna_mv_eur = suppressWarnings(as.numeric(soccerdonna_mv_eur)),
      transfer_fee_usd   = suppressWarnings(as.numeric(transfer_fee_usd)),
      age                = suppressWarnings(as.numeric(age)),
      nt_caps            = suppressWarnings(as.integer(nt_caps)),
      league_tier        = suppressWarnings(as.integer(league_tier)),
      rookie_tier        = suppressWarnings(as.integer(rookie_tier)),
      role               = map_chr(role, clean_str),
      min_override       = suppressWarnings(as.numeric(min_override)),
      notes              = map_chr(notes, clean_str),
      move_date          = coalesce(map_chr(move_date, clean_date), map_chr(notes, extract_date_from_notes))
    )

  # Load ASA lookup for exact spelling + position verification
  asa_lkp <- build_asa_player_lookup(file.path(SCRIPT_DIR, "cache"))

  # Read candidate scraped moves
  candidates <- fromJSON(json_path, simplifyVector = FALSE)
  if (length(candidates) == 0) {
    message("NO_CHANGES: 0 candidate moves in JSON.")
    quit(status = 0)
  }

  added_log    <- character()
  upgraded_log <- character()
  removed_log  <- character()
  skipped_log  <- character()
  rejected_log <- character()

  for (item in candidates) {
    act <- toupper(coalesce(clean_str(item$action), "UPSERT"))
    pname_raw <- clean_str(item$player_name)
    if (is.na(pname_raw)) {
      rejected_log <- c(rejected_log, "Missing player_name")
      next
    }

    pkey <- normalize_player_key(pname_raw)
    asa_hit <- asa_lkp |> filter(player_key == pkey) |> slice_head(n = 1)
    pname <- if (nrow(asa_hit) == 1) asa_hit$asa_name[1] else pname_raw

    f_team <- clean_club(item$from_team)
    t_team <- clean_club(item$to_team)

    # Handle re-signings that cancel a previous DEPARTURE
    if (act == "REMOVE_DEPARTURE") {
      target_team <- coalesce(f_team, t_team)
      hit_idx <- which(
        normalize_player_key(existing$player_name) == pkey &
        existing$move_type == "DEPARTURE" &
        (is.na(target_team) | existing$from_team == target_team)
      )
      if (length(hit_idx) > 0) {
        existing <- existing[-hit_idx, , drop = FALSE]
        removed_log <- c(removed_log, sprintf("%s (re-signed with %s; removed DEPARTURE)", pname, coalesce(target_team, "?")))
      } else {
        skipped_log <- c(skipped_log, sprintf("%s (REMOVE_DEPARTURE: not listed as departing)", pname))
      }
      next
    }

    mtype <- toupper(coalesce(clean_str(item$move_type), ""))
    if (!(mtype %in% VALID_MOVE_TYPES)) {
      rejected_log <- c(rejected_log, sprintf("%s: invalid move_type '%s'", pname, mtype))
      next
    }

    # Auto-fill from_team from ASA 2026 if missing on NWSL_TRANSFER / DEPARTURE / SEI_OUT / LOAN_OUT
    if (is.na(f_team) && mtype %in% c("NWSL_TRANSFER", "DEPARTURE", "SEI_OUT", "LOAN_OUT") &&
        nrow(asa_hit) == 1 && asa_hit$last_season[1] == 2026L) {
      f_team <- asa_hit$last_team[1]
    }

    # Validate required team fields per move_type
    if (mtype %in% c("DEPARTURE", "SEI_OUT", "LOAN_OUT") && is.na(f_team)) {
      rejected_log <- c(rejected_log, sprintf("%s (%s): missing valid from_team", pname, mtype))
      next
    }
    if (mtype %in% c("NWSL_TRANSFER") && (is.na(f_team) || is.na(t_team))) {
      rejected_log <- c(rejected_log, sprintf("%s (NWSL_TRANSFER): requires both valid from_team & to_team", pname))
      next
    }
    if (mtype %in% c("INTL_TRANSFER", "COLLEGE", "SEI_RETURN", "LOAN_IN", "ROLE_OVERRIDE") && is.na(t_team)) {
      rejected_log <- c(rejected_log, sprintf("%s (%s): missing valid to_team", pname, mtype))
      next
    }

    # Position: prefer ASA exact position if player is in ASA; else normalized input
    pos <- if (nrow(asa_hit) == 1 && !is.na(asa_hit$asa_pos[1])) {
      asa_hit$asa_pos[1]
    } else {
      normalize_pos(item$position)
    }
    if (is.na(pos)) pos <- "CM"

    mv_eur   <- clean_num(item$soccerdonna_mv_eur)
    fee_usd  <- clean_num(item$transfer_fee_usd)
    age_val  <- clean_num(item$age)
    caps_val <- suppressWarnings(as.integer(clean_num(item$nt_caps)))
    lt_val   <- suppressWarnings(as.integer(clean_num(item$league_tier)))
    rt_val   <- suppressWarnings(as.integer(clean_num(item$rookie_tier)))
    role_val <- clean_str(item$role)
    if (!is.na(role_val) && !(role_val %in% VALID_ROLES)) role_val <- NA_character_
    min_ovr  <- clean_num(item$min_override)
    notes_v  <- clean_str(item$notes)
    move_dt  <- coalesce(clean_date(item$move_date), extract_date_from_notes(notes_v))

    ex_keys <- normalize_player_key(existing$player_name)

    # Check exact duplicate
    dup_idx <- which(
      ex_keys == pkey &
      existing$move_type == mtype &
      ((is.na(existing$from_team) & is.na(f_team)) | (!is.na(existing$from_team) & !is.na(f_team) & existing$from_team == f_team)) &
      ((is.na(existing$to_team)   & is.na(t_team)) | (!is.na(existing$to_team)   & !is.na(t_team) & existing$to_team == t_team))
    )
    if (length(dup_idx) > 0) {
      skipped_log <- c(skipped_log, sprintf("%s (%s %s -> %s): already present", pname, mtype, coalesce(f_team, "-"), coalesce(t_team, "-")))
      next
    }

    # Check upgrade: existing DEPARTURE from same club -> now signed via NWSL_TRANSFER
    if (mtype == "NWSL_TRANSFER") {
      dep_idx <- which(ex_keys == pkey & existing$move_type == "DEPARTURE" & existing$from_team == f_team)
      if (length(dep_idx) > 0) {
        idx <- dep_idx[1]
        existing$move_type[idx] <- "NWSL_TRANSFER"
        existing$to_team[idx]   <- t_team
        existing$move_date[idx] <- coalesce(move_dt, existing$move_date[idx])
        if (is.na(existing$position[idx])) existing$position[idx] <- pos
        if (!is.na(notes_v)) existing$notes[idx] <- notes_v
        upgraded_log <- c(upgraded_log, sprintf("%s: upgraded DEPARTURE (%s) -> NWSL_TRANSFER (%s -> %s)", pname, f_team, f_team, t_team))
        next
      }
    }

    # If a player already has NWSL_TRANSFER leaving f_team, ignore a later redundant DEPARTURE from f_team
    if (mtype == "DEPARTURE") {
      tr_idx <- which(ex_keys == pkey & existing$move_type == "NWSL_TRANSFER" & existing$from_team == f_team)
      if (length(tr_idx) > 0) {
        skipped_log <- c(skipped_log, sprintf("%s (DEPARTURE %s): already recorded as NWSL_TRANSFER -> %s", pname, f_team, existing$to_team[tr_idx[1]]))
        next
      }
    }

    # Append new row
    new_row <- tibble(
      move_date          = move_dt,
      player_name        = pname,
      move_type          = mtype,
      from_team          = f_team,
      to_team            = t_team,
      position           = pos,
      soccerdonna_mv_eur = mv_eur,
      transfer_fee_usd   = fee_usd,
      age                = age_val,
      nt_caps            = caps_val,
      league_tier        = lt_val,
      rookie_tier        = rt_val,
      role               = role_val,
      min_override       = min_ovr,
      notes              = notes_v
    )
    existing <- bind_rows(existing, new_row)
    added_log <- c(added_log, sprintf("%s (%s | %s -> %s | %s)", pname, mtype, coalesce(f_team, "-"), coalesce(t_team, "-"), pos))
  }

  n_changes <- length(added_log) + length(upgraded_log) + length(removed_log)
  if (n_changes > 0) {
    # Sort cleanly: incoming transfers/signings first, then departures, grouped by club
    move_order <- c("NWSL_TRANSFER", "INTL_TRANSFER", "COLLEGE", "SEI_RETURN", "LOAN_IN", "ROLE_OVERRIDE", "LOAN_OUT", "SEI_OUT", "DEPARTURE")
    existing <- existing |>
      arrange(factor(move_type, levels = move_order), coalesce(to_team, from_team), player_name)

    write_styled_moves_xlsx(existing, guide_df, xlsx_path)
    write_csv(existing, csv_path, na = "")
  }

  cat(sprintf("CHANGES=%d | ADDED=%d | UPGRADED=%d | REMOVED=%d | SKIPPED=%d | REJECTED=%d | TOTAL_ROWS=%d\n",
              n_changes, length(added_log), length(upgraded_log), length(removed_log),
              length(skipped_log), length(rejected_log), nrow(existing)))
  if (length(added_log) > 0)    { cat("\n--- ADDED ---\n");    cat(paste0("  + ", added_log), sep = "\n") }
  if (length(upgraded_log) > 0) { cat("\n--- UPGRADED ---\n"); cat(paste0("  ^ ", upgraded_log), sep = "\n") }
  if (length(removed_log) > 0)  { cat("\n--- REMOVED ---\n");  cat(paste0("  - ", removed_log), sep = "\n") }
  if (length(rejected_log) > 0) { cat("\n--- REJECTED ---\n"); cat(paste0("  ! ", rejected_log), sep = "\n") }
}

main()
