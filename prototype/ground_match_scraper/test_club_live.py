import io
import json
import unittest
from datetime import datetime
from unittest.mock import patch, Mock

from club_live import (BERLIN, LookupError, StopLookup, discover_teams, lookup_ground,
                       page_url, parse_page, validate_config, resolve_club, search_url, club_label, configured_ground, ClubFetcher, cup_calendar_url, parse_cup_calendar)
from build_live_config import make_config
from api import upcoming

NOW = datetime(2026,12,19,19,0,tzinfo=BERLIN)
CLUB = "https://www.fussball.de/verein/test/-/id/ABCDEFGHIJKLMNOPQRST"
TEAM = "ABCDEFGHIJKLMNOPQRST1"
TEAM2 = "ABCDEFGHIJKLMNOPQRST2"
START, END = "2026-12-19", "2027-02-20"

def roster(*teams):
    vals = "".join(f'<div class="item"><h4><a href="https://www.fussball.de/mannschaft/test/-/saison/2627/team-id/{tid}">{cat} - Test Team</a></h4></div>' for tid,cat in teams)
    return ('<div class="items">'+vals+'</div>').encode()

def row(n,day,venue="",category="Herren",status=""):
    return f'''<tr class="row-headline visible-small"><td>{day} Uhr | {category} | Testliga</td></tr>
      <tr class="row-competition"><td>Testliga</td></tr>
      <tr><td><div class="club-name">Test 1.Hr.</div></td><td><div class="club-name">Gast</div></td>
      <td>{status}</td><td class="column-detail"><a href="https://www.fussball.de/spiel/test/-/spiel/M{n}">Spiel</a></td></tr>
      {f'<tr class="row-venue"><td>{venue}</td></tr>' if venue else ''}'''

def page(rows,final=True,offset=0,teams=TEAM,wrap=True):
    fragment = '<div id="id-club-matchplan-table"><table><tbody>'+rows+'</tbody></table></div>' if wrap else rows
    return json.dumps({"success":True,"html":fragment,"lastIndex":offset+9,
      "final":final,"verification":{"datum-von":START,"datum-bis":END,"team-id":teams,
      "show-venues":"true","match-type":"-1"}},ensure_ascii=False).encode()

VENUE="Kunstrasenplatz, Testplatz, Teststraße 12, 22529 Hamburg"
GROUNDS={"grounds":[{"id":"ep1","n":"Testplatz","ug":"Kunstrasen","url":True,
                     "det":{"adr":"Teststr. 12, 22529 Hamburg"}},
                    {"id":"ep2","n":"Testplatz 2","ug":"Kunstrasen","url":True,
                     "det":{"adr":"Teststr. 12, 22529 Hamburg"}}]}

