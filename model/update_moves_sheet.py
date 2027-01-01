#!/usr/bin/env python3
"""
Safe, idempotent updater for 2027_offseason_moves.xlsx (used by Antigravity Automations).
Preserves the Guide tab, header styles, column widths, dropdown validations, and any
manual Google Sheets edits (role, min_override, notes).

Usage:
  python3 update_moves_sheet.py --xlsx 2027_offseason_moves.xlsx --json scraped_moves.json [--asa asa_player_lookup.csv]
"""
import argparse
import csv
import datetime as dt
import json
import re
import sys
import unicodedata
from pathlib import Path

try:
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.datavalidation import DataValidation
except ImportError:
    sys.stderr.write("ERROR: openpyxl not installed. Run: pip install --quiet openpyxl\n")
    sys.exit(2)

VALID_CLUBS = {
    "Angel City FC", "Bay FC", "Boston Legacy FC", "Chicago Stars FC",
    "Denver Summit FC", "Houston Dash", "Kansas City Current", "NJ/NY Gotham FC",
    "North Carolina Courage", "Orlando Pride", "Portland Thorns FC",
    "Racing Louisville FC", "San Diego Wave FC", "Seattle Reign FC",
    "Utah Royals FC", "Washington Spirit",
}

CLUB_ALIASES = {
    "angel city": "Angel City FC",
    "bay": "Bay FC",
    "boston": "Boston Legacy FC",
    "boston legacy": "Boston Legacy FC",
    "chicago": "Chicago Stars FC",
    "chicago stars": "Chicago Stars FC",
    "chicago red stars": "Chicago Stars FC",
    "denver": "Denver Summit FC",
    "denver summit": "Denver Summit FC",
    "houston": "Houston Dash",
    "kc current": "Kansas City Current",
    "kansas city": "Kansas City Current",
    "current": "Kansas City Current",
    "gotham": "NJ/NY Gotham FC",
    "gotham fc": "NJ/NY Gotham FC",
    "nj/ny gotham": "NJ/NY Gotham FC",
    "north carolina": "North Carolina Courage",
    "nc courage": "North Carolina Courage",
    "orlando": "Orlando Pride",
    "portland": "Portland Thorns FC",
    "portland thorns": "Portland Thorns FC",
    "louisville": "Racing Louisville FC",
    "racing louisville": "Racing Louisville FC",
    "san diego": "San Diego Wave FC",
    "san diego wave": "San Diego Wave FC",
    "sd wave": "San Diego Wave FC",
    "seattle": "Seattle Reign FC",
    "seattle reign": "Seattle Reign FC",
    "reign": "Seattle Reign FC",
    "ol reign": "Seattle Reign FC",
    "utah": "Utah Royals FC",
    "utah royals": "Utah Royals FC",
    "royals": "Utah Royals FC",
    "washington": "Washington Spirit",
}

VALID_MOVE_TYPES = [
    "NWSL_TRANSFER", "INTL_TRANSFER", "COLLEGE", "DEPARTURE",
    "SEI_RETURN", "SEI_OUT", "LOAN_IN", "LOAN_OUT", "ROLE_OVERRIDE",
]
MOVE_SORT_ORDER = {
    "NWSL_TRANSFER": 0, "INTL_TRANSFER": 1, "COLLEGE": 2,
    "SEI_RETURN": 3, "LOAN_IN": 4, "ROLE_OVERRIDE": 5,
    "LOAN_OUT": 6, "SEI_OUT": 7, "DEPARTURE": 8,
}
VALID_POSITIONS = ["GK", "CB", "FB", "DM", "CM", "AM", "W", "ST"]
POS_MAP = {
    "GK": "GK", "GOALKEEPER": "GK",
    "CB": "CB", "CENTER BACK": "CB", "CENTRE BACK": "CB", "DF": "CB", "DEFENDER": "CB",
    "FB": "FB", "LB": "FB", "RB": "FB", "WB": "FB", "LWB": "FB", "RWB": "FB",
    "FULLBACK": "FB", "OUTSIDE BACK": "FB",
    "DM": "DM", "CDM": "DM", "DEFENSIVE MIDFIELDER": "DM",
    "CM": "CM", "MF": "CM", "MID": "CM", "MIDFIELDER": "CM",
    "AM": "AM", "CAM": "AM", "ATTACKING MIDFIELDER": "AM",
    "W": "W", "LW": "W", "RW": "W", "WINGER": "W",
    "ST": "ST", "FW": "ST", "FWD": "ST", "CF": "ST", "FORWARD": "ST", "STRIKER": "ST",
}
VALID_ROLES = ["Starter", "Rotation", "Split", "Backup", "SEI"]

