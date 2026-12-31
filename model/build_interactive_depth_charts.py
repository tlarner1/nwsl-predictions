#!/usr/bin/env python3
"""Build the fully interactive 6-tab NWSL Projected Depth Charts workbook.

Reads the raw 4-sheet workbook exported by ``nwsl_prediction_model.R``
(``export_offseason_workbook()``) and rebuilds the interactive 6-tab Excel /
Google Sheets workbook (``Team_Explorer``, ``Depth_Charts``, ``Team_Summary``,
``How_To_Use``, ``Applied_Moves``, ``MV_Bridge_Ref``) with live minute
allocation formulas and the Bayesian Talent-Anchor + IncCF + O/D split
reversion Elo formulas.
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import posixpath
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

EXPECTED_SHEETS = [
    "Team_Explorer",
    "Depth_Charts",
    "Team_Summary",
    "How_To_Use",
    "Applied_Moves",
    "MV_Bridge_Ref",
]

POS_GROUP_ORDER = {"GK": 0, "CB": 1, "FB": 2, "MID": 3, "FWD": 4}

# Palette matching the existing interactive workbook
NAVY_DARK = "0F2537"
NAVY_MID = "1E3A5F"
BLUE_HEADER = "1D4ED8"
BLUE_EDIT_BG = "DBEAFE"
BLUE_TEXT = "1E3A8A"
SLATE_SUB_BG = "E2E8F0"
SLATE_ZEBRA = "F8FAFC"
SLATE_CARD_BG = "F1F5F9"
SLATE_TEXT = "0F172A"
SLATE_MUTED = "475569"
AMBER_TIP_BG = "FFFBEB"
GREEN_BG = "DCFCE7"
GREEN_TEXT = "166534"
TEAL_BG = "CCFBF1"
TEAL_TEXT = "115E59"
AMBER_BG = "FEF3C7"
AMBER_TEXT = "92400E"
RED_BG = "FEE2E2"
RED_TEXT = "991B1B"
BORDER_COLOR = "CBD5E1"
WHITE = "FFFFFF"

THIN_SIDE = Side(border_style="thin", color=BORDER_COLOR)
MED_NAVY = Side(border_style="medium", color=NAVY_DARK)
CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
HEADER_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=MED_NAVY, bottom=MED_NAVY)

DC_VISIBLE_HEADERS = [
    "team_name",
    "pos_group",
    "position",
    "player_name",
    "role",
    "min_override",
    "proj_min",
    "baseline_min",
    "min_delta",
    "prior_team_min",
    "is_returning",
    "rating_g96",
    "off_g96",
    "def_g96",
    "proj_season_gplus",
    "rating_source",
]

DC_HIDDEN_HEADERS = [
    "_grp_key",          # Q
    "_grp_budget",       # R
    "_grp_max",          # S
    "_talent_prior",     # T
    "_base_prio",        # U
    "_is_locked",        # V
    "_raw_lock",         # W
    "_lock_min",         # X
    "_indiv_cap",        # Y
    "_eff_prio",         # Z
    "_weight",           # AA
    "_pass1_min",        # AB
    "_w_pass2",          # AC
    "_pass2_min",        # AD
    "_w_pass3",          # AE
    "_proj_o_g",         # AF
    "_proj_d_g",         # AG
    "_ret_min_credit",   # AH
    "_team_slot_key",    # AI
    "_ret_pos_credit",   # AJ
    "_ret_neg_credit",   # AK
    "_prior_min_norm",   # AL
    "_prev_alloc_min",   # AM
    "_inc_min",          # AN
    "_inc_o_g",          # AO
    "_inc_d_g",          # AP
]

DC_ALL_HEADERS = DC_VISIBLE_HEADERS + DC_HIDDEN_HEADERS

TS_HEADERS = [
    "Team",               # A
    "is_expansion",       # B
    "continuity_pct",     # C
    "reversion_rate",     # D
    "prev_alloc_O",       # E
    "prev_alloc_D",       # F
    "squad_O",            # G
    "squad_D",            # H
    "net_O_goals",        # I
    "net_D_goals",        # J
    "d_O_Elo",            # K
    "d_D_Elo",            # L
    "end_bO",             # M
    "end_bD",             # N
    "end_bElo",           # O
    "proj_pre_bO",        # P
    "proj_pre_bD",        # Q
    "proj_pre_bElo",      # R
    "baseline_pre_bElo",  # S
    "live_elo_delta",     # T
    "unfilled_repl_min",  # U
    "_repl_O",            # V (hidden)
    "_repl_D",            # W (hidden)
    "_inc_cf_O",          # X (hidden)
    "_inc_cf_D",          # Y (hidden)
    "raw_continuity_pct", # Z
    "_prev_pos_denom",    # AA (hidden)
    "_prev_neg_denom",    # AB (hidden)
    "pos_continuity_pct", # AC
    "neg_continuity_pct", # AD
    "reversion_rate_O",   # AE
    "reversion_rate_D",   # AF
    "prior_O_Elo",        # AG
    "prior_D_Elo",        # AH
    "inc_O_Elo",          # AI
    "inc_D_Elo",          # AJ
]

TS_HIDDEN_COLS = {"V", "W", "X", "Y", "AA", "AB"}


def _clean_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in {"na", "nan", "null", "none"}:
        return None
    return s


def _clean_role(val: Any) -> str | None:
    s = _clean_str(val)
    if s is None or s.startswith("="):
        return None
    if s.lower() in {"auto", "replacement"}:
        return None
    return s


def _to_float(val: Any, default: float | None = None) -> float | None:
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    s = str(val).strip()
    if not s or s.startswith("=") or s.lower() in {"na", "nan", "null", "none"}:
        return default
    try:
        f = float(s)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except ValueError:
        return default


def _to_num_or_int(val: Any, default: float | int | None = None) -> float | int | None:
    f = _to_float(val, None)
    if f is None:
        return default
    if abs(f - round(f)) < 1e-9:
        return int(round(f))
    return f


def _to_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in {"true", "t", "1", "yes"}:
        return True
    if s in {"false", "f", "0", "no"}:
        return False
    return default


def _round_cmp(val: Any, ndigits: int = 8) -> Any:
    if val is None or isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        if math.isnan(val) or math.isinf(val):
            return None
        return round(float(val), ndigits)
    if isinstance(val, (dt.datetime, dt.date)):
        return val.isoformat()[:10]
    s = str(val).strip()
    if s.lower() in {"", "na", "nan", "null", "none"}:
        return None
    try:
        f = float(s)
        if not (math.isnan(f) or math.isinf(f)):
            return round(f, ndigits)
    except ValueError:
        pass
    return s


_OOXML_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_OOXML_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _col_ref_to_idx(ref: str) -> int | None:
    col = 0
    seen = False
    for ch in ref:
        if "A" <= ch <= "Z":
            col = col * 26 + (ord(ch) - ord("A") + 1)
            seen = True
        elif "a" <= ch <= "z":
            col = col * 26 + (ord(ch) - ord("a") + 1)
            seen = True
        else:
            break
    return (col - 1) if seen else None


def _parse_numeric_text(txt: str) -> int | float | str:
    s = txt.strip()
    if not s:
        return ""
    try:
        if "." not in s and "e" not in s and "E" not in s:
            return int(s)
        return float(s)
    except ValueError:
        return s


def _read_xlsx_sheets(path: Path, data_only: bool = True) -> tuple[list[str], dict[str, dict[int, list[Any]]]]:
    """Read all worksheets from an .xlsx archive directly via XML (ignoring dimensions/drawings)."""
    ns = {"m": _OOXML_MAIN}
    sheet_order: list[str] = []
    sheets_out: dict[str, dict[int, list[Any]]] = {}

    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            t_tag = f"{{{_OOXML_MAIN}}}t"
            for si in ss_root.findall("m:si", ns):
                shared_strings.append("".join(el.text or "" for el in si.iter(t_tag)))

        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rid_to_target: dict[str, str] = {}
        for rel in rels_root:
            rid = rel.attrib.get("Id")
            target = (rel.attrib.get("Target") or "").lstrip("/")
            if not rid or not target:
                continue
            if not target.startswith("xl/"):
                target = posixpath.normpath(posixpath.join("xl", target))
            else:
                target = posixpath.normpath(target)
            rid_to_target[rid] = target

        t_tag = f"{{{_OOXML_MAIN}}}t"
        for sh in wb_root.findall(".//m:sheets/m:sheet", ns):
            name = sh.attrib.get("name", "")
            rid = sh.attrib.get(_OOXML_REL_ID, "")
            target = rid_to_target.get(rid, "")
            if not name or not target or target not in names:
                continue
            sheet_order.append(name)
            s_root = ET.fromstring(zf.read(target))
            row_map: dict[int, list[Any]] = {}
            next_row_num = 1
            for row_el in s_root.findall(".//m:sheetData/m:row", ns):
                r_attr = row_el.attrib.get("r")
                row_num = int(r_attr) if (r_attr and r_attr.isdigit()) else next_row_num
                next_row_num = row_num + 1
                cells: dict[int, Any] = {}
                next_col = 0
                for c_el in row_el.findall("m:c", ns):
                    ref = c_el.attrib.get("r", "")
                    col_idx = _col_ref_to_idx(ref) if ref else None
                    if col_idx is None:
                        col_idx = next_col
                    next_col = col_idx + 1

                    c_type = c_el.attrib.get("t", "")
                    f_el = c_el.find("m:f", ns)
                    v_el = c_el.find("m:v", ns)
                    is_el = c_el.find("m:is", ns)

                    val: Any = None
                    if not data_only and f_el is not None and f_el.text:
                        val = "=" + f_el.text
                    elif c_type == "s":
                        if v_el is not None and v_el.text is not None:
                            s_idx = int(v_el.text)
                            val = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else None
                    elif c_type == "inlineStr":
                        if is_el is not None:
                            val = "".join(el.text or "" for el in is_el.iter(t_tag))
                    elif c_type == "str":
                        val = v_el.text if v_el is not None else ""
                    elif c_type == "b":
                        val = (v_el.text == "1") if (v_el is not None and v_el.text is not None) else False
                    elif c_type == "e":
                        val = None
                    elif v_el is not None and v_el.text is not None:
                        val = _parse_numeric_text(v_el.text)

                    if val is not None:
                        cells[col_idx] = val

                if cells:
                    max_c = max(cells.keys()) + 1
                    row_map[row_num] = [cells.get(i) for i in range(max_c)]
            sheets_out[name] = row_map

    return sheet_order, sheets_out


def _rows_from_map(row_map: dict[int, list[Any]] | None) -> list[list[Any]]:
    if not row_map:
        return []
    return [row_map[r] for r in sorted(row_map.keys())]


def _read_sheet_dicts(sheets: dict[str, dict[int, list[Any]]], sheet_name: str) -> tuple[list[str], list[dict[str, Any]]]:
    rows = _rows_from_map(sheets.get(sheet_name))
    if not rows:
        return [], []
    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    out: list[dict[str, Any]] = []
    for row in rows[1:]:
        if all(c is None or str(c).strip() == "" for c in row):
            continue
        item: dict[str, Any] = {}
        for i, h in enumerate(headers):
            if not h:
                continue
            item[h] = row[i] if i < len(row) else None
        out.append(item)
    return headers, out


def _read_sheet_table(sheets: dict[str, dict[int, list[Any]]], sheet_name: str) -> tuple[list[str], list[list[Any]]]:
    rows = _rows_from_map(sheets.get(sheet_name))
    if not rows:
        return [], []
    raw_headers = list(rows[0])
    last_idx = -1
    for i, h in enumerate(raw_headers):
        if h is not None and str(h).strip() != "":
            last_idx = i
    if last_idx < 0:
        return [], []
    headers = [str(raw_headers[i]).strip() if raw_headers[i] is not None else "" for i in range(last_idx + 1)]
    data_rows: list[list[Any]] = []
    for row in rows[1:]:
        sliced = [row[i] if i < len(row) else None for i in range(last_idx + 1)]
        if all(c is None or str(c).strip() == "" for c in sliced):
            continue
        data_rows.append(sliced)
    return headers, data_rows


def _is_replacement_row(rec: dict[str, Any]) -> bool:
    rsrc = (_clean_str(rec.get("rating_source")) or "").lower()
    role = (_clean_str(rec.get("role")) or "").lower()
    pname = (_clean_str(rec.get("player_name")) or "").lower()
    return rsrc == "replacement" or role == "replacement" or pname.startswith("replacement (")


def _extract_raw_payload(raw_xlsx: Path) -> dict[str, Any]:
    _, sheets = _read_xlsx_sheets(raw_xlsx, data_only=True)
    _, dc_raw = _read_sheet_dicts(sheets, "Depth_Charts")
    _, ts_raw = _read_sheet_dicts(sheets, "Team_Summary")
    am_headers, am_rows = _read_sheet_table(sheets, "Applied_Moves")
    mv_headers, mv_rows = _read_sheet_table(sheets, "MV_Bridge_Ref")

    dc_rows: list[dict[str, Any]] = []
    for rec in dc_raw:
        team = _clean_str(rec.get("team_name"))
        player = _clean_str(rec.get("player_name"))
        if not team or not player or _is_replacement_row(rec):
            continue
        prior_min = _to_float(rec.get("prior_team_min"), 0.0) or 0.0
        prior_min_norm = _to_float(rec.get("prior_min_norm"), prior_min)
        if prior_min_norm is None:
            prior_min_norm = prior_min
        prev_alloc_min = _to_float(rec.get("prev_alloc_min"), 0.0)
        if prev_alloc_min is None:
            prev_alloc_min = 0.0
        min_ov = _to_float(rec.get("min_override"), None)
        if min_ov is not None and min_ov < 0:
            min_ov = None
        proj_min = _to_float(rec.get("proj_min"), 0.0) or 0.0
        dc_rows.append(
            {
                "team_name": team,
                "pos_group": (_clean_str(rec.get("pos_group")) or "MID").upper(),
                "position": (_clean_str(rec.get("position")) or "CM").upper(),
                "player_name": player,
                "role": _clean_role(rec.get("role")),
                "min_override": min_ov if min_ov is None else (int(round(min_ov)) if abs(min_ov - round(min_ov)) < 1e-9 else min_ov),
                "baseline_min": proj_min,
                "prior_team_min": prior_min,
                "is_returning": _to_bool(rec.get("is_returning"), False),
                "rating_g96": _to_float(rec.get("rating_g96"), 0.0) or 0.0,
                "off_g96": _to_float(rec.get("off_g96"), 0.0) or 0.0,
                "def_g96": _to_float(rec.get("def_g96"), 0.0) or 0.0,
                "rating_source": _clean_str(rec.get("rating_source")) or "ASA_3yr",
                "prior_min_norm": prior_min_norm,
                "prev_alloc_min": prev_alloc_min,
            }
        )

    dc_rows.sort(
        key=lambda r: (
            r["team_name"],
            POS_GROUP_ORDER.get(r["pos_group"], 99),
            -r["baseline_min"],
            r["player_name"],
        )
    )

    ts_rows: list[dict[str, Any]] = []
    for rec in ts_raw:
        team = _clean_str(rec.get("Team"))
        if not team:
            continue
        is_exp = _to_bool(rec.get("is_expansion"), False)
        prev_alloc_O = _to_float(rec.get("prev_alloc_O"), None)
        if prev_alloc_O is None:
            prev_alloc_O = _to_float(rec.get("prev_squad_O"), 0.0) or 0.0
        prev_alloc_D = _to_float(rec.get("prev_alloc_D"), None)
        if prev_alloc_D is None:
            prev_alloc_D = _to_float(rec.get("prev_squad_D"), 0.0) or 0.0
        end_bO = None if is_exp else _to_float(rec.get("end_bO"), None)
        end_bD = None if is_exp else _to_float(rec.get("end_bD"), None)
        baseline_pre = _to_float(rec.get("proj_pre_bElo"), None)
        if baseline_pre is None:
            baseline_pre = _to_float(rec.get("baseline_pre_bElo"), 1000.0)
        ts_rows.append(
            {
                "Team": team,
                "is_expansion": is_exp,
                "prev_alloc_O": 0.0 if is_exp else prev_alloc_O,
                "prev_alloc_D": 0.0 if is_exp else prev_alloc_D,
                "end_bO": end_bO,
                "end_bD": end_bD,
                "baseline_pre_bElo": baseline_pre if baseline_pre is not None else 1000.0,
                "_prev_pos_denom": _to_float(rec.get("prev_pos_denom"), None)
                if rec.get("prev_pos_denom") is not None
                else (_to_float(rec.get("_prev_pos_denom"), 0.0) or 0.0),
                "_prev_neg_denom": _to_float(rec.get("prev_neg_denom"), None)
                if rec.get("prev_neg_denom") is not None
                else (_to_float(rec.get("_prev_neg_denom"), 0.0) or 0.0),
            }
        )

    for row in ts_rows:
        if row["_prev_pos_denom"] is None:
            row["_prev_pos_denom"] = 0.0
        if row["_prev_neg_denom"] is None:
            row["_prev_neg_denom"] = 0.0

    ts_rows.sort(key=lambda r: (-r["baseline_pre_bElo"], r["Team"]))

    return {
        "dc_rows": dc_rows,
        "ts_rows": ts_rows,
        "am_headers": am_headers,
        "am_rows": am_rows,
        "mv_headers": mv_headers,
        "mv_rows": mv_rows,
    }


def _canonical_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    dc_canon = [
        tuple(
            _round_cmp(r[k])
            for k in (
                "team_name",
                "pos_group",
                "position",
                "player_name",
                "role",
                "min_override",
                "baseline_min",
                "prior_team_min",
                "is_returning",
                "rating_g96",
                "off_g96",
                "def_g96",
                "rating_source",
                "prior_min_norm",
                "prev_alloc_min",
            )
        )
        for r in payload["dc_rows"]
    ]
    ts_canon = [
        tuple(
            _round_cmp(r[k])
            for k in (
                "Team",
                "is_expansion",
                "prev_alloc_O",
                "prev_alloc_D",
                "end_bO",
                "end_bD",
                "baseline_pre_bElo",
                "_prev_pos_denom",
                "_prev_neg_denom",
            )
        )
        for r in payload["ts_rows"]
    ]
    am_canon = (
        tuple(payload["am_headers"]),
        [tuple(_round_cmp(v) for v in row) for row in payload["am_rows"]],
    )
    mv_canon = (
        tuple(payload["mv_headers"]),
        [tuple(_round_cmp(v) for v in row) for row in payload["mv_rows"]],
    )
    return {
        "dc": dc_canon,
        "ts": ts_canon,
        "am": am_canon,
        "mv": mv_canon,
    }


def _inspect_prev_workbook(prev_xlsx: Path | None) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Return ``(has_current_schema, selected_team, canonical_snapshot)``."""
    if prev_xlsx is None or not prev_xlsx.exists():
        return False, None, None
    try:
        sheet_names, sheets = _read_xlsx_sheets(prev_xlsx, data_only=False)

        selected_team: str | None = None
        te_rows = sheets.get("Team_Explorer")
        if te_rows and 3 in te_rows and len(te_rows[3]) > 1:
            b3 = te_rows[3][1]
            if b3 is not None and not str(b3).startswith("="):
                selected_team = _clean_str(b3)

        if sheet_names != EXPECTED_SHEETS:
            return False, selected_team, None

        dc_headers, dc_raw = _read_sheet_dicts(sheets, "Depth_Charts")
        ts_headers, ts_raw = _read_sheet_dicts(sheets, "Team_Summary")
        am_headers, am_rows = _read_sheet_table(sheets, "Applied_Moves")
        mv_headers, mv_rows = _read_sheet_table(sheets, "MV_Bridge_Ref")

        has_schema = (
            dc_headers == DC_ALL_HEADERS
            and ts_headers == TS_HEADERS
            and len(dc_raw) > 0
            and len(ts_raw) > 0
        )
        if not has_schema:
            return False, selected_team, None

        dc_rows: list[dict[str, Any]] = []
        for rec in dc_raw:
            team = _clean_str(rec.get("team_name"))
            player = _clean_str(rec.get("player_name"))
            if not team or not player:
                continue
            dc_rows.append(
                {
                    "team_name": team,
                    "pos_group": (_clean_str(rec.get("pos_group")) or "").upper(),
                    "position": (_clean_str(rec.get("position")) or "").upper(),
                    "player_name": player,
                    "role": _clean_role(rec.get("role")),
                    "min_override": _to_float(rec.get("min_override"), None),
                    "baseline_min": _to_float(rec.get("baseline_min"), 0.0) or 0.0,
                    "prior_team_min": _to_float(rec.get("prior_team_min"), 0.0) or 0.0,
                    "is_returning": _to_bool(rec.get("is_returning"), False),
                    "rating_g96": _to_float(rec.get("rating_g96"), 0.0) or 0.0,
                    "off_g96": _to_float(rec.get("off_g96"), 0.0) or 0.0,
                    "def_g96": _to_float(rec.get("def_g96"), 0.0) or 0.0,
                    "rating_source": _clean_str(rec.get("rating_source")) or "",
                    "prior_min_norm": _to_float(rec.get("_prior_min_norm"), 0.0) or 0.0,
                    "prev_alloc_min": _to_float(rec.get("_prev_alloc_min"), 0.0) or 0.0,
                }
            )

        ts_rows: list[dict[str, Any]] = []
        for rec in ts_raw:
            team = _clean_str(rec.get("Team"))
            if not team:
                continue
            is_exp = _to_bool(rec.get("is_expansion"), False)
            ts_rows.append(
                {
                    "Team": team,
                    "is_expansion": is_exp,
                    "prev_alloc_O": _to_float(rec.get("prev_alloc_O"), 0.0) or 0.0,
                    "prev_alloc_D": _to_float(rec.get("prev_alloc_D"), 0.0) or 0.0,
                    "end_bO": None if is_exp else _to_float(rec.get("end_bO"), None),
                    "end_bD": None if is_exp else _to_float(rec.get("end_bD"), None),
                    "baseline_pre_bElo": _to_float(rec.get("baseline_pre_bElo"), 0.0) or 0.0,
                    "_prev_pos_denom": _to_float(rec.get("_prev_pos_denom"), 0.0) or 0.0,
                    "_prev_neg_denom": _to_float(rec.get("_prev_neg_denom"), 0.0) or 0.0,
                }
            )

        prev_payload = {
            "dc_rows": dc_rows,
            "ts_rows": ts_rows,
            "am_headers": am_headers,
            "am_rows": am_rows,
            "mv_headers": mv_headers,
            "mv_rows": mv_rows,
        }
        return True, selected_team, _canonical_snapshot(prev_payload)
    except Exception:
        return False, None, None


