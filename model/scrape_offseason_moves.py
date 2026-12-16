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
    "Boston Legacy FC":       ("rss",  "https://news.google.com/rss/search?q=site:bostonlegacyfc.com+when:30d&hl=en-US&gl=US&ceid=US:en"),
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
)

TIER1_LEAGUES = ("women's super league", "wsl", "barclays wsl")
TIER2_LEAGUES = (
    "liga f", "primera división femenina", "première ligue", "division 1 féminine",
    "frauen-bundesliga", "bundesliga", "serie a",
)

NAME_ALIASES = {
    "mimi alidou": "Marie-Yasmine Alidou",
    "didi haracic": "Dijana Haracic",
    "alex loera": "Alexis Loera",
    "mal swanson": "Mallory Swanson",
    "maddie dahlien": "Madeline Dahlien",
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
    r"loan(?:s|ed|ing)?)\b"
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


def fetch_url(url: str, timeout: int = 18) -> str:
    """Fetch URL via urllib, falling back to curl --http1.1 for picky servers."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except Exception:
        res = subprocess.run(
            ["curl", "-fsSL", "--http1.1", "-A", USER_AGENT, "--max-time", str(timeout), url],
            capture_output=True, text=True, check=True,
        )
        return res.stdout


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
    if any(k in l for k in TIER1_LEAGUES):
        return 1
    if any(k in l for k in TIER2_LEAGUES):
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

    print(f"[Scraper] Soccerdonna (>= {since_date.isoformat()}): parsed {len(moves)} transfers.")
    return moves


# ==============================================================================
# SOURCE 3: All 16 Official NWSL Club News Pages / RSS Feeds
# ==============================================================================

def _extract_tag_href(tag, base_url: str) -> str:
    href = ""
    if tag.name == "a":
        href = tag.get("href") or ""
    else:
        a = tag.find("a", href=True)
        if a:
            href = a.get("href") or ""
        else:
            parent_a = tag.find_parent("a", href=True)
            if parent_a:
                href = parent_a.get("href") or ""
    href = href.strip()
    if not href or href.startswith("#") or href.lower().startswith("javascript:"):
        return ""
    return urllib.parse.urljoin(base_url, href) if base_url else href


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


def extract_articles_from_source(kind: str, body: str, since_date: dt.date, base_url: str = "") -> list[dict]:
    """Return list of {title, date_str, url, inline_html} from an RSS feed or HTML news page."""
    items = []
    seen = set()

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
            title_txt, pub_txt, link_txt, encoded_txt, desc_txt = "", "", "", "", ""
            for child in item:
                ctag = child.tag.split("}")[-1].lower()
                if ctag == "title" and not title_txt:
                    title_txt = child.text or ""
                elif ctag in ("pubdate", "published", "updated") and not pub_txt:
                    pub_txt = child.text or ""
                elif ctag == "link" and not link_txt:
                    link_txt = (child.text or "").strip() or (child.attrib.get("href") or "").strip()
                elif ctag == "encoded" and not encoded_txt:
                    encoded_txt = child.text or ""
                elif ctag in ("content", "description", "summary") and not desc_txt:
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
            if title and key not in seen:
                seen.add(key)
                items.append({
                    "title": title,
                    "date_str": d_str,
                    "url": link_txt,
                    "inline_html": encoded_txt or desc_txt,
                })
            if len(items) >= 25:
                break
        return items

    # HTML news page
    soup = BeautifulSoup(body, "html.parser")
    for tag in soup.find_all(["h1", "h2", "h3", "h4", "a"]):
        txt = html_lib.unescape(re.sub(r"\s+", " ", tag.get_text(" ", strip=True))).strip()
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
        if key not in seen:
            seen.add(key)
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

    # 1) Match known ASA players in head_part
    norm_head = norm_key(head_part)
    for pkey, rec in asa_names:
        if re.search(rf"\b{re.escape(pkey)}\b", norm_head):
            # Find nearest preceding position word if any
            pos_hint = None
            m_pos = re.search(
                rf"\b({'|'.join(sorted(POS_WORDS, key=len, reverse=True))})\b(?:\s+and\s+captain)?\s+[^,.;]*\b{re.escape(rec['asa_name'].split()[0])}\b",
                head_part,
                re.I,
            )
            if m_pos:
                pos_hint = POS_WORDS.get(m_pos.group(1).lower())
            add_hit(rec["asa_name"], pos_hint)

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

    # 3) Match comma/and-separated player lists after ":", "include", or "are"
    list_m = re.search(r"(?::|\binclude\b|\bare\b)\s+(.+)$", head_part)
    if list_m:
        tail = re.split(r"\b(?:will|are|were|have|who|as\s+they|whose|after|following)\b", list_m.group(1), maxsplit=1)[0]
        chunks = re.split(r"\s*,\s*|\s+and\s+", tail)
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


def _extract_eos_blocks(article_html: str) -> list[str]:
    soup = BeautifulSoup(article_html, "html.parser")
    for tag in soup.find_all(["nav", "header", "footer", "aside", "script", "style", "form", "noscript", "svg"]):
        tag.decompose()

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
    for el in container.find_all(["h1", "h2", "h3", "h4", "p", "li", "div"]):
        if el.name == "div" and el.find(["p", "li", "h1", "h2", "h3", "h4", "div"]):
            continue
        txt = html_lib.unescape(re.sub(r"\s+", " ", el.get_text(" ", strip=True))).strip()
        if not txt or len(txt) < 12:
            continue
        tl = txt.lower()
        if any(tl.startswith(stop) for stop in EOS_BOILERPLATE_STOP):
            break
        if txt not in seen_txt:
            seen_txt.add(txt)
            blocks.append(txt)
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
    Returns (candidate_moves, review_notes).
    """
    moves = []
    review_notes = []
    blocks = _extract_eos_blocks(article_html)
    if not blocks:
        return moves, review_notes

    roster_line_re = re.compile(
        r"^(goalkeepers?|defenders?|midfielders?|forwards?)\s*(?:\(\d+\))?\s*[:\-–]\s*(.+)$",
        re.I,
    )
    pos_hdr_map = {
        "goalkeeper": "GK", "goalkeepers": "GK",
        "defender": "CB", "defenders": "CB",
        "midfielder": "CM", "midfielders": "CM",
        "forward": "ST", "forwards": "ST",
    }

    seen_emitted = set()

    def emit(move: dict):
        key = (
            move.get("action"),
            move.get("move_type"),
            norm_key(move.get("player_name", "")),
            move.get("from_team"),
            move.get("to_team"),
        )
        if key not in seen_emitted:
            seen_emitted.add(key)
            moves.append(move)

    for blk in blocks:
        m_roster = roster_line_re.match(blk)
        if m_roster:
            grp_pos = pos_hdr_map.get(m_roster.group(1).lower(), "CM")
            entries = _split_outside_parens(m_roster.group(2))
            for entry in entries:
                tags = [t.strip().lower() for t in re.findall(r"\(([^)]+)\)", entry)]
                raw_name = re.sub(r"\([^)]*\)", "", entry).strip(" ,.;:*")
                if not raw_name:
                    continue
                canon = canonical_name(raw_name)
                asa_hit = asa_lkp.get(norm_key(canon))
                pname = asa_hit["asa_name"] if asa_hit else canon

                # Note: (SEI) on EOS roster lists usually indicates 2026 end-of-season status,
                # not necessarily missing all of 2027 — flag for review rather than auto-removing.
                tag_blob = " ".join(tags)
                if "sei" in tags or "season-ending injury" in tag_blob:
                    review_notes.append(f"{pname} (2026 SEI)")
                elif "ml" in tags or "maternity" in tag_blob:
                    review_notes.append(f"{pname} (ML)")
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

    return moves, review_notes


def scrape_all_club_pages(asa_lkp: dict[str, dict], since_date: dt.date) -> tuple[list[dict], list[str]]:
    """
    Scrape all 16 official club news pages/feeds.
    Returns (parsed_moves, report_lines).
    """
    moves = []
    report_lines = []
    today = dt.date.today().isoformat()

    # Build normalized-name -> asa_record index (2+ word names only, to avoid false matches on short 1-word names)
    asa_names = [
        (pkey, rec) for pkey, rec in asa_lkp.items()
        if len(pkey.split()) >= 2 and len(pkey) >= 7
    ]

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
        # Process oldest -> newest (feeds/news pages list newest-first) so newer re-signings override older EOS lists
        move_articles = sorted(
            enumerate(move_articles),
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
            t_norm = norm_key(title)
            tl = title.lower()
            date_inferred = not bool(d_str)
            date_tag = d_str or today

            # Multi-player End-of-Season Roster Update / Roster Decisions -> fetch & parse article body
            if is_eos_headline(title):
                article_html = ""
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

            # Match known ASA NWSL player(s) mentioned in headline
            matched_asa = []
            for pkey, rec in asa_names:
                if re.search(rf"\b{re.escape(pkey)}\b", t_norm):
                    matched_asa.append(rec)

            if len(matched_asa) == 1:
                rec = matched_asa[0]
                pname = rec["asa_name"]
                asa_team = rec.get("last_team") or ""
                asa_pos = rec.get("asa_pos") or infer_pos_from_text(title) or "CM"
                other_clubs = [c for c in find_mentioned_clubs(title) if c != club]

                # Case A: Re-signing / extension / option exercised with SAME club
                if any(k in tl for k in ("extend", "extension", "new contract", "re-sign", "exercises option", "exercises mutual option", "exercises club option")):
                    if asa_team == club or not other_clubs:
                        record_club_move({
                            "action": "REMOVE_DEPARTURE",
                            "player_name": pname,
                            "from_team": club,
                            "move_date": date_tag,
                            "date_inferred": date_inferred,
                            "notes": f"{date_tag} | {title} ({club} official)",
                        })
                        continue

                # Case B: Retirement
                if "retir" in tl:
                    record_club_move({
                        "action": "UPSERT",
                        "player_name": pname,
                        "move_type": "DEPARTURE",
                        "from_team": club,
                        "position": asa_pos,
                        "move_date": date_tag,
                        "date_inferred": date_inferred,
                        "notes": f"{date_tag} | {title} ({club} official)",
                    })
                    continue

                # Case C: Outgoing transfer / trade / mutual termination
                if any(k in tl for k in ("mutually", "part ways", "termination", "departs", "permanently transfers", "transfers ", "trades ")):
                    is_outgoing = any(k in tl for k in ("mutually", "part ways", "termination", "departs")) or bool(re.search(r"\b(?:transfers|trades)\b.+\bto\b", tl))
                    if is_outgoing:
                        if other_clubs:
                            record_club_move({
                                "action": "UPSERT",
                                "player_name": pname,
                                "move_type": "NWSL_TRANSFER",
                                "from_team": club,
                                "to_team": other_clubs[0],
                                "position": asa_pos,
                                "move_date": date_tag,
                                "date_inferred": date_inferred,
                                "notes": f"{date_tag} | {title} ({club} official)",
                            })
                        else:
                            record_club_move({
                                "action": "UPSERT",
                                "player_name": pname,
                                "move_type": "DEPARTURE",
                                "from_team": club,
                                "position": asa_pos,
                                "move_date": date_tag,
                                "date_inferred": date_inferred,
                                "notes": f"{date_tag} | {title} ({club} official)",
                            })
                        continue

                # Case D: Incoming signing / acquisition from another NWSL club
                if (
                    re.search(r"\b(?:re-?sign|sign)(?:s|ed|ing)?\b|\bacquir(?:e|es|ed|ing)\b|\badds\b", tl)
                    or _returns_to_nwsl_club(tl)
                ):
                    if asa_team and asa_team != club and str(rec.get("last_season")) == "2026":
                        record_club_move({
                            "action": "UPSERT",
                            "player_name": pname,
                            "move_type": "NWSL_TRANSFER",
                            "from_team": asa_team,
                            "to_team": club,
                            "position": asa_pos,
                            "move_date": date_tag,
                            "date_inferred": date_inferred,
                            "notes": f"{date_tag} | {title} ({club} official)",
                        })
                        continue
                    elif asa_team == club:
                        # Re-signed with same club (e.g. "Orlando Pride signs goalkeeper McKinley Crone to a new contract")
                        record_club_move({
                            "action": "REMOVE_DEPARTURE",
                            "player_name": pname,
                            "from_team": club,
                            "move_date": date_tag,
                            "date_inferred": date_inferred,
                            "notes": f"{date_tag} | {title} ({club} official)",
                        })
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