EXPECTED_COLS = [
    "move_date", "player_name", "move_type", "from_team", "to_team", "position",
    "soccerdonna_mv_eur", "transfer_fee_usd", "age", "nt_caps",
    "league_tier", "rookie_tier", "role", "min_override", "notes",
]
COL_WIDTHS = [13, 22, 16, 24, 24, 10, 18, 17, 7, 9, 12, 12, 12, 14, 48]


def norm_key(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name or "").strip().lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9 ]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def clean_str(val):
    if val is None:
        return None
    s = str(val).strip()
    return None if (not s or s.lower() in {"na", "nan", "null", "none"}) else s


def clean_num(val, as_int=False):
    if val is None or val == "":
        return None
    try:
        num = float(val)
        return int(round(num)) if as_int else num
    except (ValueError, TypeError):
        return None


def clean_date(val):
    if val is None or val == "":
        return None
    if isinstance(val, dt.datetime):
        return val.date().isoformat()
    if isinstance(val, dt.date):
        return val.isoformat()
    if isinstance(val, (int, float)):
        num = float(val)
        if 40000 <= num <= 60000:
            return (dt.date(1899, 12, 30) + dt.timedelta(days=int(round(num)))).isoformat()
        return None
    s = clean_str(val)
    if not s:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        num = float(s)
        if 40000 <= num <= 60000:
            return (dt.date(1899, 12, 30) + dt.timedelta(days=int(round(num)))).isoformat()
    m_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:$|T|\s)", s)
    if m_iso:
        try:
            return dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))).isoformat()
        except ValueError:
            return None
    m_us = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})$", s)
    if m_us:
        mo, d, y = int(m_us.group(1)), int(m_us.group(2)), int(m_us.group(3))
        if y < 100:
            y += 2000
        try:
            return dt.date(y, mo, d).isoformat()
        except ValueError:
            return None
    return None


def extract_date_from_notes(notes):
    s = clean_str(notes)
    if not s:
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2})\s*\|", s)
    return clean_date(m.group(1)) if m else None


def replace_leading_note_date(notes, new_date):
    s = clean_str(notes)
    if not s or not new_date:
        return s
    return re.sub(r"^\d{4}-\d{2}-\d{2}(\s*\|)", rf"{new_date}\1", s, count=1)


def clean_club(val):
    s = clean_str(val)
    if not s:
        return None
    if s in VALID_CLUBS:
        return s
    mapped = CLUB_ALIASES.get(s.lower())
    if mapped:
        return mapped
    for c in VALID_CLUBS:
        if c.lower() == s.lower():
            return c
    return None


def clean_pos(val):
    s = clean_str(val)
    if not s:
        return None
    return POS_MAP.get(s.upper())


def load_asa_lookup(path):
    lkp = {}
    if not path or not Path(path).exists():
        return lkp
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            lkp[r["player_key"]] = r
    return lkp


