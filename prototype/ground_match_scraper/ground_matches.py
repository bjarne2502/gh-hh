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
    street_address = address[:postal.start()].strip(" ,")
    # Keep hyphenated street names but remove a separated district suffix.
    street_address = re.split(r"\s+-\s+", street_address, maxsplit=1)[0].strip()
    house = re.fullmatch(r"(.+?)\s+(\d+\s*[a-zA-Z]?(?:\s*[-/]\s*(?:\d+\s*[a-zA-Z]?|[a-zA-Z]))?)", street_address)
    if house:
        return norm(house.group(1)), norm(house.group(2)), postal.group(1)
    if street_address:
        return norm(street_address), "", postal.group(1)
    return None


def compatible_address(a, b) -> bool:
    # A missing house number is not a contradictory address. Different
    # known house numbers never match automatically.
    return bool(a and b and a[0] == b[0] and a[2] == b[2] and
                (not a[1] or not b[1] or a[1] == b[1]))


def name_key(value: str) -> str:
    value = clean(value.lower())
    value = re.sub(r"^(?:bezirks)?(?:sportanlage|sportplatz|sportzentrum|sportcentrum|sportpark)\s+", "", value)
    value = re.sub(r"\bpl\.\s*(\d+)\b", r"platz \1", value)
    return norm(value)


def surface_key(value: str) -> str:
    value = norm(value)
    if "kunstrasen" in value:
        return "kunstrasen"
    if "hybridrasen" in value:
        return "hybridrasen"
    if value in ("rasen", "rasenplatz", "naturrasen", "naturrasenplatz"):
        return "naturrasen"
    if value in ("asche", "aschenplatz", "hartplatz", "tenne", "tennenplatz"):
        return "asche"
    return ""


def active_grounds(grounds: list[dict]) -> list[dict]:
    return [g for g in grounds if not g.get("ab") and g.get("url")]


def audit_grounds(grounds: list[dict]) -> dict:
    by_street = defaultdict(list)
    by_address = defaultdict(list)
    unknown_number = []
    unparsed = []
    for g in active_grounds(grounds):
        key = address_key((g.get("det") or {}).get("adr", ""))
        if not key:
            unparsed.append(g["id"])
            continue
        by_street[(key[0], key[2])].append(g["id"])
        if key[1]:
            by_address[key].append(g["id"])
        else:
            unknown_number.append(g["id"])
    return {"active": len(active_grounds(grounds)), "unparsed": unparsed,
            "without_house_number": unknown_number, "shared_full_addresses": 
            [v for v in by_address.values() if len(v) > 1],
            "shared_streets": [v for v in by_street.values() if len(v) > 1]}


def supported_category(value: str) -> bool:
    # Regular adult teams and A-Junioren/A-Juniorinnen (U19 age class).
    return clean(value).casefold() in {"herren", "frauen", "a-junioren", "a-juniorinnen", "u19"}


# The old entry of a rescheduled fixture keeps the match ID and shows the new
# date and time instead of a result. The new date has its own entry.
MOVED = re.compile(r"\b\d{2}\.\d{2}\.\d{4}\s+\d{1,2}:\d{2}\b")
U19_COMPETITION = re.compile(
    r"bundesliga|nachwuchsliga|regionalliga|oberliga|landesliga|dfb-pokal", re.I)


def relevant_competition(category: str, competition: str) -> bool:
    """Adults: every competition. U19: only from Landesliga upwards."""
    if clean(category).casefold() in {"herren", "frauen"}:
        return True
    return bool(U19_COMPETITION.search(competition or ""))


EXCLUDED_TEAM_NAME = re.compile(
    r"(?<!\w)(?:[b-g]\s*[-.]\s*(?:jun(?:ior(?:en|innen)?|\.)?|jgd\.?|jugend)"
    r"|u\s*-?\s*(?:1[0-7]|[5-9])|ü\s*-?\s*\d{2}"
    r"|alt[-\s]*senior(?:en|innen)|senior(?:en|innen)|alte\s+herren)(?!\w)", re.I
)


def excluded_team_name(value: str) -> bool:
    # Only explicit age-group markers, not inferred age from an ambiguous team name.
    return bool(EXCLUDED_TEAM_NAME.search(clean(value)))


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