def _fill(color: str) -> PatternFill:
    return PatternFill(fill_type="solid", start_color=color, end_color=color)


def _font(size: int = 10, bold: bool = False, italic: bool = False, color: str = SLATE_TEXT) -> Font:
    return Font(name="Calibri", size=size, bold=bold, italic=italic, color=color)


def _add_role_cf(ws: openpyxl.worksheet.worksheet.Worksheet, sqref: str) -> None:
    rules = [
        ("Main Starter", GREEN_BG, GREEN_TEXT),
        ("Starter", TEAL_BG, TEAL_TEXT),
        ("Backup", AMBER_BG, AMBER_TEXT),
        ("SEI / Out", RED_BG, RED_TEXT),
    ]
    for label, bg, fg in rules:
        ws.conditional_formatting.add(
            sqref,
            CellIsRule(
                operator="equal",
                formula=[f'"{label}"'],
                fill=_fill(bg),
                font=_font(10, bold=True, color=fg),
            ),
        )


def _add_delta_cf(ws: openpyxl.worksheet.worksheet.Worksheet, sqref: str, threshold: str = "1") -> None:
    ws.conditional_formatting.add(
        sqref,
        CellIsRule(
            operator="greaterThan",
            formula=[threshold],
            font=_font(10, bold=True, color=GREEN_TEXT),
        ),
    )
    ws.conditional_formatting.add(
        sqref,
        CellIsRule(
            operator="lessThan",
            formula=[f"-{threshold}"],
            font=_font(10, bold=True, color=RED_TEXT),
        ),
    )


