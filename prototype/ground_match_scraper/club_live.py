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
    match_id, parse_plan, parse_detail, supported_category, excluded_team_name, CANCELLED,
    MOVED, relevant_competition,
    text, validate_aliases, clean, norm, name_key,
)

MAX_CLUB_PAGES = 4
PAGE_SIZE = 50
MAX_RESULTS = 10
MAX_RETURNED = 25
HORIZON_DAYS = 63
DEADLINE_SECONDS = 45
MAX_TEAMS = 40
MAX_CUP_WINDOWS = 5
CUP_WINDOW_DAYS = 14
MAX_CUP_DETAILS = 6
CUP_CATEGORIES = "1,3,4,5"
CALENDAR_PATH = re.compile(r"/matchkalender/-/plz/[0-9]{5}/datum-von/[0-9]{4}-[0-9]{2}-[0-9]{2}/datum-bis/[0-9]{4}-[0-9]{2}-[0-9]{2}/wettkampftyp/8/mannschaftsart/1,3,4,5")
DETAIL_PATH = re.compile(r"/spiel/[^/]+/-/spiel/[A-Za-z0-9]{10,40}")
API_HOST = "https://www.fussball.de"
ID_PATTERN = re.compile(r"^[A-Za-z0-9]{10,40}$")
GROUND_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
# Old public club pages without teams -> page that carries the current teams.
MOVED_CLUBS = {
    "00NSUALRNO000000VTVG0001VV4PSBJF": "agagbhh-hamburg/-/id/02Q59SUVTC000000VS5489B8VSMHOE6K",
}
# Clubs that no longer exist (confirmed by the owner, December 2026): not searched.
RETIRED_CLUBS = {"Inter Eidelstedt 2010", "Egypt Sport Club 2020 Hamburg"}
VERIFIED_CLUB_PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/-/id/[A-Za-z0-9]{10,40}")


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


def club_label(value: str) -> str:
    """Extract the base club label from the privately supplied team names."""
    value = clean(re.sub(r"^IM\s+UMBAU\s+", "", value, flags=re.I))
    if re.match(r"^(?:ehemals|zukünftig|früher|vormals)\b", value, re.I):
        return ""
    # Only remove recognized team suffixes, not club identifiers.
    pattern = r"(?:\s*[-–]\s*(?:Frauen|Herren|Junior(?:en|innen)|Senioren)|\s+(?:diverse|[IVX]{1,5}|U[ -]?\d{1,2}|Ü[ -]?\d{1,2}|[A-G]-Jugend|[A-G]-Jgd\.?|[A-G]-Junior(?:en|innen)))$"
    while True:
        base = re.sub(pattern, "", value, flags=re.I).strip()
        if base == value:
            break
        value = base
    if norm(value) in {"", "hamburg", "diverse", "unbekannt", "keinverein"}:
        return ""
    return value if len(value) <= 120 else ""


def club_terms(label: str) -> tuple[str, set[str]]:
    """Compare normalized spellings conservatively, without fuzzy guessing."""
    label = clean(re.sub(r"^IM\s+UMBAU\s+", "", label, flags=re.I))
    base = re.sub(r"\b(?:18|19|20)\d{2}\b", "", label)
    base = clean(base)
    # The published club name may omit a standalone Hamburg or a club prefix.
    short = re.sub(r"^(?:1\.\s*)?(?:FC|FFC|SC|SV|TSV|TV|TuS|VfL|VfB|FTSV|ASV|TSG|HTB)\s+", "", base, flags=re.I)
    short = re.sub(r"\s+Hamburg$", "", short, flags=re.I).strip()
    shorter = re.sub(r"\s+\d{2}$", "", short).strip()
    keys = {norm(x) for x in (label, base, short, shorter) if len(norm(x)) >= 3}
    return shorter or short or base or label, keys


def search_url(label: str) -> str:
    term, _ = club_terms(label)
    return API_HOST + "/suche/-/text/" + quote(term, safe="")


