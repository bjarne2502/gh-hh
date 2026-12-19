"""Small, manually started feasibility test; not a bulk or production crawler."""
from __future__ import annotations

import argparse
import json
import re
import time
import unicodedata
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from lxml import html
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
HOSTS = {"fussball.de", "www.fussball.de"}
DATE = re.compile(r"(\d{2}\.\d{2}\.\d{4})\s*-\s*(\d{2}:\d{2})\s*Uhr")
CANCELLED = re.compile(r"\b(?:abgesagt|ausgefallen|spielausfall|annulliert|abgesetzt|absetzung|storniert|verlegt)\b", re.I)


def by_class(name: str) -> str:
    return f'contains(concat(" ", normalize-space(@class), " "), " {name} ")'


def clean(value: str) -> str:
    return " ".join(value.replace("\u200b", "").split())


def text(node) -> str:
    return clean(" ".join(node.itertext()))


def norm(value: str) -> str:
    value = value.lower().replace("ß", "ss").replace("str.", "strasse")
    value = unicodedata.normalize("NFKD", value)
    return "".join(c for c in value if c.isalnum())


def address_key(address: str) -> tuple[str, str, str] | None:
    postal = re.search(r"\b(\d{5})\b", address)
    if not postal:
        return None
    # Address before postcode, e.g. "Lokstedter Steindamm 87 - Hoheluft".
    street_address = address[:postal.start()].split(",")[-2:] if "," in address[:postal.start()] else [address[:postal.start()]]
    street_address = next((s.strip() for s in reversed(street_address) if re.search(r"\d", s)), "")
    house = re.match(r"(.+?)\s+(\d+\s*[a-zA-Z]?(?:[-/]\d+)?)\b", street_address)
    if not house:
        return None
    return norm(house.group(1)), norm(house.group(2)), postal.group(1)


def supported_category(value: str) -> bool:
    v = clean(value).lower()
    return bool(re.match(r"^(herren|frauen|senior(?:en|innen)?|alt[- ]?senior(?:en|innen)?|a[- ]junior(?:en|innen)?|ü\d+)", v))


