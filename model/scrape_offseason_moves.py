#!/usr/bin/env python3
"""
Automated NWSL Offseason Moves Scraper (for GitHub Actions CI).

Fetches verified NWSL offseason transactions from THREE layers of public sources:
  1. Official NWSL 2027 Free Agency Tracker (nwslsoccer.com)
     - Re-signings (2027 TEAM == 2026 TEAM) -> REMOVE_DEPARTURE
     - Intra-league moves (2027 TEAM != 2026 TEAM, both NWSL) -> NWSL_TRANSFER
     - Departures abroad / retirements -> DEPARTURE
  2. Soccerdonna NWSL Recent Transfers (soccerdonna.de)
     - Filtered to transactions on or after --since-date (default: 2026-11-01)
     - Intra-league -> NWSL_TRANSFER
     - Incoming from non-NWSL -> INTL_TRANSFER or COLLEGE
     - Outgoing from NWSL -> DEPARTURE
  3. All 16 Official NWSL Club News Pages / RSS Feeds
     - Scans each club's official press releases for signings, trades, transfers,
       retirements, mutual terminations, and contract extensions/re-signings.
     - Cross-references ASA player lookup (model/asa_player_lookup.csv) for high-
       precision player matching, and logs any complex/multi-player headlines
       to --report (for GitHub Actions $GITHUB_STEP_SUMMARY).

Outputs a JSON array compatible with model/update_moves_sheet.py.
Fails gracefully per source/club so a temporary outage never blocks CI.
"""
import argparse
import csv
import datetime as dt
import email.utils
import html as html_lib
import json
import re
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

from bs4 import BeautifulSoup

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

NWSL_FA_URL = "https://www.nwslsoccer.com/news/2027-nwsl-free-agency-tracker"
SOCCERDONNA_URL = "https://www.soccerdonna.de/en/nwsl/letztetransfers/wettbewerb_NWSL.html"

# All 16 NWSL clubs: (kind, url)
CLUB_NEWS_SOURCES = {
    "Angel City FC":          ("html", "https://angelcity.com/news"),
    "Bay FC":                 ("html", "https://bayfc.com/press-releases/"),
    "Boston Legacy FC":       ("rss",  "https://bostonlegacyfc.com/blogs/players.atom"),
    "Chicago Stars FC":       ("rss",  "https://news.google.com/rss/search?q=site:chicagostars.com+when:30d&hl=en-US&gl=US&ceid=US:en"),
    "Denver Summit FC":       ("html", "https://www.denversummitfc.com/news"),
    "Houston Dash":           ("html", "https://www.houstondynamofc.com/houstondash/news/"),
    "Kansas City Current":    ("html", "https://www.kansascitycurrent.com/news"),
    "NJ/NY Gotham FC":        ("html", "https://www.gothamfc.com/news"),
    "North Carolina Courage": ("rss",  "https://news.google.com/rss/search?q=site:nccourage.com/news+when:30d&hl=en-US&gl=US&ceid=US:en"),
    "Orlando Pride":          ("html", "https://www.orlandocitysc.com/pride/news/"),
    "Portland Thorns FC":     ("html", "https://www.thorns.com/news"),
    "Racing Louisville FC":   ("html", "https://www.racingloufc.com/news/"),
    "San Diego Wave FC":      ("html", "https://sandiegowavefc.com/news/"),
    "Seattle Reign FC":       ("html", "https://www.reignfc.com/news"),
    "Utah Royals FC":         ("html", "https://www.rsl.com/utahroyals/news/"),
    "Washington Spirit":      ("rss",  "https://washingtonspirit.com/feed/"),
}

NWSL_CODE_MAP = {
    "LA": "Angel City FC", "ACFC": "Angel City FC",
    "BAY": "Bay FC", "BFC": "Bay FC",
    "BOS": "Boston Legacy FC", "BLFC": "Boston Legacy FC",
    "CHI": "Chicago Stars FC", "CRS": "Chicago Stars FC",
    "DEN": "Denver Summit FC", "DSFC": "Denver Summit FC",
    "HOU": "Houston Dash",
    "KC": "Kansas City Current", "KCC": "Kansas City Current",
    "GFC": "NJ/NY Gotham FC", "NJY": "NJ/NY Gotham FC",
    "NC": "North Carolina Courage", "NCC": "North Carolina Courage",
    "ORL": "Orlando Pride",
    "POR": "Portland Thorns FC",
    "LOU": "Racing Louisville FC",
    "SD": "San Diego Wave FC", "SDW": "San Diego Wave FC",
    "RGN": "Seattle Reign FC", "SEA": "Seattle Reign FC",
    "UTA": "Utah Royals FC", "URFC": "Utah Royals FC",
    "WAS": "Washington Spirit",
}

SOCCERDONNA_CLUB_MAP = {
    "angel city fc": "Angel City FC", "angel city": "Angel City FC",
    "bay fc": "Bay FC",
    "boston legacy fc": "Boston Legacy FC", "boston legacy": "Boston Legacy FC",
    "chicago stars fc": "Chicago Stars FC", "chicago stars": "Chicago Stars FC",
    "chicago red stars": "Chicago Stars FC",
    "denver summit fc": "Denver Summit FC", "denver summit": "Denver Summit FC",
    "houston dash": "Houston Dash",
    "kansas city current": "Kansas City Current", "kc current": "Kansas City Current",
    "nj/ny gotham fc": "NJ/NY Gotham FC", "gotham fc": "NJ/NY Gotham FC", "gotham": "NJ/NY Gotham FC",
    "north carolina courage": "North Carolina Courage", "nc courage": "North Carolina Courage",
    "orlando pride": "Orlando Pride",
    "portland thorns fc": "Portland Thorns FC", "portland thorns": "Portland Thorns FC",
    "racing louisville fc": "Racing Louisville FC", "racing louisville": "Racing Louisville FC",
    "san diego wave fc": "San Diego Wave FC", "san diego wave": "San Diego Wave FC",
    "seattle reign fc": "Seattle Reign FC", "seattle reign": "Seattle Reign FC", "ol reign": "Seattle Reign FC",
    "utah royals fc": "Utah Royals FC", "utah royals": "Utah Royals FC",
    "washington spirit": "Washington Spirit",
}

COLLEGE_KEYWORDS = (
    "univ.", "university", "college", "collegiate", "state", "bruins", "tar heels",
    "cardinal", "seminoles", "cavaliers", "nittany lions", "crimson tide",
    "fighting irish", "longhorns", "gators", "wolverines", "huskies",
    "trojans", "wildcats", "bulldogs", "tigers", "scott gallagher",
    "ecnl", "academy", "high school", "u19", "u18", "u-18", "u17",
    "all-american", "mac hermann", "ncaa", "big ten", "big 12", "buckeyes",
    "buffaloes", "spartans", "hokies", "demon deacons", "blue devils",
)

TIER1_LEAGUES = (
    "women's super league", "wsl", "barclays wsl",
    "liga f", "primera división femenina", "première ligue", "division 1 féminine",
    "frauen-bundesliga",
)
TIER2_LEAGUES = (
    "bundesliga", "serie a", "liga mx femenil", "liga mx", "brasileir",
    "damallsvenskan", "toppserien", "eredivisie", "northern super league", "nsl",
)

# Maps normalized club/EOS/married-name/nickname variants -> exact asa_player_lookup.csv asa_name.
# Note: single-word keys are used ONLY for EOS roster entry matching, never headline matching.
NAME_ALIASES = {
    "mimi alidou": "Marie-Yasmine Alidou",
    "didi haracic": "Dijana Haracic",
    "alex loera": "Alexis Loera",
    "mallory swanson": "Mal Swanson",
    "maddie dahlien": "Madeline Dahlien",
    "katie stengel": "Katie Lampson",
    "casey phair": "Phair Casey Yu-Jin",
    "savy king": "Savannah King",
    "sveindis jonsdottir": "Sveindís Jane Jónsdóttir",
    "alex pfeiffer": "Alexandra Pfeiffer",
    "aissata": "Aissata Traore",
    "lais araujo": "Lais Dos Santos Araujo",
    "nicki hernandez": "Nicolette Hernández",
    "amanda gutierres": "Amanda Santos",
    "kat rader": "Katherine Rader",
    "danny colaprico": "Danielle Colaprico",
    "lorena": "Lorena Silva",
    "izzy rodriguez": "Isabel Rodriguez",
    "laney rouse": "Elaine Rouse",
    "katie scott": "Katharine Scott",
    "itala gemelli": "Ana Paula Pedrero",
    "mak whitham": "Mckenna Whitham",
    "payton crawford": "Payton Linnehan",
    "vilde boe risa": "Vilde Risa",
    "bia": "Bia Gomes",
    "erica meg parkinson": "Érica Parkinson",
    "oihane": "Oihane Hernández",
    "maitane": "Maitane López",
    "ma vignola": "Mary Vignola",
    "maddie prohaska": "Madison Prohaska",
    "macy philippus": "Macy Blackburn",
    "kiki pickett": "Kiara Pickett",
    "mimi van zanten": "Amelia Van Zanten",
    "lia godfrey": "Lia Eugenia Godfrey",
    "sofia cedeno": "Sofía Caicedo",
    "sam meza": "Samantha Meza",
    "miyabi": "Moriya Miyabi",
    "narumi": "Narumi Miura",
    "dayana pierrelouis": "Dayana Louis",
    "tamara bolt": "Tamara",
    "ivy younce": "Ivy Garner",
    "maddie dimaria": "Maddie Dimaria",
    "maddie moreau": "Madeline Moreau",
    "bianca stgeorges": "Bianca St. Georges",
    "sammy smith": "Samantha Smith",
    "samantha angel": "Samantha Cary",
    "sam angel": "Samantha Cary",
    "kaylane": "Kaylane Vieira",
}

