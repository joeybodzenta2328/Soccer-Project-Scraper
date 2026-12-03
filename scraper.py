"""
NCAA Women's Soccer 2-Hop Match Graph Scraper
---------------------------------------------
Crawls match results starting at Ohio State (team_id=3025) on college-soccer.org:
- Auto-detects whether 2027 matches have started; otherwise stays on 2026
- Hop 0: Ohio State's matches
- Hop 1: All matches for every team Ohio State played
- Hop 2: All matches for every opponent's opponent (deduplicated by team_id)
- Refuses to overwrite `ncaa_data.json` if 0 or partial matches are returned
"""

import json
import os
import re
import time
from datetime import datetime, timezone
import requests
from bs4 import BeautifulSoup

BASE_URL = "https://college-soccer.org"
ROOT_TEAM_ID = "3025"  # Ohio State Buckeyes
PRIMARY_SEASON = "2026"
NEXT_SEASON = "2027"
REQUEST_DELAY_SEC = 0.25  # Polite delay between requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

MONTH_MAP = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sept": 9, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


def headers_with_referer():
    return dict(HEADERS)


def parse_cs_date(raw_date):
    """Converts '16 Aug 2026, 12:00' or '3 Sept 2026' into 'YYYY-MM-DD'."""
    match = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", raw_date)
    if not match:
        return None
    day, mon_str, year = int(match.group(1)), match.group(2), match.group(3)
    month = MONTH_MAP.get(mon_str) or MONTH_MAP.get(mon_str[:3])
    if not month:
        return None
    return f"{year}-{month:02d}-{day:02d}"


def _parse_matches_from_soup(soup, team_id, target_year):
    """Parses completed matches for `target_year` from semantic containers/links."""
    h1 = soup.find("h1")
    team_name = h1.get_text(" ", strip=True) if h1 else f"Team_{team_id}"
    team_name = re.sub(r"\s*20\d{2}\s+Women's Soccer.*$", "", team_name, flags=re.I).strip()

    matches = []
    seen_keys = set()

    # Scan any row-like container (tr, li, div, a) that contains a target_year date and a score
    for el in soup.find_all(["tr", "li", "div", "a"]):
        # Skip huge wrapper containers that hold multiple games
        if len(el.find_all("a", href=re.compile(r"/teams/\d+"))) > 2:
            continue

        row_text = el.get_text(" ", strip=True)
        if target_year not in row_text or len(row_text) > 350:
            continue

        iso_date = parse_cs_date(row_text)
        if not iso_date or not iso_date.startswith(target_year):
            continue

        # Match "W 1–0", "L 0–1", "D 0–0" (en-dash or hyphen)
        res_match = re.search(r"\b([WLDT])\s+(\d+)\s*[-–]\s*(\d+)\b", row_text)
        if not res_match:
            continue

        # Find opponent link (/teams/<id>) that isn't the current team
        opp_id = None
        opp_name = None
        for a in el.find_all("a", href=re.compile(r"/teams/\d+")):
            id_m = re.search(r"/teams/(\d+)", a["href"])
            if id_m and id_m.group(1) != str(team_id):
                opp_id = id_m.group(1)
                opp_name = re.sub(r"^#\d+\s+", "", a.get_text(" ", strip=True)).strip()
                break

        if not opp_name:
            continue

        dedup_key = (iso_date, opp_id or opp_name)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        if re.search(r"\b(at|Away|@)\b", row_text):
            venue = "Away"
        elif re.search(r"\b(vs|Home)\b", row_text):
            venue = "Home"
        else:
            venue = "Neutral"

        raw_res, s1, s2 = res_match.group(1), int(res_match.group(2)), int(res_match.group(3))
        result = "T" if raw_res in ("D", "T") else raw_res

        matches.append({
            "date": iso_date,
            "team_id": str(team_id),
            "team": team_name,
            "opponent_id": opp_id,
            "opponent": opp_name,
            "venue": venue,
            "result": result,
            "team_score": s1,
            "opp_score": s2,
        })

    return team_name, matches