def check_url(url: str, kind: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc.lower() not in HOSTS or not parsed.path.startswith(f"/{kind}/"):
        raise ValueError(f"Keine zulässige öffentliche FUSSBALL.DE-{kind}-Adresse: {url}")
    return url


def match_id(url: str) -> str:
    check_url(url, "spiel")
    m = re.search(r"/-/spiel/([A-Za-z0-9]+)(?:/|$)", urlparse(url).path)
    if not m:
        raise ValueError("Spiel-ID fehlt")
    return m.group(1)


def parse_plan(source: bytes, now: datetime) -> list[dict]:
    doc = html.fromstring(source)
    categories = doc.xpath(f'//div[{by_class("stage-profile-content")}]/p[{by_class("subline")}][1]')
    category = text(categories[0]).split("|")[0].strip() if categories else ""
    if not supported_category(category):
        raise ValueError(f"Mannschaftsart nicht unterstützt oder nicht erkennbar: {category!r}")
    table = doc.xpath('//*[@id="id-team-matchplan-table"]//tbody')
    if not table:
        raise ValueError("Spielplantabelle nicht gefunden; leere/neu gestaltete Seite?")
    pending = None
    found = {}
    for row in table[0].xpath("./tr"):
        classes = row.get("class", "").split()
        if "row-headline" in classes:
            headline = text(row)
            match = DATE.search(headline)
            pending = None
            if match:
                kickoff = datetime.strptime(" ".join(match.groups()), "%d.%m.%Y %H:%M").replace(tzinfo=BERLIN)
                competition = headline.split("|", 1)[-1].strip()
                pending = (kickoff, competition, headline)
        elif "row-competition" in classes and pending:
            if CANCELLED.search(text(row)):
                pending = None
        elif pending:
            links = row.xpath(f'.//td[{by_class("column-detail")}]/a/@href')
            clubs = row.xpath(f'.//div[{by_class("club-name")}]')
            if not links or len(clubs) != 2:
                continue
            kickoff, competition, headline = pending
            pending = None
            if kickoff <= now or CANCELLED.search(headline + " " + text(row)):
                continue
            try:
                mid = match_id(links[0])
            except ValueError:
                continue
            found[mid] = {"id": mid, "kickoff": kickoff.isoformat(), "home": text(clubs[0]),
                          "away": text(clubs[1]), "category": category,
                          "competition": competition, "url": links[0]}
    return sorted(found.values(), key=lambda row: row["kickoff"])


def parse_detail(source: bytes) -> dict:
    doc = html.fromstring(source)
    stage = doc.xpath(f'//div[{by_class("stage-header")}]')
    if not stage:
        raise ValueError("Spielkopf fehlt")
    status = doc.xpath(f'//div[{by_class("stage-content")}]//*[contains(@class,"status")]')
    if CANCELLED.search(" ".join(text(x) for x in stage + status)):
        return {"status": "cancelled"}
    locations = stage[0].xpath(f'.//a[{by_class("location")}]')
    if not locations:
        return {"status": "no_venue"}
    location = text(locations[0])
    parts = [s.strip() for s in location.split(",")]
    if len(parts) < 4:
        return {"status": "unrecognized_venue", "venue": location}
    competition = stage[0].xpath(f'.//a[{by_class("competition")}]')
    return {"status": "venue_found", "venue": location, "surface": parts[0],
            "name": ", ".join(parts[1:-2]), "address": ", ".join(parts[-2:]),
            "competition": text(competition[0]) if competition else ""}


def match_ground(venue: dict, grounds: list[dict]) -> dict:
    key = address_key(venue.get("address", ""))
    if not key:
        return {"status": "unrecognized_address"}
    candidates = [g for g in grounds if not g.get("ab") and g.get("url") and
                  address_key((g.get("det") or {}).get("adr", "")) == key]
    # Same address is insufficient for multi-pitch facilities. Never pick by
    # proximity or by home club; require a unique name AND address for now.
    exact = [g for g in candidates if norm(g["n"]) == norm(venue["name"])]
    if len(exact) == 1:
        return {"status": "matched", "ground_id": exact[0]["id"], "ground_name": exact[0]["n"]}
    if not candidates:
        return {"status": "no_address_match"}
    return {"status": "needs_review", "candidates": [{"id": g["id"], "name": g["n"]} for g in candidates]}


class LimitedFetcher:
    def __init__(self):
        self.last = 0.0

    def get(self, url: str, kind: str) -> bytes:
        check_url(url, kind)
        time.sleep(max(0, 1.5 - (time.monotonic() - self.last)))
        request = Request(url, headers={"User-Agent": "GH-HH private feasibility test/0.1"})
        try:
            with urlopen(request, timeout=20) as response:
                check_url(response.geturl(), kind)
                if response.headers.get_content_type() != "text/html":
                    raise ValueError("HTML erwartet")
                result = response.read(2_000_001)
        except HTTPError as err:
            if err.code in (401, 403, 429):
                raise RuntimeError(f"Zugriff/Ratenlimit ({err.code}); Test gestoppt") from err
            raise
        finally:
            self.last = time.monotonic()
        if len(result) > 2_000_000:
            raise ValueError("HTML überschreitet Testlimit")
        return result


def inspect(plan: bytes, now: datetime, grounds: list[dict], detail_reader, limit: int) -> dict:
    fixtures = parse_plan(plan, now)
    grouped = defaultdict(list)
    review = []
    for fixture in fixtures[:limit]:
        try:
            venue = parse_detail(detail_reader(fixture))
            if venue["status"] == "venue_found":
                assignment = match_ground(venue, grounds)
            else:
                assignment = {"status": venue["status"]}
            result = {**fixture, "venue": venue, "assignment": assignment}
            if assignment["status"] == "matched":
                grouped[assignment["ground_id"]].append(result)
            else:
                review.append(result)
        except (OSError, ValueError) as err:
            review.append({**fixture, "assignment": {"status": "detail_error", "reason": str(err)}})
    return {"checked_at": now.isoformat(), "complete": False,
            "eligible_in_list": len(fixtures), "checked": min(len(fixtures), limit),
            "grounds": {gid: sorted(rows, key=lambda x: x["kickoff"])[:5] for gid, rows in grouped.items()},
            "review": review}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--team-url", help="One public team page, manual private test only")
    source.add_argument("--plan-html", type=Path, help="Local team HTML")
    parser.add_argument("--details-dir", type=Path, help="Local detail HTML files named <match-id>.html")
    parser.add_argument("--grounds", required=True, type=Path, help="User's private grounds JSON")
    parser.add_argument("--limit", type=int, default=4, choices=range(1, 6), help="Max 5 details per test")
    parser.add_argument("--now", help="Override ISO test time (Europe/Berlin if naive)")
    parser.add_argument("--output", type=Path, required=True, help="Local private JSON report")
    args = parser.parse_args()
    grounds = json.loads(args.grounds.read_text(encoding="utf-8"))["grounds"]
    now = datetime.fromisoformat(args.now) if args.now else datetime.now(BERLIN)
    if now.tzinfo is None:
        now = now.replace(tzinfo=BERLIN)
    if args.plan_html:
        if not args.details_dir:
            parser.error("--plan-html benötigt --details-dir")
        plan = args.plan_html.read_bytes()
        reader = lambda f: (args.details_dir / (f["id"] + ".html")).read_bytes()
    else:
        fetcher = LimitedFetcher()
        plan = fetcher.get(args.team_url, "mannschaft")
        reader = lambda f: fetcher.get(f["url"], "spiel")
    output = inspect(plan, now, grounds, reader, args.limit)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{output['checked']} Stichproben, {sum(map(len, output['grounds'].values()))} zugeordnet, "
          f"{len(output['review'])} zur Prüfung. {args.output}")


if __name__ == "__main__":
    main()
