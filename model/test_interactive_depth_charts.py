#!/usr/bin/env python3
"""Unit tests for build_interactive_depth_charts.py and sync_drive_file.py."""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import openpyxl

MODEL_DIR = Path(__file__).resolve().parent
if str(MODEL_DIR) not in sys.path:
    sys.path.insert(0, str(MODEL_DIR))

import build_interactive_depth_charts as bidc  # noqa: E402
import sync_drive_file as sdf  # noqa: E402

GROUP_BUDGETS = {"GK": 2700, "CB": 5400, "FB": 5400, "MID": 8100, "FWD": 8100}
GROUP_MAX = {"GK": 2700, "CB": 2600, "FB": 2600, "MID": 2600, "FWD": 2600}
GROUP_OSHARE = {"GK": 0.05, "CB": 0.25, "FB": 0.45, "MID": 0.55, "FWD": 0.88}


def _eval_workbook_python(players: list[dict], teams: list[dict]) -> tuple[dict[tuple[str, str], dict], dict[str, dict]]:
    """Reference evaluator mirroring the exact Excel formulas in build_interactive_depth_charts.py."""
    # Group allocation matching Depth_Charts columns Q..AE + G
    by_grp: dict[tuple[str, str], list[dict]] = {}
    for p in players:
        if p.get("role") == "Replacement" or p.get("rating_source") == "Replacement":
            continue
        by_grp.setdefault((p["team_name"], p["pos_group"]), []).append(dict(p))

    alloc_map: dict[tuple[str, str], dict] = {}
    for (tm, grp), grp_rows in by_grp.items():
        budget = GROUP_BUDGETS[grp]
        max_min = GROUP_MAX[grp]
        for row in grp_rows:
            r_g96 = row["rating_g96"]
            role = row.get("role")
            min_ov = row.get("min_override")
            is_ret = bool(row["is_returning"])
            prior_norm = float(row["prior_min_norm"])
            talent_prior = max(250.0, min(max_min, 1250.0 + r_g96 * 16000.0))
            rookie_mult = {"Rookie_Tier_1": 0.80, "Rookie_Tier_2": 0.55, "Rookie_Tier_3": 0.45}.get(
                str(row.get("rating_source") or "").strip(), 1.0
            )
            base_prio = (
                (0.65 * min(max_min, prior_norm) + 0.35 * talent_prior)
                if (is_ret and prior_norm > 0)
                else (talent_prior * rookie_mult)
            )
            is_num_ov = isinstance(min_ov, (int, float)) and not isinstance(min_ov, bool)
            is_locked = 1 if (is_num_ov or role == "Main Starter") else 0
            raw_lock = (
                max(0.0, min(max_min, float(min_ov)))
                if is_num_ov
                else ((2600.0 if grp == "GK" else 2400.0) if role == "Main Starter" else 0.0)
            )
            row.update(
                {
                    "_budget": budget,
                    "_max": max_min,
                    "_base_prio": base_prio,
                    "_is_locked": is_locked,
                    "_raw_lock": raw_lock,
                }
            )
        sum_raw_lock = sum(x["_raw_lock"] for x in grp_rows)
        lock_scale = min(1.0, budget / sum_raw_lock) if sum_raw_lock > 0 else 1.0
        for row in grp_rows:
            role = row.get("role")
            row["_lock_min"] = row["_raw_lock"] * lock_scale if row["_is_locked"] == 1 else 0.0
            if row["_is_locked"] == 1:
                row["_indiv_cap"] = row["_lock_min"]
                row["_eff_prio"] = 0.0
            elif role in ("SEI / Out", "SEI", "Out"):
                row["_indiv_cap"] = 0.0
                row["_eff_prio"] = 0.0
            elif role == "Backup":
                row["_indiv_cap"] = min(row["_max"], 800.0)
                row["_eff_prio"] = row["_base_prio"] * 0.35
            elif role == "Starter":
                row["_indiv_cap"] = row["_max"]
                row["_eff_prio"] = max(row["_base_prio"] * 1.45, 2200.0)
            else:
                row["_indiv_cap"] = row["_max"]
                row["_eff_prio"] = row["_base_prio"]
            row["_weight"] = (row["_eff_prio"] ** 1.6) if (row["_is_locked"] == 0 and row["_indiv_cap"] > 0 and row["_eff_prio"] > 0) else 0.0

        sum_lock = sum(x["_lock_min"] for x in grp_rows)
        sum_w = sum(x["_weight"] for x in grp_rows)
        for row in grp_rows:
            if row["_is_locked"] == 1:
                row["_p1"] = row["_lock_min"]
            elif row["_weight"] == 0.0:
                row["_p1"] = 0.0
            else:
                row["_p1"] = min(row["_indiv_cap"], max(0.0, budget - sum_lock) * row["_weight"] / sum_w)
            row["_w2"] = row["_weight"] if (row["_is_locked"] == 0 and row["_weight"] > 0 and row["_p1"] < row["_indiv_cap"] - 0.01) else 0.0

        sum_p1 = sum(x["_p1"] for x in grp_rows)
        sum_w2 = sum(x["_w2"] for x in grp_rows)
        for row in grp_rows:
            if row["_w2"] == 0.0:
                row["_p2"] = row["_p1"]
            else:
                row["_p2"] = min(row["_indiv_cap"], row["_p1"] + max(0.0, budget - sum_p1) * row["_w2"] / sum_w2)
            row["_w3"] = row["_weight"] if (row["_is_locked"] == 0 and row["_weight"] > 0 and row["_p2"] < row["_indiv_cap"] - 0.01) else 0.0

        sum_p2 = sum(x["_p2"] for x in grp_rows)
        sum_w3 = sum(x["_w3"] for x in grp_rows)
        for row in grp_rows:
            if row["_w3"] == 0.0:
                proj = row["_p2"]
            else:
                proj = min(row["_indiv_cap"], row["_p2"] + max(0.0, budget - sum_p2) * row["_w3"] / sum_w3)
            is_ret = bool(row["is_returning"])
            pnorm = float(row["prior_min_norm"])
            palloc = float(row["prev_alloc_min"])
            inc_min = max(0.0, proj - palloc) if is_ret else proj
            out = dict(row)
            out.update(
                {
                    "proj_min": proj,
                    "proj_o_g": (proj / 96.0) * row["off_g96"],
                    "proj_d_g": (proj / 96.0) * row["def_g96"],
                    "ret_min_credit": min(proj, pnorm) if is_ret else 0.0,
                    "ret_pos_credit": (min(proj, pnorm) * max(0.0, row["rating_g96"] + 0.025)) if is_ret else 0.0,
                    "ret_neg_credit": (min(proj, pnorm) * max(0.0, 0.025 - row["rating_g96"])) if is_ret else 0.0,
                    "inc_min": inc_min,
                    "inc_o_g": (inc_min / 96.0) * row["off_g96"],
                    "inc_d_g": (inc_min / 96.0) * row["def_g96"],
                }
            )
            alloc_map[(tm, row["player_name"])] = out

    # Team summary matching Team_Summary formulas
    ts_map: dict[str, dict] = {}
    for t in teams:
        tm = t["Team"]
        is_exp = bool(t["is_expansion"])
        t_rows = [r for (k_tm, _), r in alloc_map.items() if k_tm == tm]
        gaps = {}
        for grp, bud in GROUP_BUDGETS.items():
            gaps[grp] = max(0.0, bud - sum(r["proj_min"] for r in t_rows if r["pos_group"] == grp))
        unfilled = sum(gaps.values())
        repl_O = (-0.025 / 96.0) * sum(GROUP_OSHARE[g] * gaps[g] for g in GROUP_BUDGETS)
        repl_D = (-0.025 / 96.0) * sum((1.0 - GROUP_OSHARE[g]) * gaps[g] for g in GROUP_BUDGETS)
        sq_O = sum(r["proj_o_g"] for r in t_rows) + repl_O
        sq_D = sum(r["proj_d_g"] for r in t_rows) + repl_D
        inc_cf_O = sum(r["inc_o_g"] for r in t_rows) + repl_O
        inc_cf_D = sum(r["inc_d_g"] for r in t_rows) + repl_D
        raw_c = sum(r["ret_min_credit"] for r in t_rows) / 29700.0
        ppd = float(t["prev_pos_denom"])
        pnd = float(t["prev_neg_denom"])
        pos_c = min(1.0, max(0.0, sum(r["ret_pos_credit"] for r in t_rows) / ppd)) if ppd > 1e-6 else raw_c
        neg_c = min(1.0, max(0.0, sum(r["ret_neg_credit"] for r in t_rows) / pnd)) if pnd > 1e-6 else raw_c
        end_bElo = None if is_exp else 0.5 * (t["end_bO"] + t["end_bD"])
        cont = raw_c if is_exp else (pos_c if end_bElo >= 1000.0 else neg_c)
        ts_map[tm] = {
            **t,
            "is_expansion": is_exp,
            "unfilled_repl_min": unfilled,
            "squad_O": sq_O,
            "squad_D": sq_D,
            "inc_cf_O": inc_cf_O,
            "inc_cf_D": inc_cf_D,
            "raw_continuity_pct": raw_c,
            "pos_continuity_pct": pos_c,
            "neg_continuity_pct": neg_c,
            "continuity_pct": cont,
            "end_bElo": end_bElo,
        }

    ret = [x for x in ts_map.values() if not x["is_expansion"]]
    mean_c = sum(x["continuity_pct"] for x in ret) / len(ret)
    mean_sq_O = sum(x["squad_O"] for x in ret) / len(ret)
    mean_sq_D = sum(x["squad_D"] for x in ret) / len(ret)
    mean_inc_O = sum(x["inc_cf_O"] for x in ret) / len(ret)
    mean_inc_D = sum(x["inc_cf_D"] for x in ret) / len(ret)

    for tm, row in ts_map.items():
        if row["is_expansion"]:
            row["reversion_rate_O"] = None
            row["reversion_rate_D"] = None
            row["reversion_rate"] = None
            row["prior_O_Elo"] = None
            row["prior_D_Elo"] = None
            row["inc_O_Elo"] = 0.0
            row["inc_D_Elo"] = 0.0
            row["d_O_Elo"] = 2.0 * row["squad_O"]
            row["d_D_Elo"] = 2.0 * row["squad_D"]
            row["proj_pre_bO"] = 975.0 + row["d_O_Elo"]
            row["proj_pre_bD"] = 975.0 + row["d_D_Elo"]
        else:
            rO = min(0.65, max(0.10, 0.50 + 0.75 * (mean_c - row["continuity_pct"])))
            rD = min(0.65, max(0.10, 0.30 + 0.75 * (mean_c - row["continuity_pct"])))
            pO = 1000.0 + 7.0 * (row["squad_O"] - mean_sq_O)
            pD = 1000.0 + 4.5 * (row["squad_D"] - mean_sq_D)
            iO = 2.5 * (row["inc_cf_O"] - mean_inc_O)
            iD = 1.5 * (row["inc_cf_D"] - mean_inc_D)
            dO = rO * (pO - 1000.0) + iO
            dD = rD * (pD - 1000.0) + iD
            row["reversion_rate_O"] = rO
            row["reversion_rate_D"] = rD
            row["reversion_rate"] = 0.5 * (rO + rD)
            row["prior_O_Elo"] = pO
            row["prior_D_Elo"] = pD
            row["inc_O_Elo"] = iO
            row["inc_D_Elo"] = iD
            row["d_O_Elo"] = dO
            row["d_D_Elo"] = dD
            row["proj_pre_bO"] = row["end_bO"] * (1.0 - rO) + 1000.0 * rO + dO
            row["proj_pre_bD"] = row["end_bD"] * (1.0 - rD) + 1000.0 * rD + dD
        row["proj_pre_bElo"] = 0.5 * (row["proj_pre_bO"] + row["proj_pre_bD"])

    return alloc_map, ts_map


