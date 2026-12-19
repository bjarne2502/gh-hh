import unittest
from datetime import datetime

from ground_matches import (
    BERLIN, address_key, audit_grounds, inspect, inspect_many, match_ground, parse_detail, parse_plan, supported_category, validate_aliases,
)

NOW = datetime(2026, 12, 19, 18, 30, tzinfo=BERLIN)


def entry(date, match_id, status=""):
    return f"""<tr class="row-headline visible-small"><td>{date} Uhr | Testliga</td></tr>
      <tr class="row-competition"><td>Testliga</td></tr>
      <tr><td><div class="club-name">Test A</div></td><td><div class="club-name">Test B</div></td>
      <td>{status}</td><td class="column-detail"><a href="https://www.fussball.de/spiel/test/-/spiel/{match_id}">Spiel</a></td></tr>"""


def team(*rows, category="Herren"):
    return (f'<html><div class="stage-profile-content"><p class="subline">{category} | Test</p></div>'
            '<div id="id-team-matchplan-table"><table><tbody>' + "".join(rows)
            + '</tbody></table></div></html>').encode()


def detail(name="Testplatz", address="Teststr. 12, 22529 Hamburg", surface="Kunstrasenplatz"):
    return (f'<div class="stage-header"><a class="competition">Testliga</a>'
            f'<a class="location">{surface}, {name}, {address}</a></div>').encode()


def ground(gid, name, address="Teststraße 12, 22529 Hamburg", **extra):
    return {"id": gid, "n": name, "url": "https://example.test", "det": {"adr": address}, **extra}