def parse_plan(source: bytes, now: datetime, exclusions: dict | None = None) -> list[dict]:
    doc = html.fromstring(source, parser=html.HTMLParser(encoding="utf-8"))
    categories = doc.xpath(f'//div[{by_class("stage-profile-content")}]/p[{by_class("subline")}][1]')
    category = text(categories[0]).split("|")[0].strip() if categories else ""
    table = doc.xpath('//*[@id="id-team-matchplan-table"]//tbody')
    club = False
    if not table:
        table = doc.xpath('//*[@id="id-club-matchplan-table"]//tbody')
        club = bool(table)
    if not table:
        raise ValueError("Spielplantabelle nicht gefunden; leere/neu gestaltete Seite?")
    if not club and not supported_category(category):
        raise ValueError(f"Mannschaftsart nicht unterstützt oder nicht erkennbar: {category!r}")
    pending = None
    found = {}
    exclusions = exclusions if exclusions is not None else {}
    for row in table[0].xpath("./tr"):
        classes = row.get("class", "").split()
        if "row-headline" in classes:
            headline = text(row)
            match = DATE.search(headline)
            segments = headline.split("|")
            row_category = segments[1].strip() if club and len(segments) >= 3 else category
            competition = segments[-1].strip() if len(segments) > 1 else ""
            pending = None
            if supported_category(row_category):
                kickoff = datetime.strptime(" ".join(match.groups()), "%d.%m.%Y %H:%M").replace(tzinfo=BERLIN) if match else None
                pending = {"kickoff": kickoff, "competition": competition,
                           "category": row_category, "label": headline}
        elif "row-competition" in classes and pending:
            pending["label"] += " " + text(row)
        elif pending:
            links = row.xpath(f'.//td[{by_class("column-detail")}]/a/@href')
            clubs = row.xpath(f'.//div[{by_class("club-name")}]')
            if not links:
                continue
            current = pending
            pending = None
            try:
                mid = match_id(links[0])
            except ValueError:
                continue
            if MOVED.search(text(row)):
                # Superseded date: ignore only this entry, not the match ID.
                continue
            kickoff = current["kickoff"]
            if CANCELLED.search(current["label"] + " " + text(row)):
                exclusions[mid] = "cancelled_or_changed"
                continue
            if not kickoff or kickoff <= now:
                exclusions[mid] = "past_or_missing_kickoff"
                continue
            if len(clubs) != 2:
                exclusions[mid] = "missing_teams"
                continue
            home,away = text(clubs[0]), text(clubs[1])
            if excluded_team_name(home) or excluded_team_name(away):
                exclusions[mid] = "excluded_age_group"
                continue
            if not relevant_competition(current["category"], current["competition"]):
                exclusions[mid] = "excluded_competition"
                continue
            found[mid] = {"id": mid, "kickoff": kickoff.isoformat(), "home": home,
                          "away": away, "category": current["category"],
                          "competition": current["competition"], "url": links[0]}
    return sorted(found.values(), key=lambda row: row["kickoff"])


def parse_detail(source: bytes) -> dict:
    doc = html.fromstring(source, parser=html.HTMLParser(encoding="utf-8"))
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