def _build_depth_charts_sheet(ws: openpyxl.worksheet.worksheet.Worksheet, dc_rows: list[dict[str, Any]]) -> int:
    L = len(dc_rows) + 1
    ws.freeze_panes = "E2"
    ws.auto_filter.ref = f"A1:P{L}"

    # Row 1 headers
    for c_idx, h in enumerate(DC_ALL_HEADERS, start=1):
        cell = ws.cell(row=1, column=c_idx, value=h)
        is_edit = c_idx in (5, 6)
        cell.fill = _fill(BLUE_HEADER if is_edit else NAVY_DARK)
        cell.font = _font(10, bold=True, color=WHITE)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = HEADER_BORDER
    ws.row_dimensions[1].height = 24

    for idx, rec in enumerate(dc_rows):
        r = idx + 2
        row_bg = SLATE_ZEBRA if idx % 2 == 1 else WHITE

        values: dict[int, Any] = {
            1: rec["team_name"],
            2: rec["pos_group"],
            3: rec["position"],
            4: rec["player_name"],
            5: rec["role"],
            6: rec["min_override"],
            7: (
                f"=IF(AE{r}=0,AD{r},"
                f"MIN(Y{r},AD{r}+MAX(0,R{r}-SUMIFS($AD$2:$AD${L},$Q$2:$Q${L},Q{r}))"
                f"*AE{r}/SUMIFS($AE$2:$AE${L},$Q$2:$Q${L},Q{r})))"
            ),
            8: rec["baseline_min"],
            9: f"=G{r}-H{r}",
            10: rec["prior_team_min"],
            11: bool(rec["is_returning"]),
            12: rec["rating_g96"],
            13: rec["off_g96"],
            14: rec["def_g96"],
            15: f"=(G{r}/96)*L{r}",
            16: rec["rating_source"],
            # Hidden helper columns Q..AP (cols 17..42)
            17: f'=A{r}&"|"&B{r}',                                                                     # Q _grp_key
            18: f'=IF(B{r}="GK",2700,IF(OR(B{r}="CB",B{r}="FB"),5400,8100))',                          # R _grp_budget
            19: f'=IF(B{r}="GK",2700,2600)',                                                           # S _grp_max
            20: f"=MAX(250,MIN(S{r},1250+L{r}*16000))",                                                # T _talent_prior
            21: (
                f"=IF(AND(K{r}=TRUE,AL{r}>0),0.65*MIN(S{r},AL{r})+0.35*T{r},"
                f'T{r}*IF(P{r}="Rookie_Tier_1",0.80,IF(P{r}="Rookie_Tier_2",0.55,IF(P{r}="Rookie_Tier_3",0.45,1))))'
            ),                                                                                         # U _base_prio
            22: f'=IF(ISNUMBER(F{r}),1,IF(E{r}="Main Starter",1,0))',                                  # V _is_locked
            23: f'=IF(ISNUMBER(F{r}),MAX(0,MIN(S{r},F{r})),IF(E{r}="Main Starter",IF(B{r}="GK",2600,2400),0))',  # W _raw_lock
            24: f"=IF(V{r}=1,W{r}*MIN(1,IF(SUMIFS($W$2:$W${L},$Q$2:$Q${L},Q{r})>0,R{r}/SUMIFS($W$2:$W${L},$Q$2:$Q${L},Q{r}),1)),0)",  # X _lock_min
            25: f'=IF(V{r}=1,X{r},IF(OR(E{r}="SEI / Out",E{r}="SEI",E{r}="Out"),0,IF(E{r}="Backup",MIN(S{r},800),S{r})))',  # Y _indiv_cap
            26: f'=IF(V{r}=1,0,IF(OR(E{r}="SEI / Out",E{r}="SEI",E{r}="Out"),0,IF(E{r}="Backup",U{r}*0.35,IF(E{r}="Starter",MAX(U{r}*1.45,2200),U{r}))))',  # Z _eff_prio
            27: f"=IF(AND(V{r}=0,Y{r}>0,Z{r}>0),Z{r}^1.6,0)",                                         # AA _weight
            28: f"=IF(V{r}=1,X{r},IF(AA{r}=0,0,MIN(Y{r},MAX(0,R{r}-SUMIFS($X$2:$X${L},$Q$2:$Q${L},Q{r}))*AA{r}/SUMIFS($AA$2:$AA${L},$Q$2:$Q${L},Q{r}))))",  # AB _pass1_min
            29: f"=IF(AND(V{r}=0,AA{r}>0,AB{r}<Y{r}-0.01),AA{r},0)",                                  # AC _w_pass2
            30: f"=IF(AC{r}=0,AB{r},MIN(Y{r},AB{r}+MAX(0,R{r}-SUMIFS($AB$2:$AB${L},$Q$2:$Q${L},Q{r}))*AC{r}/SUMIFS($AC$2:$AC${L},$Q$2:$Q${L},Q{r})))",  # AD _pass2_min
            31: f"=IF(AND(V{r}=0,AA{r}>0,AD{r}<Y{r}-0.01),AA{r},0)",                                  # AE _w_pass3
            32: f"=(G{r}/96)*M{r}",                                                                    # AF _proj_o_g
            33: f"=(G{r}/96)*N{r}",                                                                    # AG _proj_d_g
            34: f"=IF(K{r}=TRUE,MIN(G{r},AL{r}),0)",                                                   # AH _ret_min_credit
            35: f'=A{r}&"|"&COUNTIFS($A$2:A{r},A{r})',                                                 # AI _team_slot_key
            36: f"=IF(K{r}=TRUE,MIN(G{r},AL{r})*MAX(0,L{r}+0.025),0)",                                 # AJ _ret_pos_credit
            37: f"=IF(K{r}=TRUE,MIN(G{r},AL{r})*MAX(0,0.025-L{r}),0)",                                 # AK _ret_neg_credit
            38: rec["prior_min_norm"],                                                                 # AL _prior_min_norm
            39: rec["prev_alloc_min"],                                                                 # AM _prev_alloc_min
            40: f"=IF(K{r}=TRUE,MAX(0,G{r}-AM{r}),G{r})",                                              # AN _inc_min
            41: f"=(AN{r}/96)*M{r}",                                                                   # AO _inc_o_g
            42: f"=(AN{r}/96)*N{r}",                                                                   # AP _inc_d_g
        }

        for c_idx, val in values.items():
            cell = ws.cell(row=r, column=c_idx, value=val)
            cell.border = CELL_BORDER
            if c_idx in (5, 6):
                cell.fill = _fill(BLUE_EDIT_BG)
                cell.font = _font(10, bold=(c_idx == 5), color=BLUE_TEXT)
            elif c_idx <= 16:
                cell.fill = _fill(row_bg)
                cell.font = _font(10, color=SLATE_TEXT)

            if c_idx in (1, 4):
                cell.alignment = Alignment(horizontal="left", vertical="center")
            elif c_idx in (2, 3, 5, 11, 16):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="right", vertical="center")

            if c_idx in (6, 7, 8, 10):
                cell.number_format = "#,##0"
            elif c_idx == 9:
                cell.number_format = "+#,##0;-#,##0;0"
            elif c_idx in (12, 13, 14):
                cell.number_format = "+0.000;-0.000;0.000"
            elif c_idx == 15:
                cell.number_format = "+0.00;-0.00;0.00"

    # Data validations (showDropDown=False displays the dropdown arrow in OOXML)
    if L >= 2:
        dv_role = DataValidation(
            type="list",
            formula1='"Main Starter,Starter,Auto,Rotation,Backup,SEI / Out"',
            allow_blank=True,
            showDropDown=False,
        )
        ws.add_data_validation(dv_role)
        dv_role.add(f"E2:E{L}")

        dv_min = DataValidation(
            type="decimal",
            operator="between",
            formula1="0",
            formula2="2700",
            allow_blank=True,
            showDropDown=False,
        )
        ws.add_data_validation(dv_min)
        dv_min.add(f"F2:F{L}")

        _add_role_cf(ws, f"E2:E{L}")
        _add_delta_cf(ws, f"I2:I{L}", "1")

    widths = {
        "A": 24, "B": 10, "C": 9, "D": 24, "E": 15, "F": 13, "G": 12, "H": 12,
        "I": 11, "J": 14, "K": 12, "L": 11, "M": 10, "N": 10, "O": 15, "P": 14,
    }
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    for c_idx in range(17, len(DC_ALL_HEADERS) + 1):
        col = get_column_letter(c_idx)
        ws.column_dimensions[col].width = 12
        ws.column_dimensions[col].hidden = True

    return L