STAFF_EXCLUSIONS = (
    "head coach", "assistant coach", "goalkeeper coach", "sporting director",
    "general manager", "president", "chief ", "ceo", "cfo", "technical director",
    "performance center", "stadium", "kit", "jersey", "sponsor", "partner",
    "broadcast", "ticket", "schedule",
    "sign up", "signing day", "newsletter", "podcast", "community",
    "match recap", "match preview", "recap:", "preview:", "autograph",
)

SOFT_TOPIC_EXCLUSIONS = (
    "uswnt", "national team", "best xi", "mvp", "player of the",
    "concacaf", "world cup", "playoff", "championship", "award", "all-star",
    "called up", "call-up", "training camp",
)

STRONG_MOVE_RE = re.compile(
    r"\b(?:re-?sign(?:s|ed|ing)?|sign(?:s|ed|ing)?|acquir(?:e|es|ed|ing)|"
    r"trad(?:e|es|ed|ing)|transfer(?:s|red|ring)?|retir(?:e|es|ed|ing|ement)|"
    r"extend(?:s|ed|ing)?|extension(?:s)?|new contract(?:s)?|contract option(?:s)?|"
    r"free agen(?:t|ts|cy)|mutually|part(?:s|ed|ing)? ways|depart(?:s|ed|ing|ure)|"
    r"loan(?:s|ed|ing)?|send(?:s|ing)?|sent|deal(?:s|t|ing)?)\b"
    r"|\bsecur(?:e|es|ed|ing)\b.+\bthrough\s+20\d{2}\b"
)

CLUB_RETURN_TARGETS = sorted(
    set(SOCCERDONNA_CLUB_MAP.keys())
    | {
        "kansas city", "portland", "seattle", "chicago", "houston", "orlando",
        "utah", "denver", "boston", "louisville", "san diego", "washington",
        "north carolina", "los angeles", "bay area",
        "spirit", "thorns", "courage", "pride", "wave", "reign",
        "royals", "current", "dash", "stars", "legacy", "summit", "racing",
    },
    key=len,
    reverse=True,
)

EOS_HEADLINE_KW = (
    "end-of-season", "end of season", "end-of-year", "end of year",
    "roster update", "roster decision", "initial offseason",
    "offseason roster", "roster moves", "roster status", "contract update",
)

MOVE_HEADLINE_KW = (
    "sign", "acquir", "trade", "transfer", "retir", "extend", "extension",
    "new contract", "re-sign", "mutually", "part ways", "loan", "roster update",
    "roster decision", "returns to", "departs", "free agent", "contract option",
    "end-of-season", "end of season", "end-of-year", "end of year",
    "offseason roster", "roster moves", "roster status", "contract update",
)

POS_WORDS = {
    "goalkeepers": "GK", "goalkeeper": "GK", "keepers": "GK", "keeper": "GK",
    "center backs": "CB", "center back": "CB", "centre back": "CB", "center-back": "CB",
    "defenders": "CB", "defender": "CB",
    "fullbacks": "FB", "fullback": "FB", "outside backs": "FB", "outside back": "FB", "wingback": "FB",
    "defensive midfielders": "DM", "defensive midfielder": "DM",
    "attacking midfielders": "AM", "attacking midfielder": "AM",
    "midfielders": "CM", "midfielder": "CM",
    "wingers": "W", "winger": "W",
    "forwards": "ST", "forward": "ST", "strikers": "ST", "striker": "ST",
}

EOS_BOILERPLATE_STOP = (
    "about the ", "about washington spirit", "about portland thorns",
    "about seattle reign", "about racing louisville", "about san diego wave",
    "about angel city", "about bay fc", "about chicago stars",
    "about denver summit", "about houston dash", "about kansas city current",
    "about gotham", "about north carolina courage", "about orlando pride",
    "about utah royals", "about boston legacy",
    "related posts", "never miss a post", "more news",
    "offseason and 2027 notable dates", "notable dates", "key dates",
    "season ticket", "season membership",
)

NON_PLAYER_NAME_WORDS = {
    "fc", "sc", "nwsl", "nwslpa", "usl", "wsl", "fifa", "concacaf", "uswnt",
    "club", "united", "city", "league", "super", "cup", "season", "offseason",
    "free", "agency", "agent", "agents", "contract", "contracts", "option",
    "options", "year", "years", "calendar", "january", "february", "march",
    "april", "may", "june", "july", "august", "september", "october",
    "november", "december", "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday", "district", "rose", "audi", "field",
    "lumen", "providence", "park", "stadium", "trinity", "dallas", "sporting",
    "jacksonville", "tampa", "bay", "gainbridge", "parent", "roster", "update",
    "updates", "decision", "decisions", "spirit", "thorns", "courage", "pride",
    "wave", "reign", "royals", "current", "dash", "stars", "legacy", "summit",
    "gotham", "angel", "racing", "louisville", "portland", "seattle",
    "washington", "chicago", "orlando", "houston", "denver", "boston", "utah",
    "kansas", "san", "diego", "north", "carolina", "new", "end", "the", "in",
    "on", "at", "for", "with", "from", "of", "to", "and", "or", "as", "by",
    "who", "will", "are", "is", "was", "were", "have", "has", "had", "not",
    "all", "both", "more", "some", "these", "those", "their", "her", "his",
    "its", "our", "club's", "team", "players", "player", "goalkeeper",
    "goalkeepers", "defender", "defenders", "midfielder", "midfielders",
    "forward", "forwards", "captain", "original", "international", "intl",
    "sei", "ml", "loan", "maternity", "leave", "injury", "list",
}


def norm_key(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name or "").strip().lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9 ]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def canonical_name(name: str) -> str:
    cleaned = re.sub(r"\s+", " ", (name or "").replace("\xa0", " ")).strip()
    return NAME_ALIASES.get(norm_key(cleaned), cleaned)


def fetch_url(url: str, timeout: int = 18, retries: int = 2) -> str:
    """Fetch URL via urllib with retry backoff, falling back to curl (HTTP/2 then HTTP/1.1)."""
    last_exc: Exception | None = None
    backoffs = (1.0, 2.5)
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="ignore")
        except Exception as exc:
            last_exc = exc
        for extra_flags in ((), ("--http1.1",)):
            try:
                res = subprocess.run(
                    ["curl", "-fsSL", *extra_flags, "-A", USER_AGENT, "--max-time", str(timeout), url],
                    capture_output=True, text=True, check=True,
                )
                return res.stdout
            except Exception as exc:
                last_exc = exc
        if attempt < retries:
            time.sleep(backoffs[min(attempt, len(backoffs) - 1)])
    raise last_exc if last_exc is not None else RuntimeError(f"Failed to fetch {url}")