def resolve_club(source: bytes, label: str) -> str | None:
    """Accept only a unique matching Hamburg club in the public club list."""
    d = html.fromstring(source, parser=html.HTMLParser(encoding="utf-8"))
    _, keys = club_terms(label)
    found = {}
    exact = {}
    for a in d.xpath('//*[@id="clublist"]//a[contains(@href,"/verein/")]'):
        names = a.xpath(f'.//p[{by_class("name")}]')
        locations = a.xpath(f'.//p[{by_class("sub")}]')
        if not names or not locations or not re.fullmatch(r"\d{5}\s+Hamburg", text(locations[0]), re.I):
            continue
        _, other = club_terms(text(names[0]))
        if not (keys & other):
            continue
        url = a.get("href", "")
        try:
            cid = club_id(url)
        except ValueError:
            continue
        found[cid] = url
        if norm(text(names[0])) == norm(label):
            exact[cid] = url
    found = exact or found
    return next(iter(found.values())) if len(found) == 1 else None


def configured_ground(config, gid):
    return gid in config.get("club_urls", {}) or gid in config.get("club_candidates", {})

def validate_config(raw):
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ValueError("Ungültige private Ground-Konfiguration")
    if not isinstance(raw.get("cup_calendar_enabled", False), bool):
        raise ValueError("Ungültige Pokalsuche-Konfiguration")
    grounds = raw.get("grounds")
    mappings = raw.get("club_urls")
    if not isinstance(grounds, list) or not isinstance(mappings, dict):
        raise ValueError("grounds und club_urls erforderlich")
    active = {g["id"]: g for g in active_grounds(grounds)}
    if len(active) != len(grounds):
        raise ValueError("Grounds müssen aktive, eindeutige IDs haben")
    for gid, urls in mappings.items():
        if gid not in active or not GROUND_PATTERN.fullmatch(gid) or not isinstance(urls, list) or not urls:
            raise ValueError("Unzulässige Vereinszuordnung")
        if len(set(club_id(url) for url in urls)) != len(urls):
            raise ValueError("Doppelte Vereinszuordnung")
    candidates = raw.get("club_candidates", {})
    if not isinstance(candidates, dict):
        raise ValueError("Ungültige Vereinsnamen")
    for gid, labels in candidates.items():
        if gid not in active or not GROUND_PATTERN.fullmatch(gid) or not isinstance(labels, list):
            raise ValueError("Ungültige Vereinsnamenzuordnung")
        if any(not isinstance(label, str) or not club_label(label) or len(label) > 120 for label in labels):
            raise ValueError("Ungültiger Vereinsname")
    verified = raw.get("verified_club_paths", {})
    if not isinstance(verified, dict):
        raise ValueError("Ungültige bestätigte Vereinsseiten")
    configured_labels = {label for labels in candidates.values() for label in labels}
    for label, path in verified.items():
        if label not in configured_labels or not isinstance(path, str) or not VERIFIED_CLUB_PATH.fullmatch(path):
            raise ValueError("Unzulässige bestätigte Vereinsseite")
        club_id(API_HOST + "/verein/" + path)
    aliases = validate_aliases(raw.get("venue_aliases", {"version":1,"aliases":[]}), grounds)
    return grounds, mappings, aliases


def discover_teams(club_html: bytes) -> list[str]:
    d = html.fromstring(club_html)
    roster = d.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," items ")]//h4/a[contains(@href,"/mannschaft/")]')
    if not roster:
        # The club page itself counts "0 Teams": no team registered this season.
        if re.search(r"(?<![\d.])0\s*Teams\b", clean(d.text_content())):
            return []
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
    if (result.get("final") is True and doc.xpath('//*[@id="id-club-matchplan-table"]')
            and not doc.xpath('//a[contains(@href,"/spiel/")]')):
        # Confirmed filters, complete answer, table without fixtures: the club
        # simply has no games in this period.
        return [], {}, True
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