_ROMAN_PITCH = {s: i for i, s in enumerate(
    ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"), 1)}


def numbered_pitch(name, address):
    """Recognize only a final, separate pitch number, keeping the facility."""
    label = clean(name).upper()
    m = re.fullmatch(r"(.+?)(?:\s+(?:PLATZ|PL\.)\s*|\s*/\s*|\s+)([1-9][0-9]?|[IVX]+)", label)
    if not m:
        return None
    base, number = m.groups()
    ordinal = int(number) if number.isdigit() else _ROMAN_PITCH.get(number)
    stem = name_key(base)
    if not ordinal or not stem or stem in ("platz", "sportplatz", "rasen", "kunstrasen"):
        return None
    # A street plus its own house number is not a numbered pitch.
    if stem == address[0] and number.isdigit() and label == base + " " + number and (
            not address[1] or re.match(r"^\d+", address[1]).group() == number):
        return None
    return stem, ordinal


def validate_aliases(data: dict, grounds: list[dict]) -> dict:
    if data.get("version") != 1 or not isinstance(data.get("aliases"), list):
        raise ValueError("Aliasdatei braucht version: 1 und aliases-Liste")
    active = {g["id"]: g for g in active_grounds(grounds)}
    result = {}
    for alias in data["aliases"]:
        if not isinstance(alias, dict) or not all(isinstance(alias.get(k), str) and alias[k].strip()
                                                  for k in ("name", "address", "ground_id")):
            raise ValueError("Alias braucht name, address und ground_id")
        key = address_key(alias["address"])
        ground = active.get(alias["ground_id"])
        if not key or not ground:
            raise ValueError(f"Unbekannter Ground oder unlesbare Adresse: {alias}")
        own = address_key((ground.get("det") or {}).get("adr", ""))
        address_variant = alias.get("confirmed_address_variant", False)
        grass_variant = alias.get("confirmed_grass_variant", False)
        reviewed_target = alias.get("reviewed_target")
        source_surface = alias.get("source_surface")
        if not isinstance(address_variant, bool) or not isinstance(grass_variant, bool):
            raise ValueError("Alias-Ausnahmen müssen explizit boolesch sein")
        if source_surface is not None and (
            not isinstance(source_surface,str) or not source_surface or
            surface_key(source_surface)!=source_surface or
            source_surface != surface_key(ground.get("ug") or "")
        ):
            raise ValueError("Alias benötigt eine exakt übereinstimmende bekannte Oberfläche")
        if reviewed_target is not None:
            # Manually corroborated differently named venues: both ends are
            # pinned to a single ground ID, exact current name/address and
            # recognized surface. This is not a fuzzy address fallback.
            if (not isinstance(reviewed_target,dict) or
                reviewed_target.get("name") != ground["n"] or
                reviewed_target.get("address") != (ground.get("det") or {}).get("adr","") or
                not own or own[2]!=key[2] or not source_surface or grass_variant):
                raise ValueError("Explizit geprüfte Spielstätte widerspricht dem Ground")
            # A numbered source must not identify a different numbered target.
            # Number 1 may be the explicitly reviewed, unnumbered main pitch.
            def pitch_num(name):
                m=re.search(r"(?:\bplatz\s*|\bpl\.\s*|\bkunstrasen\s*|\brasen\s*|\s)([0-9]{1,2})\b",name,re.I)
                return int(m.group(1)) if m else None
            src_num,dst_num=pitch_num(alias["name"]),pitch_num(ground["n"])
            # Direction is an explicit part of the reviewed pitch identity.
            direction = re.search(r"/(oben|unten)$", alias["name"], re.I)
            if direction and dst_num is None and src_num is not None:
                if (src_num != {"oben": 1, "unten": 2}[direction[1].lower()] or
                        not ground["n"].lower().endswith(" - " + direction[1].lower())):
                    raise ValueError("Widersprüchliche Platzlage")
                dst_num = src_num
            # A facility may number a pitch that the ground list names on its own
            # (no number there). Only with an explicit individual confirmation.
            if alias.get("confirmed_pitch_number") is True and dst_num is None:
                src_num = None
            if ((src_num is not None and dst_num is not None and src_num!=dst_num) or
                (src_num is not None and dst_num is None and src_num!=1) or
                (src_num is None and dst_num is not None)):
                raise ValueError("Explizit geprüfte Platznummer widerspricht dem Ground")
            # Never override another exact existing venue identity.
            if any(g["id"]!=ground["id"] and
                   name_key(g["n"])==name_key(alias["name"]) and
                   compatible_address(address_key((g.get("det") or {}).get("adr","")),key)
                   for g in active.values()):
                raise ValueError("Geprüfter Alias kollidiert mit einem anderen Ground")
        elif address_variant or grass_variant:
            # Without individually pinned proof: alternative entrance only for
            # the same, uniquely named facility in the same postcode.
            same_name = [g for g in active.values() if
                         name_key(g["n"]) == name_key(alias["name"]) and
                         (address_key((g.get("det") or {}).get("adr", "")) or ("","",""))[2]==key[2]]
            if not own or own[2]!=key[2] or len(same_name)!=1 or same_name[0]["id"]!=ground["id"]:
                raise ValueError(f"Adressvariante ist nicht eindeutig: {alias}")
        if not compatible_address(key, own) and not address_variant:
            raise ValueError(f"Alias widerspricht Groundadresse: {alias}")
        if grass_variant and surface_key(ground.get("ug") or "")!="hybridrasen":
            raise ValueError("Rasen-Variante nur für bestätigten Hybridrasen zulässig")
        source_key = (norm(alias["name"]), key)
        mapping = {"ground_id":ground["id"],"address_variant":address_variant,"grass_variant":grass_variant}
        pitch = numbered_pitch(alias["name"], key)
        if pitch:
            mapping["pitch"] = pitch
        if source_surface is not None:
            mapping["source_surface"]=source_surface
        if source_key in result and result[source_key] != mapping:
            raise ValueError(f"Widersprüchliche Aliasse: {alias}")
        result[source_key] = mapping
    return result


def match_ground(venue: dict, grounds: list[dict], aliases: dict | None = None) -> dict:
    key = address_key(venue.get("address", ""))
    if not key:
        return {"status": "unrecognized_address"}
    active = active_grounds(grounds)
    candidates = [g for g in active if compatible_address(address_key((g.get("det") or {}).get("adr", "")), key)]

    def surface_compatible(g):
        a, b = surface_key(venue.get("surface") or ""), surface_key(g.get("ug") or "")
        return not a or not b or a == b

    def result(g, method):
        return {"status": "matched", "ground_id": g["id"], "ground_name": g["n"], "method": method}

    # Exact, private, individually reviewed alias first, including an explicit
    # alternate street entrance of a uniquely named venue. Never generalize
    # to other venues or accept a different postal code/pitch name.
    entry = (aliases or {}).get((norm(venue.get("name","")), key))
    if entry:
        if isinstance(entry,str):
            entry={"ground_id":entry,"address_variant":False,"grass_variant":False}
        alias_id=entry["ground_id"]
        chosen = [g for g in (active if entry.get("address_variant") else candidates) if g["id"] == alias_id]
        if len(chosen)==1:
            g=chosen[0]
            source_surface,ground_surface=surface_key(venue.get("surface") or ""),surface_key(g.get("ug") or "")
            compatible=surface_compatible(g)
            if entry.get("address_variant"):
                compatible=bool(source_surface and ground_surface and compatible)
            if entry.get("grass_variant") and source_surface=="naturrasen" and ground_surface=="hybridrasen":
                compatible=True
            if entry.get("source_surface"):
                compatible=bool(compatible and source_surface==entry["source_surface"]==ground_surface)
            if compatible:
                return result(g,"confirmed_address_variant" if entry.get("address_variant") else "confirmed_alias")
            if g not in candidates:
                candidates.append(g)
        reason = "alias_surface_or_address_conflict"
    else:
        # Only extend explicitly numbered identities. Keep all competing
        # IDs until uniqueness is known, including reviewed source labels.
        pitch = numbered_pitch(venue.get("name", ""), key)
        surface = surface_key(venue.get("surface") or "")
        if pitch and surface:
            ids = {g["id"] for g in candidates
                   if address_key(g["det"]["adr"]) == key and
                   numbered_pitch(g["n"], key) == pitch}
            for (_, address), mapping in (aliases or {}).items():
                if address == key and isinstance(mapping, dict) and mapping.get("pitch") == pitch:
                    ids.add(mapping["ground_id"])
            if len(ids) == 1:
                selected = next((g for g in active if g["id"] in ids), None)
                if selected and surface_key(selected.get("ug") or "") == surface:
                    return result(selected, "numbered_pitch")
            if len(ids) > 1:
                return {"status": "needs_review", "reason": "conflicting_pitch_numbers",
                        "candidates": [{"id": gid} for gid in sorted(ids)]}
        if not candidates:
            return {"status": "no_address_match"}
        exact = [g for g in candidates if norm(g["n"]) == norm(venue["name"])]
        if len(exact) == 1 and surface_compatible(exact[0]):
            return result(exact[0], "exact_name_address")
        # Strip only generic facility prefixes and normalize explicit 'Pl.'.
        # Do not infer that an unnumbered pitch is Platz 1; keep numbers intact.
        equivalent = [g for g in candidates if name_key(g["n"]) == name_key(venue["name"])]
        if len(equivalent) == 1 and surface_compatible(equivalent[0]):
            return result(equivalent[0], "normalized_name_address")
        reason = "ambiguous_or_different_name"
        if exact and not any(surface_compatible(g) for g in exact):
            reason = "surface_conflict"

    return {"status": "needs_review", "reason": reason, "alias_template":
            {"name": venue["name"], "address": venue["address"], "ground_id": ""},
            "candidates": [{"id": g["id"], "name": g["n"], "surface": g.get("ug"),
                            "address": (g.get("det") or {}).get("adr", ""),
                            "surface_compatible": surface_compatible(g)} for g in candidates]}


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


def inspect_many(plans: list[bytes], now: datetime, grounds: list[dict],
                 detail_reader, limit: int | None = None, aliases: dict | None = None) -> dict:
    # One match often appears in both teams' schedules. A conflict in dates
    # between snapshots is not resolvable by guessing which one is newer.
    unique = {}
    conflicts = {}
    plan_errors = []
    exclusions = {}
    for i, plan in enumerate(plans, 1):
        try:
            rows = parse_plan(plan, now, exclusions)
        except ValueError as err:
            plan_errors.append({"plan": i, "reason": str(err)})
            continue
        for row in rows:
            mid = row["id"]
            old = unique.get(mid)
            if old and (old["kickoff"] != row["kickoff"]):
                conflicts[mid] = {"id": mid, "variants": [old, row],
                                  "assignment": {"status": "conflicting_kickoff"}}
            elif not old:
                unique[mid] = row
    for mid, reason in exclusions.items():
        if mid in unique:
            conflicts[mid] = {"id": mid, "variants": [unique[mid]],
                              "assignment": {"status": "conflicting_status", "reason": reason}}
    fixtures = sorted([row for mid, row in unique.items() if mid not in conflicts],
                      key=lambda row: row["kickoff"])
    grouped = defaultdict(list)
    review = list(conflicts.values())
    checked = 0
    for fixture in fixtures[:limit]:
        checked += 1
        try:
            venue = parse_detail(detail_reader(fixture))
            if venue["status"] == "venue_found":
                assignment = match_ground(venue, grounds, aliases)
            else:
                assignment = {"status": venue["status"]}
            result = {**fixture, "venue": venue, "assignment": assignment}
            if assignment["status"] == "matched":
                grouped[assignment["ground_id"]].append(result)
            else:
                review.append(result)
        except FileNotFoundError:
            review.append({**fixture, "assignment": {"status": "missing_detail"}})
        except (OSError, ValueError) as err:
            review.append({**fixture, "assignment": {"status": "detail_error", "reason": str(err)}})
    return {"schema_version": 1, "checked_at": now.isoformat(), "complete": False,
            "plans": len(plans), "plan_errors": plan_errors, "eligible_in_list": len(unique),
            "checked": checked, "matched": sum(map(len, grouped.values())),
            "grounds": {gid: sorted(rows, key=lambda x: x["kickoff"])[:5] for gid, rows in grouped.items()},
            "review": review, "ground_audit": audit_grounds(grounds)}


def inspect(plan: bytes, now: datetime, grounds: list[dict], detail_reader, limit: int) -> dict:
    return inspect_many([plan], now, grounds, detail_reader, limit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--team-url", help="One public team page, manual private test only")
    source.add_argument("--plan-html", type=Path, action="append", help="Local team/club HTML; repeat for multiple plans")
    parser.add_argument("--details-dir", type=Path, help="Local detail HTML files named <match-id>.html")
    parser.add_argument("--grounds", required=True, type=Path, help="User's private grounds JSON")
    parser.add_argument("--limit", type=int, choices=range(1, 6), help="Max 5 details per online test; optional sample limit offline")
    parser.add_argument("--aliases", type=Path, help="Private JSON mapping confirmed source venue names to ground IDs")
    parser.add_argument("--now", help="Override ISO test time (Europe/Berlin if naive)")
    parser.add_argument("--output", type=Path, required=True, help="Local private JSON report")
    args = parser.parse_args()
    grounds = json.loads(args.grounds.read_text(encoding="utf-8"))["grounds"]
    aliases = validate_aliases(json.loads(args.aliases.read_text(encoding="utf-8")), grounds) if args.aliases else {}
    now = datetime.fromisoformat(args.now) if args.now else datetime.now(BERLIN)
    if now.tzinfo is None:
        now = now.replace(tzinfo=BERLIN)
    if args.plan_html:
        if not args.details_dir:
            parser.error("--plan-html benötigt --details-dir")
        plans = [p.read_bytes() for p in args.plan_html]
        reader = lambda f: (args.details_dir / (f["id"] + ".html")).read_bytes()
    else:
        fetcher = LimitedFetcher()
        plans = [fetcher.get(args.team_url, "mannschaft")]
        reader = lambda f: fetcher.get(f["url"], "spiel")
    output = inspect_many(plans, now, grounds, reader, args.limit if args.plan_html else (args.limit or 4), aliases)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{output['checked']} Stichproben, {output['matched']} zugeordnet, "
          f"{len(output['review'])} zur Prüfung. {args.output}")


if __name__ == "__main__":
    main()