def load_asa_lookup(asa_path: str | None) -> dict[str, dict]:
    lkp = {}
    if not asa_path or not Path(asa_path).exists():
        return lkp
    with open(asa_path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            lkp[r["player_key"]] = r
    return lkp


def map_sd_club(name: str):
    if not name:
        return None
    s = re.sub(r"\s+", " ", name.replace("\xa0", " ")).strip().lower()
    if s in SOCCERDONNA_CLUB_MAP:
        return SOCCERDONNA_CLUB_MAP[s]
    if s.endswith("..."):
        prefix = s[:-3].strip()
        if len(prefix) >= 6:
            matches = {v for k, v in SOCCERDONNA_CLUB_MAP.items() if k.startswith(prefix)}
            if len(matches) == 1:
                return next(iter(matches))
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
    if "m" in txt or "mio" in txt:
        val = float(num_str.replace(".", "").replace(",", ".")) * 1_000_000
    else:
        val = float(num_str.replace(".", "").replace(",", "."))
    return round(val * 1.08) if val > 0 else None


def infer_league_tier(league_text: str) -> int:
    l = (league_text or "").lower()
    if any(re.search(rf"\b{re.escape(k)}", l) for k in TIER1_LEAGUES):
        return 1
    if any(re.search(rf"\b{re.escape(k)}", l) for k in TIER2_LEAGUES):
        return 2
    return 3


# ==============================================================================
# SOURCE 1: Official NWSL 2027 Free Agency Tracker
# ==============================================================================

def scrape_nwsl_free_agency() -> list[dict]:
    moves = []
    try:
        html = fetch_url(NWSL_FA_URL)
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
            continue

        pname = canonical_name(f"{first} {last}".strip())
        if not pname:
            continue

        from_club = NWSL_CODE_MAP.get(team26_raw.upper())
        if not from_club:
            continue

        to_club = NWSL_CODE_MAP.get(team27_raw.upper().strip())

        if to_club == from_club:
            moves.append({
                "action": "REMOVE_DEPARTURE",
                "player_name": pname,
                "from_team": from_club,
                "move_date": today,
                "date_inferred": True,
                "notes": f"{today} | Re-signed with {from_club} per Official NWSL 2027 Free Agency Tracker (nwslsoccer.com)",
            })
        elif to_club:
            moves.append({
                "action": "UPSERT",
                "player_name": pname,
                "move_type": "NWSL_TRANSFER",
                "from_team": from_club,
                "to_team": to_club,
                "move_date": today,
                "date_inferred": True,
                "notes": f"{today} | Free agency move {from_club} -> {to_club} per Official NWSL 2027 Free Agency Tracker (nwslsoccer.com)",
            })
        else:
            moves.append({
                "action": "UPSERT",
                "player_name": pname,
                "move_type": "DEPARTURE",
                "from_team": from_club,
                "move_date": today,
                "date_inferred": True,
                "notes": f"{today} | {team27_raw} per Official NWSL 2027 Free Agency Tracker (nwslsoccer.com)",
            })

    print(f"[Scraper] NWSL FA Tracker: parsed {len(moves)} confirmed 2027 decisions.")
    return moves


# ==============================================================================
# SOURCE 2: Soccerdonna NWSL Recent Transfers
# ==============================================================================

def _is_soccerdonna_loan_return(player_td) -> bool:
    """Return True if Soccerdonna tags the player cell with a red '*' (end of loan)."""
    for tag in player_td.find_all(["b", "span"]):
        if tag.get_text(strip=True) != "*":
            continue
        style = (tag.get("style") or "").lower()
        if re.search(r"\bcolor\s*:\s*(?:red|#(?:f00|ff0000))\b", style):
            return True
    return False


def scrape_soccerdonna(since_date: dt.date) -> list[dict]:
    moves = []
    try:
        html = fetch_url(SOCCERDONNA_URL)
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

    skipped_loan_returns = 0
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

        if _is_soccerdonna_loan_return(tds[0]):
            skipped_loan_returns += 1
            continue

        p_link = tds[0].find("a", href=lambda h: h and "/profil/spieler_" in h)
        if not p_link:
            continue
        pname = canonical_name(p_link.get_text(strip=True))
        p_meta = tds[0].get_text(" ", strip=True)
        pos = map_sd_position(p_meta)
        age_m = re.search(r"(\d{2})\s*years", p_meta, re.I)
        age = int(age_m.group(1)) if age_m and int(age_m.group(1)) >= 15 else None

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
            if not league_name:
                inner_rows = td.find_all("tr")
                if len(inner_rows) >= 2:
                    cand = inner_rows[1].get_text(" ", strip=True)
                    if cand and cand != "-" and cand.lower() != club_name.lower():
                        league_name = cand
            return club_name.strip(), league_name.strip()

        from_raw, from_league = extract_club_and_league(tds[2])
        to_raw, to_league = extract_club_and_league(tds[3])
        fee_usd = parse_eur_fee_to_usd(tds[4].get_text(strip=True))

        from_nwsl = map_sd_club(from_raw)
        to_nwsl = map_sd_club(to_raw)

        if from_nwsl and to_nwsl and from_nwsl == to_nwsl:
            continue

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
                "move_date": tx_date.isoformat(),
                "date_inferred": False,
                "notes": f"{tx_date.isoformat()} | {from_nwsl} -> {to_nwsl} (soccerdonna.de)",
            })
        elif to_nwsl and not from_nwsl:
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
                    "move_date": tx_date.isoformat(),
                    "date_inferred": False,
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
                    "move_date": tx_date.isoformat(),
                    "date_inferred": False,
                    "notes": f"{tx_date.isoformat()} | Signed from {from_raw} ({from_league or 'intl'}) (soccerdonna.de)",
                })
        elif from_nwsl and not to_nwsl:
            moves.append({
                "action": "UPSERT",
                "player_name": pname,
                "move_type": "DEPARTURE",
                "from_team": from_nwsl,
                "position": pos,
                "move_date": tx_date.isoformat(),
                "date_inferred": False,
                "notes": f"{tx_date.isoformat()} | Departed {from_nwsl} -> {to_raw} (soccerdonna.de)",
            })

    print(
        f"[Scraper] Soccerdonna (>= {since_date.isoformat()}): parsed {len(moves)} transfers"
        f" (skipped {skipped_loan_returns} loan returns)."
    )
    return moves


# ==============================================================================
# SOURCE 3: All 16 Official NWSL Club News Pages / RSS Feeds
# ==============================================================================

def _extract_tag_href(tag, base_url: str) -> str:
    def _clean_href(raw: str) -> str:
        raw = (raw or "").strip()
        if not raw or raw.startswith("#") or raw.lower().startswith("javascript:"):
            return ""
        return urllib.parse.urljoin(base_url, raw) if base_url else raw

    if tag.name == "a":
        return _clean_href(tag.get("href") or "")
    a = tag.find("a", href=True)
    if a:
        return _clean_href(a.get("href") or "")
    parent_a = tag.find_parent("a", href=True)
    if parent_a:
        return _clean_href(parent_a.get("href") or "")

    # Check nearest card container (e.g. Bay FC <li><h3>Title</h3>...<a href="...">Read more</a></li>)
    card = tag.find_parent(["li", "article"])
    if card is None and tag.parent is not None and tag.parent.name == "div":
        card = tag.parent
    if card is not None:
        uniq = []
        seen_h = set()
        for ca in card.find_all("a", href=True):
            h = _clean_href(ca.get("href") or "")
            if not h or h in seen_h:
                continue
            hl = h.lower()
            if any(skip in hl for skip in ("/tag/", "/category/", "/author/", "mailto:", "twitter.com", "facebook.com", "instagram.com")):
                continue
            seen_h.add(h)
            uniq.append(h)
        if len(uniq) == 1:
            return uniq[0]
    return ""


