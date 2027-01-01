#!/usr/bin/env python3
"""
Offline unit tests for model/scrape_offseason_moves.py.

Run with:
    python3 -m unittest -v model/test_scraper_moves.py
"""
import datetime as dt
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scrape_offseason_moves as s


def _make_asa(entries: list[tuple[str, str, str, str, str]]) -> dict[str, dict]:
    """Build minimal asa_lkp dict from (asa_name, pos, last_season, last_team, last_min)."""
    lkp = {}
    for name, pos, season, team, mins in entries:
        k = s.norm_key(name)
        lkp[k] = {
            "player_key": k,
            "asa_name": name,
            "asa_pos": pos,
            "last_season": season,
            "last_team": team,
            "last_min": mins,
        }
    return lkp


class TestScraperMoves(unittest.TestCase):
    def test_extract_eos_blocks_splits_br_and_inline_headers(self):
        html = """
        <article>
          <p>Bay FC roster — Player (contract end year, option year):<br>
          Goalkeepers (2) – Emmie Allen (2027, 2028), Jordan Silkowitz (2027, 2028)<br>
          Defenders (2) – Alyssa Malonson (2027), Joelle Anderson (2027)</p>
          <p>Midfielders (2): Claire Hutton (2029), Hannah Bebar (2028) Forwards (2): Karlie Lema, Taylor Huff</p>
        </article>
        """
        blocks = s._extract_eos_blocks(html)
        joined = "\n".join(blocks)
        self.assertIn("Goalkeepers (2) – Emmie Allen", joined)
        self.assertIn("Defenders (2) – Alyssa Malonson", joined)
        self.assertIn("Midfielders (2): Claire Hutton", joined)
        self.assertIn("Forwards (2): Karlie Lema", joined)
        self.assertTrue(any(b.startswith("Defenders (2)") for b in blocks))
        self.assertTrue(any(b.startswith("Forwards (2)") for b in blocks))

    def test_gotham_semicolon_free_agents_parsed(self):
        asa_lkp = _make_asa([
            ("Shelby Hogan", "GK", "2026", "NJ/NY Gotham FC", "310"),
            ("Mandy Freeman", "FB", "2026", "NJ/NY Gotham FC", "918"),
            ("Tess Boade", "AM", "2026", "NJ/NY Gotham FC", "190"),
            ("Talia Sommer", "W", "2026", "NJ/NY Gotham FC", "129"),
            ("Meredith Speck", "W", "2026", "NJ/NY Gotham FC", "47"),
            ("Andrea Kitahata", "FB", "2026", "NJ/NY Gotham FC", "219"),
            ("Midge Purce", "FB", "2026", "NJ/NY Gotham FC", "2500"),
            ("Olivia Wingate", "FB", "2026", "NJ/NY Gotham FC", "52"),
        ])
        asa_names = s._build_headline_asa_index(asa_lkp)
        html = """
        <article>
          <p>Gotham FC remains in ongoing discussions with eight players who are out of contract and eligible for free agency: goalkeeper Shelby Hogan; defender Mandy Freeman; midfielders Tess Boade, Talia Sommer and Meredith Speck; and forwards Andrea Kitahata, Midge Purce and Olivia Wingate. All eight players are eligible to sign with any club.</p>
        </article>
        """
        moves, _ = s.parse_eos_roster_article(
            "NJ/NY Gotham FC", "Gotham FC Announces Roster Updates", "2026-12-09", html, asa_lkp, asa_names
        )
        departed = {m["player_name"] for m in moves if m["move_type"] == "DEPARTURE"}
        expected = {
            "Shelby Hogan", "Mandy Freeman", "Tess Boade", "Talia Sommer",
            "Meredith Speck", "Andrea Kitahata", "Midge Purce", "Olivia Wingate",
        }
        self.assertEqual(departed, expected)

    def test_eos_reconciliation_missing_departures_aliases_and_sei_returns(self):
        asa_lkp = _make_asa([
            # Contracted returning (including alias/married-name forms)
            ("Claudia Dickey", "GK", "2026", "Seattle Reign FC", "2676"),
            ("Savannah King", "CB", "2026", "Seattle Reign FC", "1400"),
            ("Payton Linnehan", "W", "2026", "Seattle Reign FC", "1000"),
            ("Macy Blackburn", "FB", "2026", "Seattle Reign FC", "1000"),
            ("Ana Paula Pedrero", "CB", "2026", "Seattle Reign FC", "125"),
            ("Amanda Santos", "ST", "2026", "Seattle Reign FC", "1500"),
            ("Mary Vignola", "FB", "2026", "Seattle Reign FC", "2300"),
            ("Mckenna Whitham", "W", "2026", "Seattle Reign FC", "200"),
            ("Madeline Moreau", "FB", "2026", "Seattle Reign FC", "1679"),
            ("Bianca St. Georges", "FB", "2026", "Seattle Reign FC", "2413"),
            ("Samantha Smith", "FB", "2026", "Seattle Reign FC", "1702"),
            ("Phoebe McClernon", "CB", "2026", "Seattle Reign FC", "2000"),
            ("Jordyn Bugg", "CB", "2026", "Seattle Reign FC", "2000"),
            ("Sofia Huerta", "FB", "2026", "Seattle Reign FC", "2000"),
            ("Samantha Meza", "DM", "2026", "Seattle Reign FC", "2000"),
            ("Ainsley Mccammon", "DM", "2026", "Seattle Reign FC", "2000"),
            ("Sally Menti", "AM", "2026", "Seattle Reign FC", "1500"),
            ("Mia Fishel", "ST", "2026", "Seattle Reign FC", "1800"),
            ("Madeline Dahlien", "W", "2026", "Seattle Reign FC", "1000"),
            # Missing 2026 ASA players -> must become DEPARTURE
            ("Katie Lampson", "ST", "2026", "Seattle Reign FC", "391"),
            ("Phair Casey Yu-Jin", "ST", "2026", "Seattle Reign FC", "214"),
            ("Kelsey Branson", "DM", "2026", "Seattle Reign FC", "64"),
            # Prior-year 2025 active returns -> must become SEI_RETURN
            ("Alyssa Malonson", "FB", "2025", "Seattle Reign FC", "2173"),
            ("Marisa DiGrande", "CM", "2025", "Seattle Reign FC", "902"),
            # Prior-year tagged SEI / ML / low-min backup GK -> must NOT become SEI_RETURN
            ("Bella Bixby", "GK", "2025", "Seattle Reign FC", "716"),
            ("Aubrey Kingsbury", "GK", "2025", "Seattle Reign FC", "3008"),
            ("McKinley Crone", "GK", "2025", "Seattle Reign FC", "161"),
            ("Ryan Campbell", "GK", "2025", "Seattle Reign FC", "12"),
        ])
        asa_names = s._build_headline_asa_index(asa_lkp)
        html = """
        <article>
          <p>Goalkeepers (4): Claudia Dickey, Bella Bixby (SEI, INTL/2027), Aubrey Kingsbury (ML), McKinley Crone, Ryan Campbell (2028*)</p>
          <p>Defenders (6): Savy King, Macy Philippus, Itala Gemelli, M.A. Vignola, Maddie Moreau, Bianca St-Georges, Phoebe McClernon, Jordyn Bugg, Sofia Huerta, Alyssa Malonson</p>
          <p>Midfielders (4): Sam Meza, Ainsley Mccammon, Sally Menti, Marisa DiGrande</p>
          <p>Forwards (4): Amanda Gutierres, Payton Crawford, Sammy Smith, Mak Whitham (U18, 2028*), Mia Fishel, Maddie Dahlien (SEI)</p>
        </article>
        """
        moves, notes = s.parse_eos_roster_article(
            "Seattle Reign FC", "EOS Roster Update", "2026-12-03", html, asa_lkp, asa_names
        )
        departed = {m["player_name"] for m in moves if m["move_type"] == "DEPARTURE"}
        sei_ret = {m["player_name"] for m in moves if m["move_type"] == "SEI_RETURN"}

        self.assertEqual(departed, {"Katie Lampson", "Phair Casey Yu-Jin", "Kelsey Branson"})
        self.assertEqual(sei_ret, {"Alyssa Malonson", "Marisa DiGrande"})
        self.assertIn("Bella Bixby (2026 SEI)", notes)
        self.assertIn("Aubrey Kingsbury (ML)", notes)
        self.assertIn("Madeline Dahlien (2026 SEI)", notes)

    def test_utah_under_contract_bullets_and_partial_roster_guard(self):
        asa_lkp = _make_asa(
            [(f"Player {chr(65 + i)}", "CM", "2026", "Utah Royals FC", "1000") for i in range(15)]
            + [("Gone Player", "ST", "2026", "Utah Royals FC", "500")]
        )
        asa_names = s._build_headline_asa_index(asa_lkp)
        bullets = "\n".join(
            f"<p>Player {chr(65 + i)} - under contract through 2028</p>" for i in range(15)
        )
        html_full = f"<article><p>Utah Royals FC Players Under Contract (as of December 3, 2026):</p>{bullets}</article>"
        moves, _ = s.parse_eos_roster_article(
            "Utah Royals FC", "EOS", "2026-12-03", html_full, asa_lkp, asa_names
        )
        self.assertEqual(
            {m["player_name"] for m in moves if m["move_type"] == "DEPARTURE"},
            {"Gone Player"},
        )

        # Partial roster (< 14 players) must NOT trigger departures
        html_partial = "<article><p>Goalkeepers (1): Player A</p><p>Defenders (1): Player B</p></article>"
        moves_p, _ = s.parse_eos_roster_article(
            "Utah Royals FC", "EOS", "2026-12-03", html_partial, asa_lkp, asa_names
        )
        self.assertEqual(moves_p, [])

    def test_headline_sends_alias_and_secures(self):
        asa_lkp = _make_asa([
            ("Mandy McGlynn", "GK", "2026", "Utah Royals FC", "2558"),
            ("Dijana Haracic", "GK", "2026", "San Diego Wave FC", "740"),
            ("Mal Swanson", "W", "2026", "Chicago Stars FC", "1020"),
            ("Croix Bethune", "AM", "2026", "Kansas City Current", "2589"),
        ])

        cases = [
            ("Utah Royals FC", "Utah Royals FC Sends Goalkeeper Mandy McGlynn to Gotham FC", "2026-12-09",
             ("UPSERT", "NWSL_TRANSFER", "Mandy McGlynn", "Utah Royals FC", "NJ/NY Gotham FC")),
            ("Utah Royals FC", "Utah Royals FC Signs Goalkeeper DiDi Haračić To A Two-Year Deal", "2026-12-18",
             ("UPSERT", "NWSL_TRANSFER", "Dijana Haracic", "San Diego Wave FC", "Utah Royals FC")),
            ("Chicago Stars FC", "Chicago Stars FC Extends Forward Mallory Swanson Through 2029 in Landmark Contract", "2026-12-17",
             ("REMOVE_DEPARTURE", None, "Mal Swanson", "Chicago Stars FC", None)),
            ("Kansas City Current", "Kansas City Current Secure NWSL Midfielder of the Year Croix Bethune through 2028", "2026-12-21",
             ("REMOVE_DEPARTURE", None, "Croix Bethune", "Kansas City Current", None)),
        ]

        for club, title, date_str, expected in cases:
            self.assertTrue(s.is_move_headline(title), f"Not detected as move headline: {title}")
            feed_html = f'<article><a href="https://example.com/{s.norm_key(title).replace(" ", "-")}">{title}</a><time datetime="{date_str}"></time></article>'
            with mock.patch.dict(s.CLUB_NEWS_SOURCES, {club: ("html", "https://example.com/news")}, clear=True), \
                 mock.patch.object(s, "fetch_url", return_value=feed_html):
                parsed, _ = s.scrape_all_club_pages(asa_lkp, dt.date(2026, 11, 1))
            self.assertEqual(len(parsed), 1, f"Expected 1 move for {title}, got {parsed}")
            m = parsed[0]
            actual = (m.get("action"), m.get("move_type"), m.get("player_name"), m.get("from_team"), m.get("to_team"))
            self.assertEqual(actual, expected)

    def test_non_asa_signing_classification_and_guards(self):
        asa_lkp = _make_asa([
            ("Faith Nguyen", "GK", "2026", "Angel City FC", "0"),
        ])

        college_cases = [
            ("NJ/NY Gotham FC", "Gotham FC Signs Ohio State Captain Ava Bramblett",
             "<article><p>Ohio State standout defender Ava Bramblett, the 2026 Big Ten Defender of the Year, has signed through 2029.</p></article>",
             "Ava Bramblett", "CB", 1),
            ("Kansas City Current", "Kansas City Current Signs Collegiate Midfielder Ella Carter Through 2027",
             "<article><p>Midfielder Ella Carter joins from the University of Virginia after an All-ACC collegiate career.</p></article>",
             "Ella Carter", "CM", 2),
            ("Orlando Pride", "Orlando Pride SC signs Big 12 Defender of the Year Faith Leyba",
             "<article><p>Colorado center back Faith Leyba earned First-Team All-American honors and signed a long-term deal.</p></article>",
             "Faith Leyba", "CB", 1),
            ("Orlando Pride", "Orlando Pride SC signs forward Hope Leyba to long-term contract",
             "<article><p>Colorado forward Hope Leyba was a 2025 First-Team All-American and Big 12 Offensive Player of the Year.</p></article>",
             "Hope Leyba", "ST", 1),
            ("Orlando Pride", "Orlando Pride SC signs Midfielder Kaleigh McPherson to long-term contract",
             "<article><p>Michigan State midfielder Kaleigh McPherson earned All-Big Ten recognition in college.</p></article>",
             "Kaleigh McPherson", "CM", 2),
        ]
        for club, title, html, exp_name, exp_pos, exp_tier in college_cases:
            res = s.parse_non_asa_signing_article(club, title, "2026-12-18", html, asa_lkp)
            self.assertIsNotNone(res, f"Expected COLLEGE move for {title}")
            self.assertEqual(res["move_type"], "COLLEGE")
            self.assertEqual(res["player_name"], exp_name)
            self.assertEqual(res["position"], exp_pos)
            self.assertEqual(res["rookie_tier"], exp_tier)

        # International transfers
        frias = s.parse_non_asa_signing_article(
            "Bay FC",
            "Bay FC Signs San Jose Native Midfielder América Frías for 2027 Season",
            "2026-12-21",
            "<article><p>The 22-year-old midfielder joins Bay FC from Cruz Azul in Liga MX Femenil.</p></article>",
            asa_lkp,
        )
        self.assertIsNotNone(frias)
        self.assertEqual(frias["move_type"], "INTL_TRANSFER")
        self.assertEqual(frias["player_name"], "América Frías")
        self.assertEqual(frias["position"], "CM")
        self.assertEqual(frias["age"], 22)
        self.assertEqual(frias["league_tier"], 2)

        kaylane = s.parse_non_asa_signing_article(
            "Kansas City Current",
            "Kansas City Current Acquires Brazilian Midfielder Kaylane Vieira from Flamengo",
            "2026-12-18",
            "<article><p>Kansas City paid a $1 million transfer fee for the 18-year-old Brazilian midfielder from Flamengo in Brasileirão Feminino.</p></article>",
            asa_lkp,
        )
        self.assertIsNotNone(kaylane)
        self.assertEqual(kaylane["move_type"], "INTL_TRANSFER")
        self.assertEqual(kaylane["player_name"], "Kaylane Vieira")
        self.assertEqual(kaylane["position"], "CM")
        self.assertEqual(kaylane["age"], 18)
        self.assertEqual(kaylane["transfer_fee_usd"], 1_000_000)
        self.assertEqual(kaylane["league_tier"], 2)

        # Guard cases (must return None)
        guard_cases = [
            ("Angel City FC", "Angel City Football Club Extends Goalkeeper Faith Nguyen's Contract", "<article><p>Extension through 2027.</p></article>"),
            ("Washington Spirit", "Washington Spirit Signs Goalkeeper Sara Wojdelko to New Contract", "<article><p>Signed a new contract with the club.</p></article>"),
            ("Orlando Pride", "Orlando Pride signs goalkeeper McKinley Crone to a new contract", "<article><p>Re-signed for 2027.</p></article>"),
            ("Chicago Stars FC", "Chicago Stars FC and San Diego Wave Trade for International Roster Spot", "<article><p>Trade for roster spot.</p></article>"),
            ("Seattle Reign FC", "Seattle Reign FC Acquires $100,000 in Intra-League Transfer Funds", "<article><p>Allocation funds.</p></article>"),
            ("Angel City FC", "Angel City Football Club Announces New Contracts For Five Players Through 2028", "<article><p>Extensions for five players.</p></article>"),
        ]
        for club, title, html in guard_cases:
            res = s.parse_non_asa_signing_article(club, title, "2026-12-10", html, asa_lkp)
            self.assertIsNone(res, f"Guard failed for '{title}': got {res}")

    def test_card_link_extraction_and_news_release_dedupe(self):
        html = """
        <ul>
          <li>
            <h3>Bay FC Announces End-of-Season Roster Updates</h3>
            <a href="/press-releases/end-of-season-roster-updates-20261113/">Read More</a>
          </li>
        </ul>
        <article>
          <a href="/pride/news/orlando-pride-sc-signs-forward-hope-leyba">News Release Orlando Pride SC signs forward Hope Leyba to long-term contract</a>
          <a href="/pride/news/orlando-pride-sc-signs-forward-hope-leyba">Orlando Pride SC signs forward Hope Leyba to long-term contract</a>
        </article>
        """
        arts = s.extract_articles_from_source("html", html, dt.date(2026, 11, 1), base_url="https://bayfc.com/press-releases/")
        bay = [a for a in arts if "End-of-Season" in a["title"]]
        self.assertEqual(len(bay), 1)
        self.assertEqual(bay[0]["url"], "https://bayfc.com/press-releases/end-of-season-roster-updates-20261113/")
        self.assertEqual(bay[0]["date_str"], "2026-11-13")

        orlando = [a for a in arts if "Hope Leyba" in a["title"]]
        self.assertEqual(len(orlando), 1)
        self.assertFalse(orlando[0]["title"].startswith("News Release "))

    def test_soccerdonna_skips_loan_returns_and_extracts_league(self):
        # 5+ rows required by scrape_soccerdonna table detection
        def _row(cls, name, sid, pos_age, star_html, frm_club, frm_league, to_club, to_league, fee, date_str):
            return f"""
            <tr class="{cls}">
              <td class="al"><table>
                <tr><td></td><td><a href="/en/p/profil/spieler_{sid}.html" title="{name}">{name}</a> {star_html}</td></tr>
                <tr><td>{pos_age}</td></tr>
              </table></td>
              <td class="ac"></td>
              <td class="al"><table>
                <tr><td></td><td><a href="/en/c/startseite/verein_1.html" title="{frm_club}">{frm_club}</a></td></tr>
                <tr><td>{frm_league}</td></tr>
              </table></td>
              <td class="al"><table>
                <tr><td></td><td><a href="/en/c/startseite/verein_2.html" title="{to_club}">{to_club}</a></td></tr>
                <tr><td>{to_league}</td></tr>
              </table></td>
              <td class="ar">{fee}</td>
              <td class="ar">{date_str}</td>
            </tr>
            """

        html = "<table id='transfers'><tbody>" + "".join([
            # Red asterisk = end of loan -> must be skipped
            _row("dunkel", "Denise O'Sullivan", 10723, "Midfield, 32 years",
                 '<b style="color:red;">*</b>', "Gotham FC", "NWSL", "Liverpool FC", "Women’s Super League", "-", "31.12.2026"),
            _row("hell", "Heather Stainbrook", 96982, "Midfield, 25 years",
                 '<b style="color:red;">*</b>', "Dallas Trinity FC", "USL Super League", "Washington Spirit", "NWSL", "-", "31.12.2026"),
            # Permanent transfer from Tier 1 league (plain text in 2nd tr) -> must be kept with tier 1
            _row("dunkel", "Jane Doe", 20001, "Striker, 24 years",
                 "", "Chelsea FC", "Women's Super League", "Gotham FC", "NWSL", "500.000 €", "31.12.2026"),
            # Green asterisk = loan start -> must be kept
            _row("hell", "Loaned Star", 20002, "Midfield, 26 years",
                 '<b style="color:green;">*</b>', "Arsenal WFC", "Women's Super League", "Bay FC", "NWSL", "-", "31.12.2026"),
            # Permanent departure -> must be kept
            _row("dunkel", "Anna Gasper", 20003, "Midfield, 29 years",
                 "", "Chicago Stars FC", "NWSL", "Without Club", "", "-", "18.12.2026"),
        ]) + "</tbody></table>"

        with mock.patch.object(s, "fetch_url", return_value=html):
            moves = s.scrape_soccerdonna(dt.date(2026, 11, 1))

        names = [m["player_name"] for m in moves]
        self.assertNotIn("Denise O'Sullivan", names)
        self.assertNotIn("Heather Stainbrook", names)
        self.assertEqual(names, ["Jane Doe", "Loaned Star", "Anna Gasper"])

        jane = next(m for m in moves if m["player_name"] == "Jane Doe")
        self.assertEqual(jane["move_type"], "INTL_TRANSFER")
        self.assertEqual(jane["league_tier"], 1)
        self.assertIn("Women's Super League", jane["notes"])

        loaned = next(m for m in moves if m["player_name"] == "Loaned Star")
        self.assertEqual(loaned["move_type"], "INTL_TRANSFER")
        self.assertEqual(loaned["league_tier"], 1)

    def test_update_moves_sheet_conflict_guards(self):
        import json
        import subprocess
        import tempfile
        import update_moves_sheet as ums

        base_rows = [
            {
                "move_date": "2026-11-27", "player_name": "Princess Ademiluyi",
                "move_type": "DEPARTURE", "from_team": "NJ/NY Gotham FC", "to_team": None,
                "position": "ST", "soccerdonna_mv_eur": None, "transfer_fee_usd": None,
                "age": None, "nt_caps": None, "league_tier": None, "rookie_tier": None,
                "role": None, "min_override": None, "notes": "Transferred to Ipswich Town",
            },
            {
                "move_date": "2026-11-24", "player_name": "Mackenzie Wood",
                "move_type": "LOAN_IN", "from_team": None, "to_team": "Chicago Stars FC",
                "position": "GK", "soccerdonna_mv_eur": None, "transfer_fee_usd": None,
                "age": None, "nt_caps": None, "league_tier": None, "rookie_tier": None,
                "role": None, "min_override": None, "notes": "Returned from loan",
            },
            {
                "move_date": "2026-12-04", "player_name": "Mackenzie Wood",
                "move_type": "DEPARTURE", "from_team": "Portland Thorns FC", "to_team": None,
                "position": "GK", "soccerdonna_mv_eur": None, "transfer_fee_usd": None,
                "age": None, "nt_caps": None, "league_tier": None, "rookie_tier": None,
                "role": None, "min_override": None, "notes": "Loan ended",
            },
        ]
        candidates = [
            {
                "action": "UPSERT", "player_name": "Princess Ademiluyi",
                "move_type": "INTL_TRANSFER", "to_team": "NJ/NY Gotham FC",
                "position": "ST", "move_date": "2026-12-31", "notes": "Loan return",
            },
            {
                "action": "UPSERT", "player_name": "Mackenzie Wood",
                "move_type": "NWSL_TRANSFER", "from_team": "Portland Thorns FC",
                "to_team": "Chicago Stars FC", "position": "GK",
                "move_date": "2026-12-31", "notes": "Loan return",
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            xlsx_path = Path(td) / "moves.xlsx"
            json_path = Path(td) / "cands.json"
            ums.write_clean_workbook(str(xlsx_path), base_rows, [["col", "req", "desc"]])
            json_path.write_text(json.dumps(candidates), encoding="utf-8")
            script = Path(__file__).resolve().parent / "update_moves_sheet.py"
            res = subprocess.run(
                [sys.executable, str(script), "--xlsx", str(xlsx_path), "--json", str(json_path)],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("CHANGES=0", res.stdout)
            after_rows, _, _ = ums.read_existing_workbook(str(xlsx_path))
            self.assertEqual(len(after_rows), 3)
            self.assertEqual(
                {(r["player_name"], r["move_type"], r["from_team"], r["to_team"]) for r in after_rows},
                {
                    ("Princess Ademiluyi", "DEPARTURE", "NJ/NY Gotham FC", None),
                    ("Mackenzie Wood", "LOAN_IN", None, "Chicago Stars FC"),
                    ("Mackenzie Wood", "DEPARTURE", "Portland Thorns FC", None),
                },
            )

    def test_multi_player_trades_plural_verbs_and_swap_guards(self):
        asa_lkp = _make_asa([
            ("Sam Hiatt", "CB", "2026", "Portland Thorns FC", "2138"),
            ("Mary Vignola", "FB", "2026", "Portland Thorns FC", "2329"),
            ("Emma Sears", "W", "2026", "Racing Louisville FC", "2000"),
        ])

        def _run_headline(club: str, title: str, date_str: str = "2026-12-28"):
            feed_html = (
                f'<article><a href="https://example.com/{s.norm_key(title).replace(" ", "-")}">'
                f'{title}</a><time datetime="{date_str}"></time></article>'
            )
            with mock.patch.dict(s.CLUB_NEWS_SOURCES, {club: ("html", "https://example.com/news")}, clear=True), \
                 mock.patch.object(s, "fetch_url", return_value=feed_html):
                return s.scrape_all_club_pages(asa_lkp, dt.date(2026, 11, 1))

        # 1. Exact Portland Thorns multi-player trade headline with plural verb "Trade"
        parsed, _ = _run_headline(
            "Portland Thorns FC",
            "Portland Thorns Trade Defenders Sam Hiatt, M.A. Vignola to Racing Louisville FC",
        )
        self.assertEqual(
            {(m["action"], m["move_type"], m["player_name"], m["from_team"], m["to_team"], m["position"], m["move_date"]) for m in parsed},
            {
                ("UPSERT", "NWSL_TRANSFER", "Sam Hiatt", "Portland Thorns FC", "Racing Louisville FC", "CB", "2026-12-28"),
                ("UPSERT", "NWSL_TRANSFER", "Mary Vignola", "Portland Thorns FC", "Racing Louisville FC", "FB", "2026-12-28"),
            },
        )

        # 2. Multi-player incoming acquisition headline
        parsed_in, _ = _run_headline(
            "Racing Louisville FC",
            "Racing Louisville FC Acquires Defenders Sam Hiatt and M.A. Vignola from Portland Thorns",
        )
        self.assertEqual(
            {(m["action"], m["move_type"], m["player_name"], m["from_team"], m["to_team"]) for m in parsed_in},
            {
                ("UPSERT", "NWSL_TRANSFER", "Sam Hiatt", "Portland Thorns FC", "Racing Louisville FC"),
                ("UPSERT", "NWSL_TRANSFER", "Mary Vignola", "Portland Thorns FC", "Racing Louisville FC"),
            },
        )

        # 3. Incoming acquisition mentioning "via Trade to ..." must NOT trigger outgoing Case C
        parsed_via, _ = _run_headline(
            "Racing Louisville FC",
            "Racing Louisville FC Acquires Sam Hiatt via Trade to Bolster Backline",
        )
        self.assertEqual(
            [(m["action"], m["move_type"], m["player_name"], m["from_team"], m["to_team"]) for m in parsed_via],
            [("UPSERT", "NWSL_TRANSFER", "Sam Hiatt", "Portland Thorns FC", "Racing Louisville FC")],
        )

        # 4. Multi-player extension for same club
        parsed_ext, _ = _run_headline(
            "Portland Thorns FC",
            "Portland Thorns Extend Defenders Sam Hiatt and M.A. Vignola Through 2028",
        )
        self.assertEqual(
            {(m["action"], m["player_name"], m["from_team"]) for m in parsed_ext},
            {
                ("REMOVE_DEPARTURE", "Sam Hiatt", "Portland Thorns FC"),
                ("REMOVE_DEPARTURE", "Mary Vignola", "Portland Thorns FC"),
            },
        )

        # 5. Player-for-player swap (mixed last_team clubs) must NOT be auto-parsed in one direction
        parsed_swap, report_swap = _run_headline(
            "Portland Thorns FC",
            "Portland Thorns Trade Sam Hiatt to Racing Louisville FC in Exchange for Emma Sears",
        )
        self.assertEqual(parsed_swap, [])
        self.assertTrue(any("review=1" in line for line in report_swap))

        # 6. Outgoing trade headline framed as acquiring funds must NOT emit REMOVE_DEPARTURE
        parsed_funds, _ = _run_headline(
            "Portland Thorns FC",
            "Portland Thorns Acquire $300,000 in Trade for Sam Hiatt",
        )
        self.assertEqual(parsed_funds, [])

        # 7. _has_outgoing_verb_to ignores noun phrases like "two-year deal to" and "via trade to"
        self.assertTrue(s._has_outgoing_verb_to("portland thorns trade sam hiatt to racing louisville fc"))
        self.assertTrue(s._has_outgoing_verb_to("chicago stars send defender to bay fc"))
        self.assertFalse(s._has_outgoing_verb_to("utah royals fc signs didi haracic to a two-year deal"))
        self.assertFalse(s._has_outgoing_verb_to("club agrees to new deal to keep forward"))
        self.assertFalse(s._has_outgoing_verb_to("racing acquires sam hiatt via trade to strengthen defense"))

    def test_lead_block_filtering_u18_prior_asa_and_fee_backfill(self):
        import json
        import subprocess
        import tempfile
        import update_moves_sheet as ums

        asa_lkp = _make_asa([
            ("Evelina Duljan", "W", "2025", "Houston Dash", "539"),
            ("Michelle Cooper", "W", "2026", "Kansas City Current", "2282"),
            ("Brooklyn Courtnall", "CB", "2026", "Bay FC", "849"),
        ])

        # 1. infer_league_tier must not match 'wsl' inside 'nwsl'
        self.assertEqual(s.infer_league_tier("joins nwsl from gainbridge super league"), 3)
        self.assertEqual(s.infer_league_tier("nwsl champions acquire brazilian from brasileirão feminino"), 2)
        self.assertEqual(s.infer_league_tier("nwsl club signs star from fa wsl"), 1)

        # 2. KC Current nav-heavy HTML (15 menu blocks before headline) -> Duda Sampaio parsed cleanly
        nav_divs = "".join(f"<div>Menu Item {i}</div>" for i in range(16))
        kc_html = f"""
        <html><body>
          {nav_divs}
          <h1>Kansas City Current Acquires Brazilian Midfielder Duda Sampaio Through 2029</h1>
          <p>KANSAS CITY (Dec. 30 2026) – The Kansas City Current announced today the acquisition of Brazilian international midfielder Duda Sampaio from Sport Club Corinthians Paulista through 2029 for an undisclosed transfer fee in the NWSL.</p>
          <p>Sampaio, 25, arrives in Kansas City following an accomplished run with Corinthians, winning three Brasileirão Feminino championships. She has 55 caps for Brazil.</p>
        </body></html>
        """
        sampaio = s.parse_non_asa_signing_article(
            "Kansas City Current",
            "Kansas City Current Acquires Brazilian Midfielder Duda Sampaio Through 2029",
            "2026-12-30",
            kc_html,
            asa_lkp,
        )
        self.assertIsNotNone(sampaio)
        self.assertEqual(sampaio["move_type"], "INTL_TRANSFER")
        self.assertEqual(sampaio["player_name"], "Duda Sampaio")
        self.assertEqual(sampaio["position"], "CM")
        self.assertEqual(sampaio["age"], 25)
        self.assertEqual(sampaio["nt_caps"], 55)
        self.assertEqual(sampaio["league_tier"], 2)

        # 3. Bay FC Meila Brewer (U18 / youth national team + UCLA) -> COLLEGE tier 2
        brewer_html = """
        <html><body>
          <div>Back to News</div><div>12.28.26</div><div>Press Release</div><div>Bay FC Communications</div>
          <h1>Bay FC Signs Defender Meila Brewer Through 2029 Season</h1>
          <p>SAN JOSE, Calif. (Dec. 28, 2026) – Bay FC announced today that the club has signed defender Meila Brewer through the 2029 season.</p>
          <p>View this post on Instagram</p>
          <p>Brewer began her pro career in 2026 after representing UCLA in 2025 in the NCAA tournament.</p>
          <p>Brewer has featured extensively for the U.S. U-15 and U-17 Youth National Teams and competed at the 2025 and 2026 U-17 World Cups.</p>
        </body></html>
        """
        brewer = s.parse_non_asa_signing_article(
            "Bay FC",
            "Bay FC Signs Defender Meila Brewer Through 2029 Season",
            "2026-12-28",
            brewer_html,
            asa_lkp,
        )
        self.assertIsNotNone(brewer)
        self.assertEqual(brewer["move_type"], "COLLEGE")
        self.assertEqual(brewer["player_name"], "Meila Brewer")
        self.assertEqual(brewer["position"], "CB")
        self.assertEqual(brewer["rookie_tier"], 2)

        # 4. Prior-season (2025) ASA player Evelina Duljan -> NWSL_TRANSFER
        duljan_feed = '<article><a href="https://example.com/duljan">Orlando Pride SC signs midfielder Evelina Duljan through 2029 NWSL season</a><time datetime="2026-12-28"></time></article>'
        with mock.patch.dict(s.CLUB_NEWS_SOURCES, {"Orlando Pride": ("html", "https://example.com/news")}, clear=True), \
             mock.patch.object(s, "fetch_url", side_effect=[duljan_feed, "<article><p>Signed through 2029.</p></article>"]):
            parsed_duljan, _ = s.scrape_all_club_pages(asa_lkp, dt.date(2026, 11, 1))
        self.assertEqual(len(parsed_duljan), 1)
        self.assertEqual(
            (parsed_duljan[0]["move_type"], parsed_duljan[0]["player_name"], parsed_duljan[0]["from_team"], parsed_duljan[0]["to_team"]),
            ("NWSL_TRANSFER", "Evelina Duljan", "Houston Dash", "Orlando Pride"),
        )

        # 5. Single-player NWSL_TRANSFER extracts disclosed USD fee from article body
        cooper_feed = '<article><a href="https://example.com/cooper">Seattle Reign FC Acquires Forward Michelle Cooper from Kansas City Current</a><time datetime="2026-12-29"></time></article>'
        cooper_body = "<article><p>Seattle Reign FC acquired Michelle Cooper in exchange for a record $1.6 million transfer fee.</p></article>"
        with mock.patch.dict(s.CLUB_NEWS_SOURCES, {"Seattle Reign FC": ("html", "https://example.com/news")}, clear=True), \
             mock.patch.object(s, "fetch_url", side_effect=[cooper_feed, cooper_body]):
            parsed_cooper, _ = s.scrape_all_club_pages(asa_lkp, dt.date(2026, 11, 1))
        self.assertEqual(len(parsed_cooper), 1)
        self.assertEqual(parsed_cooper[0].get("transfer_fee_usd"), 1_600_000)

        # 6. update_moves_sheet backfills blank fee (preserving manual fee) and supersedes older loan-end DEPARTURE
        base_rows = [
            {
                "move_date": "2026-12-29", "player_name": "Michelle Cooper",
                "move_type": "NWSL_TRANSFER", "from_team": "Kansas City Current", "to_team": "Seattle Reign FC",
                "position": "W", "soccerdonna_mv_eur": None, "transfer_fee_usd": None,
                "age": None, "nt_caps": None, "league_tier": None, "rookie_tier": None,
                "role": None, "min_override": None, "notes": "Official transfer",
            },
            {
                "move_date": "2026-12-30", "player_name": "Duda Sampaio",
                "move_type": "INTL_TRANSFER", "from_team": None, "to_team": "Kansas City Current",
                "position": "CM", "soccerdonna_mv_eur": None, "transfer_fee_usd": 1_100_000.0,
                "age": 25.0, "nt_caps": 55, "league_tier": 2, "rookie_tier": None,
                "role": None, "min_override": None, "notes": "$1.1M reported fee",
            },
            {
                "move_date": "2026-12-04", "player_name": "Brooklyn Courtnall",
                "move_type": "DEPARTURE", "from_team": "San Diego Wave FC", "to_team": None,
                "position": "CB", "soccerdonna_mv_eur": None, "transfer_fee_usd": None,
                "age": None, "nt_caps": None, "league_tier": None, "rookie_tier": None,
                "role": None, "min_override": None, "notes": "2026-12-04 | loan from Bay FC concluded",
            },
        ]
        candidates = [
            {
                "action": "UPSERT", "player_name": "Michelle Cooper",
                "move_type": "NWSL_TRANSFER", "from_team": "Kansas City Current", "to_team": "Seattle Reign FC",
                "position": "W", "transfer_fee_usd": 1_600_000, "move_date": "2026-12-29", "notes": "Official",
            },
            {
                "action": "UPSERT", "player_name": "Duda Sampaio",
                "move_type": "INTL_TRANSFER", "to_team": "Kansas City Current",
                "position": "CM", "transfer_fee_usd": 999_999, "move_date": "2026-12-30", "notes": "Should not overwrite",
            },
            {
                "action": "UPSERT", "player_name": "Brooklyn Courtnall",
                "move_type": "NWSL_TRANSFER", "from_team": "Bay FC", "to_team": "San Diego Wave FC",
                "position": "CB", "transfer_fee_usd": 160_000, "move_date": "2026-12-30", "notes": "Permanent buyout",
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            xlsx_path = Path(td) / "moves.xlsx"
            json_path = Path(td) / "cands.json"
            ums.write_clean_workbook(str(xlsx_path), base_rows, [["col", "req", "desc"]])
            json_path.write_text(json.dumps(candidates), encoding="utf-8")
            script = Path(__file__).resolve().parent / "update_moves_sheet.py"
            subprocess.run(
                [sys.executable, str(script), "--xlsx", str(xlsx_path), "--json", str(json_path)],
                capture_output=True, text=True, check=True,
            )
            after_rows, _, _ = ums.read_existing_workbook(str(xlsx_path))
            by_name = {r["player_name"]: r for r in after_rows}
            self.assertEqual(by_name["Michelle Cooper"]["transfer_fee_usd"], 1_600_000.0)
            self.assertEqual(by_name["Duda Sampaio"]["transfer_fee_usd"], 1_100_000.0)  # preserved manual fee
            self.assertEqual(by_name["Brooklyn Courtnall"]["move_type"], "NWSL_TRANSFER")
            self.assertEqual(by_name["Brooklyn Courtnall"]["transfer_fee_usd"], 160_000.0)
            self.assertEqual(len(after_rows), 3)

    def test_mononym_alias_and_incoming_dedup(self):
        """Soccerdonna mononyms (e.g. 'Kaylane' vs 'Kaylane Vieira') must not duplicate incoming moves."""
        import json
        import subprocess
        import tempfile
        import update_moves_sheet as ums

        self.assertEqual(s.canonical_name("Kaylane"), "Kaylane Vieira")

        base_rows = [
            {
                "move_date": "2026-12-18", "player_name": "Kaylane Vieira",
                "move_type": "INTL_TRANSFER", "from_team": None, "to_team": "Kansas City Current",
                "position": "AM", "soccerdonna_mv_eur": None, "transfer_fee_usd": 1_000_000.0,
                "age": 18.0, "nt_caps": 4, "league_tier": 2, "rookie_tier": None,
                "role": None, "min_override": None, "notes": "Official $1M signing from Flamengo",
            },
        ]
        candidates = [
            {
                "action": "UPSERT", "player_name": "Kaylane",
                "move_type": "COLLEGE", "to_team": "Kansas City Current",
                "position": "CM", "age": 18, "rookie_tier": 2,
                "move_date": "2027-01-01", "notes": "2027-01-01 | Signed from CR Flamengo U18 (soccerdonna.de)",
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            xlsx_path = Path(td) / "moves.xlsx"
            json_path = Path(td) / "cands.json"
            ums.write_clean_workbook(str(xlsx_path), base_rows, [["col", "req", "desc"]])
            json_path.write_text(json.dumps(candidates), encoding="utf-8")
            script = Path(__file__).resolve().parent / "update_moves_sheet.py"
            subprocess.run(
                [sys.executable, str(script), "--xlsx", str(xlsx_path), "--json", str(json_path)],
                capture_output=True, text=True, check=True,
            )
            after_rows, _, _ = ums.read_existing_workbook(str(xlsx_path))
            self.assertEqual(len(after_rows), 1)
            self.assertEqual(after_rows[0]["player_name"], "Kaylane Vieira")
            self.assertEqual(after_rows[0]["move_type"], "INTL_TRANSFER")


if __name__ == "__main__":
    unittest.main()
