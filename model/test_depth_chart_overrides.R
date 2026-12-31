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

message("=== [Test 8] Prior-Season Minute Normalization (Stoppage Time & Playoff/ET Invariance) ===")
reg_slots <- tibble(
  position       = c("GK", "GK", "CB", "CB", "CB", "FB", "FB", "FB", "CM", "CM", "CM", "CM", "ST", "W", "W", "ST"),
  minutes_played = c(2090, 610, 2400, 2200, 800, 2400, 2200, 800, 2400, 2300, 2200, 1200, 2400, 2300, 2200, 1200),
  gplus_off      = c(0.10, -0.05, 0.30, 0.15, -0.15, 0.50, 0.25, -0.15, 0.80, 0.40, 0.15, -0.35, 1.50, 0.90, 0.30, -0.50),
  gplus_def      = c(0.80, -0.15, 0.90, 0.45, -0.35, 0.50, 0.20, -0.25, 0.40, 0.20, 0.05, -0.25, 0.20, 0.10, 0.05, -0.15)
) |>
  mutate(
    slot_id     = row_number(),
    gplus_total = gplus_off + gplus_def
  )

et_mult <- 1.30
w_recent <- OFFSEASON_DEFAULTS$season_weights[1]
m0_slots <- unname(OFFSEASON_DEFAULTS$shrinkage_m0[reg_slots$position])
sf_reg   <- (w_recent * reg_slots$minutes_played) / (w_recent * reg_slots$minutes_played + m0_slots)
sf_et    <- (w_recent * (reg_slots$minutes_played * et_mult)) / (w_recent * (reg_slots$minutes_played * et_mult) + m0_slots)
g_scale  <- et_mult * (sf_reg / sf_et)

mock_et_asa <- bind_rows(
  reg_slots |>
    transmute(
      player_id      = sprintf("reg_%02d", slot_id),
      team_id        = "t_reg",
      season         = 2026L,
      position       = position,
      minutes_played = minutes_played,
      gplus_total    = gplus_total,
      gplus_off      = gplus_off,
      gplus_def      = gplus_def,
      team_name      = "Club Reg",
      player_name    = sprintf("Reg Player %02d", slot_id),
      birth_date     = NA_character_,
      nationality    = NA_character_,
      primary_pos    = position
    ),
  reg_slots |>
    transmute(
      player_id      = sprintf("et_%02d", slot_id),
      team_id        = "t_et",
      season         = 2026L,
      position       = position,
      minutes_played = minutes_played * et_mult,
      gplus_total    = gplus_total * g_scale,
      gplus_off      = gplus_off * g_scale,
      gplus_def      = gplus_def * g_scale,
      team_name      = "Club ET",
      player_name    = sprintf("ET Player %02d", slot_id),
      birth_date     = NA_character_,
      nationality    = NA_character_,
      primary_pos    = position
    )
)

# 8a: Zero moves — Club ET (38,610 raw min) must match Club Reg (29,700 raw min) exactly
off_et_0 <- compute_offseason_adjustments_from_moves(
  asa_stats     = mock_et_asa,
  target_season = 2027L,
  moves_df      = NULL,
  sd_df         = NULL
)
adj_0 <- off_et_0$team_adjustments
reg_0 <- adj_0 |> filter(Team == "Club Reg")
et_0  <- adj_0 |> filter(Team == "Club ET")

assert_near(et_0$pos_continuity_pct, reg_0$pos_continuity_pct, 1e-5, "ET vs Reg pos_continuity_pct (0 moves)")
assert_near(et_0$neg_continuity_pct, reg_0$neg_continuity_pct, 1e-5, "ET vs Reg neg_continuity_pct (0 moves)")
assert_near(et_0$raw_continuity_pct, reg_0$raw_continuity_pct, 1e-5, "ET vs Reg raw_continuity_pct (0 moves)")
assert_near(et_0$squad_O,            reg_0$squad_O,            1e-5, "ET vs Reg squad_O (0 moves)")
assert_near(et_0$squad_D,            reg_0$squad_D,            1e-5, "ET vs Reg squad_D (0 moves)")
assert_near(reg_0$inc_cf_O,          0,                        1e-6, "Reg inc_cf_O == 0 (0 moves)")
assert_near(et_0$inc_cf_O,           0,                        1e-6, "ET inc_cf_O == 0 (0 moves)")
assert_near(reg_0$inc_cf_D,          0,                        1e-6, "Reg inc_cf_D == 0 (0 moves)")
assert_near(et_0$inc_cf_D,           0,                        1e-6, "ET inc_cf_D == 0 (0 moves)")
assert_near(reg_0$net_O_goals,       0,                        1e-6, "Reg net_O_goals == 0 (0 moves)")
assert_near(et_0$net_O_goals,        0,                        1e-6, "ET net_O_goals == 0 (0 moves)")
assert_near(reg_0$net_D_goals,       0,                        1e-6, "Reg net_D_goals == 0 (0 moves)")
assert_near(et_0$net_D_goals,        0,                        1e-6, "ET net_D_goals == 0 (0 moves)")
assert_true(et_0$pos_continuity_pct >= 0.96, "Club ET with 0 departures must retain >=96% pos continuity")
et_dc_0 <- off_et_0$depth_charts |> filter(team_name == "Club ET")
assert_true(max(et_dc_0$prior_team_min) > 2700, "Display prior_team_min must remain raw ASA minutes (>2700)")