def _extract_date_from_url(url: str) -> str:
    if not url:
        return ""
    patterns = [
        r"/(20\d{2})/(\d{2})/(\d{2})(?:/|$)",
        r"(20\d{2})-(\d{2})-(\d{2})",
        r"(?:[-_/])(20\d{2})(\d{2})(\d{2})(?:[-_/.?&#]|$)",
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            try:
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                return dt.date(y, mo, d).isoformat()
            except ValueError:
                pass
    return ""


def _extract_date_from_article_html(article_html: str) -> str:
    if not article_html:
        return ""
    soup = BeautifulSoup(article_html, "html.parser")
    candidates = []
    for attr_name, attr_val in (
        ("property", "article:published_time"),
        ("name", "pubdate"),
        ("name", "date"),
        ("property", "og:published_time"),
        ("itemprop", "datePublished"),
    ):
        for tag in soup.find_all("meta", attrs={attr_name: re.compile(rf"^{re.escape(attr_val)}$", re.I)}):
            c = (tag.get("content") or "").strip()
            if c:
                candidates.append(c)
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = script.string or script.get_text() or ""
        for m in re.finditer(r'"datePublished"\s*:\s*"([^"]+)"', raw):
            candidates.append(m.group(1))
    for t_tag in soup.find_all("time"):
        dt_attr = (t_tag.get("datetime") or "").strip()
        if dt_attr:
            candidates.append(dt_attr)

    for raw in candidates:
        m = re.search(r"(20\d{2})-(\d{2})-(\d{2})", raw)
        if m:
            try:
                return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
            except ValueError:
                pass
    return ""


def _clean_article_url_key(url: str) -> str:
    if not url or "news.google.com" in url:
        return ""
    parsed = urllib.parse.urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/").lower()


def extract_articles_from_source(kind: str, body: str, since_date: dt.date, base_url: str = "") -> list[dict]:
    """Return list of {title, date_str, url, inline_html} from an RSS/Atom feed or HTML news page."""
    items = []
    seen_titles = set()
    seen_urls: dict[str, int] = {}

    if kind == "rss":
        import xml.etree.ElementTree as ET
        try:
            root = ET.fromstring(body)
        except Exception:
            return items
        for item in root.iter():
            tag_local = item.tag.split("}")[-1].lower()
            if tag_local not in ("item", "entry"):
                continue
            title_txt, pub_txt, link_txt, encoded_txt, content_txt, desc_txt = "", "", "", "", "", ""
            for child in item:
                ctag = child.tag.split("}")[-1].lower()
                if ctag == "title" and not title_txt:
                    title_txt = child.text or ""
                elif ctag in ("pubdate", "published", "updated") and not pub_txt:
                    pub_txt = child.text or ""
                elif ctag == "link":
                    href = (child.attrib.get("href") or "").strip()
                    rel = (child.attrib.get("rel") or "alternate").lower()
                    if not link_txt and ((child.text or "").strip() or (href and rel == "alternate")):
                        link_txt = (child.text or "").strip() or href
                elif ctag == "encoded" and not encoded_txt:
                    encoded_txt = child.text or ""
                elif ctag == "content" and not content_txt:
                    content_txt = child.text or ""
                elif ctag in ("description", "summary") and not desc_txt:
                    desc_txt = child.text or ""
            title = html_lib.unescape(re.sub(r"\s+", " ", title_txt)).strip()
            title = re.sub(r"\s+-\s+[^-]+$", "", title).strip()
            d_str = ""
            if pub_txt:
                raw_d = pub_txt.strip()
                try:
                    parsed_dt = email.utils.parsedate_to_datetime(raw_d).date()
                    if parsed_dt < since_date:
                        continue
                    d_str = parsed_dt.isoformat()
                except Exception:
                    m_iso = re.match(r"(\d{4}-\d{2}-\d{2})", raw_d)
                    if m_iso:
                        parsed_dt = dt.date.fromisoformat(m_iso.group(1))
                        if parsed_dt < since_date:
                            continue
                        d_str = parsed_dt.isoformat()
            key = title.lower()
            if title and key not in seen_titles:
                seen_titles.add(key)
                items.append({
                    "title": title,
                    "date_str": d_str,
                    "url": link_txt,
                    "inline_html": encoded_txt or content_txt or desc_txt,
                })
            if len(items) >= 25:
                break
        return items

    # HTML news page
    soup = BeautifulSoup(body, "html.parser")
    for tag in soup.find_all(["h1", "h2", "h3", "h4", "a"]):
        txt = html_lib.unescape(re.sub(r"\s+", " ", tag.get_text(" ", strip=True))).strip()
        txt = re.sub(r"^News\s+Release\s+", "", txt, flags=re.I).strip()
        if not (22 <= len(txt) <= 180):
            continue
        href = _extract_tag_href(tag, base_url)
        # Remove leading date prefix like "Dec 04, 2026 " or "November 27, 2026 "
        d_str = ""
        m_d = re.match(r"^(?:FEATURED\s+)?([A-Z][a-z]{2,8}\s+\d{1,2},\s+20\d{2})\s+(.+)$", txt)
        if m_d:
            try:
                raw_date_clean = m_d.group(1).replace("Sept ", "Sep ")
                for fmt in ("%b %d, %Y", "%B %d, %Y"):
                    try:
                        parsed_dt = dt.datetime.strptime(raw_date_clean, fmt).date()
                        if parsed_dt < since_date:
                            d_str = "OLD"
                        else:
                            d_str = parsed_dt.isoformat()
                        break
                    except ValueError:
                        pass
            except Exception:
                pass
            txt = m_d.group(2).strip()
        if d_str == "OLD":
            continue
        if not d_str:
            url_d = _extract_date_from_url(href)
            if url_d:
                parsed_dt = dt.date.fromisoformat(url_d)
                if parsed_dt < since_date:
                    continue
                d_str = url_d
        if not d_str:
            time_el = tag.find("time") or (tag.parent.find("time") if tag.parent else None)
            if time_el:
                dt_attr = (time_el.get("datetime") or "").strip()
                m_iso = re.match(r"(20\d{2})-(\d{2})-(\d{2})", dt_attr)
                if m_iso:
                    try:
                        parsed_dt = dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
                        if parsed_dt < since_date:
                            continue
                        d_str = parsed_dt.isoformat()
                    except ValueError:
                        pass
        key = txt.lower()
        ukey = _clean_article_url_key(href)
        if ukey and ukey in seen_urls:
            prev = items[seen_urls[ukey]]
            if not prev["date_str"] and d_str:
                prev["date_str"] = d_str
            if len(txt) < len(prev["title"]) and len(txt) >= 22:
                prev["title"] = txt
            continue
        if key not in seen_titles:
            seen_titles.add(key)
            if ukey:
                seen_urls[ukey] = len(items)
            items.append({
                "title": txt,
                "date_str": d_str,
                "url": href,
                "inline_html": "",
            })
    return items


def extract_headlines_from_source(kind: str, body: str, since_date: dt.date) -> list[tuple[str, str]]:
    """Return list of (headline, date_str) from an RSS feed or HTML news page."""
    return [(a["title"], a["date_str"]) for a in extract_articles_from_source(kind, body, since_date)]


def is_eos_headline(title: str) -> bool:
    tl = title.lower()
    if any(ex in tl for ex in ("head coach", "assistant coach", "goalkeeper coach", "sporting director", "general manager", "front office")):
        return False
    return any(k in tl for k in EOS_HEADLINE_KW)


def _returns_to_nwsl_club(tl: str) -> bool:
    if "returns to" not in tl:
        return False
    m = re.search(r"\breturns to\s+(?:the\s+)?(.+)$", tl)
    if not m:
        return False
    after = m.group(1)
    return any(re.match(rf"{re.escape(alias)}\b", after) for alias in CLUB_RETURN_TARGETS)


def is_move_headline(title: str) -> bool:
    if is_eos_headline(title):
        return True
    tl = title.lower()
    if any(ex in tl for ex in STAFF_EXCLUSIONS):
        return False
    has_strong_move = bool(STRONG_MOVE_RE.search(tl)) or _returns_to_nwsl_club(tl)
    if any(ex in tl for ex in SOFT_TOPIC_EXCLUSIONS):
        return has_strong_move
    return has_strong_move


def find_mentioned_clubs(title: str) -> list[str]:
    tl = title.lower()
    found = []
    for alias, canon in sorted(SOCCERDONNA_CLUB_MAP.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(alias)}\b", tl) and canon not in found:
            found.append(canon)
    return found


def infer_pos_from_text(title: str) -> str | None:
    tl = title.lower()
    for word, code in POS_WORDS.items():
        if re.search(rf"\b{re.escape(word)}\b", tl):
            return code
    return None


def _split_outside_parens(text: str) -> list[str]:
    parts, buf, depth = [], [], 0
    for ch in text:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_sentences(text: str) -> list[str]:
    # Protect common abbreviations (D.C., U.S., M.A., months, St.) from sentence splitting
    protected = re.sub(r"\b(D\.C|U\.S|M\.A|W\.F\.C|St|Dr|Jr|Sr|Jan|Feb|Mar|Apr|Aug|Sep|Sept|Oct|Nov|Dec)\.", r"\1<DOT>", text)
    raw_sents = re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-ÖØ-Þ\"“])", protected)
    out = []
    for s in raw_sents:
        s = s.replace("<DOT>", ".").strip()
        if not s:
            continue
        # Keep colon-introduced semicolon lists intact (e.g. "...free agency: goalkeeper X; defender Y; and forwards Z.")
        if re.search(r":\s*[^.!?]*;", s):
            out.append(s)
            continue
        # Split contrast clauses ("..., while ...", "...; ...") so ML and SEI in one sentence stay separate
        for sub in re.split(r";\s+|,\s+(?:while|whereas)\s+", s):
            sub = sub.strip()
            if sub:
                out.append(sub)
    return out


def _is_plausible_player_name(candidate: str) -> bool:
    c = re.sub(r"\s+", " ", candidate).strip(" ,.;:*")
    words = c.split()
    if not (2 <= len(words) <= 3):
        return False
    low_words = [w.lower().strip(".,'") for w in words]
    if any(lw in NON_PLAYER_NAME_WORDS for lw in low_words):
        return False
    if " ".join(low_words) in SOCCERDONNA_CLUB_MAP:
        return False
    # First and last tokens must start uppercase
    if not (words[0][0].isupper() and words[-1][0].isupper()):
        return False
    return True