def read_existing_workbook(path):
    wb_ro = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws_m = wb_ro["Moves"]
    ws_m.reset_dimensions()
    m_iter = ws_m.iter_rows(values_only=True)
    headers = [clean_str(h) for h in next(m_iter, [])]
    col_idx = {h: i for i, h in enumerate(headers) if h}
    has_move_date_col = "move_date" in col_idx
    rows = []
    for raw in m_iter:
        if not raw:
            continue
        idx_p = col_idx.get("player_name", 0)
        pname = clean_str(raw[idx_p] if idx_p < len(raw) else None)
        if not pname or pname.startswith("#"):
            continue
        row = {}
        for col in EXPECTED_COLS:
            ci = col_idx.get(col)
            row[col] = raw[ci] if (ci is not None and ci < len(raw)) else None
        raw_md = clean_date(row.get("move_date"))
        notes_v = clean_str(row["notes"])
        note_md = extract_date_from_notes(notes_v)
        row["move_date"] = raw_md or note_md
        if has_move_date_col and not raw_md and note_md:
            row["_date_backfilled"] = True
        row["player_name"] = pname
        row["move_type"] = (clean_str(row["move_type"]) or "").upper()
        row["from_team"] = clean_club(row["from_team"])
        row["to_team"] = clean_club(row["to_team"])
        row["position"] = clean_pos(row["position"])
        row["soccerdonna_mv_eur"] = clean_num(row["soccerdonna_mv_eur"])
        row["transfer_fee_usd"] = clean_num(row["transfer_fee_usd"])
        row["age"] = clean_num(row["age"])
        row["nt_caps"] = clean_num(row["nt_caps"], as_int=True)
        row["league_tier"] = clean_num(row["league_tier"], as_int=True)
        row["rookie_tier"] = clean_num(row["rookie_tier"], as_int=True)
        row["role"] = clean_str(row["role"])
        row["min_override"] = clean_num(row["min_override"])
        row["notes"] = notes_v
        rows.append(row)

    guide_rows = []
    if "Guide" in wb_ro.sheetnames:
        ws_g = wb_ro["Guide"]
        ws_g.reset_dimensions()
        for raw in ws_g.iter_rows(values_only=True):
            if any(v is not None for v in raw):
                guide_rows.append(list(raw))
    wb_ro.close()
    if len(rows) == 0:
        raise RuntimeError(f"Safety abort: parsed 0 existing rows from {path} (expected existing moves).")
    return rows, guide_rows, has_move_date_col