def _build_fixture_raw_xlsx(path: Path) -> tuple[list[dict], list[dict]]:
    """Create a realistic raw 4-tab workbook mimicking export_offseason_workbook()."""
    players = [
        # Denver Summit FC (returning >= 1000 Elo; Kurtz & Gorden Main Starter CBs + SEI + Backup + min_override + Starter)
        {"team_name": "Denver Summit FC", "pos_group": "GK", "position": "GK", "player_name": "Abby Smith", "is_returning": True, "prior_team_min": 2721, "prior_min_norm": 2650, "prev_alloc_min": 2680, "rating_g96": 0.015, "off_g96": 0.001, "def_g96": 0.014, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "CB", "position": "CB", "player_name": "Kaleigh Kurtz", "is_returning": True, "prior_team_min": 3011, "prior_min_norm": 2600, "prev_alloc_min": 2400, "rating_g96": 0.035, "off_g96": 0.010, "def_g96": 0.025, "role": "Main Starter", "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "CB", "position": "CB", "player_name": "Sarah Gorden", "is_returning": False, "prior_team_min": 0, "prior_min_norm": 0, "prev_alloc_min": 0, "rating_g96": -0.024, "off_g96": -0.009, "def_g96": -0.015, "role": "Main Starter", "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "CB", "position": "CB", "player_name": "Eva Gaetino", "is_returning": True, "prior_team_min": 2104, "prior_min_norm": 1950, "prev_alloc_min": 1800, "rating_g96": -0.034, "off_g96": -0.002, "def_g96": -0.032, "role": "Backup", "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "CB", "position": "CB", "player_name": "Megan Reid", "is_returning": True, "prior_team_min": 950, "prior_min_norm": 900, "prev_alloc_min": 1200, "rating_g96": 0.019, "off_g96": 0.004, "def_g96": 0.015, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "FB", "position": "FB", "player_name": "Janine Sonis", "is_returning": True, "prior_team_min": 2841, "prior_min_norm": 2500, "prev_alloc_min": 2300, "rating_g96": 0.025, "off_g96": 0.012, "def_g96": 0.013, "role": None, "min_override": 2500, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "FB", "position": "FB", "player_name": "Carson Pickett", "is_returning": True, "prior_team_min": 824, "prior_min_norm": 800, "prev_alloc_min": 900, "rating_g96": -0.005, "off_g96": -0.002, "def_g96": -0.003, "role": "SEI / Out", "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "FB", "position": "FB", "player_name": "Ayooluwa Oke", "is_returning": True, "prior_team_min": 2026, "prior_min_norm": 1900, "prev_alloc_min": 1800, "rating_g96": 0.010, "off_g96": 0.004, "def_g96": 0.006, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "MID", "position": "DM", "player_name": "Kenza Dali", "is_returning": False, "prior_team_min": 0, "prior_min_norm": 0, "prev_alloc_min": 0, "rating_g96": 0.045, "off_g96": 0.025, "def_g96": 0.020, "role": "Starter", "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "MID", "position": "CM", "player_name": "Delanie Sheehan", "is_returning": True, "prior_team_min": 2570, "prior_min_norm": 2400, "prev_alloc_min": 2300, "rating_g96": 0.020, "off_g96": 0.010, "def_g96": 0.010, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "MID", "position": "AM", "player_name": "Lindsey Heaps", "is_returning": True, "prior_team_min": 1217, "prior_min_norm": 1150, "prev_alloc_min": 1300, "rating_g96": 0.030, "off_g96": 0.024, "def_g96": 0.006, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "MID", "position": "DM", "player_name": "Emma Regan", "is_returning": True, "prior_team_min": 1275, "prior_min_norm": 1200, "prev_alloc_min": 1200, "rating_g96": 0.002, "off_g96": 0.000, "def_g96": 0.002, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "FWD", "position": "W", "player_name": "Yazmeen Ryan", "is_returning": True, "prior_team_min": 2865, "prior_min_norm": 2500, "prev_alloc_min": 2400, "rating_g96": 0.040, "off_g96": 0.034, "def_g96": 0.006, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "FWD", "position": "ST", "player_name": "Melissa Kossler", "is_returning": True, "prior_team_min": 1987, "prior_min_norm": 1850, "prev_alloc_min": 1800, "rating_g96": 0.015, "off_g96": 0.013, "def_g96": 0.002, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Denver Summit FC", "pos_group": "FWD", "position": "W", "player_name": "Jasmine Aikey", "is_returning": False, "prior_team_min": 0, "prior_min_norm": 0, "prev_alloc_min": 0, "rating_g96": 0.030, "off_g96": 0.026, "def_g96": 0.004, "role": None, "min_override": None, "rating_source": "Rookie_Tier_1"},
        {"team_name": "Denver Summit FC", "pos_group": "FWD", "position": "W", "player_name": "Natasha Flint", "is_returning": True, "prior_team_min": 2176, "prior_min_norm": 2000, "prev_alloc_min": 1900, "rating_g96": -0.008, "off_g96": -0.006, "def_g96": -0.002, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        # Angel City FC (returning < 1000 Elo; Savannah King CB Main Starter + Replacement MID gap!)
        {"team_name": "Angel City FC", "pos_group": "GK", "position": "GK", "player_name": "Angelina Anderson", "is_returning": True, "prior_team_min": 3189, "prior_min_norm": 2700, "prev_alloc_min": 2700, "rating_g96": -0.012, "off_g96": -0.001, "def_g96": -0.011, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Angel City FC", "pos_group": "CB", "position": "CB", "player_name": "Emily Sams", "is_returning": True, "prior_team_min": 3158, "prior_min_norm": 2600, "prev_alloc_min": 2500, "rating_g96": 0.018, "off_g96": 0.004, "def_g96": 0.014, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Angel City FC", "pos_group": "CB", "position": "CB", "player_name": "Savannah King", "is_returning": True, "prior_team_min": 1432, "prior_min_norm": 1300, "prev_alloc_min": 1200, "rating_g96": -0.018, "off_g96": -0.008, "def_g96": -0.010, "role": "Main Starter", "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Angel City FC", "pos_group": "CB", "position": "CB", "player_name": "Maddie Dimaria", "is_returning": True, "prior_team_min": 100, "prior_min_norm": 100, "prev_alloc_min": 400, "rating_g96": -0.030, "off_g96": -0.005, "def_g96": -0.025, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Angel City FC", "pos_group": "FB", "position": "FB", "player_name": "Gisele Thompson", "is_returning": True, "prior_team_min": 3156, "prior_min_norm": 2600, "prev_alloc_min": 2400, "rating_g96": 0.022, "off_g96": 0.012, "def_g96": 0.010, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Angel City FC", "pos_group": "FB", "position": "FB", "player_name": "Evelyn Shores", "is_returning": True, "prior_team_min": 2767, "prior_min_norm": 2400, "prev_alloc_min": 2200, "rating_g96": 0.014, "off_g96": 0.008, "def_g96": 0.006, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Angel City FC", "pos_group": "MID", "position": "CM", "player_name": "Hina Sugita", "is_returning": False, "prior_team_min": 0, "prior_min_norm": 0, "prev_alloc_min": 0, "rating_g96": 0.035, "off_g96": 0.020, "def_g96": 0.015, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Angel City FC", "pos_group": "MID", "position": "DM", "player_name": "Ary Borges", "is_returning": True, "prior_team_min": 2729, "prior_min_norm": 2500, "prev_alloc_min": 2400, "rating_g96": 0.011, "off_g96": 0.004, "def_g96": 0.007, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        # Synthetic Replacement row in raw R output (should be stripped from Depth_Charts)
        {"team_name": "Angel City FC", "pos_group": "MID", "position": "MID", "player_name": "Replacement (MID)", "is_returning": False, "prior_team_min": 0, "prior_min_norm": 0, "prev_alloc_min": 0, "rating_g96": -0.025, "off_g96": -0.01375, "def_g96": -0.01125, "role": "Replacement", "min_override": None, "rating_source": "Replacement"},
        {"team_name": "Angel City FC", "pos_group": "FWD", "position": "ST", "player_name": "Sveindis Jonsdottir", "is_returning": True, "prior_team_min": 2272, "prior_min_norm": 2100, "prev_alloc_min": 2200, "rating_g96": 0.028, "off_g96": 0.025, "def_g96": 0.003, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        {"team_name": "Angel City FC", "pos_group": "FWD", "position": "W", "player_name": "Ally Sentnor", "is_returning": True, "prior_team_min": 1903, "prior_min_norm": 1800, "prev_alloc_min": 1900, "rating_g96": 0.019, "off_g96": 0.016, "def_g96": 0.003, "role": None, "min_override": None, "rating_source": "ASA_3yr"},
        # Expansion club (missing some groups -> tests Replacement unfilled logic + expansion Elo)
        {"team_name": "Atlanta NWSL", "pos_group": "GK", "position": "GK", "player_name": "New Keeper", "is_returning": False, "prior_team_min": 0, "prior_min_norm": 0, "prev_alloc_min": 0, "rating_g96": 0.005, "off_g96": 0.000, "def_g96": 0.005, "role": None, "min_override": None, "rating_source": "MV_Bridge"},
        {"team_name": "Atlanta NWSL", "pos_group": "FWD", "position": "ST", "player_name": "New Striker", "is_returning": False, "prior_team_min": 0, "prior_min_norm": 0, "prev_alloc_min": 0, "rating_g96": 0.025, "off_g96": 0.022, "def_g96": 0.003, "role": None, "min_override": None, "rating_source": "MV_Bridge"},
    ]

    teams = [
        {"Team": "Denver Summit FC", "is_expansion": False, "prev_alloc_O": 2.1, "prev_alloc_D": 1.4, "end_bO": 1020.0, "end_bD": 1015.0, "prev_pos_denom": 1200.0, "prev_neg_denom": 800.0},
        {"Team": "Angel City FC", "is_expansion": False, "prev_alloc_O": 0.9, "prev_alloc_D": -0.5, "end_bO": 975.0, "end_bD": 985.0, "prev_pos_denom": 950.0, "prev_neg_denom": 1100.0},
        {"Team": "Atlanta NWSL", "is_expansion": True, "prev_alloc_O": 0.0, "prev_alloc_D": 0.0, "end_bO": None, "end_bD": None, "prev_pos_denom": 0.0, "prev_neg_denom": 0.0},
    ]

    alloc_map, ts_map = _eval_workbook_python(players, teams)

    wb = openpyxl.Workbook()
    ws_ts = wb.active
    ws_ts.title = "Team_Summary"
    ts_cols = [
        "Team", "is_expansion", "continuity_pct", "raw_continuity_pct", "pos_continuity_pct",
        "neg_continuity_pct", "prev_pos_denom", "prev_neg_denom", "prev_squad_O", "prev_squad_D",
        "prev_alloc_O", "prev_alloc_D", "squad_O", "squad_D", "net_O_goals", "net_D_goals",
        "inc_cf_O", "inc_cf_D", "prior_O_Elo", "prior_D_Elo", "inc_O_Elo", "inc_D_Elo",
        "d_O_Elo", "d_D_Elo", "reversion_rate_O", "reversion_rate_D", "reversion_rate",
        "end_bO", "end_bD", "end_bElo", "proj_pre_bO", "proj_pre_bD", "proj_pre_bElo",
    ]
    ws_ts.append(ts_cols)
    for t in teams:
        calc = ts_map[t["Team"]]
        ws_ts.append([
            calc["Team"], calc["is_expansion"], calc["continuity_pct"], calc["raw_continuity_pct"],
            calc["pos_continuity_pct"], calc["neg_continuity_pct"], calc["prev_pos_denom"],
            calc["prev_neg_denom"], calc["prev_alloc_O"], calc["prev_alloc_D"], calc["prev_alloc_O"],
            calc["prev_alloc_D"], calc["squad_O"], calc["squad_D"], calc["squad_O"] - calc["prev_alloc_O"],
            calc["squad_D"] - calc["prev_alloc_D"], calc["inc_cf_O"], calc["inc_cf_D"],
            calc["prior_O_Elo"], calc["prior_D_Elo"], calc["inc_O_Elo"], calc["inc_D_Elo"],
            calc["d_O_Elo"], calc["d_D_Elo"], calc["reversion_rate_O"], calc["reversion_rate_D"],
            calc["reversion_rate"], calc["end_bO"], calc["end_bD"], calc["end_bElo"],
            calc["proj_pre_bO"], calc["proj_pre_bD"], calc["proj_pre_bElo"],
        ])

    ws_dc = wb.create_sheet("Depth_Charts")
    dc_cols = [
        "team_name", "pos_group", "position", "player_name", "is_returning",
        "prior_team_min", "prior_min_norm", "prev_alloc_min", "proj_min",
        "rating_g96", "off_g96", "def_g96", "role", "min_override", "rating_source",
    ]
    ws_dc.append(dc_cols)
    for p in players:
        if p["rating_source"] == "Replacement":
            proj_min = 2900.0
        else:
            proj_min = alloc_map[(p["team_name"], p["player_name"])]["proj_min"]
        ws_dc.append([
            p["team_name"], p["pos_group"], p["position"], p["player_name"], p["is_returning"],
            p["prior_team_min"], p["prior_min_norm"], p["prev_alloc_min"], proj_min,
            p["rating_g96"], p["off_g96"], p["def_g96"], p["role"], p["min_override"], p["rating_source"],
        ])

    ws_am = wb.create_sheet("Applied_Moves")
    ws_am.append(["move_date", "player_name", "move_type", "from_team", "to_team", "position", "asa_last_min", "asa_rating_g96", "notes"])
    ws_am.append(["2026-11-30", "Sarah Gorden", "NWSL_TRANSFER", "Angel City FC", "Denver Summit FC", "CB", 2400, -0.024, "Free agent signing"])

    ws_mv = wb.create_sheet("MV_Bridge_Ref")
    ws_mv.append(["Profile", "Pred_g96", "Season_g_at_2200m", "Est_FWD_Off_Elo", "Est_CB_Def_Elo"])
    ws_mv.append(["Global Superstar (500k EUR, 40 NT caps)", 0.029, 0.67, 2.0, 0.8])

    wb.save(path)
    return players, teams


class TestInteractiveDepthCharts(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_build_structure_formulas_and_overrides(self) -> None:
        raw_xlsx = self.tmp_path / "raw.xlsx"
        out_xlsx = self.tmp_path / "interactive.xlsx"
        players, teams = _build_fixture_raw_xlsx(raw_xlsx)
        expected_alloc, expected_ts = _eval_workbook_python(players, teams)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = bidc.main(["--raw-xlsx", str(raw_xlsx), "--out-xlsx", str(out_xlsx), "--season", "2027"])
        self.assertEqual(rc, 0)
        self.assertIn("UPDATED", buf.getvalue())
        self.assertTrue(out_xlsx.exists())

        wb = openpyxl.load_workbook(out_xlsx, data_only=False)
        try:
            self.assertEqual(wb.sheetnames, bidc.EXPECTED_SHEETS)
            self.assertEqual(wb.calculation.calcMode, "auto")
            self.assertTrue(wb.calculation.fullCalcOnLoad)

            ws_dc = wb["Depth_Charts"]
            dc_headers = [c.value for c in ws_dc[1]]
            self.assertEqual(dc_headers, bidc.DC_ALL_HEADERS)
            # Replacement row must be filtered out
            real_count = sum(1 for p in players if p["rating_source"] != "Replacement")
            self.assertEqual(ws_dc.max_row, real_count + 1)
            L = ws_dc.max_row

            # Check literal override cells and hidden columns
            dc_by_key = {}
            for r in range(2, L + 1):
                tm = ws_dc.cell(r, 1).value
                pl = ws_dc.cell(r, 4).value
                dc_by_key[(tm, pl)] = r
                self.assertNotEqual(pl, "Replacement (MID)")
                self.assertIn(f"SUMIFS($AD$2:$AD${L}", str(ws_dc.cell(r, 7).value))
                self.assertIn(f"AL{r}", str(ws_dc.cell(r, 21).value))
                self.assertIn(f"AM{r}", str(ws_dc.cell(r, 40).value))

            self.assertEqual(ws_dc.cell(dc_by_key[("Denver Summit FC", "Kaleigh Kurtz")], 5).value, "Main Starter")
            self.assertEqual(ws_dc.cell(dc_by_key[("Denver Summit FC", "Sarah Gorden")], 5).value, "Main Starter")
            self.assertEqual(ws_dc.cell(dc_by_key[("Denver Summit FC", "Eva Gaetino")], 5).value, "Backup")
            self.assertEqual(ws_dc.cell(dc_by_key[("Denver Summit FC", "Carson Pickett")], 5).value, "SEI / Out")
            self.assertEqual(ws_dc.cell(dc_by_key[("Denver Summit FC", "Kenza Dali")], 5).value, "Starter")
            self.assertEqual(ws_dc.cell(dc_by_key[("Denver Summit FC", "Janine Sonis")], 6).value, 2500)
            self.assertEqual(ws_dc.cell(dc_by_key[("Angel City FC", "Savannah King")], 2).value, "CB")
            self.assertEqual(ws_dc.cell(dc_by_key[("Angel City FC", "Savannah King")], 5).value, "Main Starter")
            r_aikey = dc_by_key[("Denver Summit FC", "Jasmine Aikey")]
            self.assertEqual(
                ws_dc.cell(r_aikey, 21).value,
                f"=IF(AND(K{r_aikey}=TRUE,AL{r_aikey}>0),0.65*MIN(S{r_aikey},AL{r_aikey})+0.35*T{r_aikey},"
                f'T{r_aikey}*IF(P{r_aikey}="Rookie_Tier_1",0.80,IF(P{r_aikey}="Rookie_Tier_2",0.55,IF(P{r_aikey}="Rookie_Tier_3",0.45,1))))',
            )

            # Verify hidden columns Q..AP are hidden
            for ci in range(17, len(bidc.DC_ALL_HEADERS) + 1):
                col = openpyxl.utils.get_column_letter(ci)
                self.assertTrue(ws_dc.column_dimensions[col].hidden, f"Depth_Charts col {col} should be hidden")

            # Verify dropdown validations have showDropDown != True (False shows arrow!)
            self.assertEqual(len(ws_dc.data_validations.dataValidation), 2)
            for dv in ws_dc.data_validations.dataValidation:
                self.assertFalse(bool(dv.showDropDown))
            self.assertEqual(ws_dc.freeze_panes, "E2")
            self.assertGreaterEqual(len(ws_dc.conditional_formatting), 2)

            # Team_Summary checks
            ws_ts = wb["Team_Summary"]
            self.assertEqual([c.value for c in ws_ts[1]], bidc.TS_HEADERS)
            T = ws_ts.max_row
            self.assertEqual(T, len(teams) + 1)
            for col in bidc.TS_HIDDEN_COLS:
                self.assertTrue(ws_ts.column_dimensions[col].hidden, f"Team_Summary col {col} should be hidden")
            self.assertEqual(ws_ts.freeze_panes, "B2")
            self.assertGreaterEqual(len(ws_ts.conditional_formatting), 1)
            for r in range(2, T + 1):
                tm = ws_ts.cell(r, 1).value
                self.assertIn("AVERAGEIF($B$2:$B$" + str(T), str(ws_ts.cell(r, 31).value))
                self.assertIn("AE" + str(r), str(ws_ts.cell(r, 16).value))
                self.assertIn("AF" + str(r), str(ws_ts.cell(r, 17).value))
                self.assertAlmostEqual(float(ws_ts.cell(r, 19).value), expected_ts[tm]["proj_pre_bElo"], places=6)

            # Verify Team_Explorer formulas, freeze pane, dropdown, and conditional formatting
            ws_te = wb["Team_Explorer"]
            self.assertEqual(ws_te.freeze_panes, "A19")
            self.assertEqual(len(ws_te.data_validations.dataValidation), 1)
            dv_club = ws_te.data_validations.dataValidation[0]
            self.assertFalse(bool(dv_club.showDropDown))
            self.assertEqual(dv_club.formula1, f"=Team_Summary!$A$2:$A${T}")
            self.assertIn(f"Depth_Charts!$AI$2:$AI${L}", str(ws_te["A19"].value))
            self.assertGreaterEqual(len(ws_te.conditional_formatting), 2)

            # Verify exact reference invariants (Kurtz/Gorden locked, Backup <=800, SEI=0, min_ov=2500, expansion Elo)
            self.assertAlmostEqual(expected_alloc[("Denver Summit FC", "Kaleigh Kurtz")]["proj_min"], 2400.0, places=6)
            self.assertAlmostEqual(expected_alloc[("Denver Summit FC", "Sarah Gorden")]["proj_min"], 2400.0, places=6)
            self.assertLessEqual(expected_alloc[("Denver Summit FC", "Eva Gaetino")]["proj_min"], 800.0 + 1e-6)
            self.assertAlmostEqual(expected_alloc[("Denver Summit FC", "Carson Pickett")]["proj_min"], 0.0, places=6)
            self.assertAlmostEqual(expected_alloc[("Denver Summit FC", "Janine Sonis")]["proj_min"], 2500.0, places=6)
            # Verify Angel City unfilled replacement minutes:
            # FB (2*2600=5200 vs 5400 -> 200) + MID (2*2600=5200 vs 8100 -> 2900) + FWD (2*2600=5200 vs 8100 -> 2900) = 6000
            self.assertAlmostEqual(expected_ts["Angel City FC"]["unfilled_repl_min"], 6000.0, places=6)
            self.assertAlmostEqual(
                expected_ts["Atlanta NWSL"]["proj_pre_bO"],
                975.0 + 2.0 * expected_ts["Atlanta NWSL"]["squad_O"],
                places=6,
            )
            # Re-verify canonical round-trip extracted values match
            self.assertAlmostEqual(
                ws_ts.cell(2, 19).value,
                max(expected_ts[t["Team"]]["proj_pre_bElo"] for t in teams),
                places=6,
            )
            # Verify generated Team_Summary formula syntax matches exact Bayesian Talent-Anchor + IncCF equations
            ts_row_den = next(r for r in range(2, T + 1) if ws_ts.cell(r, 1).value == "Denver Summit FC")
            self.assertEqual(ws_ts.cell(ts_row_den, 3).value, f"=IF(B{ts_row_den},Z{ts_row_den},IF(O{ts_row_den}>=1000,AC{ts_row_den},AD{ts_row_den}))")
            self.assertEqual(ws_ts.cell(ts_row_den, 4).value, f"=IF(B{ts_row_den},NA(),0.5*(AE{ts_row_den}+AF{ts_row_den}))")
            self.assertEqual(ws_ts.cell(ts_row_den, 11).value, f"=IF(B{ts_row_den},2*G{ts_row_den},AE{ts_row_den}*(AG{ts_row_den}-1000)+AI{ts_row_den})")
            self.assertEqual(ws_ts.cell(ts_row_den, 12).value, f"=IF(B{ts_row_den},2*H{ts_row_den},AF{ts_row_den}*(AH{ts_row_den}-1000)+AJ{ts_row_den})")
            self.assertEqual(ws_ts.cell(ts_row_den, 16).value, f"=IF(B{ts_row_den},975+K{ts_row_den},M{ts_row_den}*(1-AE{ts_row_den})+1000*AE{ts_row_den}+K{ts_row_den})")
            self.assertEqual(ws_ts.cell(ts_row_den, 17).value, f"=IF(B{ts_row_den},975+L{ts_row_den},N{ts_row_den}*(1-AF{ts_row_den})+1000*AF{ts_row_den}+L{ts_row_den})")
            self.assertEqual(ws_ts.cell(ts_row_den, 31).value, f"=IF(B{ts_row_den},NA(),MIN(0.65,MAX(0.10,0.50+0.75*(AVERAGEIF($B$2:$B${T},FALSE,$C$2:$C${T})-C{ts_row_den}))))")
            self.assertEqual(ws_ts.cell(ts_row_den, 32).value, f"=IF(B{ts_row_den},NA(),MIN(0.65,MAX(0.10,0.30+0.75*(AVERAGEIF($B$2:$B${T},FALSE,$C$2:$C${T})-C{ts_row_den}))))")
            self.assertEqual(ws_ts.cell(ts_row_den, 33).value, f"=IF(B{ts_row_den},NA(),1000+7*(G{ts_row_den}-AVERAGEIF($B$2:$B${T},FALSE,$G$2:$G${T})))")
            self.assertEqual(ws_ts.cell(ts_row_den, 34).value, f"=IF(B{ts_row_den},NA(),1000+4.5*(H{ts_row_den}-AVERAGEIF($B$2:$B${T},FALSE,$H$2:$H${T})))")
            self.assertEqual(ws_ts.cell(ts_row_den, 35).value, f"=IF(B{ts_row_den},0,2.5*(X{ts_row_den}-AVERAGEIF($B$2:$B${T},FALSE,$X$2:$X${T})))")
            self.assertEqual(ws_ts.cell(ts_row_den, 36).value, f"=IF(B{ts_row_den},0,1.5*(Y{ts_row_den}-AVERAGEIF($B$2:$B${T},FALSE,$Y$2:$Y${T})))")

            # Verify raw XML never sets showDropDown="1" (which hides dropdown arrows in Excel/Sheets)
            with zipfile.ZipFile(out_xlsx) as zf:
                for name in zf.namelist():
                    if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                        xml_txt = zf.read(name).decode("utf-8")
                        self.assertNotIn('showDropDown="1"', xml_txt)
        finally:
            wb.close()

    def test_only_if_changed_and_preserve_selected_team(self) -> None:
        raw_xlsx = self.tmp_path / "raw.xlsx"
        first_xlsx = self.tmp_path / "first.xlsx"
        second_xlsx = self.tmp_path / "second.xlsx"
        players, teams = _build_fixture_raw_xlsx(raw_xlsx)

        rc1 = bidc.main(["--raw-xlsx", str(raw_xlsx), "--out-xlsx", str(first_xlsx), "--season", "2027"])
        self.assertEqual(rc1, 0)

        # Change selected team in Team_Explorer!B3 -> UNCHANGED must still trigger on identical canonical data
        wb = openpyxl.load_workbook(first_xlsx)
        wb["Team_Explorer"]["B3"] = "Angel City FC"
        wb.save(first_xlsx)
        wb.close()

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc2 = bidc.main(
                ["--raw-xlsx", str(raw_xlsx), "--prev-xlsx", str(first_xlsx), "--out-xlsx", str(second_xlsx), "--only-if-changed"]
            )
        self.assertEqual(rc2, 0)
        self.assertEqual(buf.getvalue().strip(), "UNCHANGED")
        self.assertFalse(second_xlsx.exists())

        # Modify a player's rating -> UPDATED and preserves selected team Angel City FC
        wb_raw = openpyxl.load_workbook(raw_xlsx)
        wb_raw["Depth_Charts"]["J2"] = 0.099  # rating_g96
        wb_raw.save(raw_xlsx)
        wb_raw.close()

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc3 = bidc.main(
                ["--raw-xlsx", str(raw_xlsx), "--prev-xlsx", str(first_xlsx), "--out-xlsx", str(second_xlsx), "--only-if-changed"]
            )
        self.assertEqual(rc3, 0)
        self.assertIn("UPDATED", buf2.getvalue())
        self.assertTrue(second_xlsx.exists())

        wb_out = openpyxl.load_workbook(second_xlsx, data_only=False)
        self.assertEqual(wb_out["Team_Explorer"]["B3"].value, "Angel City FC")
        wb_out.close()

        # Upgrading legacy Dec 12 committed workbook must report UPDATED
        legacy_path = MODEL_DIR / "2027_Projected_Depth_Charts.xlsx"
        if legacy_path.exists():
            upgraded_xlsx = self.tmp_path / "upgraded.xlsx"
            buf3 = io.StringIO()
            with redirect_stdout(buf3):
                rc4 = bidc.main(
                    ["--raw-xlsx", str(raw_xlsx), "--prev-xlsx", str(legacy_path), "--out-xlsx", str(upgraded_xlsx), "--only-if-changed"]
                )
            self.assertEqual(rc4, 0)
            self.assertIn("UPDATED", buf3.getvalue())
            self.assertTrue(upgraded_xlsx.exists())

    def test_sync_drive_file_helpers_and_mocked_io(self) -> None:
        # 1. File ID extraction
        fid = "15RmRM0F6_N7muFCh8tl6_33DgsJ3dV1O"
        self.assertEqual(sdf.extract_drive_file_id(fid), fid)
        self.assertEqual(
            sdf.extract_drive_file_id(f"https://docs.google.com/spreadsheets/d/{fid}/export?format=xlsx"),
            fid,
        )
        self.assertEqual(
            sdf.extract_drive_file_id(f"https://drive.google.com/open?id={fid}"),
            fid,
        )
        with self.assertRaises(ValueError):
            sdf.extract_drive_file_id("not-valid!")

        # 2. SA JSON parsing: raw JSON, base64, and file path
        sa_info = {"type": "service_account", "client_email": "bot@example.iam.gserviceaccount.com"}
        raw_str = json.dumps(sa_info)
        b64_str = base64.b64encode(raw_str.encode("utf-8")).decode("ascii")
        sa_file = self.tmp_path / "sa.json"
        sa_file.write_text(raw_str, encoding="utf-8")
        self.assertEqual(sdf._parse_service_account_info(raw_str)["client_email"], sa_info["client_email"])
        self.assertEqual(sdf._parse_service_account_info(b64_str)["client_email"], sa_info["client_email"])
        self.assertEqual(sdf._parse_service_account_info(str(sa_file))["client_email"], sa_info["client_email"])

        # Build valid in-memory xlsx bytes
        buf_zip = io.BytesIO()
        with zipfile.ZipFile(buf_zip, "w") as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
        xlsx_bytes = buf_zip.getvalue()

        fake_creds = mock.Mock()
        fake_creds.token = "tok_123"

        # 3. Download falls back to export endpoint on fileNotDownloadable 403
        r_403 = mock.Mock(status_code=403, ok=False, text='{"error":{"errors":[{"reason":"fileNotDownloadable"}]}}')
        r_200 = mock.Mock(status_code=200, ok=True, content=xlsx_bytes, text="")
        dl_out = self.tmp_path / "downloaded.xlsx"

        with mock.patch.object(sdf, "load_service_account_credentials", return_value=(fake_creds, "bot@example.com")):
            with mock.patch.object(sdf.requests, "get", side_effect=[r_403, r_200]) as m_get:
                sdf.download_file(f"https://docs.google.com/spreadsheets/d/{fid}/edit", dl_out)
        self.assertTrue(zipfile.is_zipfile(dl_out))
        self.assertEqual(m_get.call_count, 2)
        self.assertIn("alt=media", m_get.call_args_list[0].args[0])
        self.assertIn("/export?mimeType=", m_get.call_args_list[1].args[0])

        # 4. Upload sends PATCH with raw xlsx payload and Bearer token
        r_patch = mock.Mock(status_code=200, ok=True, text="{}")
        with mock.patch.object(sdf, "load_service_account_credentials", return_value=(fake_creds, "bot@example.com")):
            with mock.patch.object(sdf.requests, "patch", return_value=r_patch) as m_patch:
                sdf.upload_file(fid, dl_out)
        self.assertEqual(m_patch.call_count, 1)
        call_url = m_patch.call_args.args[0]
        call_kwargs = m_patch.call_args.kwargs
        self.assertIn(f"/upload/drive/v3/files/{fid}?uploadType=media", call_url)
        self.assertEqual(call_kwargs["headers"]["Authorization"], "Bearer tok_123")
        self.assertEqual(call_kwargs["headers"]["Content-Type"], sdf.XLSX_MIME)
        self.assertEqual(call_kwargs["data"], xlsx_bytes)

    def test_dimensionless_raw_xlsx_and_sa_paste_variants(self) -> None:
        import re as _re

        # 1. Strip <dimension .../> tags from every worksheet XML (mimicking R openxlsx output)
        raw_xlsx = self.tmp_path / "raw_with_dims.xlsx"
        nodim_xlsx = self.tmp_path / "raw_no_dims.xlsx"
        out_xlsx = self.tmp_path / "built_from_nodim.xlsx"
        players, teams = _build_fixture_raw_xlsx(raw_xlsx)
        with zipfile.ZipFile(raw_xlsx, "r") as zin, zipfile.ZipFile(nodim_xlsx, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.startswith("xl/worksheets/sheet") and item.filename.endswith(".xml"):
                    txt = data.decode("utf-8")
                    txt = _re.sub(r"<dimension[^>]*/>", "", txt)
                    data = txt.encode("utf-8")
                zout.writestr(item, data)
            # Mimic R openxlsx dangling drawing relationship bug that crashes openpyxl read_only=False
            dangling_rels = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" '
                'Target="../drawings/drawing1.xml"/>'
                "</Relationships>"
            )
            zout.writestr("xl/worksheets/_rels/sheet1.xml.rels", dangling_rels)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = bidc.main(["--raw-xlsx", str(nodim_xlsx), "--out-xlsx", str(out_xlsx), "--season", "2027"])
        self.assertEqual(rc, 0)
        self.assertIn("UPDATED", buf.getvalue())
        self.assertTrue(out_xlsx.exists())

        wb = openpyxl.load_workbook(out_xlsx, data_only=False)
        real_count = sum(1 for p in players if p["rating_source"] != "Replacement")
        self.assertEqual(wb["Depth_Charts"].max_row, real_count + 1)
        self.assertEqual(wb["Team_Summary"].max_row, len(teams) + 1)
        wb.close()

        # 2. Service account JSON paste variants: BOM, single-quoted, double-encoded, raw newline, escaped
        sa_info = {
            "type": "service_account",
            "client_email": "bot@example.iam.gserviceaccount.com",
            "private_key": "line1\nline2",
        }
        canonical = json.dumps(sa_info)
        with_bom = "\ufeff  " + canonical + "\n"
        single_quoted = "'" + canonical + "'"
        double_encoded = json.dumps(canonical)
        raw_newline = '{"type":"service_account","client_email":"bot@example.iam.gserviceaccount.com","private_key":"line1\nline2"}'
        escaped = canonical.replace('"', '\\"')
        b64_wrapped = base64.b64encode(canonical.encode("utf-8")).decode("ascii")
        b64_wrapped = b64_wrapped[:20] + "\n" + b64_wrapped[20:]

        for variant in (with_bom, single_quoted, double_encoded, raw_newline, escaped, b64_wrapped):
            parsed = sdf._parse_service_account_info(variant)
            self.assertEqual(parsed["client_email"], sa_info["client_email"])

        # 3. Invalid value raises safe diagnostic without leaking value text
        sentinel = "super_secret_token_value_12345"
        with self.assertRaises(RuntimeError) as ctx:
            sdf._parse_service_account_info(sentinel)
        msg = str(ctx.exception)
        self.assertNotIn(sentinel, msg)
        self.assertIn("len=", msg)
        self.assertIn("starts_brace=False", msg)
        self.assertIn("has_private_key=False", msg)


if __name__ == "__main__":
    unittest.main()
