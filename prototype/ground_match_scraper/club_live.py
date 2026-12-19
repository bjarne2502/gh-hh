"""Bounded private lookup using the club's visible schedule and venue filter.

Disabled at deployment until an appropriate data-use authorization is configured.
No bulk jobs, no background refresh, no requests for unconfigured grounds.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta
from urllib.parse import quote, urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError

from lxml import html
from ground_matches import (
    BERLIN, HOSTS, active_grounds, address_key, by_class, check_url, match_ground,
    match_id, parse_plan, supported_category, text, validate_aliases,
)

MAX_CLUBS = 2
MAX_CLUB_PAGES = 4
PAGE_SIZE = 10
HORIZON_DAYS = 63
DEADLINE_SECONDS = 45
MAX_TEAMS = 40
API_HOST = "https://www.fussball.de"
ID_PATTERN = re.compile(r"^[A-Za-z0-9]{10,40}$")
GROUND_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


class LookupError(Exception):
    pass


class StopLookup(LookupError):
    """The source or request budget requires stopping all further requests."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def club_id(url: str) -> str:
    check_url(url, "verein")
    m = re.search(r"/-/id/([A-Za-z0-9]{10,40})(?:/|$)", urlparse(url).path)
    if not m:
        raise ValueError("Vereins-ID fehlt")
    return m.group(1)


def validate_config(raw):
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ValueError("Ungültige private Ground-Konfiguration")
    grounds = raw.get("grounds")
    mappings = raw.get("club_urls")
    if not isinstance(grounds, list) or not isinstance(mappings, dict):
        raise ValueError("grounds und club_urls erforderlich")
    active = {g["id"]: g for g in active_grounds(grounds)}
    if len(active) != len(grounds):
        raise ValueError("Grounds müssen aktive, eindeutige IDs haben")
    for gid, urls in mappings.items():
        if gid not in active or not GROUND_PATTERN.fullmatch(gid) or not isinstance(urls, list) or not 1 <= len(urls) <= MAX_CLUBS:
            raise ValueError("Unzulässige Vereinszuordnung")
        if len(set(club_id(url) for url in urls)) != len(urls):
            raise ValueError("Doppelte Vereinszuordnung")
    aliases = validate_aliases(raw.get("venue_aliases", {"version":1,"aliases":[]}), grounds)
    return grounds, mappings, aliases


def discover_teams(club_html: bytes) -> list[str]:
    d = html.fromstring(club_html)
    roster = d.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," items ")]//h4/a[contains(@href,"/mannschaft/")]')
    if not roster:
        raise LookupError("Mannschaftsliste nicht erkannt")
    result = []
    for a in roster:
        category = text(a).split(" - ", 1)[0].strip()
        if not supported_category(category):
            continue
        try:
            url = check_url(a.get("href", ""), "mannschaft")
        except ValueError:
            continue
        match = re.search(r"/team-id/([A-Za-z0-9]{10,40})(?:/|$)", urlparse(url).path)
        if match and match.group(1) not in result:
            result.append(match.group(1))
    return result


def page_url(cid: str, teams: list[str], start: str, end: str, offset: int) -> str:
    if not ID_PATTERN.fullmatch(cid) or not teams or any(not ID_PATTERN.fullmatch(t) for t in teams):
        raise ValueError("Unzulässige Vereins-/Team-ID")
    if offset < 0 or offset % PAGE_SIZE:
        raise ValueError("Unzulässige Seitennummer")
    endpoint = "ajax.club.matchplan" if offset == 0 else "ajax.club.matchplan.loadmore"
    params = {"id":cid, "mime-type":"JSON", "mode":"PAGE", "show-filter":"false",
              "show-venues":"true", "datum-von":start, "datum-bis":end, "match-type":"-1",
              "team-id":",".join(teams), "max":str(PAGE_SIZE), "offset":str(offset)}
    if offset:
        params.pop("show-filter")
    path = "/".join(quote(k, safe="-") + "/" + quote(v, safe="-") for k,v in params.items())
    return f"{API_HOST}/{endpoint}/-/{path}"


