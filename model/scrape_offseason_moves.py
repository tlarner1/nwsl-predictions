#!/usr/bin/env python3
"""
Automated NWSL Offseason Moves Scraper (for GitHub Actions CI).

Fetches verified NWSL offseason transactions from structured public trackers:
  1. Official NWSL 2027 Free Agency Tracker (nwslsoccer.com)
     - Re-signings (2027 TEAM == 2026 TEAM) -> REMOVE_DEPARTURE
     - Intra-league moves (2027 TEAM != 2026 TEAM, both NWSL) -> NWSL_TRANSFER
     - Departures abroad / retirements -> DEPARTURE
  2. Soccerdonna NWSL Recent Transfers (soccerdonna.de)
     - Filtered to transactions on or after --since-date (default: 2026-11-01)
     - Intra-league -> NWSL_TRANSFER
     - Incoming from non-NWSL -> INTL_TRANSFER or COLLEGE
     - Outgoing from NWSL -> DEPARTURE

Outputs a JSON array compatible with model/update_moves_sheet.py.
Fails gracefully per source so a temporary outage never blocks CI.
"""
import argparse
import datetime as dt
import json
import re
import sys
import unicodedata
import urllib.request
from pathlib import Path

from bs4 import BeautifulSoup

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

NWSL_FA_URL = "https://www.nwslsoccer.com/news/2027-nwsl-free-agency-tracker"
SOCCERDONNA_URL = "https://www.soccerdonna.de/en/nwsl/letztetransfers/wettbewerb_NWSL.html"

NWSL_CODE_MAP = {
    "LA": "Angel City FC",
    "ACFC": "Angel City FC",
    "BAY": "Bay FC",
    "BFC": "Bay FC",
    "BOS": "Boston Legacy FC",
    "BLFC": "Boston Legacy FC",
    "CHI": "Chicago Stars FC",
    "CRS": "Chicago Stars FC",
    "DEN": "Denver Summit FC",
    "DSFC": "Denver Summit FC",
    "HOU": "Houston Dash",
    "KC": "Kansas City Current",
    "KCC": "Kansas City Current",
    "GFC": "NJ/NY Gotham FC",
    "NJY": "NJ/NY Gotham FC",
    "NC": "North Carolina Courage",
    "NCC": "North Carolina Courage",
    "ORL": "Orlando Pride",
    "POR": "Portland Thorns FC",
    "LOU": "Racing Louisville FC",
    "SD": "San Diego Wave FC",
    "SDW": "San Diego Wave FC",
    "RGN": "Seattle Reign FC",
    "SEA": "Seattle Reign FC",
    "UTA": "Utah Royals FC",
    "URFC": "Utah Royals FC",
    "WAS": "Washington Spirit",
}

SOCCERDONNA_CLUB_MAP = {
    "angel city fc": "Angel City FC",
    "angel city": "Angel City FC",
    "bay fc": "Bay FC",
    "boston legacy fc": "Boston Legacy FC",
    "boston legacy": "Boston Legacy FC",
    "chicago stars fc": "Chicago Stars FC",
    "chicago stars": "Chicago Stars FC",
    "chicago red stars": "Chicago Stars FC",
    "denver summit fc": "Denver Summit FC",
    "denver summit": "Denver Summit FC",
    "houston dash": "Houston Dash",
    "kansas city current": "Kansas City Current",
    "nj/ny gotham fc": "NJ/NY Gotham FC",
    "gotham fc": "NJ/NY Gotham FC",
    "north carolina courage": "North Carolina Courage",
    "nc courage": "North Carolina Courage",
    "orlando pride": "Orlando Pride",
    "portland thorns fc": "Portland Thorns FC",
    "portland thorns": "Portland Thorns FC",
    "racing louisville fc": "Racing Louisville FC",
    "racing louisville": "Racing Louisville FC",
    "san diego wave fc": "San Diego Wave FC",
    "san diego wave": "San Diego Wave FC",
    "seattle reign fc": "Seattle Reign FC",
    "seattle reign": "Seattle Reign FC",
    "ol reign": "Seattle Reign FC",
    "utah royals fc": "Utah Royals FC",
    "utah royals": "Utah Royals FC",
    "washington spirit": "Washington Spirit",
}