def fetch_team_schedule(team_id, target_year):
    """
    Fetches a team's schedule for `target_year`. Tries the default URL first,
    then falls back to `?gender=WOMEN&season={target_year}` if needed.
    """
    urls = [
        f"{BASE_URL}/teams/{team_id}/matches?gender=WOMEN",
        f"{BASE_URL}/teams/{team_id}/matches?gender=WOMEN&season={target_year}",
    ]
    team_name = f"Team_{team_id}"
    for url in urls:
        resp = requests.get(url, headers=headers_with_referer(), timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        team_name, matches = _parse_matches_from_soup(soup, team_id, target_year)
        if matches:
            return team_name, matches
    return team_name, []


def detect_active_season(root_id):
    """
    Switches to 2027 once at least 1 completed 2027 match is posted for Ohio State;
    otherwise stays locked on 2026.
    """
    _, next_matches = fetch_team_schedule(root_id, NEXT_SEASON)
    if len(next_matches) >= 1:
        print(f"Detected {len(next_matches)} completed {NEXT_SEASON} matches — switching to {NEXT_SEASON}.")
        return NEXT_SEASON
    print(f"No {NEXT_SEASON} matches live yet — staying on {PRIMARY_SEASON} season.")
    return PRIMARY_SEASON


def crawl_two_hops(root_id, target_year):
    """
    Crawls Hop 0 (root), Hop 1 (opponents), and Hop 2 (opponents' opponents).
    Deduplicates teams by team_id so each team's schedule is fetched once.
    """
    teams_cache = {}  # team_id -> {"team_name": str, "hop": int, "matches": list}

    def get_or_fetch(tid, hop_level):
        if tid in teams_cache:
            return teams_cache[tid]["matches"]
        try:
            name, team_matches = fetch_team_schedule(tid, target_year)
            teams_cache[tid] = {
                "team_id": tid,
                "team_name": name,
                "hop": hop_level,
                "match_count": len(team_matches),
                "matches": team_matches,
            }
            print(f"[Hop {hop_level}] Fetched {name} (ID {tid}): {len(team_matches)} matches")
            time.sleep(REQUEST_DELAY_SEC)
            return team_matches
        except Exception as e:
            print(f"[Hop {hop_level}] Failed ID {tid}: {e}")
            teams_cache[tid] = {
                "team_id": tid,
                "team_name": f"Unknown_{tid}",
                "hop": hop_level,
                "match_count": 0,
                "matches": [],
            }
            return []

    # Hop 0: Ohio State
    osu_matches = get_or_fetch(root_id, hop_level=0)
    hop1_ids = sorted({m["opponent_id"] for m in osu_matches if m["opponent_id"]})
    print(f"Discovered {len(hop1_ids)} unique Hop-1 opponents.")

    # Hop 1: OSU Opponents
    hop2_ids = set()
    for opp_id in hop1_ids:
        opp_matches = get_or_fetch(opp_id, hop_level=1)
        for m in opp_matches:
            if m["opponent_id"] and m["opponent_id"] not in teams_cache:
                hop2_ids.add(m["opponent_id"])

    print(f"Discovered {len(hop2_ids)} unique Hop-2 opponents' opponents.")

    # Hop 2: Opponents' Opponents
    for oop_id in sorted(hop2_ids):
        get_or_fetch(oop_id, hop_level=2)

    return teams_cache


def main():
    active_season = detect_active_season(ROOT_TEAM_ID)
    teams_data = crawl_two_hops(ROOT_TEAM_ID, active_season)
    total_matches = sum(t["match_count"] for t in teams_data.values())
    osu_matches = teams_data.get(ROOT_TEAM_ID, {}).get("matches", [])

    # Guardrail 1: never overwrite existing ncaa_data.json with an empty scrape
    if len(osu_matches) == 0 or total_matches == 0:
        print(
            f"Guardrail triggered: 0 matches parsed for {active_season}. "
            "Preserving existing `ncaa_data.json` untouched."
        )
        return

    # Guardrail 2: never downgrade a fuller 2026 dataset already saved on disk
    if active_season == PRIMARY_SEASON and os.path.exists("ncaa_data.json"):
        try:
            with open("ncaa_data.json", "r", encoding="utf-8") as f:
                existing = json.load(f)
            existing_rows = existing.get("metadata", {}).get("total_team_match_rows", 0)
            if total_matches < existing_rows:
                print(
                    f"Guardrail triggered: scraped {total_matches} rows vs {existing_rows} already saved "
                    f"for {PRIMARY_SEASON}. Keeping existing `ncaa_data.json`."
                )
                return
        except Exception:
            pass

    payload = {
        "metadata": {
            "last_updated": datetime.now(timezone.utc).isoformat(),
            "source": f"{BASE_URL}/teams/{ROOT_TEAM_ID}/matches?gender=WOMEN",
            "season": int(active_season),
            "root_team_id": ROOT_TEAM_ID,
            "total_teams_scraped": len(teams_data),
            "total_team_match_rows": total_matches,
        },
        "osu_matches": osu_matches,
        "teams": teams_data,
    }

    with open("ncaa_data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    print(
        f"Done: Saved {len(teams_data)} teams and {total_matches} total match rows "
        f"({active_season}) to `ncaa_data.json`."
    )


if __name__ == "__main__":
    main()