def write_clean_workbook(out_path, rows, guide_rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Moves"

    hdr_fill = PatternFill(start_color="1B365D", end_color="1B365D", fill_type="solid")
    hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    hdr_align = Alignment(horizontal="center")
    hdr_border = Border(bottom=Side(style="thin", color="000000"))

    for c_i, col in enumerate(EXPECTED_COLS, start=1):
        cell = ws.cell(1, c_i, col)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = hdr_align
        cell.border = hdr_border
        ws.column_dimensions[openpyxl.utils.get_column_letter(c_i)].width = COL_WIDTHS[c_i - 1]

    for r_i, row in enumerate(rows, start=2):
        for c_i, col in enumerate(EXPECTED_COLS, start=1):
            ws.cell(r_i, c_i, row.get(col))

    ws.freeze_panes = "A2"

    dv_move = DataValidation(type="list", formula1=f'"{",".join(VALID_MOVE_TYPES)}"', allow_blank=True)
    dv_pos = DataValidation(type="list", formula1=f'"{",".join(VALID_POSITIONS)}"', allow_blank=True)
    dv_role = DataValidation(type="list", formula1=f'"{",".join(VALID_ROLES)}"', allow_blank=True)
    ws.add_data_validation(dv_move)
    ws.add_data_validation(dv_pos)
    ws.add_data_validation(dv_role)
    col_move = openpyxl.utils.get_column_letter(EXPECTED_COLS.index("move_type") + 1)
    col_pos = openpyxl.utils.get_column_letter(EXPECTED_COLS.index("position") + 1)
    col_role = openpyxl.utils.get_column_letter(EXPECTED_COLS.index("role") + 1)
    dv_move.add(f"{col_move}2:{col_move}400")
    dv_pos.add(f"{col_pos}2:{col_pos}400")
    dv_role.add(f"{col_role}2:{col_role}400")

    guide_rows_out = [list(r) for r in guide_rows]
    has_guide_date = any(len(r) > 0 and str(r[0] or "").strip().lower() == "move_date" for r in guide_rows_out)
    if guide_rows_out and not has_guide_date:
        guide_rows_out.insert(1, [
            "move_date",
            "Recommended for all rows",
            "ISO date YYYY-MM-DD of official announcement or roster update (e.g., 2026-12-09)",
        ])

    ws_g = wb.create_sheet("Guide")
    for r_i, g_row in enumerate(guide_rows_out, start=1):
        for c_i, val in enumerate(g_row, start=1):
            cell = ws_g.cell(r_i, c_i, val)
            if r_i == 1:
                cell.fill = hdr_fill
                cell.font = hdr_font
                cell.alignment = hdr_align
                cell.border = hdr_border
    ws_g.freeze_panes = "A2"
    for c_i, w in enumerate([22, 34, 72], start=1):
        ws_g.column_dimensions[openpyxl.utils.get_column_letter(c_i)].width = w

    wb.save(out_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--xlsx", required=True)
    ap.add_argument("--json", required=True)
    ap.add_argument("--asa", default=None)
    ap.add_argument("--csv", default=None)
    ap.add_argument("--prev-xlsx", default=None, help="Prior committed workbook used to preserve move_date across Drive syncs")
    args = ap.parse_args()

    existing, guide_rows, has_move_date_col = read_existing_workbook(args.xlsx)
    asa_lkp = load_asa_lookup(args.asa)

    prev_dates = {}
    if args.prev_xlsx and Path(args.prev_xlsx).exists():
        prev_rows, _, _ = read_existing_workbook(args.prev_xlsx)
        for pr in prev_rows:
            pr.pop("_date_backfilled", None)
            if pr.get("move_date"):
                pk_prev = (norm_key(pr["player_name"]), pr["move_type"], pr["from_team"], pr["to_team"])
                prev_dates[pk_prev] = pr["move_date"]

    dates_backfilled = 0
    for r in existing:
        if r.pop("_date_backfilled", False):
            dates_backfilled += 1
        if not r.get("move_date"):
            pk_r = (norm_key(r["player_name"]), r["move_type"], r["from_team"], r["to_team"])
            if pk_r in prev_dates:
                r["move_date"] = prev_dates[pk_r]
                dates_backfilled += 1

    with open(args.json, encoding="utf-8") as f:
        candidates = json.load(f)

    added, upgraded, removed, skipped, rejected = [], [], [], [], []

    for item in candidates:
        act = (clean_str(item.get("action")) or "UPSERT").upper()
        pname_raw = clean_str(item.get("player_name"))
        if not pname_raw:
            rejected.append("Missing player_name")
            continue

        pkey = norm_key(pname_raw)
        asa_hit = asa_lkp.get(pkey)
        pname = asa_hit["asa_name"] if asa_hit else pname_raw
        f_team = clean_club(item.get("from_team"))
        t_team = clean_club(item.get("to_team"))

        if act == "REMOVE_DEPARTURE":
            target = f_team or t_team
            before = len(existing)
            existing = [
                r for r in existing
                if not (norm_key(r["player_name"]) == pkey and r["move_type"] == "DEPARTURE"
                        and (target is None or r["from_team"] == target))
            ]
            if len(existing) < before:
                removed.append(f"{pname} (re-signed with {target or '?'}; removed DEPARTURE)")
            else:
                skipped.append(f"{pname} (REMOVE_DEPARTURE: not listed as departing)")
            continue

        mtype = (clean_str(item.get("move_type")) or "").upper()
        if mtype not in VALID_MOVE_TYPES:
            rejected.append(f"{pname}: invalid move_type '{mtype}'")
            continue

        if not f_team and mtype in {"NWSL_TRANSFER", "DEPARTURE", "SEI_OUT", "LOAN_OUT"}:
            if asa_hit and str(asa_hit.get("last_season")) == "2026":
                f_team = clean_club(asa_hit.get("last_team"))

        if mtype in {"DEPARTURE", "SEI_OUT", "LOAN_OUT"} and not f_team:
            rejected.append(f"{pname} ({mtype}): missing valid from_team")
            continue
        if mtype == "NWSL_TRANSFER" and (not f_team or not t_team):
            rejected.append(f"{pname} (NWSL_TRANSFER): requires both valid from_team & to_team")
            continue
        if mtype in {"INTL_TRANSFER", "COLLEGE", "SEI_RETURN", "LOAN_IN", "ROLE_OVERRIDE"} and not t_team:
            rejected.append(f"{pname} ({mtype}): missing valid to_team")
            continue

        pos = (asa_hit["asa_pos"] if (asa_hit and asa_hit.get("asa_pos")) else None) or clean_pos(item.get("position")) or "CM"
        role_v = clean_str(item.get("role"))
        if role_v not in VALID_ROLES:
            role_v = None
        notes_v = clean_str(item.get("notes"))

        cand_date = clean_date(item.get("move_date")) or extract_date_from_notes(notes_v)
        cand_inferred = bool(item.get("date_inferred", False))
        prev_date = prev_dates.get((pkey, mtype, f_team, t_team))
        if cand_inferred and prev_date:
            resolved_date = prev_date
            notes_v = replace_leading_note_date(notes_v, prev_date)
        else:
            resolved_date = cand_date or prev_date

        # Exact duplicate check (preserve manual edits, but backfill blank metadata such as transfer_fee_usd)
        dup_row = next(
            (
                r for r in existing
                if norm_key(r["player_name"]) == pkey and r["move_type"] == mtype
                and r["from_team"] == f_team and r["to_team"] == t_team
            ),
            None,
        )
        if dup_row is not None:
            meta_updated = False
            if not dup_row.get("move_date") and resolved_date:
                dup_row["move_date"] = resolved_date
                dates_backfilled += 1
            for col, as_int in (
                ("soccerdonna_mv_eur", False),
                ("transfer_fee_usd", False),
                ("age", False),
                ("nt_caps", True),
                ("league_tier", True),
                ("rookie_tier", True),
            ):
                if dup_row.get(col) is None:
                    cand_val = clean_num(item.get(col), as_int=as_int)
                    if cand_val is not None:
                        dup_row[col] = cand_val
                        meta_updated = True
            if meta_updated:
                upgraded.append(f"{pname} ({mtype}): backfilled metadata")
            else:
                skipped.append(f"{pname} ({mtype} {f_team or '-'} -> {t_team or '-'}): already present")
            continue

        # Skip incoming move if player is already on to_team in 2026 ASA baseline (and not departed from to_team)
        if mtype in {"COLLEGE", "INTL_TRANSFER", "NWSL_TRANSFER"} and asa_hit:
            if str(asa_hit.get("last_season")) == "2026" and clean_club(asa_hit.get("last_team")) == t_team:
                departed_to = any(
                    norm_key(r["player_name"]) == pkey and r["move_type"] == "DEPARTURE" and r["from_team"] == t_team
                    for r in existing
                )
                if not departed_to:
                    skipped.append(f"{pname} ({mtype} -> {t_team}): already on {t_team} 2026 ASA baseline")
                    continue

        # Skip incoming signing if player already has a DEPARTURE from to_team
        # UNLESS a newer permanent NWSL_TRANSFER supersedes an older loan-concluded DEPARTURE from to_team
        if mtype in {"NWSL_TRANSFER", "INTL_TRANSFER", "COLLEGE"}:
            dep_to_rows = [
                r for r in existing
                if norm_key(r["player_name"]) == pkey and r["move_type"] == "DEPARTURE" and r["from_team"] == t_team
            ]
            if dep_to_rows:
                can_supersede_loan = (
                    mtype == "NWSL_TRANSFER"
                    and resolved_date
                    and all(
                        "loan" in (r.get("notes") or "").lower()
                        and r.get("move_date")
                        and resolved_date > r["move_date"]
                        for r in dep_to_rows
                    )
                )
                if can_supersede_loan:
                    existing = [r for r in existing if r not in dep_to_rows]
                    removed.append(f"{pname} (superseded earlier loan-end DEPARTURE from {t_team} with permanent transfer)")
                else:
                    skipped.append(f"{pname} ({mtype} -> {t_team}): already departed {t_team}")
                    continue

        # Skip incoming addition if player already has LOAN_IN, SEI_RETURN, or another incoming arrival to to_team
        # Also catch mononym vs full-name variants (e.g. Soccerdonna "Kaylane" vs "Kaylane Vieira") on the same club.
        if mtype in {"NWSL_TRANSFER", "INTL_TRANSFER", "COLLEGE", "LOAN_IN"}:
            cand_age = clean_num(item.get("age"))
            p_toks = pkey.split()

            def _same_incoming_player(existing_row) -> bool:
                rkey = norm_key(existing_row["player_name"])
                if rkey == pkey:
                    return True
                r_toks = rkey.split()
                # Match single-token mononym (len >= 4) against first token of a multi-token name on the same club
                if (
                    (len(p_toks) == 1 and len(r_toks) >= 2 and len(p_toks[0]) >= 4 and r_toks[0] == p_toks[0])
                    or (len(r_toks) == 1 and len(p_toks) >= 2 and len(r_toks[0]) >= 4 and p_toks[0] == r_toks[0])
                ):
                    r_age = existing_row.get("age")
                    if cand_age is not None and r_age is not None and abs(cand_age - r_age) > 1:
                        return False
                    return True
                return False

            if any(
                r["move_type"] in {"NWSL_TRANSFER", "INTL_TRANSFER", "COLLEGE", "LOAN_IN", "SEI_RETURN"}
                and r["to_team"] == t_team
                and _same_incoming_player(r)
                for r in existing
            ):
                skipped.append(f"{pname} ({mtype} -> {t_team}): already has incoming move to {t_team}")
                continue

        # Upgrade existing DEPARTURE -> NWSL_TRANSFER (unless it's a mid-2026 transfer already in destination's ASA stats)
        if mtype == "NWSL_TRANSFER":
            upgraded_row = False
            skip_midseason = False
            for r in existing:
                if norm_key(r["player_name"]) == pkey and r["move_type"] == "DEPARTURE" and r["from_team"] == f_team:
                    if "already logged minutes" in (r.get("notes") or "").lower() or "already in" in (r.get("notes") or "").lower():
                        skipped.append(f"{pname} (NWSL_TRANSFER {f_team} -> {t_team}): mid-2026 transfer already on {t_team} ASA baseline")
                        skip_midseason = True
                        break
                    r["move_type"] = "NWSL_TRANSFER"
                    r["to_team"] = t_team
                    r["move_date"] = resolved_date or r.get("move_date")
                    if not r["position"]:
                        r["position"] = pos
                    if r.get("transfer_fee_usd") is None:
                        fee_v = clean_num(item.get("transfer_fee_usd"))
                        if fee_v is not None:
                            r["transfer_fee_usd"] = fee_v
                    if notes_v:
                        r["notes"] = notes_v
                    upgraded.append(f"{pname}: upgraded DEPARTURE ({f_team}) -> NWSL_TRANSFER ({f_team} -> {t_team})")
                    upgraded_row = True
                    break
            if upgraded_row or skip_midseason:
                continue

        # Skip redundant DEPARTURE if already recorded as NWSL_TRANSFER from same club
        if mtype == "DEPARTURE":
            if any(norm_key(r["player_name"]) == pkey and r["move_type"] == "NWSL_TRANSFER" and r["from_team"] == f_team for r in existing):
                skipped.append(f"{pname} (DEPARTURE {f_team}): already recorded as NWSL_TRANSFER")
                continue

        existing.append({
            "move_date": resolved_date,
            "player_name": pname,
            "move_type": mtype,
            "from_team": f_team,
            "to_team": t_team,
            "position": pos,
            "soccerdonna_mv_eur": clean_num(item.get("soccerdonna_mv_eur")),
            "transfer_fee_usd": clean_num(item.get("transfer_fee_usd")),
            "age": clean_num(item.get("age")),
            "nt_caps": clean_num(item.get("nt_caps"), as_int=True),
            "league_tier": clean_num(item.get("league_tier"), as_int=True),
            "rookie_tier": clean_num(item.get("rookie_tier"), as_int=True),
            "role": role_v,
            "min_override": clean_num(item.get("min_override")),
            "notes": notes_v,
        })
        added.append(f"{pname} ({mtype} | {f_team or '-'} -> {t_team or '-'} | {pos})")

    n_changes = len(added) + len(upgraded) + len(removed)
    if n_changes > 0 or dates_backfilled > 0 or not has_move_date_col:
        existing.sort(key=lambda r: (
            MOVE_SORT_ORDER.get(r["move_type"], 99),
            r["to_team"] or r["from_team"] or "",
            r["player_name"],
        ))
        write_clean_workbook(args.xlsx, existing, guide_rows)
        if args.csv:
            with open(args.csv, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=EXPECTED_COLS)
                w.writeheader()
                for r in existing:
                    w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in EXPECTED_COLS})

    print(
        f"CHANGES={n_changes} | ADDED={len(added)} | UPGRADED={len(upgraded)} | "
        f"REMOVED={len(removed)} | DATES_BACKFILLED={dates_backfilled} | "
        f"SKIPPED={len(skipped)} | REJECTED={len(rejected)} | TOTAL_ROWS={len(existing)}"
    )
    if added:
        print("\n--- ADDED ---\n" + "\n".join(f"  + {x}" for x in added))
    if upgraded:
        print("\n--- UPGRADED ---\n" + "\n".join(f"  ^ {x}" for x in upgraded))
    if removed:
        print("\n--- REMOVED ---\n" + "\n".join(f"  - {x}" for x in removed))
    if rejected:
        print("\n--- REJECTED ---\n" + "\n".join(f"  ! {x}" for x in rejected))


if __name__ == "__main__":
    main()