class ClubTests(unittest.TestCase):
    def test_discovery_age_categories(self):
        self.assertEqual(discover_teams(roster((TEAM,"Herren Ü40"),(TEAM2,"B-Junioren"))),[])
        self.assertEqual(discover_teams(roster((TEAM,"A-Juniorinnen"),(TEAM2,"Frauen"))),[TEAM,TEAM2])
        self.assertEqual(discover_teams(roster((TEAM,"Herren"),(TEAM2,"Frauen"))),[TEAM,TEAM2])
        with self.assertRaises(LookupError):
            discover_teams(b'<html>Unavailable</html>')

    def test_inline_venue_no_detail_request_needed(self):
        data=page(row(1,"20.12.2026 - 13:00",VENUE)+row(2,"21.12.2026 - 13:00",VENUE,"A-Junioren")+row(4,"22.12.2026 - 13:00",VENUE,"Herren Ü40")+
                  row(3,"22.12.2026 - 13:00",VENUE,status="Absetzung"))
        matches,excluded,final=parse_page(data,NOW,[TEAM],START,END,0)
        self.assertEqual(len(matches),2)
        self.assertEqual(matches[0]["home"],"Test 1.Hr.")
        self.assertEqual(matches[0]["venue"]["name"],"Testplatz")
        self.assertTrue(final)
        self.assertIn("M3",excluded)

    def test_filter_echo_required(self):
        with self.assertRaises(LookupError):
            parse_page(page(row(1,"20.12.2026 - 13:00",VENUE),teams=TEAM2),NOW,[TEAM],START,END,0)

    def test_pagination_fragment_and_max_five(self):
        rows1="".join(row(i,f"{19+i}.12.2026 - 13:00",VENUE) for i in range(1,5))
        rows2="".join(row(i,f"{19+i}.12.2026 - 13:00",VENUE) for i in range(4,8))
        cfg=make_config(GROUNDS,{"ep1":[CLUB]})
        requested=[]
        def read(url):
            requested.append(url)
            if url==CLUB:return roster((TEAM,"Herren"))
            if "/offset/0" in url:return page(rows1,False)
            if "/offset/10" in url:return page(rows2,True,10,wrap=False)
            self.fail(url)
        result=lookup_ground("ep1",cfg,read,NOW)
        self.assertEqual(len(requested),3)
        self.assertEqual(result["coverage"]["fixtures"],7)
        self.assertEqual([x["id"] for x in result["grounds"]["ep1"]],["M1","M2","M3","M4","M5"])
        self.assertFalse(result["complete"])

    def test_ambiguous_never_assigned(self):
        cfg=make_config(GROUNDS,{"ep1":[CLUB]})
        result=lookup_ground("ep1",cfg,lambda url:roster((TEAM,"Herren")) if url==CLUB else page(
            row(1,"20.12.2026 - 13:00",VENUE.replace("Testplatz,","Testplatz 1,"))),NOW)
        self.assertEqual(result["grounds"]["ep1"],[])
        self.assertEqual(result["coverage"]["ambiguous"],1)

    def test_diagnostics_scope_venue_details_and_never_change_assignment(self):
        cfg=make_config(GROUNDS,{"ep1":[CLUB]})
        rows=row(1,"20.12.2026 - 13:00",VENUE.replace("Testplatz,","Testplatz 1,"))
        rows+=row(2,"21.12.2026 - 13:00",VENUE.replace("12,","99,"))
        rows+=row(3,"22.12.2026 - 13:00",VENUE.replace("Teststraße","Fremdstraße").replace("22529","22528"))
        calls=[]
        def read(url):
            calls.append(url)
            return roster((TEAM,"Herren")) if url==CLUB else page(rows)
        result=lookup_ground("ep1",cfg,read,NOW)
        self.assertEqual(len(calls),2)
        self.assertFalse(result["grounds"]["ep1"])
        self.assertEqual(len(result["diagnostics"]),2)
        self.assertEqual({d["stage"] for d in result["diagnostics"]},{"venue_assignment"})
        self.assertEqual({d["venue"]["address"] for d in result["diagnostics"]},
                         {"Teststraße 12, 22529 Hamburg","Teststraße 99, 22529 Hamburg"})
        self.assertNotIn("Gast",json.dumps(result["diagnostics"]))

    def test_diagnostics_safe_http_cause_and_stage(self):
        from urllib.error import HTTPError
        cfg=make_config(GROUNDS,{"ep1":[CLUB]})
        def fail(_):
            try: raise HTTPError("https://example.test/?secret=TOKEN",403,"secret",{},None)
            except HTTPError as err: raise StopLookup("Quellzugriff nicht möglich") from err
        result=lookup_ground("ep1",cfg,fail,NOW)
        d=result["diagnostics"][0]
        self.assertEqual(d["stage"],"club_roster")
        self.assertEqual(d["source_http_status"],403)
        self.assertEqual(d["club"],"test/-/id/ABCDEFGHIJKLMNOPQRST")
        self.assertNotIn("TOKEN",json.dumps(d))

    def test_stop_and_unknown_mapping(self):
        cfg=make_config(GROUNDS,{"ep1":[CLUB]})
        def fail(_):raise StopLookup("Quellzugriff nicht möglich")
        result=lookup_ground("ep1",cfg,fail,NOW)
        self.assertEqual(result["coverage"]["pages"],0)
        self.assertEqual(len(result["warnings"]),1)
        with self.assertRaises(KeyError):
            lookup_ground("ep2",cfg,fail,NOW)

    def test_config_disallows_external_club(self):
        with self.assertRaises(ValueError):
            make_config(GROUNDS,{"ep1":["https://evil.test/verein/test/-/id/ABCDEFGHIJKLMNOPQRST"]})