# 8b: Identical incoming signing — newcomer gets identical minutes & IncCF on both clubs
moves_et_in <- tibble(
  player_name        = c("New Star Reg", "New Star ET"),
  move_type          = c("INTL_TRANSFER", "INTL_TRANSFER"),
  from_team          = c(NA_character_, NA_character_),
  to_team            = c("Club Reg", "Club ET"),
  position           = c("CM", "CM"),
  soccerdonna_mv_eur = c(NA_real_, NA_real_),
  transfer_fee_usd   = c(NA_real_, NA_real_),
  age                = c(24, 24),
  nt_caps            = c(10L, 10L),
  league_tier        = c(1L, 1L),
  rookie_tier        = c(NA_integer_, NA_integer_),
  role               = c("Rotation", "Rotation"),
  min_override       = c(NA_real_, NA_real_)
)
off_et_in <- compute_offseason_adjustments_from_moves(
  asa_stats     = mock_et_asa,
  target_season = 2027L,
  moves_df      = moves_et_in,
  sd_df         = NULL
)
adj_in <- off_et_in$team_adjustments
reg_in <- adj_in |> filter(Team == "Club Reg")
et_in  <- adj_in |> filter(Team == "Club ET")
min_new_reg <- (off_et_in$depth_charts |> filter(team_name == "Club Reg", player_name == "New Star Reg"))$proj_min
min_new_et  <- (off_et_in$depth_charts |> filter(team_name == "Club ET",  player_name == "New Star ET"))$proj_min

assert_near(min_new_et,               min_new_reg,               0.1,  "Incoming signing gets identical proj_min on ET vs Reg")
assert_near(et_in$inc_cf_O,           reg_in$inc_cf_O,           1e-5, "ET vs Reg inc_cf_O (identical signing)")
assert_near(et_in$inc_cf_D,           reg_in$inc_cf_D,           1e-5, "ET vs Reg inc_cf_D (identical signing)")
assert_near(et_in$pos_continuity_pct, reg_in$pos_continuity_pct, 1e-5, "ET vs Reg pos_continuity_pct (identical signing)")
assert_near(et_in$neg_continuity_pct, reg_in$neg_continuity_pct, 1e-5, "ET vs Reg neg_continuity_pct (identical signing)")
message(sprintf("  Verified ET vs Reg invariance: 0-move pos_cont=%.1f%% vs %.1f%% | signing proj_min=%.1f vs %.1f, IncCF_O=%.3f vs %.3f",
                et_0$pos_continuity_pct*100, reg_0$pos_continuity_pct*100, min_new_et, min_new_reg, et_in$inc_cf_O, reg_in$inc_cf_O))

# ==============================================================================
# 9. Fee-to-MV Power-Law Scaling & Rubric Tier Base Tests
# ==============================================================================
message("[Test 9] Fee-to-MV power-law scaling & Rubric_Fallback tier bases...")

# 9a: Sub-linear fee compression (ratio mv / fee_eur decreases monotonically)
fees_usd <- c(100000, 500000, 1000000, 1500000)
mvs_sub  <- vapply(fees_usd, function(f) fee_to_equiv_mv_eur(f, age = 24, league_tier = 2L), numeric(1))
ratios   <- mvs_sub / (fees_usd * 0.92)
assert_true(all(diff(mvs_sub) > 0), "fee_to_equiv_mv_eur increases with fee")
assert_true(all(diff(ratios) < 0),  "MV/fee_eur ratio decreases monotonically (sub-linear scaling)")

