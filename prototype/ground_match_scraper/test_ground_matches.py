import unittest
from datetime import datetime

from ground_matches import (
    BERLIN, address_key, inspect, match_ground, parse_detail, parse_plan, supported_category,
)

NOW = datetime(2026, 12, 19, 18, 30, tzinfo=BERLIN)


def entry(date, match_id, status=""):
    return f"""<tr class="row-headline visible-small"><td>{date} Uhr | Testliga</td></tr>
      <tr class="row-competition"><td>Testliga</td></tr>
      <tr><td><div class="club-name">Test A</div></td><td><div class="club-name">Test B</div></td>
      <td>{status}</td><td class="column-detail"><a href="https://www.fussball.de/spiel/test/-/spiel/{match_id}">Spiel</a></td></tr>"""


def team(*rows, category="A-Junioren"):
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
        for name in ("A-Junioren", "A-Juniorinnen", "Herren Ü40", "Frauen"):
            self.assertTrue(supported_category(name))
        self.assertFalse(supported_category("B-Junioren"))
        with self.assertRaises(ValueError):
            parse_plan(team(category="C-Juniorinnen"), NOW)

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


if __name__ == "__main__":
    unittest.main()