class OnDemandTests(unittest.TestCase):
    def result(self, *rows):
        return ('<div id="clublist">'+''.join(
            f'<a href="{url}"><p class="name">{name}</p><p class="sub">{location}</p></a>'
            for url,name,location in rows)+'</div>').encode("utf-8")

    def test_exact_name_and_hamburg_only(self):
        second = CLUB.replace("ABCDEFGHIJKLMNOPQRST","ZYXWVUTSRQPONMLKJIHG")
        self.assertEqual(resolve_club(self.result((CLUB,"Test SV","22529 Hamburg"),
            (second,"Test SV","24103 Kiel")), "Test SV 1920"), CLUB)
        self.assertIsNone(resolve_club(self.result((CLUB,"Test SV","22529 Hamburg"),
            (second,"Test SV","22001 Hamburg")), "Test SV 1920"))

    def test_dynamic_lookup_only_selected_ground(self):
        data={"grounds":[{**GROUNDS["grounds"][0],"v":["Test SV 1920 II","Test SV 1920 - Frauen"]},
                         {**GROUNDS["grounds"][1],"v":["Fremder Verein"]}]}
        cfg=make_config(data,{},include_candidates=True)
        self.assertEqual(cfg["club_candidates"]["ep1"],["Test SV 1920"])
        requested=[]
        def read(url):
            requested.append(url)
            if url==search_url("Test SV 1920"):
                return self.result((CLUB,"Test SV","22529 Hamburg"))
            if url==CLUB:
                return roster((TEAM,"Herren"),(TEAM2,"A-Junioren"))
            return page(row(1,"20.12.2026 - 13:00",VENUE),teams=TEAM+","+TEAM2)
        res=lookup_ground("ep1",cfg,read,NOW)
        self.assertEqual(len(requested),3)
        self.assertEqual(res["coverage"]["club_searches"],1)
        self.assertEqual([x["id"] for x in res["grounds"]["ep1"]],["M1"])

    def test_verified_club_path_skips_name_search_and_deduplicates(self):
        data={"grounds":[{**GROUNDS["grounds"][0],"v":["Other SV","Test SV"]}]}
        cfg=make_config(data,{"ep1":[CLUB]},include_candidates=True)
        other=CLUB.replace("test/-/id/ABCDEFGHIJKLMNOPQRST","other/-/id/ZYXWVUTSRQPONMLKJIHG")
        cfg["verified_club_paths"]={"Test SV":CLUB.split("/verein/")[1],
                                    "Other SV":other.split("/verein/")[1]}
        calls=[]
        def read(url):
            calls.append(url)
            if url in (CLUB,other): return roster((TEAM,"Herren"))
            return page(row(1,"20.12.2026 - 13:00",VENUE))
        res=lookup_ground("ep1",cfg,read,NOW)
        self.assertEqual(len(calls),4)
        self.assertEqual(res["coverage"]["club_searches"],0)
        self.assertEqual(res["coverage"]["clubs_searched"],2)
        self.assertEqual(len(res["grounds"]["ep1"]),1)
        for bad in ("https://evil.example/verein/test/-/id/ABCDEFGHIJKLMNOPQRST",
                    "../other/-/id/ABCDEFGHIJKLMNOPQRST","test/-/id/ABCDEFGHIJKLMNOPQRST?x=1"):
            with self.assertRaises(ValueError):
                validate_config({**cfg,"verified_club_paths":{"Test SV":bad}})
        with self.assertRaises(ValueError):
            validate_config({**cfg,"verified_club_paths":{"Unconfigured SV":CLUB.split("/verein/")[1]}})

    def test_no_club_no_requests(self):
        cfg=make_config(GROUNDS,{},include_candidates=True)
        self.assertTrue(configured_ground(cfg,"ep1"))
        result=lookup_ground("ep1",cfg,lambda _:self.fail("Unexpected source request"),NOW)
        self.assertEqual(result["coverage"]["pages"],0)
        self.assertTrue(result["warnings"])

    def test_ambiguous_search_no_club_schedule(self):
        cfg=make_config({"grounds":[{**GROUNDS["grounds"][0],"v":["Test SV"]}]},{},include_candidates=True)
        calls=[]
        result=lookup_ground("ep1",cfg,lambda url:calls.append(url) or self.result(),NOW)
        self.assertEqual(calls,[search_url("Test SV")])
        self.assertEqual(result["coverage"]["pages"],0)

    def test_source_denial_stops_other_requests(self):
        cfg=make_config({"grounds":[{**GROUNDS["grounds"][0],"v":["Test SV","Other SV"]}]},{},include_candidates=True)
        calls=[]
        def read(url):
            calls.append(url)
            raise StopLookup("Quellzugriff nicht möglich")
        res=lookup_ground("ep1",cfg,read,NOW)
        self.assertEqual(len(calls),1)
        self.assertEqual(res["coverage"]["pages"],0)

    def test_external_search_rejected(self):
        with self.assertRaises(ValueError):
            ClubFetcher().get("https://evil.example/suche/-/text/Test")
        with self.assertRaises(ValueError):
            ClubFetcher().get("https://www.fussball.de/suche/-/text/Test/other")