COLLEGE_KEYWORDS = (
    "univ.", "university", "college", "state", "bruins", "tar heels",
    "cardinal", "seminoles", "cavaliers", "nittany lions", "crimson tide",
    "fighting irish", "longhorns", "gators", "wolverines", "huskies",
    "trojans", "wildcats", "bulldogs", "tigers", "scott gallagher",
    "ecnl", "academy", "high school", "u19", "u18", "u17",
)

TIER1_LEAGUES = ("women's super league", "wsl", "barclays wsl")
TIER2_LEAGUES = (
    "liga f", "primera división femenina", "première ligue", "division 1 féminine",
    "frauen-bundesliga", "bundesliga", "serie a",
)

# Known nickname/spelling aliases on trackers -> ASA canonical name
NAME_ALIASES = {
    "mimi alidou": "Marie-Yasmine Alidou",
    "didi haracic": "Dijana Haracic",
    "alex loera": "Alexis Loera",
    "mal swanson": "Mallory Swanson",
}


def norm_key(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name or "").strip().lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9 ]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def canonical_name(name: str) -> str:
    cleaned = re.sub(r"\s+", " ", (name or "").replace("\xa0", " ")).strip()
    return NAME_ALIASES.get(norm_key(cleaned), cleaned)


def fetch_html(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def map_sd_club(name: str):
    if not name:
        return None
    s = re.sub(r"\s+", " ", name.replace("\xa0", " ")).strip().lower()
    if s in SOCCERDONNA_CLUB_MAP:
        return SOCCERDONNA_CLUB_MAP[s]
    # Handle Soccerdonna ellipsis truncation like "North Carolina ..."
    if s.endswith("..."):
        prefix = s[:-3].strip()
        if len(prefix) >= 6:
            matches = [v for k, v in SOCCERDONNA_CLUB_MAP.items() if k.startswith(prefix)]
            unique = set(matches)
            if len(unique) == 1:
                return next(iter(unique))
    return None


def map_sd_position(pos_text: str) -> str:
    p = (pos_text or "").lower()
    if "goalkeeper" in p or "torwart" in p:
        return "GK"
    if "centre-back" in p or "center-back" in p or "iv" in p:
        return "CB"
    if "full-back" in p or "left-back" in p or "right-back" in p or "defence" in p:
        return "FB"
    if "defensive" in p or "dm" in p:
        return "DM"
    if "attacking" in p or "om" in p:
        return "AM"
    if "midfield" in p:
        return "CM"
    if "wing" in p:
        return "W"
    if "striker" in p or "forward" in p or "attack" in p:
        return "ST"
    return "CM"


def parse_eur_fee_to_usd(fee_text: str):
    if not fee_text:
        return None
    txt = fee_text.strip().lower()
    if "€" not in txt and "eur" not in txt:
        return None
    m = re.search(r"([\d.,]+)\s*(?:m|mio)?", txt)
    if not m:
        return None
    num_str = m.group(1)
    # European format: "624.000 €" or "1,20 m €"
    if "m" in txt or "mio" in txt:
        val = float(num_str.replace(".", "").replace(",", ".")) * 1_000_000
    else:
        val = float(num_str.replace(".", "").replace(",", "."))
    if val <= 0:
        return None
    return round(val * 1.08)


def infer_league_tier(league_text: str) -> int:
    l = (league_text or "").lower()
    if any(k in l for k in TIER1_LEAGUES):
        return 1
    if any(k in l for k in TIER2_LEAGUES):
        return 2
    return 3


def scrape_nwsl_free_agency() -> list[dict]:
    moves = []
    try:
        html = fetch_html(NWSL_FA_URL)
    except Exception as exc:
        print(f"[WARN] NWSL Free Agency Tracker fetch failed: {exc}", file=sys.stderr)
        return moves

    soup = BeautifulSoup(html, "html.parser")
    tbl = soup.find("table")
    if not tbl:
        print("[WARN] NWSL Free Agency Tracker: no table found", file=sys.stderr)
        return moves

    today = dt.date.today().isoformat()
    for tr in tbl.find_all("tr")[1:]:
        tds = [td.get_text(" ", strip=True).replace("\xa0", "").strip() for td in tr.find_all(["td", "th"])]
        if len(tds) < 4:
            continue
        first, last, team26_raw, team27_raw = tds[0], tds[1], tds[2], tds[3]
        if not team27_raw:
            continue  # Still unsigned / no 2027 decision recorded

        pname = canonical_name(f"{first} {last}".strip())
        if not pname:
            continue

        from_club = NWSL_CODE_MAP.get(team26_raw.upper())
        if not from_club:
            continue

        to_code = team27_raw.upper().strip()
        to_club = NWSL_CODE_MAP.get(to_code)

        if to_club == from_club:
            # Re-signed with 2026 club -> remove any prior DEPARTURE row
            moves.append({
                "action": "REMOVE_DEPARTURE",
                "player_name": pname,
                "from_team": from_club,
                "notes": f"{today} | Re-signed with {from_club} per Official NWSL 2027 Free Agency Tracker (nwslsoccer.com)",
            })
        elif to_club:
            # Signed with a different NWSL club
            moves.append({
                "action": "UPSERT",
                "player_name": pname,
                "move_type": "NWSL_TRANSFER",
                "from_team": from_club,
                "to_team": to_club,
                "notes": f"{today} | Free agency move {from_club} -> {to_club} per Official NWSL 2027 Free Agency Tracker (nwslsoccer.com)",
            })
        else:
            # Retiring or signed with an international / non-NWSL club
            moves.append({
                "action": "UPSERT",
                "player_name": pname,
                "move_type": "DEPARTURE",
                "from_team": from_club,
                "notes": f"{today} | {team27_raw} per Official NWSL 2027 Free Agency Tracker (nwslsoccer.com)",
            })

    print(f"[Scraper] NWSL FA Tracker: parsed {len(moves)} confirmed 2027 decisions.")
    return moves


def scrape_soccerdonna(since_date: dt.date) -> list[dict]:
    moves = []
    try:
        html = fetch_html(SOCCERDONNA_URL)
    except Exception as exc:
        print(f"[WARN] Soccerdonna fetch failed: {exc}", file=sys.stderr)
        return moves

    soup = BeautifulSoup(html, "html.parser")
    target_rows = []
    for tbl in soup.find_all("table"):
        rows = tbl.find_all("tr", class_=lambda c: c and ("hell" in c or "dunkel" in c), recursive=False)
        if not rows:
            tb = tbl.find("tbody", recursive=False)
            if tb:
                rows = tb.find_all("tr", class_=lambda c: c and ("hell" in c or "dunkel" in c), recursive=False)
        if len(rows) >= 5:
            target_rows = rows
            break

    if not target_rows:
        print("[WARN] Soccerdonna: transfer table not found", file=sys.stderr)
        return moves

    for tr in target_rows:
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 6:
            continue

        date_txt = tds[5].get_text(strip=True)
        m_date = re.match(r"(\d{2})\.(\d{2})\.(\d{4})", date_txt)
        if not m_date:
            continue
        tx_date = dt.date(int(m_date.group(3)), int(m_date.group(2)), int(m_date.group(1)))
        if tx_date < since_date:
            continue

        # Player name, position, age
        p_link = tds[0].find("a", href=lambda h: h and "/profil/spieler_" in h)
        if not p_link:
            continue
        pname = canonical_name(p_link.get_text(strip=True))
        p_meta = tds[0].get_text(" ", strip=True)
        pos = map_sd_position(p_meta)
        age_m = re.search(r"(\d{2})\s*years", p_meta, re.I)
        age = int(age_m.group(1)) if age_m and int(age_m.group(1)) >= 15 else None

        # From club & To club (skip crest-image links with title="-")
        def extract_club_and_league(td):
            club_name = ""
            for a in td.find_all("a", href=lambda h: h and "/verein_" in h):
                t = (a.get("title") or "").strip()
                txt = a.get_text(strip=True)
                if t and t != "-":
                    club_name = t
                    break
                if txt and txt != "-":
                    club_name = txt
            if not club_name:
                club_name = td.get_text(" ", strip=True)

            league_name = ""
            for a in td.find_all("a", href=lambda h: h and "/wettbewerb_" in h):
                t = (a.get("title") or "").strip()
                txt = a.get_text(strip=True)
                if t and t != "-":
                    league_name = t
                    break
                if txt and txt != "-":
                    league_name = txt
            return club_name.strip(), league_name.strip()

        from_raw, from_league = extract_club_and_league(tds[2])
        to_raw, to_league = extract_club_and_league(tds[3])
        fee_raw = tds[4].get_text(strip=True)
        fee_usd = parse_eur_fee_to_usd(fee_raw)

        from_nwsl = map_sd_club(from_raw)
        to_nwsl = map_sd_club(to_raw)

        if from_nwsl and to_nwsl and from_nwsl == to_nwsl:
            continue  # Internal youth/B-team promotion or duplicate

        if from_nwsl and to_nwsl:
            moves.append({
                "action": "UPSERT",
                "player_name": pname,
                "move_type": "NWSL_TRANSFER",
                "from_team": from_nwsl,
                "to_team": to_nwsl,
                "position": pos,
                "transfer_fee_usd": fee_usd,
                "age": age,
                "notes": f"{tx_date.isoformat()} | {from_nwsl} -> {to_nwsl} (soccerdonna.de)",
            })
        elif to_nwsl and not from_nwsl:
            # Skip "Without Club" / ambiguous unknown sources if no club name
            from_l = from_raw.lower()
            is_college = any(k in from_l for k in COLLEGE_KEYWORDS) or (age is not None and age <= 18)
            if is_college:
                moves.append({
                    "action": "UPSERT",
                    "player_name": pname,
                    "move_type": "COLLEGE",
                    "to_team": to_nwsl,
                    "position": pos,
                    "age": age,
                    "rookie_tier": 2,
                    "notes": f"{tx_date.isoformat()} | Signed from {from_raw} (soccerdonna.de)",
                })
            elif from_l not in {"", "-", "without club", "unknown"}:
                moves.append({
                    "action": "UPSERT",
                    "player_name": pname,
                    "move_type": "INTL_TRANSFER",
                    "to_team": to_nwsl,
                    "position": pos,
                    "transfer_fee_usd": fee_usd,
                    "age": age,
                    "league_tier": infer_league_tier(from_league),
                    "notes": f"{tx_date.isoformat()} | Signed from {from_raw} ({from_league or 'intl'}) (soccerdonna.de)",
                })
        elif from_nwsl and not to_nwsl:
            moves.append({
                "action": "UPSERT",
                "player_name": pname,
                "move_type": "DEPARTURE",
                "from_team": from_nwsl,
                "position": pos,
                "notes": f"{tx_date.isoformat()} | Departed {from_nwsl} -> {to_raw} (soccerdonna.de)",
            })

    print(f"[Scraper] Soccerdonna (>= {since_date.isoformat()}): parsed {len(moves)} transfers.")
    return moves


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="Output JSON path for scraped moves")
    ap.add_argument("--since-date", default="2026-11-01", help="Earliest Soccerdonna transfer date (YYYY-MM-DD)")
    args = ap.parse_args()

    since_dt = dt.date.fromisoformat(args.since_date)
    all_moves = []
    all_moves.extend(scrape_nwsl_free_agency())
    all_moves.extend(scrape_soccerdonna(since_dt))

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(all_moves, f, indent=2, ensure_ascii=False)
    print(f"[Scraper] Wrote {len(all_moves)} candidate move(s) to {out_path}")


if __name__ == "__main__":
    main()
