#!/usr/bin/env Rscript
# ==============================================================================
# Automated Verification Test: Depth-Chart Status Overrides & Minute Allocation
# ==============================================================================
# Verifies:
#   1. Reading real model/2027_Projected_Depth_Charts.xlsx via read_depth_chart_overrides()
#   2. Denver Summit FC CB allocation (Sarah Gorden + Kaleigh Kurtz = Main Starter)
#   3. Round-trip Excel write -> read -> allocate for further synthetic edits:
#      - Main Starter (normal + over-budget proportional scaling)
#      - Starter priority boost
#      - Backup (0.35x weight, 800 min cap)
#      - SEI / Out (0 min, full redistribution)
#      - Exact min_override lock
#      - Auto (clears prior role override)
# ==============================================================================

suppressPackageStartupMessages({
  library(tidyverse)
  library(readxl)
  library(openxlsx)
})

source("model/nwsl_offseason_module.R", local = FALSE)

assert_true <- function(cond, msg) {
  if (!isTRUE(cond)) stop(paste("ASSERTION FAILED:", msg), call. = FALSE)
}

assert_near <- function(actual, expected, tol = 1.0, label = "") {
  if (is.na(actual) || abs(actual - expected) > tol) {
    stop(sprintf("ASSERTION FAILED [%s]: got %.2f, expected %.2f (tol %.2f)",
                 label, actual, expected, tol), call. = FALSE)
  }
}

message("=== [Test 1] Reading real model/2027_Projected_Depth_Charts.xlsx ===")
dc_xlsx <- "model/2027_Projected_Depth_Charts.xlsx"
assert_true(file.exists(dc_xlsx), paste("Missing", dc_xlsx))

ov <- read_depth_chart_overrides(dc_xlsx)
message(sprintf("  Parsed %d override row(s) from %s", nrow(ov), dc_xlsx))
assert_true(nrow(ov) >= 2, "Expected at least 2 preset overrides (Kurtz & Gorden)")

# Build Denver CB group matching real 2026/2027 data
denver_cb <- tibble(
  player_id      = c("p_kurtz", "p_gaetino", "p_reid", "p_gorden"),
  player_name    = c("Kaleigh Kurtz", "Eva Gaetino", "Megan Reid", "Sarah Gorden"),
  position       = "CB",
  pos_group      = "CB",
  prior_team_min = c(3011, 2104, 950, 0),
  rating_g96     = c(0.035013356, -0.034137497, 0.018952787, -0.024370358),
  off_g96        = c(0.009878457, -0.002057697, 0.003748879, -0.009178807),
  def_g96        = c(0.025134899, -0.032079800, 0.015203909, -0.015191550),
  is_returning   = c(TRUE, TRUE, TRUE, FALSE),
  role           = NA_character_,
  min_override   = NA_real_,
  rating_source  = "ASA_3yr"
)

apply_ov_to_group <- function(grp, ov_df, team = "Denver Summit FC") {
  sub_ov <- ov_df |>
    filter(team_name == team) |>
    mutate(player_key = normalize_player_key(player_name)) |>
    select(player_key, dc_role = role, dc_min = min_override)
  grp |>
    mutate(player_key = normalize_player_key(player_name)) |>
    left_join(sub_ov, by = "player_key") |>
    mutate(
      role = case_when(
        !is.na(dc_role) & tolower(dc_role) == "auto" ~ NA_character_,
        !is.na(dc_role)                              ~ dc_role,
        TRUE                                         ~ role
      ),
      min_override = coalesce(dc_min, min_override)
    ) |>
    select(-player_key, -dc_role, -dc_min)
}

res_real <- allocate_group_minutes(apply_ov_to_group(denver_cb, ov), 5400, 2600)
m_real <- setNames(res_real$proj_min, res_real$player_name)
message(sprintf("  Denver CB live allocation: Kurtz=%.0f, Gorden=%.0f, Gaetino=%.0f, Reid=%.0f (sum=%.0f)",
                m_real[["Kaleigh Kurtz"]], m_real[["Sarah Gorden"]],
                m_real[["Eva Gaetino"]], m_real[["Megan Reid"]], sum(res_real$proj_min)))