def calendar(postal, start, end, rows=""):
    opts = "".join(f'<option value="{i}" selected="selected">{i}</option>' for i in [1,3,4,5])
    return (f'<div id="matchcalendar"><input name="plz" value="{postal}">'
            f'<input name="datum-von" data-ng-init="dt=&apos;{start}&apos;">'
            f'<input name="datum-bis" data-ng-init="dt=&apos;{end}&apos;">'
            '<select name="wettkampftyp"><option value="8" selected="selected">Pokale</option></select>'
            f'<select name="mannschaftsart">{opts}</select></div>'
            f'<div id="matchcaltable-{postal if rows else ""}"><table><tbody>{rows}</tbody></table></div>').encode()


CUP_ID = "ABCDEFGHIJKLMNOPQRST1234"
CUP_URL = f"https://www.fussball.de/spiel/test/-/spiel/{CUP_ID}"


def cup_row(category="A-Junioren", match_url=CUP_URL):
    return (f'<tr><td class="column-date"><span>So, 20.12.26 | </span>13:00</td>'
            f'<td class="column-team">{category}</td><td class="column-league">DFB-Pokal</td>'
            '<td class="column-club"><div class="club-name">Fremder Verein U19</div></td>'
            '<td class="column-club"><div class="club-name">Gast U19</div></td>'
            f'<td class="column-detail"><a href="{match_url}">Zum Spiel</a></td></tr>')


class CupTests(unittest.TestCase):
    def test_calendar_filters_exact_postcode_and_age(self):
        start,end = START,"2027-01-01"
        data = calendar("22529",start,end,cup_row()+cup_row("B-Junioren")+cup_row("Herren Ü40"))
        fixtures,excluded = parse_cup_calendar(data,"22529",start,end,NOW)
        self.assertEqual([x["id"] for x in fixtures],[CUP_ID])
        self.assertEqual(fixtures[0]["category"],"A-Junioren")
        self.assertFalse(excluded)
        with self.assertRaises(LookupError):
            parse_cup_calendar(data,"22528",start,end,NOW)
        with self.assertRaises(ValueError):
            cup_calendar_url("225",start,end)
        with self.assertRaises(ValueError):
            cup_calendar_url("22529",start,END)
        self.assertEqual(parse_cup_calendar(calendar("22529",start,end),"22529",start,end,NOW),([],{}))

    def test_neutral_cup_matches_only_confirmed_ground(self):
        cfg=make_config(GROUNDS,{},include_candidates=True,enable_cups=True)
        calls=[]
        def read(url):
            calls.append(url)
            if url==CUP_URL:
                return f'<div class="stage-header"><a class="competition">DFB-Pokal Junioren</a><a class="location">{VENUE}</a></div>'.encode()
            parts=url.split("/")
            start,end=parts[parts.index("datum-von")+1],parts[parts.index("datum-bis")+1]
            return calendar("22529",start,end,cup_row() if start==START else "")
        result=lookup_ground("ep1",cfg,read,NOW)
        self.assertEqual([x["id"] for x in result["grounds"]["ep1"]],[CUP_ID])
        self.assertEqual(result["grounds"]["ep1"][0]["competition"],"DFB-Pokal Junioren")
        self.assertEqual(result["coverage"]["cup_details"],1)
        self.assertEqual(result["coverage"]["cup_pages"],5)
        self.assertEqual(len(calls),6)

    def test_blocked_source_no_cup_requests(self):
        cfg=make_config(GROUNDS,{"ep1":[CLUB]},enable_cups=True)
        calls=[]
        def fail(url):
            calls.append(url)
            raise StopLookup("Quellzugriff nicht möglich")
        lookup_ground("ep1",cfg,fail,NOW)
        self.assertEqual(calls,[CLUB])