def cup_calendar_url(postal: str, start: str, end: str) -> str:
    first, last = datetime.fromisoformat(start).date(), datetime.fromisoformat(end).date()
    if (not re.fullmatch(r"[0-9]{5}", postal) or first.isoformat() != start or
        last.isoformat() != end or not 0 <= (last-first).days < CUP_WINDOW_DAYS):
        raise ValueError("Unzulässiger Matchkalender-Filter")
    return f"{API_HOST}/matchkalender/-/plz/{postal}/datum-von/{start}/datum-bis/{end}/wettkampftyp/8/mannschaftsart/{CUP_CATEGORIES}"


def parse_cup_calendar(source, postal, start, end, now):
    """Read only the exact-postcode cup results, with the public filter echoed."""
    d = html.fromstring(source, parser=html.HTMLParser(encoding="utf-8"))
    form = d.xpath('//*[@id="matchcalendar"]')
    if len(form) != 1:
        raise LookupError("Pokalkalender nicht erkannt")
    form = form[0]
    if (form.xpath('.//input[@name="plz"]/@value') != [postal] or
        form.xpath('.//input[@name="datum-von"]/@data-ng-init') != ["dt='"+start+"'"] or
        form.xpath('.//input[@name="datum-bis"]/@data-ng-init') != ["dt='"+end+"'"] or
        form.xpath('.//select[@name="wettkampftyp"]/option[@selected]/@value') != ["8"] or
        set(form.xpath('.//select[@name="mannschaftsart"]/option[@selected]/@value')) != set(CUP_CATEGORIES.split(","))):
        raise LookupError("Pokalkalender-Filter nicht bestätigt")
    tables = d.xpath(f'//*[@id="matchcaltable-{postal}"]//table/tbody')
    if not tables:
        empty = d.xpath('//*[@id="matchcaltable-"]//table')
        if len(empty)==1 and not empty[0].xpath('.//tbody/tr | .//a[contains(@href,"/-/spiel/")]'):
            return [], {}
        raise LookupError("Keine bestätigte PLZ-Ergebnistabelle")
    if len(tables)!=1:
        raise LookupError("Mehrdeutige PLZ-Ergebnistabelle")
    found, excluded = {}, {}
    for row in tables[0].xpath("./tr"):
        links = row.xpath(f'.//td[{by_class("column-detail")}]/a/@href')
        if not links:
            continue
        url = links[0]
        try:
            mid = match_id(url)
            parsed = urlparse(url)
            if not DETAIL_PATH.fullmatch(parsed.path) or parsed.query or parsed.fragment:
                continue
        except ValueError:
            continue
        cats = row.xpath(f'./td[{by_class("column-team")}]')
        dates = row.xpath(f'./td[{by_class("column-date")}]')
        comps = row.xpath(f'./td[{by_class("column-league")}]')
        clubs = row.xpath(f'.//div[{by_class("club-name")}]')
        if len(cats)!=1 or len(dates)!=1 or len(clubs)!=2 or not supported_category(text(cats[0])):
            continue
        if MOVED.search(text(row)):
            continue
        competition = text(comps[0]) if comps else "Pokal"
        if not relevant_competition(text(cats[0]), competition):
            continue
        if CANCELLED.search(text(row)):
            excluded[mid] = "cancelled_or_changed"
            continue
        stamp = re.search(r"(\d{2}\.\d{2}\.(?:\d{4}|\d{2}))\s*\|\s*(\d{1,2}:\d{2})",text(dates[0]))
        if not stamp:
            continue
        try:
            fmt = "%d.%m.%Y %H:%M" if len(stamp.group(1))==10 else "%d.%m.%y %H:%M"
            kickoff = datetime.strptime(" ".join(stamp.groups()),fmt).replace(tzinfo=BERLIN)
        except ValueError:
            continue
        if kickoff<=now or not start<=kickoff.date().isoformat()<=end:
            continue
        home,away = map(text,clubs)
        if not home or not away or excluded_team_name(home) or excluded_team_name(away):
            continue
        found[mid] = {"id":mid,"kickoff":kickoff.isoformat(),"home":home,"away":away,
                      "category":text(cats[0]),"competition":competition,"url":url}
    return sorted(found.values(),key=lambda x:x["kickoff"]), excluded