# 9b: Selling league-tier ordering at $1M, age 24
mv_t1 <- fee_to_equiv_mv_eur(1000000, age = 24, league_tier = 1L)
mv_t2 <- fee_to_equiv_mv_eur(1000000, age = 24, league_tier = 2L)
mv_t3 <- fee_to_equiv_mv_eur(1000000, age = 24, league_tier = 3L)
assert_true(mv_t1 > mv_t2 && mv_t2 > mv_t3, "Tier ordering T1 > T2 > T3 at $1M, age 24")

# 9c: U23 youth-upside discount at $1M, T2 (no discount above age 23)
mv_a18 <- fee_to_equiv_mv_eur(1000000, age = 18, league_tier = 2L)
mv_a21 <- fee_to_equiv_mv_eur(1000000, age = 21, league_tier = 2L)
mv_a23 <- fee_to_equiv_mv_eur(1000000, age = 23, league_tier = 2L)
mv_a26 <- fee_to_equiv_mv_eur(1000000, age = 26, league_tier = 2L)
assert_true(mv_a18 < mv_a21 && mv_a21 < mv_a23, "U23 youth discount: age 18 < 21 < 23")
assert_near(mv_a23, mv_a26, 1e-6, "No youth discount above age 23 (age 23 == age 26)")

# 9d: Exact spot check for Kaylane Vieira profile ($1M, age 18, T2)
assert_true(abs(mv_a18 - 214273) < 500, sprintf("Kaylane equiv MV expected ~214,273 EUR, got %.0f", mv_a18))

# 9e: MV + fee blend uses fee_equiv_mv rather than raw fee_eur
mock_bridge <- list(model = lm(rating_g96 ~ log_mv + has_nt + age_c, data = tibble(
  log_mv     = c(4.5, 5.0, 5.5, 6.0),
  has_nt     = c(0, 0, 1, 1),
  age_c      = c(-2, 0, 0, 2),
  rating_g96 = c(-0.04, -0.01, 0.02, 0.05)
)))
pred_blend <- predict_external_player_g96(
  mv_eur           = 150000,
  transfer_fee_usd = 1000000,
  age              = 18,
  nt_caps          = 4L,
  league_tier      = 2L,
  mv_bridge        = mock_bridge
)
expected_eff_mv <- max(150000, 0.5 * 150000 + 0.5 * mv_a18)
expected_blend  <- as.numeric(predict(mock_bridge$model, newdata = tibble(
  log_mv = log10(expected_eff_mv), has_nt = 0, age_c = 18 - 25
)))
raw_fee_eff_mv  <- max(150000, 0.5 * 150000 + 0.5 * (1000000 * 0.92))
raw_fee_pred    <- as.numeric(predict(mock_bridge$model, newdata = tibble(
  log_mv = log10(raw_fee_eff_mv), has_nt = 0, age_c = 18 - 25
)))
assert_near(pred_blend, max(-0.04, min(0.09, expected_blend)), 1e-6, "MV + fee blend uses fee_equiv_mv")
assert_true(pred_blend < raw_fee_pred, "MV + fee blend is strictly lower than raw fee_eur blend")

# 9f: Rubric_Fallback tier bases (mv_bridge = NULL, no MV or fee)
assert_near(predict_external_player_g96(league_tier = 1L, nt_caps =  0L, role_hint = "Rotation", mv_bridge = NULL), -0.008, 1e-6, "Rubric T1, 0 caps, Rotation = -0.008")
assert_near(predict_external_player_g96(league_tier = 2L, nt_caps =  0L, role_hint = "Rotation", mv_bridge = NULL), -0.022, 1e-6, "Rubric T2, 0 caps, Rotation = -0.022 (America Frias)")
assert_near(predict_external_player_g96(league_tier = 3L, nt_caps =  6L, role_hint = "Rotation", mv_bridge = NULL), -0.027, 1e-6, "Rubric T3, 6 caps, Rotation = -0.027 (Maeva Nyadjou)")
assert_near(predict_external_player_g96(league_tier = 3L, nt_caps =  2L, role_hint = "Rotation", mv_bridge = NULL), -0.032, 1e-6, "Rubric T3, 2 caps, Rotation = -0.032 (Ami Diallo)")
assert_near(predict_external_player_g96(league_tier = 1L, nt_caps = 10L, role_hint = "Starter",  mv_bridge = NULL),  0.019, 1e-6, "Rubric T1, 10 caps, Starter = +0.019")
message(sprintf("  Verified Fee_Bridge & Rubric_Fallback: Kaylane equiv_MV=EUR %.0f, T1/T2/T3 rubric OK", mv_a18))