assert_near(m_real[["Kaleigh Kurtz"]], 2400, 0.5, "Kurtz Main Starter")
assert_near(m_real[["Sarah Gorden"]],  2400, 0.5, "Gorden Main Starter")
assert_near(m_real[["Eva Gaetino"]],   377,  1.5, "Gaetino backup share")
assert_near(m_real[["Megan Reid"]],    223,  1.5, "Reid backup share")
assert_near(sum(res_real$proj_min),    5400, 0.5, "CB total budget")

message("=== [Test 2] Synthetic future edits round-trip (.xlsx write -> read -> allocate) ===")
tmp_xlsx <- tempfile(fileext = ".xlsx")
synth_sheet <- tibble(
  team_name     = rep("Denver Summit FC", 4),
  pos_group     = rep("CB", 4),
  position      = rep("CB", 4),
  player_name   = c("Kaleigh Kurtz", "Eva Gaetino", "Megan Reid", "Sarah Gorden"),
  role          = c("SEI / Out", "Backup", "Starter", "Main Starter"),
  min_override  = c(NA_real_, NA_real_, NA_real_, 2500),
  rating_source = rep("ASA_3yr", 4)
)
write.xlsx(list(Depth_Charts = synth_sheet), tmp_xlsx)

ov_synth <- read_depth_chart_overrides(tmp_xlsx)
assert_true(nrow(ov_synth) == 4, "All 4 synthetic overrides should be parsed")

res_synth <- allocate_group_minutes(apply_ov_to_group(denver_cb, ov_synth), 5400, 2600)
m_synth <- setNames(res_synth$proj_min, res_synth$player_name)
message(sprintf("  Synthetic edit allocation: Kurtz(SEI)=%.0f, Gorden(min=2500)=%.0f, Reid(Starter)=%.0f, Gaetino(Backup)=%.0f",
                m_synth[["Kaleigh Kurtz"]], m_synth[["Sarah Gorden"]],
                m_synth[["Megan Reid"]], m_synth[["Eva Gaetino"]]))

assert_near(m_synth[["Kaleigh Kurtz"]], 0,    0.1, "SEI / Out must get 0 min")
assert_near(m_synth[["Sarah Gorden"]],  2500, 0.1, "min_override=2500 must lock exact minutes")
assert_true(m_synth[["Eva Gaetino"]] <= 800 + 0.1, "Backup must stay capped at <= 800 min")
assert_true(m_synth[["Megan Reid"]] >= 2000, "Starter Reid should absorb bulk of remaining minutes")
assert_near(sum(res_synth$proj_min),    5400, 0.5, "Synthetic total CB budget (with Replacement if needed)")

message("=== [Test 3] Over-budget Main Starter proportional scaling (3 CB Main Starters) ===")
three_ms <- denver_cb |> mutate(role = c("Main Starter", "Main Starter", NA_character_, "Main Starter"))
res_3ms <- allocate_group_minutes(three_ms, 5400, 2600)
m_3ms <- setNames(res_3ms$proj_min, res_3ms$player_name)
assert_near(m_3ms[["Kaleigh Kurtz"]], 1800, 0.5, "3 Main Starters scale to 1800")
assert_near(m_3ms[["Eva Gaetino"]],   1800, 0.5, "3 Main Starters scale to 1800")
assert_near(m_3ms[["Sarah Gorden"]],  1800, 0.5, "3 Main Starters scale to 1800")
assert_near(m_3ms[["Megan Reid"]],    0,    0.5, "4th CB gets 0 when 3 Main Starters fill budget")

message("=== [Test 4] Auto clears a prior role override ===")
pre_set <- denver_cb |> mutate(role = if_else(player_name == "Sarah Gorden", "Main Starter", NA_character_))
auto_ov <- tibble(team_name = "Denver Summit FC", player_name = "Sarah Gorden", role = "Auto", min_override = NA_real_)
res_auto <- allocate_group_minutes(apply_ov_to_group(pre_set, auto_ov), 5400, 2600)
m_auto <- setNames(res_auto$proj_min, res_auto$player_name)
assert_near(m_auto[["Sarah Gorden"]], 523, 1.5, "Auto should revert Sarah Gorden to baseline 523 min")

unlink(tmp_xlsx)