# Shared by all lookups of a warm instance: several grounds of one club need its
# pages only once, and the pause between source requests holds across lookups.
PAGE_CACHE_SECONDS = 30 * 60
MAX_CACHED_PAGES = 120
_pages = {}
_pace = {"last": 0.0}


class ClubFetcher:
    def __init__(self):
        self.end = time.monotonic() + DEADLINE_SECONDS
        self.opener = build_opener(NoRedirect())

    def get(self, url: str) -> bytes:
        parsed = urlparse(url)
        if (parsed.scheme != "https" or parsed.netloc not in HOSTS or not
            (parsed.path.startswith("/verein/") or parsed.path.startswith("/ajax.club.matchplan/") or
             parsed.path.startswith("/ajax.club.matchplan.loadmore/") or
             re.fullmatch(r"/suche/-/text/[^/]+", parsed.path) or
             (not parsed.query and not parsed.fragment and
              (CALENDAR_PATH.fullmatch(parsed.path) or DETAIL_PATH.fullmatch(parsed.path))))):
            raise ValueError("Nicht zugelassene Quelladresse")
        cached = _pages.get(url)
        if cached and time.monotonic() - cached[0] < PAGE_CACHE_SECONDS:
            return cached[1]
        delay = max(0, 1.5 - (time.monotonic() - _pace["last"]))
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
            _pages[url] = (time.monotonic(), data)
            while len(_pages) > MAX_CACHED_PAGES:
                del _pages[min(_pages, key=lambda k: _pages[k][0])]
            return data
        except HTTPError as err:
            if err.code in (401,403,429) or 300 <= err.code < 400:
                raise StopLookup("Quellzugriff nicht möglich; keine weiteren Abrufe") from err
            raise LookupError("Quellseite nicht erreichbar") from err
        except OSError as err:
            raise StopLookup("Quellabfrage fehlgeschlagen") from err
        finally:
            _pace["last"] = time.monotonic()