class PrototypeTests(unittest.TestCase):
    def test_plan_filters(self):
        plan = team(
            entry("19.12.2026 - 17:00", "OLD"),
            entry("20.12.2026 - 13:00", "SAME"),
            entry("20.12.2026 - 13:00", "SAME"),
            entry("21.12.2026 - 15:00", "CANCEL", "Absetzung"),
            entry("22.12.2026 - **", "TBD"),
            entry("23.12.2026 - 15:00", "OK"),
        )
        self.assertEqual([x["id"] for x in parse_plan(plan, NOW)], ["SAME", "OK"])

    def test_categories(self):
        for name in ("Herren", "Frauen", " herren ", "FRAUEN", "A-Junioren", "A-Juniorinnen", "U19"):
            self.assertTrue(supported_category(name))
        for name in ("B-Junioren", "Herren Ü40",
                     "Herren Ü32", "Frauen Ü35", "Alte Herren", "Senioren", "Ü50"):
            self.assertFalse(supported_category(name))
            with self.assertRaises(ValueError):
                parse_plan(team(category=name), NOW)

    def test_address(self):
        self.assertEqual(address_key("Teststr. 12, 22529 Hamburg"), address_key("Teststraße 12 - Ort, 22529 Hamburg-Nord"))
        self.assertNotEqual(address_key("Teststr. 12, 22529 Hamburg"), address_key("Teststr. 12, 22528 Hamburg"))

    def test_exact_name(self):
        v = parse_detail(detail())
        g = [ground("1", "Testplatz"), ground("2", "Testplatz 2"), ground("3", "Testplatz", ab=1)]
        self.assertEqual(match_ground(v, g)["ground_id"], "1")
        self.assertEqual(match_ground(parse_detail(detail("Testplatz 3")), g)["status"], "needs_review")
        self.assertEqual(match_ground(parse_detail(detail(address="Teststr. 13, 22529 Hamburg")), g)["status"], "no_address_match")

    def test_missing_venue(self):
        self.assertEqual(parse_detail(b'<div class="stage-header"></div>')["status"], "no_venue")

    def test_report_bound_and_errors(self):
        plan = team(*(entry(f"{d:02d}.12.2026 - 13:00", f"M{d}") for d in range(20, 28)))
        def read(f):
            if f["id"] == "M20":
                return b'<div class="stage-header"></div>'
            return detail()
        report = inspect(plan, NOW, [ground("1", "Testplatz")], read, 4)
        self.assertFalse(report["complete"])
        self.assertEqual(report["checked"], 4)
        self.assertEqual(len(report["grounds"]["1"]), 3)
        self.assertEqual(report["review"][0]["assignment"]["status"], "no_venue")

    def test_missing_house_number_and_street_conflicts(self):
        grounds = [ground("1", "Testplatz", address="Teststraße, 22529 Hamburg"),
                   ground("2", "Testplatz 2", address="Teststraße 12, 22529 Hamburg"),
                   ground("3", "Testplatz", address="Teststraße 12, 22528 Hamburg"),
                   ground("4", "Testplatz", address="Otherstraße 12, 22529 Hamburg")]
        self.assertEqual(match_ground(parse_detail(detail()), grounds)["ground_id"], "1")
        self.assertEqual(address_key("Wilsonstraße 74 a-b, 22045 Hamburg"), ("wilsonstrasse", "74ab", "22045"))
        self.assertEqual(len(audit_grounds(grounds)["without_house_number"]), 1)

    def test_normalized_name_and_surface(self):
        grounds = [ground("1", "Sportanlage Testplatz Platz 2", ug="Kunstrasen"),
                   ground("2", "Sportanlage Testplatz Platz 1", ug="Naturrasen")]
        v = parse_detail(detail("Testplatz Pl. 2"))
        self.assertEqual(match_ground(v, grounds)["ground_id"], "1")
        self.assertEqual(match_ground(parse_detail(detail("Testplatz Pl. 2", surface="Rasenplatz")), grounds)["status"], "needs_review")
        self.assertEqual(match_ground(parse_detail(detail("Testplatz")), grounds)["status"], "needs_review")

    def test_confirmed_alias_and_conflicts(self):
        grounds = [ground("1", "Testplatz"), ground("2", "Testplatz 2")]
        item = {"name": "Testplatz 1", "address": "Teststr. 12, 22529 Hamburg", "ground_id": "1"}
        v = parse_detail(detail("Testplatz 1"))
        self.assertEqual(match_ground(v, grounds)["status"], "needs_review")
        aliases = validate_aliases({"version": 1, "aliases": [item]}, grounds)
        self.assertEqual(match_ground(v, grounds, aliases)["method"], "confirmed_alias")
        with self.assertRaises(ValueError):
            validate_aliases({"version": 1, "aliases": [item, {**item, "ground_id": "2"}]}, grounds)
        with self.assertRaises(ValueError):
            validate_aliases({"version": 1, "aliases": [{**item, "address": "Otherstr. 12, 22529 Hamburg"}]}, grounds)

    def test_confirmed_address_variant_is_specific(self):
        grounds=[ground("1","Teststadion",ug="Hybridrasen"),ground("2","Teststadion Platz 2",ug="Kunstrasen")]
        item={"name":"Teststadion","address":"Andere Straße 9, 22529 Hamburg","ground_id":"1",
              "confirmed_address_variant":True,"confirmed_grass_variant":True}
        aliases=validate_aliases({"version":1,"aliases":[item]},grounds)
        v=parse_detail(detail("Teststadion",item["address"],"Rasenplatz"))
        self.assertEqual(match_ground(v,grounds,aliases)["ground_id"],"1")
        self.assertEqual(match_ground(v,grounds,aliases)["method"],"confirmed_address_variant")
        self.assertNotEqual(match_ground({**v,"surface":"Kunstrasenplatz"},grounds,aliases)["status"],"matched")
        self.assertNotEqual(match_ground({**v,"name":"Teststadion Platz 2"},grounds,aliases)["status"],"matched")
        self.assertNotEqual(match_ground({**v,"address":"Andere Straße 10, 22529 Hamburg"},grounds,aliases)["status"],"matched")
        for bad in ({**item,"address":"Andere Straße 9, 22528 Hamburg"},
                    {**item,"name":"Unbekannt"}, {**item,"confirmed_address_variant":False}):
            with self.assertRaises(ValueError):
                validate_aliases({"version":1,"aliases":[bad]},grounds)
        with self.assertRaises(ValueError):
            validate_aliases({"version":1,"aliases":[item]},grounds+[ground("3","Teststadion")])

    def test_reviewed_address_and_name_variant_pins_exact_pitch(self):
        grounds=[ground("1","Sportpark Testplatz",ug="Kunstrasen"),
                 ground("2","Sportpark Testplatz Platz 2",ug="Kunstrasen")]
        item={"name":"Teststraße Platz 2","address":"Andere Straße 9, 22529 Hamburg","ground_id":"2",
              "confirmed_address_variant":True,"source_surface":"kunstrasen",
              "reviewed_target":{"name":grounds[1]["n"],"address":grounds[1]["det"]["adr"]}}
        aliases=validate_aliases({"version":1,"aliases":[item]},grounds)
        v=parse_detail(detail(item["name"],item["address"],"Kunstrasenplatz"))
        self.assertEqual(match_ground(v,grounds,aliases)["ground_id"],"2")
        for diff in ({"name":"Teststraße Platz 1"},{"address":"Andere Straße 10, 22529 Hamburg"},
                     {"surface":"Rasenplatz"},{"surface":"Halle"},{"surface":""}):
            self.assertNotEqual(match_ground({**v,**diff},grounds,aliases)["status"],"matched")
        for bad in ({**item,"reviewed_target":None},{**item,"name":"Teststraße Platz 1"},
                    {**item,"name":"Teststraße"},{**item,"source_surface":"naturrasen"},
                    {**item,"source_surface":None},{**item,"address":"Andere Straße 9, 22528 Hamburg"},
                    {**item,"ground_id":"1"},{**item,"confirmed_address_variant":False}):
            with self.assertRaises(ValueError):
                validate_aliases({"version":1,"aliases":[bad]},grounds)
        with self.assertRaises(ValueError):
            validate_aliases({"version":1,"aliases":[item]},grounds+[
                ground("3",item["name"],address=item["address"],ug="Kunstrasen")])
        main={**item,"name":"Teststraße Platz 1","ground_id":"1",
              "reviewed_target":{"name":grounds[0]["n"],"address":grounds[0]["det"]["adr"]}}
        self.assertEqual(match_ground({**v,"name":main["name"]},grounds,
            validate_aliases({"version":1,"aliases":[main]},grounds))["ground_id"],"1")

    def test_mixed_club_plan(self):
        def row(mid, category):
            return entry("20.12.2026 - 13:00", mid).replace("| Testliga", f"| {category} | Testliga")
        rows=[row("MEN","Herren"),row("WOMEN","Frauen"),row("YOUTH","A-Junioren"),
              row("OLD","Herren Ü40"),row("SENIOR","Senioren")]
        # Explicit lower youth/senior participants in a friendly listed as Herren are excluded too.
        rows.extend([row("MIXED","Herren").replace("Test B","Test 1.A-Jun. (J1)"),
                     row("LOWERMIX","Herren").replace("Test B","Test U17"),
                     row("OLDMIX","Herren").replace("Test B","Test Ü40"),
                     row("U23","Herren").replace("Test B","Test U23")])
        plan=('<div id="id-club-matchplan-table"><table><tbody>' + ''.join(rows) + '</tbody></table></div>').encode()
        excluded={}
        self.assertEqual([x["id"] for x in parse_plan(plan, NOW, excluded)], ["MEN","WOMEN","YOUTH","MIXED","U23"])
        self.assertEqual(excluded["LOWERMIX"],"excluded_age_group")
        self.assertEqual(excluded["OLDMIX"],"excluded_age_group")

    def test_multiple_plans_deduplicate_and_limit_per_ground(self):
        rows = [entry(f"{d:02d}.12.2026 - 13:00", f"M{d}") for d in range(20, 28)]
        p1, p2 = team(*rows[:6]), team(*rows[3:])
        report = inspect_many([p1, p2], NOW, [ground("1", "Testplatz")], lambda _: detail())
        self.assertEqual(report["eligible_in_list"], 8)
        self.assertEqual(report["matched"], 8)
        self.assertEqual([x["id"] for x in report["grounds"]["1"]], [f"M{d}" for d in range(20, 25)])
        self.assertFalse(report["complete"])

    def test_conflicting_snapshots(self):
        p1 = team(entry("20.12.2026 - 13:00", "M"))
        p2 = team(entry("21.12.2026 - 13:00", "M"))
        report = inspect_many([p1, p2], NOW, [ground("1", "Testplatz")], lambda _: detail())
        self.assertEqual(report["matched"], 0)
        self.assertEqual(report["review"][0]["assignment"]["status"], "conflicting_kickoff")

    def test_conflicting_cancellation(self):
        p1 = team(entry("20.12.2026 - 13:00", "M"))
        p2 = team(entry("20.12.2026 - 13:00", "M", "Absetzung"))
        report = inspect_many([p1, p2], NOW, [ground("1", "Testplatz")], lambda _: detail())
        self.assertEqual(report["matched"], 0)
        self.assertEqual(report["review"][0]["assignment"]["status"], "conflicting_status")


if __name__ == "__main__":
    unittest.main()