def venue_from_text(location: str) -> dict:
    parts = [s.strip() for s in location.split(",")]
    if len(parts) < 4:
        return {"status":"unrecognized_venue","venue":location}
    return {"status":"venue_found","venue":location,"surface":parts[0],
            "name":", ".join(parts[1:-2]),"address":", ".join(parts[-2:])}


def parse_page(payload: bytes, now: datetime, teams: list[str], start: str, end: str, offset: int):
    result = json.loads(payload)
    if not isinstance(result, dict) or result.get("success") is not True:
        raise LookupError("Spielplan nicht verfügbar")
    verification = result.get("verification") or {}
    # Do not silently accept a response that has ignored the requested filters.
    # Both the initial result and public load-more response echo the filters.
    if not verification:
        raise LookupError("Spielplanfilter nicht bestätigt")
    if verification:
        expected = {"show-venues":"true","datum-von":start,"datum-bis":end,"match-type":"-1"}
        if any(str(verification.get(k, "")).lower() != v for k,v in expected.items()):
            raise LookupError("Spielplanfilter nicht bestätigt")
        if set(str(verification.get("team-id", "")).split(",")) != set(teams):
            raise LookupError("Mannschaftsfilter nicht bestätigt")
    fragment = result.get("html")
    if not isinstance(fragment, str):
        raise LookupError("Antwort enthält keinen Spielplan")
    if not fragment.strip() and result.get("final") is True:
        return [], {}, True
    doc = html.fromstring(fragment)
    if not doc.xpath('//*[@id="id-club-matchplan-table"]'):
        # The public 'Mehr laden' response contains only table rows.
        rows = doc.xpath("//tr")
        if not rows:
            raise LookupError("Spielplanzeilen nicht erkannt")
        from lxml import etree
        fragment = '<div id="id-club-matchplan-table"><table><tbody>' + "".join(
            etree.tostring(x,encoding="unicode",method="html") for x in rows) + '</tbody></table></div>'
        doc = html.fromstring(fragment)
    rows = doc.xpath('//*[@id="id-club-matchplan-table"]//tbody/tr')
    exclusions = {}
    fixtures = parse_plan(fragment.encode("utf-8"), now, exclusions)
    # row-venue follows the matching fixture row in the same table.
    current = None
    venues = {}
    for row in rows:
        classes = row.get("class", "").split()
        if "row-headline" in classes:
            current = None
        elif "row-venue" in classes and current:
            venues[current] = venue_from_text(text(row))
        else:
            links = row.xpath(f'.//td[{by_class("column-detail")}]/a/@href')
            if links:
                try:
                    current = match_id(links[0])
                except ValueError:
                    current = None
    for fixture in fixtures:
        fixture["venue"] = venues.get(fixture["id"], {"status":"no_venue"})
        # The venue is part of the list: never guess the field from the club.
    if result.get("final") is not True and not rows:
        raise LookupError("Leere unvollständige Spielplanantwort")
    last = result.get("lastIndex")
    if result.get("final") is not True and (not isinstance(last,int) or last < offset):
        raise LookupError("Seitennavigation ist nicht bestätigt")
    return fixtures, exclusions, result.get("final") is True


class ClubFetcher:
    def __init__(self):
        self.end = time.monotonic() + DEADLINE_SECONDS
        self.last = 0.0
        self.opener = build_opener(NoRedirect())

    def get(self, url: str) -> bytes:
        parsed = urlparse(url)
        if (parsed.scheme != "https" or parsed.netloc not in HOSTS or not
            (parsed.path.startswith("/verein/") or parsed.path.startswith("/ajax.club.matchplan/") or
             parsed.path.startswith("/ajax.club.matchplan.loadmore/"))):
            raise ValueError("Nicht zugelassene Quelladresse")
        delay = max(0, 1.5 - (time.monotonic() - self.last))
        if time.monotonic() + delay + 1 >= self.end:
            raise StopLookup("Zeitlimit erreicht")
        time.sleep(delay)
        timeout = min(7.0, max(1.0, self.end - time.monotonic()))
        try:
            request = Request(url, headers={"User-Agent":"GH-HH private match lookup/0.2"})
            with self.opener.open(request,timeout=timeout) as response:
                if response.geturl() != url:
                    raise StopLookup("Unerwartete Weiterleitung")
                data = response.read(2_000_001)
            if len(data) > 2_000_000:
                raise StopLookup("Antwortgrößenlimit erreicht")
            return data
        except HTTPError as err:
            if err.code in (401,403,429) or 300 <= err.code < 400:
                raise StopLookup("Quellzugriff nicht möglich; keine weiteren Abrufe") from err
            raise LookupError("Quellseite nicht erreichbar") from err
        except OSError as err:
            raise StopLookup("Quellabfrage fehlgeschlagen") from err
        finally:
            self.last = time.monotonic()