def _repl_gap_sum_expr(row: int, dc_last: int, grp: str, budget: int) -> str:
    return (
        f"MAX(0,{budget}-SUMIFS(Depth_Charts!$G$2:$G${dc_last},"
        f"Depth_Charts!$A$2:$A${dc_last},A{row},"
        f'Depth_Charts!$B$2:$B${dc_last},"{grp}"))'
    )


def _build_team_summary_sheet(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    ts_rows: list[dict[str, Any]],
    dc_last: int,
) -> int:
    T = len(ts_rows) + 1
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:U{T}"

    for c_idx, h in enumerate(TS_HEADERS, start=1):
        cell = ws.cell(row=1, column=c_idx, value=h)
        cell.fill = _fill(NAVY_DARK)
        cell.font = _font(10, bold=True, color=WHITE)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = HEADER_BORDER
    ws.row_dimensions[1].height = 24

    for idx, rec in enumerate(ts_rows):
        r = idx + 2
        row_bg = SLATE_ZEBRA if idx % 2 == 1 else WHITE
        is_exp = bool(rec["is_expansion"])

        g_gk = _repl_gap_sum_expr(r, dc_last, "GK", 2700)
        g_cb = _repl_gap_sum_expr(r, dc_last, "CB", 5400)
        g_fb = _repl_gap_sum_expr(r, dc_last, "FB", 5400)
        g_mid = _repl_gap_sum_expr(r, dc_last, "MID", 8100)
        g_fwd = _repl_gap_sum_expr(r, dc_last, "FWD", 8100)

        values: dict[int, Any] = {
            1: rec["Team"],                                                                        # A Team
            2: is_exp,                                                                             # B is_expansion
            3: f"=IF(B{r},Z{r},IF(O{r}>=1000,AC{r},AD{r}))",                                       # C continuity_pct
            4: f"=IF(B{r},NA(),0.5*(AE{r}+AF{r}))",                                                # D reversion_rate
            5: rec["prev_alloc_O"],                                                                # E prev_alloc_O
            6: rec["prev_alloc_D"],                                                                # F prev_alloc_D
            7: f"=SUMIFS(Depth_Charts!$AF$2:$AF${dc_last},Depth_Charts!$A$2:$A${dc_last},A{r})+V{r}",  # G squad_O
            8: f"=SUMIFS(Depth_Charts!$AG$2:$AG${dc_last},Depth_Charts!$A$2:$A${dc_last},A{r})+W{r}",  # H squad_D
            9: f"=IF(B{r},G{r},G{r}-E{r})",                                                        # I net_O_goals
            10: f"=IF(B{r},H{r},H{r}-F{r})",                                                       # J net_D_goals
            11: f"=IF(B{r},2*G{r},AE{r}*(AG{r}-1000)+AI{r})",                                      # K d_O_Elo
            12: f"=IF(B{r},2*H{r},AF{r}*(AH{r}-1000)+AJ{r})",                                      # L d_D_Elo
            13: None if is_exp else rec["end_bO"],                                                 # M end_bO
            14: None if is_exp else rec["end_bD"],                                                 # N end_bD
            15: f"=IF(B{r},NA(),0.5*(M{r}+N{r}))",                                                 # O end_bElo
            16: f"=IF(B{r},975+K{r},M{r}*(1-AE{r})+1000*AE{r}+K{r})",                              # P proj_pre_bO
            17: f"=IF(B{r},975+L{r},N{r}*(1-AF{r})+1000*AF{r}+L{r})",                              # Q proj_pre_bD
            18: f"=0.5*(P{r}+Q{r})",                                                               # R proj_pre_bElo
            19: rec["baseline_pre_bElo"],                                                          # S baseline_pre_bElo
            20: f"=R{r}-S{r}",                                                                     # T live_elo_delta
            21: f"={g_gk}+{g_cb}+{g_fb}+{g_mid}+{g_fwd}",                                          # U unfilled_repl_min
            22: f"=(-0.025/96)*(0.05*{g_gk}+0.25*{g_cb}+0.45*{g_fb}+0.55*{g_mid}+0.88*{g_fwd})",   # V _repl_O (hidden)
            23: f"=(-0.025/96)*(0.95*{g_gk}+0.75*{g_cb}+0.55*{g_fb}+0.45*{g_mid}+0.12*{g_fwd})",   # W _repl_D (hidden)
            24: f"=SUMIFS(Depth_Charts!$AO$2:$AO${dc_last},Depth_Charts!$A$2:$A${dc_last},A{r})+V{r}",  # X _inc_cf_O (hidden)
            25: f"=SUMIFS(Depth_Charts!$AP$2:$AP${dc_last},Depth_Charts!$A$2:$A${dc_last},A{r})+W{r}",  # Y _inc_cf_D (hidden)
            26: f"=SUMIFS(Depth_Charts!$AH$2:$AH${dc_last},Depth_Charts!$A$2:$A${dc_last},A{r})/29700",  # Z raw_continuity_pct
            27: rec["_prev_pos_denom"],                                                            # AA _prev_pos_denom (hidden)
            28: rec["_prev_neg_denom"],                                                            # AB _prev_neg_denom (hidden)
            29: f"=IF(AA{r}>0.000001,MIN(1,MAX(0,SUMIFS(Depth_Charts!$AJ$2:$AJ${dc_last},Depth_Charts!$A$2:$A${dc_last},A{r})/AA{r})),Z{r})",  # AC pos_continuity_pct
            30: f"=IF(AB{r}>0.000001,MIN(1,MAX(0,SUMIFS(Depth_Charts!$AK$2:$AK${dc_last},Depth_Charts!$A$2:$A${dc_last},A{r})/AB{r})),Z{r})",  # AD neg_continuity_pct
            31: f"=IF(B{r},NA(),MIN(0.65,MAX(0.10,0.50+0.75*(AVERAGEIF($B$2:$B${T},FALSE,$C$2:$C${T})-C{r}))))",  # AE reversion_rate_O
            32: f"=IF(B{r},NA(),MIN(0.65,MAX(0.10,0.30+0.75*(AVERAGEIF($B$2:$B${T},FALSE,$C$2:$C${T})-C{r}))))",  # AF reversion_rate_D
            33: f"=IF(B{r},NA(),1000+7*(G{r}-AVERAGEIF($B$2:$B${T},FALSE,$G$2:$G${T})))",          # AG prior_O_Elo
            34: f"=IF(B{r},NA(),1000+4.5*(H{r}-AVERAGEIF($B$2:$B${T},FALSE,$H$2:$H${T})))",        # AH prior_D_Elo
            35: f"=IF(B{r},0,2.5*(X{r}-AVERAGEIF($B$2:$B${T},FALSE,$X$2:$X${T})))",                # AI inc_O_Elo
            36: f"=IF(B{r},0,1.5*(Y{r}-AVERAGEIF($B$2:$B${T},FALSE,$Y$2:$Y${T})))",                # AJ inc_D_Elo
        }

        for c_idx, val in values.items():
            cell = ws.cell(row=r, column=c_idx, value=val)
            cell.border = CELL_BORDER
            cell.fill = _fill(row_bg)
            cell.font = _font(10, bold=(c_idx in (1, 18)), color=SLATE_TEXT)
            if c_idx == 1:
                cell.alignment = Alignment(horizontal="left", vertical="center")
            elif c_idx == 2:
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="right", vertical="center")

            if c_idx in (3, 4, 26, 29, 30, 31, 32):
                cell.number_format = "0.0%"
            elif c_idx in (5, 6, 7, 8, 9, 10):
                cell.number_format = "+0.00;-0.00;0.00"
            elif c_idx in (11, 12, 20, 35, 36):
                cell.number_format = "+0.0;-0.0;0.0"
            elif c_idx in (13, 14, 15, 16, 17, 18, 19, 33, 34):
                cell.number_format = "0.0"
            elif c_idx == 21:
                cell.number_format = "#,##0"

    if T >= 2:
        _add_delta_cf(ws, f"T2:T{T}", "0.005")

    widths = {
        "A": 24, "B": 12, "C": 13, "D": 13, "E": 12, "F": 12, "G": 11, "H": 11,
        "I": 11, "J": 11, "K": 10, "L": 10, "M": 10, "N": 10, "O": 10, "P": 12,
        "Q": 12, "R": 14, "S": 14, "T": 13, "U": 15,
        "Z": 15, "AC": 15, "AD": 15, "AE": 14, "AF": 14, "AG": 12, "AH": 12,
        "AI": 11, "AJ": 11,
    }
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    for col in TS_HIDDEN_COLS:
        ws.column_dimensions[col].width = 13
        ws.column_dimensions[col].hidden = True

    return T