message("=== [Test 10] Recalibrated College Rookie Priors & Tiered Minute-Priority Discount ===")
assert_near(unname(OFFSEASON_DEFAULTS$rookie_tier_g96["1"]), -0.002, 1e-6, "Rookie Tier 1 prior = -0.002")
assert_near(unname(OFFSEASON_DEFAULTS$rookie_tier_g96["2"]), -0.015, 1e-6, "Rookie Tier 2 prior = -0.015")
assert_near(unname(OFFSEASON_DEFAULTS$rookie_tier_g96["3"]), -0.028, 1e-6, "Rookie Tier 3 prior = -0.028")
assert_near(unname(OFFSEASON_DEFAULTS$rookie_min_mult["1"]),  0.80,  1e-6, "Rookie Tier 1 min mult = 0.80")
assert_near(unname(OFFSEASON_DEFAULTS$rookie_min_mult["2"]),  0.55,  1e-6, "Rookie Tier 2 min mult = 0.55")
assert_near(unname(OFFSEASON_DEFAULTS$rookie_min_mult["3"]),  0.45,  1e-6, "Rookie Tier 3 min mult = 0.45")

# Compare identical-rating newcomers: ASA_3yr (1.00x) > Tier 1 (0.80x) > Tier 2 (0.55x) > Tier 3 (0.45x)
mock_rk_grp <- tibble(
  player_id      = c("vet", "t1", "t2", "t3"),
  player_name    = c("Vet Transfer", "Rookie T1", "Rookie T2", "Rookie T3"),
  position       = "CM",
  pos_group      = "MID",
  prior_team_min = 0,
  prior_min_norm = 0,
  rating_g96     = -0.002,
  off_g96        = -0.0012,
  def_g96        = -0.0008,
  is_returning   = FALSE,
  role           = NA_character_,
  min_override   = NA_real_,
  rating_source  = c("ASA_3yr", "Rookie_Tier_1", "Rookie_Tier_2", "Rookie_Tier_3")
)
res_rk <- allocate_group_minutes(mock_rk_grp, 8100, 2600)
m_rk <- setNames(res_rk$proj_min, res_rk$player_name)
assert_true(
  m_rk[["Vet Transfer"]] == 2600 &&
    m_rk[["Rookie T1"]] >= m_rk[["Rookie T2"]] &&
    m_rk[["Rookie T2"]] > m_rk[["Rookie T3"]],
  sprintf("Expected capped ordering (Vet=2600, T1>=T2>T3), got %.0f / %.0f / %.0f / %.0f",
          m_rk[["Vet Transfer"]], m_rk[["Rookie T1"]], m_rk[["Rookie T2"]], m_rk[["Rookie T3"]])
)
# Also verify strictly descending order and exact ratios when uncapped (budget = 2500)
res_rk_uncap <- allocate_group_minutes(mock_rk_grp, 2500, 2600)
m_rku <- setNames(res_rk_uncap$proj_min, res_rk_uncap$player_name)
assert_true(
  m_rku[["Vet Transfer"]] > m_rku[["Rookie T1"]] &&
    m_rku[["Rookie T1"]] > m_rku[["Rookie T2"]] &&
    m_rku[["Rookie T2"]] > m_rku[["Rookie T3"]],
  sprintf("Expected strictly descending uncapped minutes (Vet > T1 > T2 > T3), got %.1f / %.1f / %.1f / %.1f",
          m_rku[["Vet Transfer"]], m_rku[["Rookie T1"]], m_rku[["Rookie T2"]], m_rku[["Rookie T3"]])
)
assert_near(m_rku[["Rookie T1"]] / m_rku[["Rookie T2"]], (0.80 / 0.55)^1.6, 1e-4, "T1/T2 uncapped ratio = (0.80/0.55)^1.6")
assert_near(m_rku[["Rookie T2"]] / m_rku[["Rookie T3"]], (0.55 / 0.45)^1.6, 1e-4, "T2/T3 uncapped ratio = (0.55/0.45)^1.6")
assert_near(m_rku[["Rookie T1"]] / m_rku[["Vet Transfer"]], 0.80^1.6, 1e-4, "T1/Vet uncapped ratio = 0.80^1.6")
message(sprintf("  Verified rookie priors (-0.002/-0.015/-0.028) & tiered min mult (0.80/0.55/0.45): T1=%.0f, T2=%.0f, T3=%.0f vs Vet=%.0f",
                m_rku[["Rookie T1"]], m_rku[["Rookie T2"]], m_rku[["Rookie T3"]], m_rku[["Vet Transfer"]]))

message("ALL DEPTH-CHART OVERRIDE, ALIGNED CONTINUITY & TALENT-ANCHOR TESTS PASSED!")