class AuthTests(unittest.TestCase):
    def test_disabled_default(self):
        with patch.dict(upcoming.os.environ,{},clear=True):
            self.assertIsNone(upcoming.settings())

    def test_authorizes_only_firebase_validated_allowlist(self):
        class Reply(io.BytesIO):
            def __enter__(self):return self
            def __exit__(self,*args):self.close()
        class Opener:
            def __init__(self,result):self.result=result;self.calls=0
            def open(self,req,timeout):
                self.calls+=1
                assert req.full_url.startswith("https://identitytoolkit.googleapis.com/")
                assert "idToken" in json.loads(req.data)
                return Reply(json.dumps(self.result).encode())
        valid=Opener({"users":[{"localId":"allowed"}]})
        self.assertTrue(upcoming.authorize("Bearer "+"x"*25,"key",{"allowed"},valid))
        self.assertFalse(upcoming.authorize("Bearer "+"x"*25,"key",{"another"},valid))
        self.assertFalse(upcoming.authorize("Bearer invalid","key",{"allowed"},valid))
        self.assertEqual(valid.calls,2)

    def _handler(self, query, origin="https://bjarne2502.github.io", token="Bearer "+"x"*25):
        h=object.__new__(upcoming.handler)
        h.path="/api/upcoming?"+query
        h.headers={"Origin":origin,"Authorization":token}
        h._reply=Mock()
        return h

    def _environment(self, enabled="0"):
        return {"GH_MATCH_CONFIG":json.dumps(make_config(GROUNDS,{"ep1":[CLUB]})),
                "GH_LIVE_ENABLED":enabled,"GH_ALLOWED_UIDS":"allowed",
                "GH_FIREBASE_WEB_API_KEY":"fake-key"}

    def test_connection_check_does_not_fetch_source(self):
        for enabled in ("0","1"):
            with patch.dict(upcoming.os.environ,self._environment(enabled),clear=True), \
                 patch.object(upcoming,"authorize",return_value=True) as auth, \
                 patch.object(upcoming,"fetch_or_cache") as fetch:
                h=self._handler("ground=ep1&check=1")
                h.do_GET()
                h._reply.assert_called_once_with(200,{"schema_version":1,"mode":"connection-check",
                    "authenticated":True,"live_enabled":enabled=="1","ground_configured":True},
                    "https://bjarne2502.github.io")
                auth.assert_called_once()
                fetch.assert_not_called()

    def test_connection_check_denies_unauthorized_requests(self):
        with patch.dict(upcoming.os.environ,self._environment(),clear=True), \
             patch.object(upcoming,"authorize",return_value=False) as auth, \
             patch.object(upcoming,"fetch_or_cache") as fetch:
            h=self._handler("ground=ep1&check=1")
            h.do_GET()
            self.assertEqual(h._reply.call_args.args[0],401)
            h=self._handler("ground=ep1&check=1",origin="https://wrong.example")
            h.do_GET()
            self.assertEqual(h._reply.call_args.args[0],403)
            auth.assert_called_once()
            fetch.assert_not_called()

    def test_check_preflight_and_disabled_normal_lookup(self):
        with patch.dict(upcoming.os.environ,self._environment(),clear=True), \
             patch.object(upcoming,"authorize") as auth, \
             patch.object(upcoming,"fetch_or_cache") as fetch:
            h=self._handler("ground=ep1&check=1")
            h.do_OPTIONS()
            h._reply.assert_called_once_with(204,origin="https://bjarne2502.github.io")
            h=self._handler("ground=ep1")
            h.do_GET()
            self.assertEqual(h._reply.call_args.args[0],503)
            h=self._handler("ground=ep1&check=1&check=1")
            h.do_GET()
            self.assertEqual(h._reply.call_args.args[0],400)
            auth.assert_not_called()
            fetch.assert_not_called()

    def _test_environment(self):
        env=self._environment()
        env["GH_PRIVATE_TEST_GROUND"]="ep1"
        env["GH_PRIVATE_TEST_UNTIL"]=str(int(upcoming.time.time())+600)
        return env

    def test_private_test_window_limits_ground_and_time(self):
        with patch.dict(upcoming.os.environ,{"GH_PRIVATE_TEST_GROUND":"ep1",
            "GH_PRIVATE_TEST_UNTIL":"1000"},clear=True):
            self.assertTrue(upcoming.private_test_active("ep1",now=900))
            self.assertFalse(upcoming.private_test_active("ep2",now=900))
            self.assertFalse(upcoming.private_test_active("ep1",now=1000))
            self.assertFalse(upcoming.private_test_active("ep1",now=-1000))
        with patch.dict(upcoming.os.environ,{},clear=True):
            self.assertFalse(upcoming.private_test_active("ep1"))

    def test_private_test_source_is_scoped_and_requires_auth(self):
        with patch.dict(upcoming.os.environ,self._test_environment(),clear=True), \
             patch.object(upcoming,"authorize",return_value=True) as auth, \
             patch.object(upcoming,"fetch_or_cache",return_value=(200,{})) as fetch:
            h=self._handler("ground=ep1&check=1")
            h.do_GET()
            self.assertTrue(h._reply.call_args.args[1]["live_enabled"])
            h=self._handler("ground=ep2&check=1")
            h.do_GET()
            self.assertFalse(h._reply.call_args.args[1]["live_enabled"])
            h=self._handler("ground=ep2")
            h.do_GET()
            self.assertEqual(h._reply.call_args.args[0],503)
            fetch.assert_not_called()
            h=self._handler("ground=ep1")
            h.do_GET()
            self.assertTrue(fetch.call_args.kwargs["private_test"])
            auth.return_value=False
            h=self._handler("ground=ep1")
            h.do_GET()
            self.assertEqual(h._reply.call_args.args[0],401)
            self.assertEqual(fetch.call_count,1)

    def test_private_test_narrows_clubs_and_caches_even_failure(self):
        env=self._test_environment()
        second="https://www.fussball.de/verein/test2/-/id/ZYXWVUTSRQPONMLKJIHG"
        cfg=make_config(GROUNDS,{"ep1":[CLUB,second]})
        result={"complete":False,"coverage":{"pages":0},"warnings":["source unavailable"]}
        with patch.dict(upcoming.os.environ,env,clear=True), \
             patch.object(upcoming,"lookup_ground",return_value=result) as lookup:
            upcoming._cache.clear()
            upcoming._test_attempts.clear()
            upcoming._last_fetch=float("-inf")
            upcoming._inflight=False
            reader=lambda:type("F",(),{"get":lambda self,url:b""})()
            status,first=upcoming.fetch_or_cache("ep1",cfg,reader,private_test=True)
            status2,second_read=upcoming.fetch_or_cache("ep1",cfg,reader,private_test=True)
            self.assertEqual((status,status2),(200,200))
            self.assertEqual(lookup.call_args.args[1]["club_urls"],{"ep1":[CLUB]})
            self.assertEqual(first["warnings"][0],"source unavailable")
            self.assertEqual(first["scope"],"private-test")
            self.assertTrue(second_read["cached"])
            lookup.assert_called_once()

    def test_cache_avoids_duplicate_lookup(self):
        result={"complete":False,"coverage":{"pages":1}}
        with patch.object(upcoming,"lookup_ground",return_value=result) as lookup:
            upcoming._cache.clear()
            upcoming._last_fetch=float("-inf")
            upcoming._inflight=False
            status,first=upcoming.fetch_or_cache("ep1",{},lambda:type("F",(),{"get":lambda self,url:b""})())
            status2,second=upcoming.fetch_or_cache("ep1",{},lambda:self.fail("unexpected fetch"))
            self.assertEqual((status,status2),(200,200))
            self.assertFalse(first["cached"])
            self.assertTrue(second["cached"])
            lookup.assert_called_once()

if __name__=="__main__":
    unittest.main()