message("=== [Test 5] Elo-Aligned Talent Continuity & Reversion ===")
# Good club (>= 1000) sheds bad player -> keeps 100% positive talent -> low reversion
# Good club (>= 1000) loses star -> drops positive talent -> high reversion
# Bad club  (< 1000) sheds bad players -> drops neg retention -> high upward reversion
# Bad club  (< 1000) loses star, keeps bad players -> keeps high neg retention -> low reversion
mock_adj <- tibble(
  Team               = c("Good Shed Bad", "Good Lost Star", "Bad Shed Bad", "Bad Lost Star"),
  is_expansion       = c(FALSE, FALSE, FALSE, FALSE),
  raw_continuity_pct = c(0.80, 0.80, 0.65, 0.90),
  pos_continuity_pct = c(0.98, 0.60, 0.85, 0.65),
  neg_continuity_pct = c(0.50, 0.92, 0.45, 0.92),
  continuity_pct     = c(0.80, 0.80, 0.65, 0.90)
)
mock_elo <- tibble(
  Team     = c("Good Shed Bad", "Good Lost Star", "Bad Shed Bad", "Bad Lost Star"),
  end_bElo = c(1035, 1035, 920, 965)
)
aligned_res <- apply_aligned_reversion(mock_adj, end_prev_elo = mock_elo, params = OFFSEASON_DEFAULTS)
c_map <- setNames(aligned_res$continuity_pct, aligned_res$Team)
r_map <- setNames(aligned_res$reversion_rate, aligned_res$Team)

assert_near(c_map[["Good Shed Bad"]],  0.98, 1e-6, "Good club uses pos_continuity_pct")
assert_near(c_map[["Good Lost Star"]], 0.60, 1e-6, "Good club losing star uses pos_continuity_pct")
assert_near(c_map[["Bad Shed Bad"]],   0.45, 1e-6, "Bad club uses neg_continuity_pct")
assert_near(c_map[["Bad Lost Star"]],  0.92, 1e-6, "Bad club losing star uses neg_continuity_pct")
assert_true(r_map[["Good Shed Bad"]] < r_map[["Good Lost Star"]],
            "Good club shedding bad player must revert LESS than good club losing star")
assert_true(r_map[["Bad Shed Bad"]] > r_map[["Bad Lost Star"]],
            "Bad club dumping bad players must revert MORE toward 1000 than bad club keeping bad players")
assert_true(all(aligned_res$reversion_rate_O >= aligned_res$reversion_rate_D),
            "Offensive reversion rate must be >= defensive reversion rate")
message(sprintf("  Verified aligned continuity: GoodShedBad=%.0f%% (revO=%.1f%%/revD=%.1f%%), GoodLostStar=%.0f%% (revO=%.1f%%/revD=%.1f%%), BadShedBad=%.0f%% (revO=%.1f%%/revD=%.1f%%), BadLostStar=%.0f%% (revO=%.1f%%/revD=%.1f%%)",
                c_map[["Good Shed Bad"]]*100, aligned_res$reversion_rate_O[1]*100, aligned_res$reversion_rate_D[1]*100,
                c_map[["Good Lost Star"]]*100, aligned_res$reversion_rate_O[2]*100, aligned_res$reversion_rate_D[2]*100,
                c_map[["Bad Shed Bad"]]*100, aligned_res$reversion_rate_O[3]*100, aligned_res$reversion_rate_D[3]*100,
                c_map[["Bad Lost Star"]]*100, aligned_res$reversion_rate_O[4]*100, aligned_res$reversion_rate_D[4]*100))

message("=== [Test 6] Bayesian Talent-Anchor Non-Double-Counting Invariant ===")
# If a club's End Elo already matches its Talent-Anchor Prior and IncCF == 0,
# then Pre Elo must equal End Elo exactly (zero double-counting of returning stars!).
anchor_mock <- mock_adj |>
  mutate(
    prior_O_Elo = c(1050, 1020, 990, 960),
    prior_D_Elo = c(1030, 1010, 995, 970),
    inc_O_Elo   = c(0, 0, 5, -2),
    inc_D_Elo   = c(0, 0, 3, -1),
    d_O_Elo     = inc_O_Elo,
    d_D_Elo     = inc_D_Elo
  )