def _extract_players_from_clause(
    clause: str,
    club: str,
    asa_lkp: dict[str, dict],
    asa_names: list[tuple[str, dict]],
    default_pos: str = "CM",
) -> list[dict]:
    """
    Extract (player_name, pos) hits from a single EOS prose clause.
    Combines ASA lookup matching with position-prefixed & list-based capitalized name extraction.
    """
    # Strip parenthetical tags and relative ", who ..." clauses (which often name other clubs/leagues)
    cleaned = re.sub(r"\([^)]*\)", "", clause)
    cleaned = re.sub(r",\s+who\b[^.;]*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"^(?:In addition to|Along with|Following)\s+[^,]+,\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    # Truncate before destination/parent-club phrases so opponent/parent club names aren't parsed
    head_part = re.split(r"\b(?:to parent club|to join|with parent club|away on loan with)\b", cleaned, maxsplit=1, flags=re.I)[0]

    results = []
    seen_keys = set()

    def add_hit(raw_name: str, inferred_pos: str | None = None):
        canon = canonical_name(raw_name.strip(" ,.;:*\"'"))
        pkey = norm_key(canon)
        if not pkey or pkey in seen_keys:
            return
        asa_hit = asa_lkp.get(pkey)
        if asa_hit:
            seen_keys.add(pkey)
            results.append({
                "player_name": asa_hit["asa_name"],
                "position": asa_hit.get("asa_pos") or inferred_pos or default_pos,
            })
        elif _is_plausible_player_name(canon):
            seen_keys.add(pkey)
            results.append({
                "player_name": canon,
                "position": inferred_pos or default_pos,
            })

    # 1) Match known ASA players (plus multi-word aliases) in head_part
    norm_head = norm_key(head_part)
    for pkey, rec in asa_names:
        if re.search(rf"\b{re.escape(pkey)}\b", norm_head):
            pos_hint = None
            m_pos = re.search(
                rf"\b({'|'.join(sorted(POS_WORDS, key=len, reverse=True))})\b(?:\s+and\s+captain)?\s+[^,.;]*\b{re.escape(rec['asa_name'].split()[0])}\b",
                head_part,
                re.I,
            )
            if m_pos:
                pos_hint = POS_WORDS.get(m_pos.group(1).lower())
            add_hit(rec["asa_name"], pos_hint)

    for alias_key, canon_name in NAME_ALIASES.items():
        if len(alias_key.split()) >= 2 and len(alias_key) >= 7:
            if re.search(rf"\b{re.escape(alias_key)}\b", norm_head):
                add_hit(canon_name)

    # 2) Match position-prefixed names (handles non-ASA players like "goalkeeper Kaylie Collins",
    #    "forward Emma Gaines-Ramos", "DiDi Haračić", "Defenders Mallie McKenzie and Isabella Obaze")
    name_tok = r"[A-Z\u00C0-\u024F][^\W\d_]*(?:['’.\-][^\W\d_]+)*"
    particle = r"(?:da|de|del|di|do|dos|la|le|van|von)"
    full_name_pat = rf"({name_tok}(?:\s+{particle})?\s+{name_tok}(?:\s+{name_tok})?)"
    pos_alt = "|".join(sorted(POS_WORDS.keys(), key=len, reverse=True))

    pos_pat = re.compile(
        rf"\b({pos_alt})\b(?:\s+and\s+captain|\s+captain)?\s+{full_name_pat}(?:\s+and\s+{full_name_pat})?",
        re.UNICODE,
    )
    for m in pos_pat.finditer(head_part):
        pos_code = POS_WORDS.get(m.group(1).lower(), default_pos)
        add_hit(m.group(2), pos_code)
        if m.group(3):
            add_hit(m.group(3), pos_code)

    # 3) Match comma/semicolon/and-separated player lists after ":", "include", or "are"
    list_m = re.search(r"(?::|\binclude\b|\bare\b)\s+(.+)$", head_part)
    if list_m:
        tail = re.split(r"\b(?:will|are|were|have|who|as\s+they|whose|after|following)\b", list_m.group(1), maxsplit=1)[0]
        chunks = re.split(r"\s*[;,]\s*|\s+and\s+", tail)
        for chunk in chunks:
            chunk = chunk.strip(" ,.;:*")
            if not chunk:
                continue
            # Strip optional leading position word in the list chunk
            cm = re.match(rf"^(?:{pos_alt})\s+(.+)$", chunk, re.I)
            pos_code = None
            if cm:
                pos_word_m = re.match(rf"^({pos_alt})\b", chunk, re.I)
                pos_code = POS_WORDS.get(pos_word_m.group(1).lower()) if pos_word_m else None
                chunk = cm.group(1).strip()
            add_hit(chunk, pos_code)

    return results


_INLINE_ROSTER_SPLIT_RE = re.compile(
    r"\s+(?=(?:Goalkeepers?|Defenders?|Midfielders?|Forwards?)\s*(?:\(\d+\))?\s*[:\-–—])",
    re.I,
)


def _extract_eos_blocks(article_html: str) -> list[str]:
    soup = BeautifulSoup(article_html, "html.parser")
    for tag in soup.find_all(["nav", "header", "footer", "aside", "script", "style", "form", "noscript", "svg"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")

    container = None
    for sel in ("article", "main"):
        cand = soup.find(sel)
        if cand and len(cand.get_text(" ", strip=True)) >= 200:
            container = cand
            break
    if container is None:
        container = soup.body or soup

    blocks = []
    seen_txt = set()
    stop_hit = False
    for el in container.find_all(["h1", "h2", "h3", "h4", "p", "li", "tr", "div"]):
        if stop_hit:
            break
        if el.name == "div" and el.find(["p", "li", "tr", "h1", "h2", "h3", "h4", "div"]):
            continue
        if el.name == "tr":
            raw_txt = html_lib.unescape(" | ".join(c.get_text("", strip=True) for c in el.find_all(["th", "td"])))
        else:
            raw_txt = html_lib.unescape(el.get_text(""))
        for line in raw_txt.splitlines():
            line = re.sub(r"\s+", " ", line).strip()
            if not line or len(line) < 8:
                continue
            tl = line.lower()
            if any(tl.startswith(stop) for stop in EOS_BOILERPLATE_STOP):
                stop_hit = True
                break
            # Split inline multi-group roster lines (e.g. "Goalkeepers (3): ... Defenders (6): ...")
            if len(re.findall(r"\b(?:Goalkeepers?|Defenders?|Midfielders?|Forwards?)\s*(?:\(\d+\))?\s*[:\-–—]", line, re.I)) >= 2:
                parts = _INLINE_ROSTER_SPLIT_RE.split(line)
            else:
                parts = [line]
            for part in parts:
                part = part.strip()
                if part and len(part) >= 8 and part not in seen_txt:
                    seen_txt.add(part)
                    blocks.append(part)
    return blocks


def parse_eos_roster_article(
    club: str,
    title: str,
    date_tag: str,
    article_html: str,
    asa_lkp: dict[str, dict],
    asa_names: list[tuple[str, dict]],
    date_inferred: bool = False,
) -> tuple[list[dict], list[str]]:
    """
    Parse an End-of-Season Roster Update / Roster Decisions article body.
    Reconciles contracted roster lists against the club's 2026 ASA baseline to catch
    mid-season departures/retirements and prior-year SEI/maternity returns.
    Returns (candidate_moves, review_notes).
    """
    moves = []
    review_notes = []
    blocks = _extract_eos_blocks(article_html)
    if not blocks:
        return moves, review_notes

    roster_line_re = re.compile(
        r"^(goalkeepers?|defenders?|midfielders?|forwards?)\s*(?:\(\d+\))?\s*[:\-–—]\s*(.+)$",
        re.I,
    )
    under_contract_re = re.compile(
        r"^(.+?)\s+[-–—]\s+under contract\b",
        re.I,
    )
    pos_hdr_map = {
        "goalkeeper": "GK", "goalkeepers": "GK",
        "defender": "CB", "defenders": "CB",
        "midfielder": "CM", "midfielders": "CM",
        "forward": "ST", "forwards": "ST",
    }

    seen_emitted = set()
    emitted_non_dep_keys = set()
    parsed_contracted: list[dict] = []
    parsed_groups = set()
    under_contract_bullets = 0
    in_under_contract_section = False

    def emit(move: dict):
        pk = norm_key(move.get("player_name", ""))
        key = (
            move.get("action"),
            move.get("move_type"),
            pk,
            move.get("from_team"),
            move.get("to_team"),
        )
        if key not in seen_emitted:
            seen_emitted.add(key)
            if move.get("move_type") in {"SEI_OUT", "LOAN_OUT", "NWSL_TRANSFER"}:
                emitted_non_dep_keys.add(pk)
            moves.append(move)

    def record_contracted_entry(raw_entry: str, grp_pos: str):
        tags = [t.strip().lower() for t in re.findall(r"\(([^)]+)\)", raw_entry)]
        has_star = "*" in raw_entry
        raw_name = re.sub(r"\([^)]*\)", "", raw_entry).strip(" ,.;:*")
        if not raw_name:
            return
        canon = canonical_name(raw_name)
        ckey = norm_key(canon)
        asa_hit = asa_lkp.get(ckey)
        pname = asa_hit["asa_name"] if asa_hit else canon
        pkey = norm_key(pname)

        tag_blob = " ".join(tags)
        has_sei = bool(re.search(r"\bsei\b|season-ending injury", tag_blob))
        has_ml = bool(re.search(r"\bml\b|maternity", tag_blob))
        has_loan = bool(re.search(r"\bloan\b", tag_blob)) or has_star

        parsed_contracted.append({
            "pkey": pkey,
            "raw_key": norm_key(raw_name),
            "player_name": pname,
            "grp_pos": grp_pos,
            "has_sei": has_sei,
            "has_ml": has_ml,
            "has_loan": has_loan,
        })

        # Note: (SEI) on EOS roster lists usually indicates 2026 end-of-season status,
        # not necessarily missing all of 2027 — flag for review rather than auto-removing.
        if has_sei:
            review_notes.append(f"{pname} (2026 SEI)")
        elif has_ml:
            review_notes.append(f"{pname} (ML)")

    for blk in blocks:
        blk_low = blk.lower()
        if "under contract" in blk_low and blk.endswith(":"):
            in_under_contract_section = True
            continue

        m_roster = roster_line_re.match(blk)
        if m_roster:
            grp_pos = pos_hdr_map.get(m_roster.group(1).lower(), "CM")
            parsed_groups.add(grp_pos)
            entries = _split_outside_parens(m_roster.group(2))
            for entry in entries:
                record_contracted_entry(entry, grp_pos)
            continue

        m_uc = under_contract_re.match(blk)
        if m_uc and (in_under_contract_section or under_contract_bullets >= 1 or len(m_uc.group(1).split()) <= 4):
            under_contract_bullets += 1
            record_contracted_entry(m_uc.group(1), "CM")
            continue

        # Prose paragraphs
        for cl in _split_sentences(blk):
            cl_low = cl.lower()

            # 1) Extensions / re-signings / exercised options (check FIRST so "...whose contracts were set to expire" doesn't fire as DEPARTURE)
            is_extension = any(k in cl_low for k in (
                "extension", "extensions", "re-sign", "new contract",
                "agreed to a new", "exercised", "exercises option", "exercises club option",
            ))
            has_neg_option = any(neg in cl_low for neg in (
                "not yet exercised", "did not exercise", "not exercising",
                "not returning", "will not return", "declined",
            ))
            has_negotiation = any(neg in cl_low for neg in (
                "negotiations", "in discussions", "in talks", "working to",
                "hoping to", "looking to", "remains a free agent", "remain active",
            ))
            if is_extension and not has_neg_option and not has_negotiation:
                for hit in _extract_players_from_clause(cl, club, asa_lkp, asa_names):
                    emit({
                        "action": "REMOVE_DEPARTURE",
                        "player_name": hit["player_name"],
                        "from_team": club,
                        "move_date": date_tag,
                        "date_inferred": date_inferred,
                        "notes": f"{date_tag} | {title}: extension/re-signing ({club} official)",
                    })
                continue

            # 2) Prose 2027 Season-Ending Injury list mention ("remains on the season-ending injury list")
            if any(k in cl_low for k in ("remains on the season-ending injury", "remaining on the season-ending injury", "remains on the sei list")) and not any(
                k in cl_low for k in ("return from", "returning from", "removed from")
            ):
                for hit in _extract_players_from_clause(cl, club, asa_lkp, asa_names):
                    emit({
                        "action": "UPSERT",
                        "player_name": hit["player_name"],
                        "move_type": "SEI_OUT",
                        "from_team": club,
                        "position": hit["position"],
                        "move_date": date_tag,
                        "date_inferred": date_inferred,
                        "notes": f"{date_tag} | {title}: remains on SEI list ({club} official)",
                    })
                continue

            # 3) Prose Maternity Leave mention (flag for review unless also departing/out of contract)
            is_departure = any(k in cl_low for k in (
                "departing", "will depart", "departs", "not returning",
                "will not be returning", "will not return", "out of contract",
                "contracts expiring", "contract expiring", "contracts expire",
                "contract expires", "enter free agency", "entering free agency",
                "in free agency", "become free agents", "entered free agency",
                "not exercising", "not yet exercised", "option declined",
                "retired", "retires", "retiring", "retirement",
                "return to parent club", "return to her parent club",
                "returning to parent club", "loan concluded", "loan ended", "loan expires",
            ))
            if "maternity leave" in cl_low and not is_departure:
                for hit in _extract_players_from_clause(cl, club, asa_lkp, asa_names):
                    review_notes.append(f"{hit['player_name']} (ML)")
                continue

            if not is_departure:
                continue

            reason = "retired" if "retir" in cl_low else (
                "loan ended" if ("parent club" in cl_low or "loan " in cl_low) else "free agent / out of contract"
            )
            for hit in _extract_players_from_clause(cl, club, asa_lkp, asa_names):
                emit({
                    "action": "UPSERT",
                    "player_name": hit["player_name"],
                    "move_type": "DEPARTURE",
                    "from_team": club,
                    "position": hit["position"],
                    "move_date": date_tag,
                    "date_inferred": date_inferred,
                    "notes": f"{date_tag} | {title}: {reason} ({club} official)",
                })

    # Reconcile full official contracted roster against the club's 2026 ASA baseline
    contracted_keys = {p["pkey"] for p in parsed_contracted} | {p["raw_key"] for p in parsed_contracted}
    has_full_roster = (
        (len(parsed_groups) >= 4 and len(contracted_keys) >= 14)
        or (under_contract_bullets >= 14)
    )
    if has_full_roster:
        # 1) Any 2026 ASA player for this club missing from the contracted roster -> DEPARTURE
        for pkey, rec in asa_lkp.items():
            if str(rec.get("last_season")) != "2026" or rec.get("last_team") != club:
                continue
            if pkey in contracted_keys or pkey in emitted_non_dep_keys:
                continue
            emit({
                "action": "UPSERT",
                "player_name": rec["asa_name"],
                "move_type": "DEPARTURE",
                "from_team": club,
                "position": rec.get("asa_pos") or "CM",
                "move_date": date_tag,
                "date_inferred": date_inferred,
                "notes": f"{date_tag} | {title}: not on official contracted roster ({club} official)",
            })

        # 2) Active contracted players whose last ASA season with this club was < 2026 -> SEI_RETURN
        for entry in parsed_contracted:
            if entry["has_sei"] or entry["has_ml"] or entry["has_loan"]:
                continue
            asa_hit = asa_lkp.get(entry["pkey"])
            if not asa_hit:
                continue
            if asa_hit.get("last_team") != club or str(asa_hit.get("last_season")) == "2026":
                continue
            try:
                last_min = int(float(asa_hit.get("last_min") or 0))
            except (ValueError, TypeError):
                last_min = 0
            # Skip low-minute backup GKs to avoid cluttering moves ledger with 0-min 2026 reserves
            if (asa_hit.get("asa_pos") or entry["grp_pos"]) == "GK" and last_min < 450:
                continue
            emit({
                "action": "UPSERT",
                "player_name": asa_hit["asa_name"],
                "move_type": "SEI_RETURN",
                "to_team": club,
                "position": asa_hit.get("asa_pos") or entry["grp_pos"],
                "move_date": date_tag,
                "date_inferred": date_inferred,
                "notes": f"{date_tag} | {title}: returning from prior-season absence, active on contracted roster ({club} official)",
            })

    return moves, review_notes


_SIGNING_HEADLINE_EXCLUSIONS = (
    "re-sign", "extend", "extension", "new contract", "roster spot",
    "allocation money", "transfer funds", "draft pick", "multiple", "players",
    "trio", "pair", "two ", "three ", "four ", "five ", "short-term",
    "injury replacement", "national team replacement", "trialist", "preseason",
    "coach", "director", "manager", "loan", "roster update", "roster decision",
)

_COLLEGE_BODY_SIGNALS = (
    "collegiate", "university of ", "mac hermann", "all-american", "ncaa",
    "big ten", "big 12", "acc ", "sec ", "pac-12", "college",
    "tar heels", "cardinal", "buckeyes", "buffaloes", "spartans", "cavaliers",
    "bruins", "seminoles", "nittany lions", "fighting irish", "longhorns",
    "gators", "wolverines", "huskies", "trojans", "wildcats", "bulldogs",
    "tigers", "hokies", "demon deacons", "blue devils", "ohio state",
    "michigan state", "penn state", "florida state", "north carolina",
)

_INTL_BODY_SIGNALS = (
    "liga mx", "brasileir", "flamengo", "cruz azul", "corinthians", "palmeiras",
    "barclays wsl", "women's super league", "wsl", "liga f", "première ligue",
    "division 1 féminine", "frauen-bundesliga", "bundesliga", "serie a",
    "damallsvenskan", "toppserien", "eredivisie", "a-league",
    "northern super league", "international transfer", "transfer fee",
    "asec mimosas", "amazone fap", "sd eibar", "psv", "juventus", "chelsea",
    "arsenal", "liverpool", "lyon", "psg", "paris saint-germain", "benfica",
)


def _extract_signing_name_from_headline(title: str) -> tuple[str | None, str | None]:
    """Extract (player_name, pos_hint) from a single-player incoming signing headline."""
    # Narrow to text after the signing verb, stopping before destination/contract suffixes
    m_verb = re.search(r"\b(?:signs?|acquires?|adds?)\b\s+(.+)$", title, re.I)
    if not m_verb:
        return None, None
    tail = m_verb.group(1)
    tail = re.split(r"\s+\b(?:from|to|through|for|on|in|ahead)\b\s+", tail, maxsplit=1, flags=re.I)[0].strip()
    pos_hint = infer_pos_from_text(tail)

    name_tok = r"[A-Z\u00C0-\u024F][^\W\d_]*(?:['’.\-][^\W\d_]+)*"
    particle = r"(?:da|de|del|di|do|dos|la|le|van|von)"
    # Grab the trailing 2-3 capitalized words (handles "San Jose Native Midfielder América Frías",
    # "Ohio State Captain Ava Bramblett", "Big 12 Defender of the Year Faith Leyba", etc.)
    m_name = re.search(rf"({name_tok}(?:\s+{particle})?\s+{name_tok}(?:\s+{name_tok})?)\s*$", tail)
    if not m_name:
        return None, pos_hint
    cand = m_name.group(1).strip(" ,.;:*\"'")
    # Trim leading descriptor/position word if captured as part of a 3-word match
    words = cand.split()
    pos_alt = "|".join(sorted(POS_WORDS.keys(), key=len, reverse=True))
    while len(words) > 2 and words[0].lower() in (NON_PLAYER_NAME_WORDS | set(POS_WORDS.keys()) | {"year", "native", "brazilian", "mexican", "spanish", "english", "german", "french", "japanese", "colombian", "cameroonian", "ivorian", "italian", "swedish", "norwegian", "dutch", "canadian", "standout", "star", "veteran", "collegiate", "international", "captain", "defender", "midfielder", "forward", "goalkeeper", "striker", "winger", "fullback"}):
        words.pop(0)
    cand = " ".join(words)
    if not _is_plausible_player_name(cand):
        return None, pos_hint
    return cand, pos_hint


def _extract_usd_fee_from_text(text: str) -> int | None:
    for m in re.finditer(r"\$\s*([\d.,]+)\s*(million|m|thousand|k)?\b", text, re.I):
        start = max(0, m.start() - 60)
        end = min(len(text), m.end() + 60)
        ctx = text[start:end].lower()
        if not any(k in ctx for k in ("fee", "transfer", "acquir", "paid", "record", "reportedly")):
            continue
        try:
            num = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        unit = (m.group(2) or "").lower()
        if unit in ("million", "m"):
            num *= 1_000_000
        elif unit in ("thousand", "k"):
            num *= 1_000
        if num >= 10_000:
            return int(round(num))
    return None


_U18_BODY_SIGNALS = (
    "u-18 entry mechanism", "u18 entry mechanism", "under-18 entry mechanism",
    "u-17 youth national team", "u-17 world cup", "u-18 youth national team",
    "u-15 and u-17 youth national", "youth national team",
)


def _extract_article_lead_blocks(blocks: list[str], title: str, limit: int = 8) -> list[str]:
    """Skip pre-headline nav/menu items and short UI fragments to return substantive article paragraphs."""
    if not blocks:
        return []
    t_key = norm_key(title)
    start_idx = 0
    if t_key:
        for i, blk in enumerate(blocks):
            if norm_key(blk) == t_key:
                start_idx = i + 1
                break
    tail = blocks[start_idx:] if start_idx < len(blocks) else blocks
    substantive = [b for b in tail if len(b) >= 60 or len(b.split()) >= 10]
    if substantive:
        return substantive[:limit]
    return tail[:limit]


def _extract_age_from_text(text: str) -> int | None:
    m = re.search(r"\b(1[5-9]|2\d|3\d)-year-old\b", text, re.I)
    if m:
        return int(m.group(1))
    m = re.search(
        r"\b[A-Z\u00C0-\u024F][^\W\d_'-]+,\s*(1[5-9]|2\d|3\d),\s+"
        r"(?:arrives|joins|returns|comes|has|was|is|spent|played|made|enters|brings|signs|signed|recently|competed|featured|began)\b",
        text,
    )
    if m:
        return int(m.group(1))
    m = re.search(r"\bat age (1[5-9]|2\d|3\d)\b", text, re.I)
    if m:
        return int(m.group(1))
    return None


def _extract_nt_caps_from_text(text: str) -> int | None:
    for pat in (
        r"\b(\d{1,3})\s+(?:senior\s+)?(?:international\s+)?caps\b",
        r"\b(?:more than\s+)?(\d{1,3})\s+(?:senior\s+)?appearances\s+for\s+(?:the\s+)?[A-Z][a-z]+(?:\s+women['’]s)?\s+(?:senior\s+)?national\s+team\b",
    ):
        m = re.search(pat, text, re.I)
        if m:
            val = int(m.group(1))
            if 1 <= val <= 350:
                return val
    return None


def parse_non_asa_signing_article(
    club: str,
    title: str,
    date_tag: str,
    article_html: str,
    asa_lkp: dict[str, dict],
    date_inferred: bool = False,
) -> dict | None:
    """
    Parse a single-player incoming COLLEGE/U18 or INTL_TRANSFER announcement for a player
    not present in asa_player_lookup.csv. Returns a candidate move dict or None if uncertain.
    """
    tl = title.lower()
    if any(ex in tl for ex in _SIGNING_HEADLINE_EXCLUSIONS):
        return None
    if not re.search(r"\b(?:signs?|acquires?|adds?)\b", tl):
        return None

    pname, pos_hint = _extract_signing_name_from_headline(title)
    if not pname:
        return None
    if norm_key(canonical_name(pname)) in asa_lkp:
        return None

    blocks = _extract_eos_blocks(article_html) if article_html else []
    lead_blocks = _extract_article_lead_blocks(blocks, title, limit=8)
    lead_text = " ".join(lead_blocks) if lead_blocks else ""
    combined = f"{title} {lead_text}"
    comb_low = combined.lower()

    # Safety guards: avoid re-signings, extensions, short-term deals, or intra-league NWSL moves
    if any(k in comb_low for k in (
        "contract extension", "re-signs", "re-signed", "signs a new contract",
        "signed a new contract", "new contract with", "short-term",
        "injury replacement", "national team replacement", "mutually exercised",
    )):
        return None
    other_nwsl = [c for c in find_mentioned_clubs(title) if c != club]
    if other_nwsl:
        return None

    pos = pos_hint or infer_pos_from_text(lead_text[:400]) or "CM"
    # Refine defender -> CB if "defender of the year" or "center back"
    if pos == "CB" or "center back" in comb_low or "centre back" in comb_low:
        if pos_hint is None or pos_hint == "CB":
            pos = "CB"

    age = _extract_age_from_text(combined)
    has_intl_from = bool(re.search(r"\bfrom\s+[A-Z\u00C0-\u024F][^\W\d_]+(?:\s+[A-Z\u00C0-\u024F][^\W\d_]+){0,3}", title))
    has_intl_body = any(k in comb_low for k in _INTL_BODY_SIGNALS)
    has_pro_league = has_intl_from or has_intl_body or ("gainbridge super league" in comb_low) or ("usl super league" in comb_low)
    has_u18_signal = any(k in comb_low for k in _U18_BODY_SIGNALS) or (age is not None and age <= 18)
    is_u18_domestic = has_u18_signal and (not has_intl_from) and (not has_intl_body)
    is_college = (not has_pro_league) and any(k in comb_low for k in _COLLEGE_BODY_SIGNALS)
    is_intl = (not is_u18_domestic) and has_pro_league

    if is_college or is_u18_domestic:
        if any(k in comb_low for k in (
            "first-team all-american", "1st-team all-american", "mac hermann",
            "defender of the year", "offensive player of the year",
            "midfielder of the year", "goalkeeper of the year", "player of the year",
        )):
            rookie_tier = 1
        elif is_u18_domestic or has_u18_signal or any(k in comb_low for k in (
            "all-american", "all-big ten", "all-big 12", "all-acc", "all-sec",
            "all-conference", "big ten", "big 12", "acc", "sec", "pac-12", "long-term",
        )):
            rookie_tier = 2
        else:
            rookie_tier = 3
        move = {
            "action": "UPSERT",
            "player_name": pname,
            "move_type": "COLLEGE",
            "to_team": club,
            "position": pos,
            "rookie_tier": rookie_tier,
            "move_date": date_tag,
            "date_inferred": date_inferred,
            "notes": f"{date_tag} | {title} ({club} official)",
        }
        if age is not None:
            move["age"] = age
        return move

    if is_intl:
        fee_usd = _extract_usd_fee_from_text(combined)
        nt_caps = _extract_nt_caps_from_text(combined)
        league_tier = infer_league_tier(comb_low)
        move = {
            "action": "UPSERT",
            "player_name": pname,
            "move_type": "INTL_TRANSFER",
            "to_team": club,
            "position": pos,
            "league_tier": league_tier,
            "move_date": date_tag,
            "date_inferred": date_inferred,
            "notes": f"{date_tag} | {title} ({club} official)",
        }
        if age is not None:
            move["age"] = age
        if nt_caps is not None:
            move["nt_caps"] = nt_caps
        if fee_usd is not None:
            move["transfer_fee_usd"] = fee_usd
        return move

    return None


def _has_outgoing_verb_to(tl: str) -> bool:
    """Return True if an outgoing verb (transfer/trade/send/deal ... to ...) appears as a verb."""
    noun_prefixes = {
        "via", "in", "a", "an", "the", "new", "loan", "permanent",
        "short-term", "long-term", "multi-year", "one-year",
        "two-year", "three-year", "four-year", "five-year",
        "intra-league", "intraleague", "record", "blockbuster",
    }
    for m in re.finditer(r"\b(?:transfers?|trades?|sends?|deals?)\b", tl):
        prefix = tl[:m.start()].rstrip()
        prev_word = prefix.split()[-1] if prefix else ""
        if prev_word in noun_prefixes or prev_word.endswith("-year"):
            continue
        if re.search(r"\bto\b", tl[m.end():]):
            return True
    return False


def _build_headline_asa_index(asa_lkp: dict[str, dict]) -> list[tuple[str, dict]]:
    """
    Build (normalized_multiword_key, asa_record) pairs for headline matching.
    Includes canonical ASA names AND multi-word NAME_ALIASES pointing to ASA records.
    """
    idx = []
    seen = set()
    for pkey, rec in asa_lkp.items():
        if len(pkey.split()) >= 2 and len(pkey) >= 7:
            idx.append((pkey, rec))
            seen.add(pkey)
    for alias_key, canon_name in NAME_ALIASES.items():
        if alias_key in seen or len(alias_key.split()) < 2 or len(alias_key) < 7:
            continue
        rec = asa_lkp.get(norm_key(canon_name))
        if rec:
            idx.append((alias_key, rec))
            seen.add(alias_key)
    return idx


def scrape_all_club_pages(asa_lkp: dict[str, dict], since_date: dt.date) -> tuple[list[dict], list[str]]:
    """
    Scrape all 16 official club news pages/feeds.
    Returns (parsed_moves, report_lines).
    """
    moves = []
    report_lines = []
    today = dt.date.today().isoformat()

    # Build normalized-name -> asa_record index (2+ word names only, to avoid false matches on short 1-word names)
    asa_names = _build_headline_asa_index(asa_lkp)

    ok_clubs = 0
    for club, (kind, url) in CLUB_NEWS_SOURCES.items():
        try:
            body = fetch_url(url, timeout=15)
            ok_clubs += 1
        except Exception as exc:
            report_lines.append(f"- **{club}**: fetch error (`{exc}`)")
            continue

        raw_articles = extract_articles_from_source(kind, body, since_date, base_url=url)
        move_articles = [a for a in raw_articles if is_move_headline(a["title"])][:15]

        # Pre-resolve dates on dateless move articles (caching HTML so EOS/signing parsers reuse it)
        resolved_articles = []
        for art in move_articles:
            article_url = art.get("url") or ""
            if not art.get("date_str") and article_url and "news.google.com" not in article_url:
                try:
                    cached_html = fetch_url(article_url, timeout=15)
                    art["_html"] = cached_html
                    html_d = _extract_date_from_article_html(cached_html)
                    if html_d:
                        if dt.date.fromisoformat(html_d) < since_date:
                            continue
                        art["date_str"] = html_d
                except Exception:
                    pass
            resolved_articles.append(art)

        # Process oldest -> newest (feeds/news pages list newest-first) so newer re-signings override older EOS lists
        move_articles = sorted(
            enumerate(resolved_articles),
            key=lambda pair: (pair[1].get("date_str") or "", -pair[0]),
        )
        move_articles = [a for _, a in move_articles]

        club_moves = []
        club_unparsed = []

        def record_club_move(m: dict):
            if m.get("action") == "REMOVE_DEPARTURE":
                pk = norm_key(m.get("player_name", ""))
                club_moves[:] = [
                    prev for prev in club_moves
                    if not (prev.get("move_type") == "DEPARTURE" and norm_key(prev.get("player_name", "")) == pk)
                ]
            club_moves.append(m)

        for art in move_articles:
            title = art["title"]
            d_str = art["date_str"]
            article_url = art.get("url") or ""
            inline_html = art.get("inline_html") or ""
            cached_html = art.get("_html") or ""
            t_norm = norm_key(title)
            tl = title.lower()
            date_inferred = not bool(d_str)
            date_tag = d_str or today

            # Multi-player End-of-Season Roster Update / Roster Decisions -> fetch & parse article body
            if is_eos_headline(title):
                article_html = cached_html
                if not article_html:
                    if inline_html and len(BeautifulSoup(inline_html, "html.parser").get_text(" ", strip=True)) >= 400:
                        article_html = inline_html
                    elif article_url and "news.google.com" not in article_url:
                        try:
                            article_html = fetch_url(article_url, timeout=15)
                        except Exception as exc:
                            club_unparsed.append(f"[{date_tag}] {title} (body fetch failed: {exc})")
                            continue

                if article_html:
                    if not d_str:
                        html_d = _extract_date_from_article_html(article_html)
                        if html_d:
                            if dt.date.fromisoformat(html_d) < since_date:
                                continue
                            d_str = html_d
                            date_inferred = False
                            date_tag = d_str
                    eos_moves, eos_notes = parse_eos_roster_article(
                        club, title, date_tag, article_html, asa_lkp, asa_names, date_inferred=date_inferred
                    )
                    for m in eos_moves:
                        record_club_move(m)
                    if eos_notes:
                        club_unparsed.append(f"[{date_tag}] {title} (notes: {', '.join(eos_notes)})")
                    elif not eos_moves:
                        club_unparsed.append(f"[{date_tag}] {title}")
                else:
                    club_unparsed.append(f"[{date_tag}] {title}")
                continue

            # Match known ASA NWSL player(s) (incl. multi-word aliases) mentioned in headline
            matched_asa = []
            matched_pkeys = set()
            for pkey, rec in asa_names:
                if re.search(rf"\b{re.escape(pkey)}\b", t_norm):
                    rkey = rec.get("player_key") or norm_key(rec["asa_name"])
                    if rkey not in matched_pkeys:
                        matched_pkeys.add(rkey)
                        matched_asa.append(rec)

            if len(matched_asa) >= 1:
                is_multi = len(matched_asa) > 1
                other_clubs = [c for c in find_mentioned_clubs(title) if c != club]
                all_from_club = all((r.get("last_team") or "") == club for r in matched_asa)
                has_incoming_verb = bool(
                    re.search(r"\b(?:re-?sign|sign)(?:s|ed|ing)?\b|\bacquir(?:e|es|ed|ing)\b|\badds?\b", tl)
                    or _returns_to_nwsl_club(tl)
                )

                # Case A: Re-signing / extension / option exercised with SAME club
                if (
                    any(k in tl for k in ("extend", "extension", "new contract", "re-sign", "exercises option", "exercises mutual option", "exercises club option"))
                    or bool(re.search(r"\bsecur(?:e|es|ed|ing)\b.+\bthrough\s+20\d{2}\b", tl))
                ):
                    can_extend = (all_from_club and not other_clubs) if is_multi else (all_from_club or not other_clubs)
                    if can_extend:
                        for rec in matched_asa:
                            record_club_move({
                                "action": "REMOVE_DEPARTURE",
                                "player_name": rec["asa_name"],
                                "from_team": club,
                                "move_date": date_tag,
                                "date_inferred": date_inferred,
                                "notes": f"{date_tag} | {title} ({club} official)",
                            })
                        continue

                # Case B: Retirement
                if "retir" in tl and (not is_multi or all_from_club):
                    for rec in matched_asa:
                        asa_pos = rec.get("asa_pos") or infer_pos_from_text(title) or "CM"
                        record_club_move({
                            "action": "UPSERT",
                            "player_name": rec["asa_name"],
                            "move_type": "DEPARTURE",
                            "from_team": club,
                            "position": asa_pos,
                            "move_date": date_tag,
                            "date_inferred": date_inferred,
                            "notes": f"{date_tag} | {title} ({club} official)",
                        })
                    continue

                # Case C: Outgoing transfer / trade / mutual termination
                is_direct_dep = bool(re.search(r"\b(?:mutually|part ways|termination|departs?)\b", tl))
                is_outgoing_verb = (not has_incoming_verb) and _has_outgoing_verb_to(tl)
                if is_direct_dep or is_outgoing_verb:
                    # For multi-player outgoing headlines, require all matched players to come from this club
                    # and at most one destination NWSL club (avoids misclassifying player-for-player swaps)
                    if (not is_multi) or (all_from_club and len(other_clubs) <= 1):
                        tx_fee_usd = None
                        if other_clubs and not is_multi:
                            tx_html = cached_html or inline_html
                            if not tx_html and article_url and "news.google.com" not in article_url:
                                try:
                                    tx_html = fetch_url(article_url, timeout=15)
                                except Exception:
                                    tx_html = ""
                            lead_txt = " ".join(_extract_article_lead_blocks(_extract_eos_blocks(tx_html), title, limit=6)) if tx_html else ""
                            tx_fee_usd = _extract_usd_fee_from_text(f"{title} {lead_txt}")
                        for rec in matched_asa:
                            asa_pos = rec.get("asa_pos") or infer_pos_from_text(title) or "CM"
                            if other_clubs:
                                mv = {
                                    "action": "UPSERT",
                                    "player_name": rec["asa_name"],
                                    "move_type": "NWSL_TRANSFER",
                                    "from_team": club,
                                    "to_team": other_clubs[0],
                                    "position": asa_pos,
                                    "move_date": date_tag,
                                    "date_inferred": date_inferred,
                                    "notes": f"{date_tag} | {title} ({club} official)",
                                }
                                if tx_fee_usd is not None:
                                    mv["transfer_fee_usd"] = tx_fee_usd
                                record_club_move(mv)
                            else:
                                record_club_move({
                                    "action": "UPSERT",
                                    "player_name": rec["asa_name"],
                                    "move_type": "DEPARTURE",
                                    "from_team": club,
                                    "position": asa_pos,
                                    "move_date": date_tag,
                                    "date_inferred": date_inferred,
                                    "notes": f"{date_tag} | {title} ({club} official)",
                                })
                        continue

                # Case D: Incoming signing / acquisition from another NWSL club (any 3-yr ASA 2024-2026 player)
                if has_incoming_verb:
                    all_incoming_nwsl = all(
                        (r.get("last_team") or "") and (r.get("last_team") or "") != club
                        and str(r.get("last_season")) in {"2024", "2025", "2026"}
                        for r in matched_asa
                    )
                    if all_incoming_nwsl:
                        tx_fee_usd = None
                        if not is_multi:
                            tx_html = cached_html or inline_html
                            if not tx_html and article_url and "news.google.com" not in article_url:
                                try:
                                    tx_html = fetch_url(article_url, timeout=15)
                                except Exception:
                                    tx_html = ""
                            lead_txt = " ".join(_extract_article_lead_blocks(_extract_eos_blocks(tx_html), title, limit=6)) if tx_html else ""
                            tx_fee_usd = _extract_usd_fee_from_text(f"{title} {lead_txt}")
                        for rec in matched_asa:
                            asa_pos = rec.get("asa_pos") or infer_pos_from_text(title) or "CM"
                            mv = {
                                "action": "UPSERT",
                                "player_name": rec["asa_name"],
                                "move_type": "NWSL_TRANSFER",
                                "from_team": rec["last_team"],
                                "to_team": club,
                                "position": asa_pos,
                                "move_date": date_tag,
                                "date_inferred": date_inferred,
                                "notes": f"{date_tag} | {title} ({club} official)",
                            }
                            if tx_fee_usd is not None:
                                mv["transfer_fee_usd"] = tx_fee_usd
                            record_club_move(mv)
                        continue
                    elif all_from_club and not re.search(r"\btrad(?:e|es|ed|ing)\b|\bin exchange for\b", tl):
                        for rec in matched_asa:
                            record_club_move({
                                "action": "REMOVE_DEPARTURE",
                                "player_name": rec["asa_name"],
                                "from_team": club,
                                "move_date": date_tag,
                                "date_inferred": date_inferred,
                                "notes": f"{date_tag} | {title} ({club} official)",
                            })
                        continue

            elif len(matched_asa) == 0 and re.search(r"\b(?:signs?|acquires?|adds?)\b", tl):
                if not any(ex in tl for ex in _SIGNING_HEADLINE_EXCLUSIONS):
                    article_html = cached_html
                    if not article_html:
                        if inline_html and len(BeautifulSoup(inline_html, "html.parser").get_text(" ", strip=True)) >= 200:
                            article_html = inline_html
                        elif article_url and "news.google.com" not in article_url:
                            try:
                                article_html = fetch_url(article_url, timeout=15)
                            except Exception:
                                article_html = ""
                    parsed_new = parse_non_asa_signing_article(
                        club, title, date_tag, article_html, asa_lkp, date_inferred=date_inferred
                    )
                    if parsed_new is not None:
                        record_club_move(parsed_new)
                        continue

            # Unparsed move headline -> log for visibility in Actions summary
            club_unparsed.append(f"[{date_tag}] {title}")

        moves.extend(club_moves)
        club_parsed = len(club_moves)
        if club_parsed > 0 or club_unparsed:
            detail = f"parsed={club_parsed}"
            if club_unparsed:
                detail += f", review={len(club_unparsed)}"
            report_lines.append(f"- **{club}** ({detail}): " + ("; ".join(club_unparsed[:3]) if club_unparsed else "all matched"))

    print(f"[Scraper] Official Club Pages: checked {ok_clubs}/{len(CLUB_NEWS_SOURCES)} clubs, parsed {len(moves)} candidate move(s).")
    return moves, report_lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="Output JSON path for scraped moves")
    ap.add_argument("--asa", default="model/asa_player_lookup.csv", help="ASA player lookup CSV for club-news matching")
    ap.add_argument("--since-date", default="2026-11-01", help="Earliest transfer/news date (YYYY-MM-DD)")
    ap.add_argument("--report", default=None, help="Optional Markdown summary report path")
    args = ap.parse_args()

    since_dt = dt.date.fromisoformat(args.since_date)
    asa_lkp = load_asa_lookup(args.asa)

    all_moves = []
    # Run dated sources before the dateless NWSL FA Tracker fallback so true announcement dates win
    all_moves.extend(scrape_soccerdonna(since_dt))
    club_moves, club_report = scrape_all_club_pages(asa_lkp, since_dt)
    all_moves.extend(club_moves)
    all_moves.extend(scrape_nwsl_free_agency())

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(all_moves, f, indent=2, ensure_ascii=False)
    print(f"[Scraper] Wrote {len(all_moves)} total candidate move(s) to {out_path}")

    if args.report:
        rep_path = Path(args.report)
        rep_path.parent.mkdir(parents=True, exist_ok=True)
        with open(rep_path, "w", encoding="utf-8") as f:
            f.write("## NWSL Offseason Scraper Summary\n\n")
            f.write(f"- Total candidate moves extracted: **{len(all_moves)}**\n")
            f.write(f"- Club news pages scanned: **{len(CLUB_NEWS_SOURCES)}**\n\n")
            if club_report:
                f.write("### Official Club News Headlines Spotted\n")
                f.write("\n".join(club_report) + "\n")


if __name__ == "__main__":
    main()