def lookup_ground(gid: str, config: dict, reader, now: datetime | None = None) -> dict:
    grounds, mappings, aliases = validate_config(config)
    if not configured_ground(config, gid):
        raise KeyError(gid)
    now = now or datetime.now(BERLIN)
    start, end = now.date().isoformat(), (now.date()+timedelta(days=HORIZON_DAYS)).isoformat()
    unique, excluded, conflicts = {}, {}, set()
    pages, clubs_searched, warnings = 0, 0, []
    diagnostics = []
    def diagnostic(stage, message, *, club=None, error=None, venue=None):
        # Only bounded, actionable metadata. Never include a token, headers,
        # request/response payload, traceback, match participants or raw exception.
        entry={"stage":stage,"message":message[:240]}
        if club:
            entry["club"]=club[:120]
        if error is not None:
            entry["reason"]=str(error)[:160] if isinstance(error,LookupError) else type(error).__name__
            cause=error.__cause__
            if isinstance(cause,HTTPError):
                entry["source_http_status"]=cause.code
        if venue:
            entry["venue"]={k:str(venue.get(k,""))[:180] for k in ("name","address","surface")}
        if len(diagnostics)<32 and entry not in diagnostics:
            diagnostics.append(entry)
    def warn(message, stage, **details):
        warnings.append(message)
        diagnostic(stage,message,**details)
    # In a winter break or after a venue change the answer can be incomplete.
    # Return the best confirmed partial result, never claim there are no games.
    urls = list(mappings.get(gid, []))
    labels = [x for x in config.get("club_candidates", {}).get(gid, []) if x not in RETIRED_CLUBS]
    verified = config.get("verified_club_paths", {})
    unresolved = []
    seen_ids = {club_id(url) for url in urls}
    for label in dict.fromkeys(labels):
        if label not in verified:
            unresolved.append(label)
            continue
        url = API_HOST + "/verein/" + verified[label]
        cid = club_id(url)
        if cid in MOVED_CLUBS:
            url = API_HOST + "/verein/" + MOVED_CLUBS[cid]
            cid = club_id(url)
        if cid not in seen_ids:
            seen_ids.add(cid)
            urls.append(url)
    searches = 0
    stopped = False
    for label in unresolved:
        searches += 1
        try:
            url = resolve_club(reader(search_url(label)), label)
            if url is None:
                warn("Verein nicht eindeutig auf FUSSBALL.DE gefunden: " + label,"club_search",club=label)
                continue
            cid = club_id(url)
            if cid not in seen_ids:
                seen_ids.add(cid)
                urls.append(url)
        except StopLookup as err:
            warn(str(err),"club_search",club=label,error=err)
            stopped = True
            break
        except (LookupError, ValueError, TypeError) as err:
            warn("Eine Vereinssuche konnte nicht verarbeitet werden","club_search",club=label,error=err)
    cups_enabled = config.get("cup_calendar_enabled", False)
    if not urls and not labels:
        warn("Keine Vereinszuordnung; nur Pokalsuche im Matchkalender." if cups_enabled else "Für diesen Ground sind keine Vereinsangaben hinterlegt. Eine gezielte Spielplansuche ist dort noch nicht möglich.","club_search")
    scanned = []
    def scan_plan(club_path, cid, teams, first, last):
        nonlocal pages
        for i in range(MAX_CLUB_PAGES):
            offset = PAGE_SIZE*i
            response = reader(page_url(cid, teams, first, last, offset))
            rows, exclusions, final = parse_page(response, now, teams, first, last, offset)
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
            warn("Seitenlimit erreicht; weitere Spiele möglich","club_plan",club=club_path)
    # Search only the selected ground's clubs; never initiate a bulk scan.
    for url in ([] if stopped else urls):
        club_path=urlparse(url).path.removeprefix("/verein/")
        stage="club_roster"
        try:
            teams = discover_teams(reader(url))
            if not teams:
                warn("Keine relevanten Mannschaften in einer Vereinsliste gefunden",stage,club=club_path)
                continue
            if len(teams) > MAX_TEAMS:
                teams = teams[:MAX_TEAMS]
                warn("Mannschaftslimit erreicht",stage,club=club_path)
            clubs_searched += 1
            cid = club_id(url)
            stage="club_plan"
            scanned.append((club_path, cid, teams))
            scan_plan(club_path, cid, teams, start, end)
        except StopLookup as err:
            warn(str(err),stage,club=club_path,error=err)
            stopped = True
            break
        except (LookupError,ValueError,TypeError) as err:
            warn("Eine Vereinsseite konnte nicht vollständig verarbeitet werden",stage,club=club_path,error=err)
    # Complement club schedules with exact-postcode cup fixtures, including neutral venues.
    cup_pages, cup_details, cup_date_to = 0, 0, None
    if cups_enabled and not stopped:
        ground = next(g for g in grounds if g["id"] == gid)
        address = address_key((ground.get("det") or {}).get("adr",""))
        postal = address[2] if address else None
        if not postal:
            warn("Keine eindeutige PLZ für den Pokalkalender","cup_calendar")
        else:
            for window in range(MAX_CUP_WINDOWS):
                first = now.date()+timedelta(days=window*CUP_WINDOW_DAYS)
                last = min(first+timedelta(days=CUP_WINDOW_DAYS-1),now.date()+timedelta(days=HORIZON_DAYS))
                if first>last:
                    break
                cup_stage="cup_calendar"
                try:
                    first_iso,last_iso = first.isoformat(),last.isoformat()
                    rows, skipped = parse_cup_calendar(reader(cup_calendar_url(postal,first_iso,last_iso)),postal,first_iso,last_iso,now)
                    cup_pages += 1
                    pages += 1
                    excluded.update(skipped)
                    limit = False
                    for fixture in rows:
                        mid = fixture["id"]
                        if mid in conflicts or mid in excluded:
                            continue
                        old = unique.get(mid)
                        if old and old["kickoff"] != fixture["kickoff"]:
                            conflicts.add(mid)
                            continue
                        if old and old["venue"]["status"]=="venue_found":
                            continue
                        if cup_details >= MAX_CUP_DETAILS:
                            warn("Pokaldetail-Limit erreicht; weitere Pokalspiele möglich","cup_detail")
                            limit = True
                            break
                        cup_details += 1
                        cup_stage="cup_detail"
                        try:
                            venue = parse_detail(reader(fixture["url"]))
                            if venue["status"]=="cancelled":
                                excluded[mid]="cancelled_or_changed"
                                continue
                            fixture["venue"] = venue
                            fixture["competition"] = venue.get("competition") or fixture["competition"]
                            unique[mid] = fixture
                        except StopLookup:
                            raise
                        except (LookupError,ValueError,TypeError) as err:
                            warn("Ein Pokalspiel konnte nicht vollständig geprüft werden","cup_detail",error=err)
                    if limit:
                        break
                    cup_date_to = last_iso
                    # Once enough verified fixtures fall within the scanned interval,
                    # later cup dates cannot change the shown results.
                    confirmed = sum(1 for mid,f in unique.items() if mid not in excluded and mid not in conflicts
                        and f["kickoff"][:10]<=last_iso and f["venue"]["status"]=="venue_found"
                        and f["venue"].get("surface","").lower() not in {"halle","hallenboden"}
                        and match_ground(f["venue"],grounds,aliases).get("ground_id")==gid)
                    if confirmed>=MAX_RESULTS:
                        break
                except StopLookup as err:
                    warn(str(err),cup_stage,error=err)
                    stopped = True
                    break
                except (LookupError,ValueError,TypeError) as err:
                    warn("Pokalkalender konnte nicht vollständig verarbeitet werden",cup_stage,error=err)
                    break
                    break
    selected_ground=next(g for g in grounds if g["id"]==gid)
    selected_address=address_key((selected_ground.get("det") or {}).get("adr",""))
    def select():
        selected, ambiguous, missing_venues = [], 0, 0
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
                diagnostic("venue_assignment","Spielstätte nicht eindeutig zugeordnet",venue=venue)
            elif assignment["status"]=="no_address_match" and selected_address:
                source_address=address_key(venue.get("address",""))
                if source_address and source_address[2]==selected_address[2] and (
                   source_address[0]==selected_address[0] or
                   name_key(venue.get("name",""))==name_key(selected_ground["n"])):
                    diagnostic("venue_assignment","Möglicher Prüffall: abweichende Adresse",venue=venue)
        return selected, ambiguous, missing_venues
    selected, ambiguous, missing_venues = select()
    # Rarely used grounds: nothing in the usual period, so read the same clubs'
    # schedules once more up to the end of the season (30 June).
    later = (now.date()+timedelta(days=HORIZON_DAYS+1)).isoformat()
    season_end = f"{now.year + (now.month >= 7)}-06-30"
    if not selected and not stopped and later <= season_end:
        complete = bool(scanned)
        for club_path, cid, teams in scanned:
            try:
                scan_plan(club_path, cid, teams, later, season_end)
            except StopLookup as err:
                warn(str(err),"club_plan",club=club_path,error=err)
                complete = False
                break
            except (LookupError,ValueError,TypeError) as err:
                warn("Eine Vereinsseite konnte nicht vollständig verarbeitet werden","club_plan",club=club_path,error=err)
                complete = False
        if complete:
            end = season_end
        selected, ambiguous, missing_venues = select()
    selected.sort(key=lambda f:f["kickoff"])
    if conflicts:
        warn("Widersprüchliche Spielansetzungen zur Prüfung zurückgestellt","match_conflict")
    return {
        "schema_version":1,"checked_at":now.isoformat(),"complete":False,"mode":"live",
        "scope":"club-and-cup" if cups_enabled else "club","grounds":{gid:selected[:MAX_RETURNED]},"warnings":list(dict.fromkeys(warnings)),
        "diagnostics":diagnostics,
        "coverage":{"clubs_configured":len(urls),"clubs_searched":clubs_searched,"club_searches":searches,
                    "pages":pages,"cup_pages":cup_pages,"cup_details":cup_details,"cup_date_to":cup_date_to,"fixtures":len(unique),"missing_venues":missing_venues,
                    "ambiguous":ambiguous,"date_to":end}
    }