def _build_team_explorer_sheet(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    season: int,
    ts_rows: list[dict[str, Any]],
    dc_rows: list[dict[str, Any]],
    dc_last: int,
    ts_last: int,
    selected_team: str | None,
    refreshed_utc: str,
) -> None:
    team_names = [r["Team"] for r in ts_rows]
    default_team = selected_team if (selected_team in team_names) else (team_names[0] if team_names else "")

    team_counts: dict[str, int] = {}
    for r in dc_rows:
        team_counts[r["team_name"]] = team_counts.get(r["team_name"], 0) + 1
    max_team_size = max(team_counts.values(), default=28)
    num_slots = max(32, max_team_size + 4)

    ws.freeze_panes = "A19"

    # Title & subtitle
    ws.merge_cells("A1:M1")
    ws["A1"] = f"{season} NWSL Projected Depth Chart Explorer"
    ws["A1"].fill = _fill(NAVY_DARK)
    ws["A1"].font = _font(15, bold=True, color=WHITE)
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 30

    ws.merge_cells("A2:M2")
    ws["A2"] = (
        "Pick any club in B3 to inspect live minutes & Elo. "
        "To edit any player's status, go to the 'Depth_Charts' tab and update blue Columns E (role) or F (min_override)."
    )
    ws["A2"].fill = _fill(NAVY_MID)
    ws["A2"].font = _font(10, italic=True, color=SLATE_SUB_BG)
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20

    # Club selector row
    ws["A3"] = "Select Club:"
    ws["A3"].fill = _fill(SLATE_CARD_BG)
    ws["A3"].font = _font(10, bold=True, color=NAVY_DARK)
    ws["A3"].alignment = Alignment(horizontal="right", vertical="center")
    ws["A3"].border = CELL_BORDER

    ws.merge_cells("B3:D3")
    ws["B3"] = default_team
    for col in ("B", "C", "D"):
        cell = ws[f"{col}3"]
        cell.fill = _fill(BLUE_EDIT_BG)
        cell.font = _font(12, bold=True, color=BLUE_TEXT)
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = CELL_BORDER

    ws.merge_cells("F3:M3")
    ws["F3"] = f"Auto-synced from latest model run ({refreshed_utc}). Manual role/min overrides carry forward automatically."
    for col_i in range(6, 14):
        cell = ws.cell(row=3, column=col_i)
        cell.fill = _fill(AMBER_TIP_BG)
        cell.font = _font(9, italic=True, color=SLATE_MUTED)
        cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        cell.border = CELL_BORDER
    ws.row_dimensions[3].height = 26

    if ts_last >= 2:
        dv_club = DataValidation(
            type="list",
            formula1=f"=Team_Summary!$A$2:$A${ts_last}",
            allow_blank=False,
            showDropDown=False,
        )
        ws.add_data_validation(dv_club)
        dv_club.add("B3")

    # KPI Cards (rows 5-6)
    kpi_defs = [
        ("A", "B", "Projected Preseason Elo", f"=INDEX(Team_Summary!$R$2:$R${ts_last},MATCH($B$3,Team_Summary!$A$2:$A${ts_last},0))", "0.0"),
        ("C", "D", "Live Elo Delta vs Baseline", f"=INDEX(Team_Summary!$T$2:$T${ts_last},MATCH($B$3,Team_Summary!$A$2:$A${ts_last},0))", "+0.0;-0.0;0.0"),
        (
            "E",
            "F",
            "Off / Def Preseason Elo",
            f'=TEXT(INDEX(Team_Summary!$P$2:$P${ts_last},MATCH($B$3,Team_Summary!$A$2:$A${ts_last},0)),"0.0")'
            f'&" / "&TEXT(INDEX(Team_Summary!$Q$2:$Q${ts_last},MATCH($B$3,Team_Summary!$A$2:$A${ts_last},0)),"0.0")',
            "@",
        ),
        ("G", "H", "Aligned Talent Cont. %", f"=INDEX(Team_Summary!$C$2:$C${ts_last},MATCH($B$3,Team_Summary!$A$2:$A${ts_last},0))", "0.0%"),
        (
            "I",
            "J",
            "Squad O / D (Season g+)",
            f'=TEXT(INDEX(Team_Summary!$G$2:$G${ts_last},MATCH($B$3,Team_Summary!$A$2:$A${ts_last},0)),"+0.00;-0.00;0.00")'
            f'&" / "&TEXT(INDEX(Team_Summary!$H$2:$H${ts_last},MATCH($B$3,Team_Summary!$A$2:$A${ts_last},0)),"+0.00;-0.00;0.00")',
            "@",
        ),
        ("K", "M", "Unfilled Replacement Min", f"=INDEX(Team_Summary!$U$2:$U${ts_last},MATCH($B$3,Team_Summary!$A$2:$A${ts_last},0))", "#,##0"),
    ]
    for c1, c2, label, formula, num_fmt in kpi_defs:
        ws.merge_cells(f"{c1}5:{c2}5")
        ws.merge_cells(f"{c1}6:{c2}6")
        lbl_cell = ws[f"{c1}5"]
        lbl_cell.value = label
        lbl_cell.fill = _fill(SLATE_SUB_BG)
        lbl_cell.font = _font(9, bold=True, color=SLATE_MUTED)
        lbl_cell.alignment = Alignment(horizontal="center", vertical="center")
        val_cell = ws[f"{c1}6"]
        val_cell.value = formula
        val_cell.fill = _fill(SLATE_CARD_BG)
        val_cell.font = _font(14, bold=True, color=NAVY_DARK)
        val_cell.alignment = Alignment(horizontal="center", vertical="center")
        val_cell.number_format = num_fmt
        start_i = openpyxl.utils.column_index_from_string(c1)
        end_i = openpyxl.utils.column_index_from_string(c2)
        for ci in range(start_i, end_i + 1):
            ws.cell(row=5, column=ci).border = CELL_BORDER
            ws.cell(row=6, column=ci).border = CELL_BORDER
    ws.row_dimensions[5].height = 18
    ws.row_dimensions[6].height = 28

    # Position-group budget check (rows 8-15) & status legend (rows 8-14)
    ws.merge_cells("A8:G8")
    ws["A8"] = "POSITION-GROUP MINUTE BUDGET CHECK (LIVE)"
    ws["A8"].fill = _fill(NAVY_MID)
    ws["A8"].font = _font(10, bold=True, color=WHITE)
    ws["A8"].alignment = Alignment(horizontal="left", vertical="center", indent=1)

    ws.merge_cells("I8:M8")
    ws["I8"] = "STATUS LEGEND (EDIT ON DEPTH_CHARTS TAB)"
    ws["I8"].fill = _fill(NAVY_MID)
    ws["I8"].font = _font(10, bold=True, color=WHITE)
    ws["I8"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[8].height = 20

    budget_headers = ["Pos Group", "Budget", "Assigned Min", "Unfilled (Repl)", "Players", "Group Off g+", "Group Def g+"]
    for ci, h in enumerate(budget_headers, start=1):
        cell = ws.cell(row=9, column=ci, value=h)
        cell.fill = _fill(SLATE_SUB_BG)
        cell.font = _font(9, bold=True, color=SLATE_TEXT)
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = CELL_BORDER

    legend_rows = [
        ("Main Starter", "2,400 min target (2,600 GK)", GREEN_BG, GREEN_TEXT),
        ("Starter", "1.45× boost (min 2,200 prio)", TEAL_BG, TEAL_TEXT),
        ("Auto / Blank", "Model default (prior min + g+)", SLATE_CARD_BG, SLATE_TEXT),
        ("Rotation", "Standard 1.0× rotation", WHITE, SLATE_TEXT),
        ("Backup", "0.35× weight, capped at 800m", AMBER_BG, AMBER_TEXT),
        ("SEI / Out", "0 minutes (injured / out)", RED_BG, RED_TEXT),
    ]
    for offset, (lbl, desc, bg, fg) in enumerate(legend_rows):
        rr = 9 + offset
        c_lbl = ws.cell(row=rr, column=9, value=lbl)
        c_lbl.fill = _fill(bg)
        c_lbl.font = _font(9, bold=True, color=fg)
        c_lbl.alignment = Alignment(horizontal="center", vertical="center")
        c_lbl.border = CELL_BORDER
        ws.merge_cells(f"J{rr}:M{rr}")
        c_desc = ws.cell(row=rr, column=10, value=desc)
        c_desc.fill = _fill(WHITE)
        c_desc.font = _font(9, color=SLATE_MUTED)
        c_desc.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        for ci in range(10, 14):
            ws.cell(row=rr, column=ci).border = CELL_BORDER

    group_budgets = [("GK", 2700), ("CB", 5400), ("FB", 5400), ("MID", 8100), ("FWD", 8100)]
    for i, (grp, bud) in enumerate(group_budgets):
        rr = 10 + i
        bg = SLATE_ZEBRA if i % 2 == 1 else WHITE
        vals = [
            grp,
            bud,
            f"=SUMIFS(Depth_Charts!$G$2:$G${dc_last},Depth_Charts!$A$2:$A${dc_last},$B$3,Depth_Charts!$B$2:$B${dc_last},A{rr})",
            f"=MAX(0,B{rr}-C{rr})",
            f"=COUNTIFS(Depth_Charts!$A$2:$A${dc_last},$B$3,Depth_Charts!$B$2:$B${dc_last},A{rr})",
            f"=SUMIFS(Depth_Charts!$AF$2:$AF${dc_last},Depth_Charts!$A$2:$A${dc_last},$B$3,Depth_Charts!$B$2:$B${dc_last},A{rr})",
            f"=SUMIFS(Depth_Charts!$AG$2:$AG${dc_last},Depth_Charts!$A$2:$A${dc_last},$B$3,Depth_Charts!$B$2:$B${dc_last},A{rr})",
        ]
        for ci, v in enumerate(vals, start=1):
            c = ws.cell(row=rr, column=ci, value=v)
            c.fill = _fill(bg)
            c.font = _font(10, bold=(ci == 1), color=SLATE_TEXT)
            c.border = CELL_BORDER
            c.alignment = Alignment(horizontal="center" if ci in (1, 5) else "right", vertical="center")
            if ci in (2, 3, 4):
                c.number_format = "#,##0"
            elif ci in (6, 7):
                c.number_format = "+0.00;-0.00;0.00"

    # TOTAL row 15
    total_vals = [
        "TOTAL",
        "=SUM(B10:B14)",
        "=SUM(C10:C14)",
        "=SUM(D10:D14)",
        "=SUM(E10:E14)",
        "=SUM(F10:F14)",
        "=SUM(G10:G14)",
    ]
    for ci, v in enumerate(total_vals, start=1):
        c = ws.cell(row=15, column=ci, value=v)
        c.fill = _fill(SLATE_SUB_BG)
        c.font = _font(10, bold=True, color=NAVY_DARK)
        c.border = HEADER_BORDER
        c.alignment = Alignment(horizontal="center" if ci in (1, 5) else "right", vertical="center")
        if ci in (2, 3, 4):
            c.number_format = "#,##0"
        elif ci in (6, 7):
            c.number_format = "+0.00;-0.00;0.00"

    # Roster section (rows 17..)
    ws.merge_cells("A17:M17")
    ws["A17"] = '=UPPER($B$3)&" — LIVE PROJECTED DEPTH CHART (READ-ONLY VIEW · EDIT ON DEPTH_CHARTS TAB)"'
    ws["A17"].fill = _fill(NAVY_DARK)
    ws["A17"].font = _font(11, bold=True, color=WHITE)
    ws["A17"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[17].height = 22

    roster_headers = [
        "Pos Group", "Pos", "Player", "Status (role)", "Min Override", "Live Proj Min",
        "Baseline Min", "Min Delta", f"{season - 1} Club Min", "Returning?", "Rating g+/96",
        "Season g+", "Source",
    ]
    for ci, h in enumerate(roster_headers, start=1):
        c = ws.cell(row=18, column=ci, value=h)
        c.fill = _fill(NAVY_MID)
        c.font = _font(10, bold=True, color=WHITE)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = HEADER_BORDER
    ws.row_dimensions[18].height = 22

    col_map = [
        ("B", False), ("C", False), ("D", False), ("E", True), ("F", True),
        ("G", False), ("H", False), ("I", False), ("J", False), ("K", False),
        ("L", False), ("O", False), ("P", False),
    ]
    for slot in range(1, num_slots + 1):
        rr = 18 + slot
        bg = SLATE_ZEBRA if slot % 2 == 0 else WHITE
        m_expr = f'MATCH($B$3&"|"&{slot},Depth_Charts!$AI$2:$AI${dc_last},0)'
        for ci, (src_col, blank_guard) in enumerate(col_map, start=1):
            idx_expr = f"INDEX(Depth_Charts!${src_col}$2:${src_col}${dc_last},{m_expr})"
            formula = (
                f'=IFERROR(IF({idx_expr}="","",{idx_expr}),"")'
                if blank_guard
                else f'=IFERROR({idx_expr},"")'
            )
            c = ws.cell(row=rr, column=ci, value=formula)
            c.fill = _fill(bg)
            c.font = _font(10, color=SLATE_TEXT)
            c.border = CELL_BORDER
            if ci == 3:
                c.alignment = Alignment(horizontal="left", vertical="center")
            elif ci in (1, 2, 4, 10, 13):
                c.alignment = Alignment(horizontal="center", vertical="center")
            else:
                c.alignment = Alignment(horizontal="right", vertical="center")

            if ci in (5, 6, 7, 9):
                c.number_format = "#,##0"
            elif ci == 8:
                c.number_format = "+#,##0;-#,##0;0"
            elif ci == 11:
                c.number_format = "+0.000;-0.000;0.000"
            elif ci == 12:
                c.number_format = "+0.00;-0.00;0.00"

    last_roster_row = 18 + num_slots
    _add_role_cf(ws, f"D19:D{last_roster_row}")
    _add_delta_cf(ws, f"H19:H{last_roster_row}", "1")

    widths = {
        "A": 12, "B": 9, "C": 25, "D": 15, "E": 13, "F": 13, "G": 13,
        "H": 11, "I": 15, "J": 11, "K": 13, "L": 11, "M": 14,
    }
    for col, w in widths.items():
        ws.column_dimensions[col].width = w


def _build_how_to_use_sheet(ws: openpyxl.worksheet.worksheet.Worksheet, season: int) -> None:
    ws.merge_cells("A1:E1")
    ws["A1"] = f"{season} NWSL Projected Depth Charts — Interactive User Guide"
    ws["A1"].fill = _fill(NAVY_DARK)
    ws["A1"].font = _font(15, bold=True, color=WHITE)
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 30

    ws.merge_cells("A2:E2")
    ws["A2"] = "Change any player's Status dropdown or exact Min Override on Depth_Charts to recalculate minutes & preseason Elo live."
    ws["A2"].fill = _fill(NAVY_MID)
    ws["A2"].font = _font(10, italic=True, color=SLATE_SUB_BG)
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20

    ws.merge_cells("A4:E4")
    ws["A4"] = "QUICK START: HOW TO CHANGE A PLAYER'S STATUS"
    ws["A4"].fill = _fill(BLUE_HEADER)
    ws["A4"].font = _font(10, bold=True, color=WHITE)
    ws["A4"].alignment = Alignment(horizontal="left", vertical="center", indent=1)

    steps = [
        ("Step 1", "Open the 'Depth_Charts' tab and filter Column A (team_name) to a club (e.g., Denver Summit FC)."),
        ("Step 2", "In light-blue Column E (role), pick from the dropdown: Main Starter, Starter, Rotation, Backup, SEI / Out, or Auto."),
        ("Step 3", "Optional: enter an exact minute count (0–2,700) in light-blue Column F (min_override) to hard-lock minutes."),
        ("Step 4", "Minutes (Column G), teammates' shares, Season g+, Team_Summary Elo, and Team_Explorer all update LIVE!"),
        ("Note", "Automated pipeline runs rebuild rosters from the latest moves while preserving your role, position, and min overrides."),
    ]
    for i, (label, text) in enumerate(steps):
        rr = 5 + i
        ws.cell(row=rr, column=1, value=label).font = _font(10, bold=True, color=NAVY_DARK)
        ws.cell(row=rr, column=1).fill = _fill(SLATE_CARD_BG)
        ws.cell(row=rr, column=1).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(row=rr, column=1).border = CELL_BORDER
        ws.merge_cells(f"B{rr}:E{rr}")
        ws.cell(row=rr, column=2, value=text).font = _font(10, color=SLATE_TEXT)
        ws.cell(row=rr, column=2).fill = _fill(WHITE)
        ws.cell(row=rr, column=2).alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
        for ci in range(2, 6):
            ws.cell(row=rr, column=ci).border = CELL_BORDER
        ws.row_dimensions[rr].height = 24

    ws.merge_cells("A12:E12")
    ws["A12"] = "PLAYER STATUS DROPDOWN OPTIONS (Depth_Charts Column E)"
    ws["A12"].fill = _fill(NAVY_MID)
    ws["A12"].font = _font(10, bold=True, color=WHITE)
    ws["A12"].alignment = Alignment(horizontal="left", vertical="center", indent=1)

    hdrs = [("#", 1), ("Status (role)", 2), ("How It Affects Minute Allocation", 3)]
    ws.merge_cells("C13:E13")
    for text, ci in hdrs:
        c = ws.cell(row=13, column=ci, value=text)
        c.fill = _fill(SLATE_SUB_BG)
        c.font = _font(9, bold=True, color=SLATE_TEXT)
        c.alignment = Alignment(horizontal="center" if ci < 3 else "left", vertical="center", indent=(1 if ci == 3 else 0))
    for ci in range(1, 6):
        ws.cell(row=13, column=ci).border = CELL_BORDER

    opts = [
        ("1", "Auto", f"Model decides automatically from budget-normalized {season - 1} club minutes (65%) + 3-yr ASA g+ (35%). Blank also = Auto."),
        ("2", "Main Starter", "Locked-in starter (2,400 min outfield / 2,600 min GK; scales down proportionally only if group locks exceed budget)."),
        ("3", "Starter", "Starter priority boost: MAX(base priority × 1.45, 2,200). Elevates newcomers without hard-locking minutes."),
        ("4", "Rotation", "Standard rotation weight (1.0×, no boost or cap)."),
        ("5", "Backup", "Bench / depth role: 0.35× priority weight, capped at 800 minutes max."),
        ("6", "SEI / Out", "Season-ending injury or unavailable: 0 minutes (minutes automatically redistribute to teammates)."),
    ]
    for i, (num, role, desc) in enumerate(opts):
        rr = 14 + i
        bg = SLATE_ZEBRA if i % 2 == 1 else WHITE
        ws.cell(row=rr, column=1, value=num).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(row=rr, column=2, value=role).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(row=rr, column=2).font = _font(10, bold=True, color=NAVY_DARK)
        ws.merge_cells(f"C{rr}:E{rr}")
        ws.cell(row=rr, column=3, value=desc).alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
        for ci in range(1, 6):
            cell = ws.cell(row=rr, column=ci)
            cell.fill = _fill(bg)
            if ci != 2:
                cell.font = _font(10, color=SLATE_TEXT)
            cell.border = CELL_BORDER
        ws.row_dimensions[rr].height = 24

    ws.merge_cells("A21:E21")
    ws["A21"] = "POSITION-GROUP MINUTE BUDGETS (30-Match Regular Season = 29,700 Total Min)"
    ws["A21"].fill = _fill(NAVY_MID)
    ws["A21"].font = _font(10, bold=True, color=WHITE)
    ws["A21"].alignment = Alignment(horizontal="left", vertical="center", indent=1)

    b_hdrs = ["Pos Group", "Season Budget", "Max Min / Player", "Main Starter Target", "Typical Starters"]
    for ci, h in enumerate(b_hdrs, start=1):
        c = ws.cell(row=22, column=ci, value=h)
        c.fill = _fill(SLATE_SUB_BG)
        c.font = _font(9, bold=True, color=SLATE_TEXT)
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = CELL_BORDER

    budgets = [
        ("GK", 2700, 2700, 2600, "1 starting GK"),
        ("CB", 5400, 2600, 2400, "2 starting CBs"),
        ("FB", 5400, 2600, 2400, "2 starting Fullbacks"),
        ("MID", 8100, 2600, 2400, "3 starting Midfielders (DM/CM/AM)"),
        ("FWD", 8100, 2600, 2400, "3 starting Forwards (W/ST)"),
    ]
    for i, row_vals in enumerate(budgets):
        rr = 23 + i
        bg = SLATE_ZEBRA if i % 2 == 1 else WHITE
        for ci, v in enumerate(row_vals, start=1):
            c = ws.cell(row=rr, column=ci, value=v)
            c.fill = _fill(bg)
            c.font = _font(10, bold=(ci == 1), color=SLATE_TEXT)
            c.alignment = Alignment(horizontal="center" if ci <= 4 else "left", vertical="center")
            c.border = CELL_BORDER
            if ci in (2, 3, 4):
                c.number_format = "#,##0"

    ws.merge_cells("A29:E29")
    ws["A29"] = "MODEL FORMULA & AUTOMATED MODAL ↔ GOOGLE DRIVE SYNC"
    ws["A29"].fill = _fill(NAVY_MID)
    ws["A29"].font = _font(10, bold=True, color=WHITE)
    ws["A29"].alignment = Alignment(horizontal="left", vertical="center", indent=1)

    ws.merge_cells("A30:E33")
    ws["A30"] = (
        "Live Preseason Elo uses the calibrated Bayesian Talent-Anchor + Counterfactual Incremental g+ (IncCF) formula:\n"
        "  Pre_O = (1 - r_O) * End_O + r_O * (1000 + 7.0 * centered(Squad_O)) + 2.5 * centered(IncCF_O)\n"
        "  Pre_D = (1 - r_D) * End_D + r_D * (1000 + 4.5 * centered(Squad_D)) + 1.5 * centered(IncCF_D)\n"
        "Twice daily, Modal pulls your latest Google Drive overrides, scrapes new moves, re-runs the R model, rebuilds this "
        "workbook (preserving your role/position/minute overrides), commits changes to GitHub, and updates Google Drive in-place."
    )
    ws["A30"].fill = _fill(AMBER_TIP_BG)
    ws["A30"].font = _font(9, color=SLATE_TEXT)
    ws["A30"].alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
    for rr in range(30, 34):
        ws.row_dimensions[rr].height = 18
        for ci in range(1, 6):
            ws.cell(row=rr, column=ci).border = CELL_BORDER

    widths = {"A": 14, "B": 18, "C": 24, "D": 24, "E": 38}
    for col, w in widths.items():
        ws.column_dimensions[col].width = w


def _build_table_sheet(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    headers: list[str],
    rows: list[list[Any]],
    freeze_panes: str | None = None,
    enable_filter: bool = False,
    num_formats: dict[str, str] | None = None,
    width_overrides: dict[str, int] | None = None,
) -> None:
    if not headers:
        ws.cell(row=1, column=1, value="Note")
        ws.cell(row=2, column=1, value="No rows available.")
        return

    num_formats = num_formats or {}
    width_overrides = width_overrides or {}

    if freeze_panes:
        ws.freeze_panes = freeze_panes
    if enable_filter:
        last_col = get_column_letter(len(headers))
        last_row = max(1, len(rows) + 1)
        ws.auto_filter.ref = f"A1:{last_col}{last_row}"

    for ci, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=ci, value=h)
        c.fill = _fill(NAVY_DARK)
        c.font = _font(10, bold=True, color=WHITE)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = HEADER_BORDER
    ws.row_dimensions[1].height = 24

    for idx, row in enumerate(rows):
        rr = idx + 2
        bg = SLATE_ZEBRA if idx % 2 == 1 else WHITE
        for ci, h in enumerate(headers, start=1):
            raw_val = row[ci - 1] if ci - 1 < len(row) else None
            val = raw_val
            if isinstance(raw_val, float) and (math.isnan(raw_val) or math.isinf(raw_val)):
                val = None
            c = ws.cell(row=rr, column=ci, value=val)
            c.fill = _fill(bg)
            c.font = _font(10, color=SLATE_TEXT)
            c.border = CELL_BORDER
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                c.alignment = Alignment(horizontal="right", vertical="center")
            elif h.lower() in {"notes", "player_name", "profile", "from_team", "to_team"}:
                c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=(h.lower() == "notes"))
            else:
                c.alignment = Alignment(horizontal="center", vertical="center")
            if h in num_formats:
                c.number_format = num_formats[h]

    for ci, h in enumerate(headers, start=1):
        col = get_column_letter(ci)
        if h in width_overrides:
            ws.column_dimensions[col].width = width_overrides[h]
        else:
            max_len = len(str(h))
            for row in rows[:100]:
                if ci - 1 < len(row) and row[ci - 1] is not None:
                    max_len = max(max_len, min(52, len(str(row[ci - 1]))))
            ws.column_dimensions[col].width = max(11, min(52, max_len + 3))