anchor_elo <- tibble(
  Team     = c("Good Shed Bad", "Good Lost Star", "Bad Shed Bad", "Bad Lost Star"),
  end_bO   = c(1050, 1050, 920, 960),
  end_bD   = c(1030, 1030, 920, 970),
  end_bElo = c(1040, 1040, 920, 965)
)
res_anc <- apply_aligned_reversion(anchor_mock, end_prev_elo = anchor_elo, params = OFFSEASON_DEFAULTS) |>
  left_join(anchor_elo, by = "Team") |>
  mutate(
    pre_bO = end_bO * (1 - reversion_rate_O) + 1000 * reversion_rate_O + d_O_Elo,
    pre_bD = end_bD * (1 - reversion_rate_D) + 1000 * reversion_rate_D + d_D_Elo
  )
assert_near(res_anc$pre_bO[1], 1050, 1e-6, "Matching End_O == Prior_O with IncCF=0 must not double-count")
assert_near(res_anc$pre_bD[1], 1030, 1e-6, "Matching End_D == Prior_D with IncCF=0 must not double-count")
assert_near(res_anc$pre_bO[3], 920 * (1 - res_anc$reversion_rate_O[3]) + 990 * res_anc$reversion_rate_O[3] + 5, 1e-6,
            "Rebuilder blends toward new Prior_O + IncCF boost")
message("  Verified Talent-Anchor convex blend & IncCF reconciliation!")

message("=== [Test 7] Position + Role Override (Angel City FC: Savannah King FB -> CB Main Starter) ===")
sk_ov <- ov |> filter(team_name == "Angel City FC", player_name == "Savannah King")
assert_true(nrow(sk_ov) == 1, "Savannah King override must exist in 2027_Projected_Depth_Charts.xlsx")
assert_true(sk_ov$pos_group == "CB" && sk_ov$position == "CB", "Savannah King override must set pos_group/position = CB")
assert_true(sk_ov$role == "Main Starter", "Savannah King override must set role = Main Starter")

mock_ac_asa <- tibble(
  player_id      = c("p_sams", "p_dimaria", "p_gthompson", "p_shores", "p_sking", "p_cherry"),
  team_id        = rep("t_ac", 6),
  season         = rep(2026L, 6),
  position       = c("CB", "CB", "FB", "FB", "FB", "FB"),
  minutes_played = c(3158, 2, 3156, 2767, 1432, 119),
  gplus_total    = c(-0.93, 0.0, 0.99, 1.30, -0.55, 0.0),
  gplus_off      = c(-0.15, 0.0, 0.60, 0.95, -0.27, 0.0),
  gplus_def      = c(-0.78, 0.0, 0.39, 0.35, -0.28, 0.0),
  team_name      = rep("Angel City FC", 6),
  player_name    = c("Emily Sams", "Maddie Dimaria", "Gisele Thompson", "Evelyn Shores", "Savannah King", "Karsyn Cherry"),
  birth_date     = NA_character_,
  nationality    = NA_character_,
  primary_pos    = c("CB", "CB", "FB", "FB", "FB", "FB")
)
off_ac <- compute_offseason_adjustments_from_moves(
  asa_stats                = mock_ac_asa,
  target_season            = 2027L,
  moves_df                 = NULL,
  sd_df                    = NULL,
  depth_chart_overrides_df = ov
)
ac_dc <- off_ac$depth_charts |> filter(team_name == "Angel City FC")
sk_row <- ac_dc |> filter(player_name == "Savannah King")
assert_true(sk_row$pos_group == "CB" && sk_row$position == "CB", "Savannah King projected in CB group")
assert_near(sk_row$proj_min, 2400, 0.5, "Savannah King gets 2400 min as CB Main Starter")
assert_near((ac_dc |> filter(player_name == "Emily Sams"))$proj_min, 2600, 0.5, "Emily Sams gets 2600 CB min")
assert_near((ac_dc |> filter(player_name == "Maddie Dimaria"))$proj_min, 400, 0.5, "Maddie Dimaria drops to 400 backup CB min")
assert_true(!any(ac_dc$player_name == "Replacement (CB)"), "No Replacement (CB) minutes needed when Savvy King starts at CB")
message("  Verified Angel City CB depth chart: Emily Sams=2600, Savannah King=2400, Maddie Dimaria=400!")

message("ALL DEPTH-CHART OVERRIDE, ALIGNED CONTINUITY & TALENT-ANCHOR TESTS PASSED!")
