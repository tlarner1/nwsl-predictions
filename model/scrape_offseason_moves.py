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
}

STAFF_EXCLUSIONS = (
    "head coach", "assistant coach", "goalkeeper coach", "sporting director",
    "general manager", "president", "chief ", "ceo", "cfo", "technical director",
    "performance center", "stadium", "kit", "jersey", "sponsor", "partner",
    "broadcast", "ticket", "schedule", "uswnt", "national team", "best xi",
    "mvp", "player of the", "concacaf", "world cup", "playoff", "championship",
    "sign up", "newsletter", "podcast", "community", "award", "all-star",
)

MOVE_HEADLINE_KW = (
    "sign", "acquir", "trade", "transfer", "retir", "extend", "extension",
    "new contract", "re-sign", "mutually", "part ways", "loan", "roster update",
    "roster decision", "returns to", "departs", "free agent", "contract option",
)

POS_WORDS = {
    "goalkeeper": "GK", "keeper": "GK",
    "center back": "CB", "centre back": "CB", "center-back": "CB", "defender": "CB",
    "fullback": "FB", "outside back": "FB", "wingback": "FB",
    "defensive midfielder": "DM",
    "attacking midfielder": "AM",
    "midfielder": "CM",
    "winger": "W",
    "forward": "ST", "striker": "ST",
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
                "notes": f"{today} | Re-signed with {from_club} per Official NWSL 2027 Free Agency Tracker (nwslsoccer.com)",
            })
        elif to_club:
            moves.append({
                "action": "UPSERT",
                "player_name": pname,
                "move_type": "NWSL_TRANSFER",
                "from_team": from_club,
                "to_team": to_club,
                "notes": f"{today} | Free agency move {from_club} -> {to_club} per Official NWSL 2027 Free Agency Tracker (nwslsoccer.com)",
            })
        else:
            moves.append({
                "action": "UPSERT",
                "player_name": pname,
                "move_type": "DEPARTURE",
                "from_team": from_club,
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


# ==============================================================================
# SOURCE 3: All 16 Official NWSL Club News Pages / RSS Feeds
# ==============================================================================

def extract_headlines_from_source(kind: str, body: str, since_date: dt.date) -> list[tuple[str, str]]:
    """Return list of (headline, date_str) from an RSS feed or HTML news page."""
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
            title_txt, pub_txt = "", ""
            for child in item:
                ctag = child.tag.split("}")[-1].lower()
                if ctag == "title" and not title_txt:
                    title_txt = child.text or ""
                elif ctag in ("pubdate", "published", "updated") and not pub_txt:
                    pub_txt = child.text or ""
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
                items.append((title, d_str))
            if len(items) >= 25:
                break
        return items

    # HTML news page
    soup = BeautifulSoup(body, "html.parser")
    for tag in soup.find_all(["h1", "h2", "h3", "h4", "a"]):
        txt = html_lib.unescape(re.sub(r"\s+", " ", tag.get_text(" ", strip=True))).strip()
        if not (22 <= len(txt) <= 180):
            continue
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
        key = txt.lower()
        if key not in seen:
            seen.add(key)
            items.append((txt, d_str))
    return items


def is_move_headline(title: str) -> bool:
    tl = title.lower()
    if any(ex in tl for ex in STAFF_EXCLUSIONS):
        return False
    return any(kw in tl for kw in MOVE_HEADLINE_KW)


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

        raw_headlines = extract_headlines_from_source(kind, body, since_date)
        move_headlines = [(h, d) for (h, d) in raw_headlines if is_move_headline(h)]

        club_parsed = 0
        club_unparsed = []

        for title, d_str in move_headlines[:15]:
            t_norm = norm_key(title)
            tl = title.lower()
            date_tag = d_str or today

            # Skip generic multi-player EOS roster update roundups (log them for awareness)
            if any(k in tl for k in ("end-of-season", "end of season", "end-of-year", "end of year", "roster update", "roster decision", "initial offseason")):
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
                        moves.append({
                            "action": "REMOVE_DEPARTURE",
                            "player_name": pname,
                            "from_team": club,
                            "notes": f"{date_tag} | {title} ({club} official)",
                        })
                        club_parsed += 1
                        continue

                # Case B: Retirement
                if "retir" in tl:
                    moves.append({
                        "action": "UPSERT",
                        "player_name": pname,
                        "move_type": "DEPARTURE",
                        "from_team": club,
                        "position": asa_pos,
                        "notes": f"{date_tag} | {title} ({club} official)",
                    })
                    club_parsed += 1
                    continue

                # Case C: Outgoing transfer / trade / mutual termination
                if any(k in tl for k in ("mutually", "part ways", "termination", "departs", "permanently transfers", "transfers ", "trades ")):
                    is_outgoing = any(k in tl for k in ("mutually", "part ways", "termination", "departs")) or bool(re.search(r"\b(?:transfers|trades)\b.+\bto\b", tl))
                    if is_outgoing:
                        if other_clubs:
                            moves.append({
                                "action": "UPSERT",
                                "player_name": pname,
                                "move_type": "NWSL_TRANSFER",
                                "from_team": club,
                                "to_team": other_clubs[0],
                                "position": asa_pos,
                                "notes": f"{date_tag} | {title} ({club} official)",
                            })
                        else:
                            moves.append({
                                "action": "UPSERT",
                                "player_name": pname,
                                "move_type": "DEPARTURE",
                                "from_team": club,
                                "position": asa_pos,
                                "notes": f"{date_tag} | {title} ({club} official)",
                            })
                        club_parsed += 1
                        continue

                # Case D: Incoming signing / acquisition from another NWSL club
                if any(k in tl for k in ("sign", "acquir", "returns to", "adds ")):
                    if asa_team and asa_team != club and str(rec.get("last_season")) == "2026":
                        moves.append({
                            "action": "UPSERT",
                            "player_name": pname,
                            "move_type": "NWSL_TRANSFER",
                            "from_team": asa_team,
                            "to_team": club,
                            "position": asa_pos,
                            "notes": f"{date_tag} | {title} ({club} official)",
                        })
                        club_parsed += 1
                        continue
                    elif asa_team == club:
                        # Re-signed with same club (e.g. "Orlando Pride signs goalkeeper McKinley Crone to a new contract")
                        moves.append({
                            "action": "REMOVE_DEPARTURE",
                            "player_name": pname,
                            "from_team": club,
                            "notes": f"{date_tag} | {title} ({club} official)",
                        })
                        club_parsed += 1
                        continue

            # Unparsed move headline -> log for visibility in Actions summary
            club_unparsed.append(f"[{date_tag}] {title}")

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
    all_moves.extend(scrape_nwsl_free_agency())
    all_moves.extend(scrape_soccerdonna(since_dt))
    club_moves, club_report = scrape_all_club_pages(asa_lkp, since_dt)
    all_moves.extend(club_moves)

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