def build_workbook(
    payload: dict[str, Any],
    season: int,
    selected_team: str | None = None,
    refreshed_utc: str | None = None,
) -> openpyxl.Workbook:
    if refreshed_utc is None:
        refreshed_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    wb = openpyxl.Workbook()
    wb.calculation.calcMode = "auto"
    wb.calculation.fullCalcOnLoad = True

    ws_te = wb.active
    ws_te.title = "Team_Explorer"
    ws_dc = wb.create_sheet("Depth_Charts")
    ws_ts = wb.create_sheet("Team_Summary")
    ws_ht = wb.create_sheet("How_To_Use")
    ws_am = wb.create_sheet("Applied_Moves")
    ws_mv = wb.create_sheet("MV_Bridge_Ref")

    dc_last = _build_depth_charts_sheet(ws_dc, payload["dc_rows"])
    ts_last = _build_team_summary_sheet(ws_ts, payload["ts_rows"], dc_last)
    _build_team_explorer_sheet(
        ws_te,
        season=season,
        ts_rows=payload["ts_rows"],
        dc_rows=payload["dc_rows"],
        dc_last=dc_last,
        ts_last=ts_last,
        selected_team=selected_team,
        refreshed_utc=refreshed_utc,
    )
    _build_how_to_use_sheet(ws_ht, season=season)
    _build_table_sheet(
        ws_am,
        headers=payload["am_headers"],
        rows=payload["am_rows"],
        freeze_panes="B2",
        enable_filter=True,
        num_formats={
            "asa_last_min": "#,##0",
            "asa_rating_g96": "+0.000;-0.000;0.000",
            "soccerdonna_mv_eur": "#,##0",
            "transfer_fee_usd": "#,##0",
            "min_override": "#,##0",
        },
        width_overrides={
            "move_date": 12,
            "player_name": 22,
            "move_type": 16,
            "from_team": 22,
            "to_team": 22,
            "notes": 50,
        },
    )
    _build_table_sheet(
        ws_mv,
        headers=payload["mv_headers"],
        rows=payload["mv_rows"],
        freeze_panes=None,
        enable_filter=False,
        num_formats={
            "Pred_g96": "+0.000;-0.000;0.000",
            "Season_g_at_2200m": "+0.00;-0.00;0.00",
            "Est_FWD_Off_Elo": "+0.0;-0.0;0.0",
            "Est_CB_Def_Elo": "+0.0;-0.0;0.0",
        },
        width_overrides={
            "Profile": 46,
            "Pred_g96": 13,
            "Season_g_at_2200m": 18,
            "Est_FWD_Off_Elo": 16,
            "Est_CB_Def_Elo": 16,
        },
    )

    return wb


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Rebuild the interactive 6-tab NWSL Projected Depth Charts workbook."
    )
    parser.add_argument("--raw-xlsx", required=True, help="Raw 4-tab workbook from nwsl_prediction_model.R")
    parser.add_argument("--prev-xlsx", default=None, help="Existing interactive workbook (optional)")
    parser.add_argument("--out-xlsx", required=True, help="Output path for rebuilt interactive workbook")
    parser.add_argument("--season", type=int, default=2027, help="Target NWSL season year (default: 2027)")
    parser.add_argument(
        "--only-if-changed",
        action="store_true",
        help="Skip writing --out-xlsx and print UNCHANGED if schema and canonical data match --prev-xlsx",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    raw_path = Path(args.raw_xlsx)
    if not raw_path.exists():
        print(f"Error: raw workbook not found: {raw_path}", file=sys.stderr)
        return 1

    prev_path = Path(args.prev_xlsx) if args.prev_xlsx else None
    out_path = Path(args.out_xlsx)

    payload = _extract_raw_payload(raw_path)
    if not payload["dc_rows"] or not payload["ts_rows"]:
        print("Error: raw workbook is missing Depth_Charts or Team_Summary rows.", file=sys.stderr)
        return 1

    has_schema, selected_team, prev_snap = _inspect_prev_workbook(prev_path)
    if args.only_if_changed and has_schema and prev_snap is not None:
        new_snap = _canonical_snapshot(payload)
        if new_snap == prev_snap:
            print("UNCHANGED")
            return 0

    wb = build_workbook(payload, season=args.season, selected_team=selected_team)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    print(f"UPDATED ({len(payload['dc_rows'])} players, {len(payload['ts_rows'])} clubs -> {out_path})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