def lookup_ground(gid: str, config: dict, reader, now: datetime | None = None) -> dict:
    grounds, mappings, aliases = validate_config(config)
    if gid not in mappings:
        raise KeyError(gid)
    now = now or datetime.now(BERLIN)
    start, end = now.date().isoformat(), (now.date()+timedelta(days=HORIZON_DAYS)).isoformat()
    unique, excluded, conflicts = {}, {}, set()
    pages, missing_venues, clubs_searched, warnings = 0, 0, 0, []
    # In a winter break or after a venue change the answer can be incomplete.
    # Return the best confirmed partial result, never claim there are no games.
    for url in mappings[gid]:
        try:
            teams = discover_teams(reader(url))
            if not teams:
                warnings.append("Keine relevanten Mannschaften in einer Vereinsliste gefunden")
                continue
            if len(teams) > MAX_TEAMS:
                teams = teams[:MAX_TEAMS]
                warnings.append("Mannschaftslimit erreicht")
            clubs_searched += 1
            cid = club_id(url)
            for i in range(MAX_CLUB_PAGES):
                offset = PAGE_SIZE*i
                response = reader(page_url(cid, teams, start, end, offset))
                rows, exclusions, final = parse_page(response, now, teams, start, end, offset)
                pages += 1
                excluded.update(exclusions)
                for fixture in rows:
                    mid = fixture["id"]
                    old = unique.get(mid)
                    if old and old["kickoff"] != fixture["kickoff"]:
                        conflicts.add(mid)
                        continue
                    if old:
                        old_venue, new_venue = old["venue"], fixture["venue"]
                        if (old_venue["status"] == new_venue["status"] == "venue_found" and
                            old_venue["venue"] != new_venue["venue"]):
                            conflicts.add(mid)
                        elif old_venue["status"] != "venue_found" and new_venue["status"] == "venue_found":
                            unique[mid] = fixture
                    else:
                        unique[mid] = fixture
                if final:
                    break
            else:
                warnings.append("Seitenlimit erreicht; weitere Spiele möglich")
        except StopLookup as err:
            warnings.append(str(err))
            break
        except (LookupError,ValueError,TypeError):
            warnings.append("Eine Vereinsseite konnte nicht vollständig verarbeitet werden")
    selected, ambiguous = [], 0
    for mid, fixture in unique.items():
        if mid in conflicts or mid in excluded:
            continue
        venue = fixture["venue"]
        if venue["status"] != "venue_found":
            missing_venues += 1
            continue
        if venue.get("surface","").lower() in {"halle","hallenboden"}:
            continue
        assignment = match_ground(venue, grounds, aliases)
        if assignment["status"] == "matched" and assignment["ground_id"] == gid:
            selected.append({**fixture,"assignment":assignment})
        elif assignment["status"] == "needs_review" and any(c["id"] == gid for c in assignment["candidates"]):
            ambiguous += 1
    selected.sort(key=lambda f:f["kickoff"])
    if conflicts:
        warnings.append("Widersprüchliche Spielansetzungen zur Prüfung zurückgestellt")
    return {
        "schema_version":1,"checked_at":now.isoformat(),"complete":False,"mode":"live",
        "scope":"club","grounds":{gid:selected[:5]},"warnings":list(dict.fromkeys(warnings)),
        "coverage":{"clubs_configured":len(mappings[gid]),"clubs_searched":clubs_searched,
                    "pages":pages,"fixtures":len(unique),"missing_venues":missing_venues,
                    "ambiguous":ambiguous,"date_to":end}
    }
