"""Private, explicitly enabled Vercel Hobby function for club-scoped searches."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import threading
import time
import zlib
from pathlib import Path
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, build_opener
from urllib.error import HTTPError

# Vercel's Python runtime packages reachable project files.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from club_live import ClubFetcher, NoRedirect, lookup_ground, validate_config, configured_ground

CACHE_SECONDS = 30 * 60
MAX_CACHE = 32
_lock = threading.Lock()
_cache = {}
_last_fetch = float("-inf")
_inflight = False
_test_attempts = set()
MAX_TEST_WINDOW = 30 * 60
MAX_CONFIG_BYTES = 512 * 1024


def private_test_active(gid, now=None):
    """Explicit, short-lived, authenticated single-ground test, fail closed."""
    if not gid or gid != os.environ.get("GH_PRIVATE_TEST_GROUND"):
        return False
    try:
        until=int(os.environ.get("GH_PRIVATE_TEST_UNTIL","0"))
        remaining=until-(time.time() if now is None else now)
        return 0 < remaining <= MAX_TEST_WINDOW
    except (ValueError,TypeError):
        return False


def live_allowed(gid):
    return os.environ.get("GH_LIVE_ENABLED")=="1" or private_test_active(gid)


def decode_match_config(value):
    """Keep the private configuration below Vercel's combined env size limit.

    The legacy JSON format remains supported; compressed values are bounded,
    validated and never written to logs or returned to the frontend.
    """
    if not isinstance(value, str) or len(value) > MAX_CONFIG_BYTES:
        raise ValueError("Invalid match configuration size")
    value = value.strip().lstrip("\ufeff")
    if not value.startswith("zlib64:"):
        return json.loads(value)
    try:
        # Copy and paste may add line breaks or spaces; they carry no data and
        # the zlib checksum still detects any real damage.
        compressed = base64.b64decode("".join(value[len("zlib64:"):].split()), validate=True)
        decoder = zlib.decompressobj()
        payload = decoder.decompress(compressed, MAX_CONFIG_BYTES + 1)
        if (len(payload) > MAX_CONFIG_BYTES or not decoder.eof or
                decoder.unused_data or decoder.unconsumed_tail):
            raise ValueError("Invalid compressed match configuration")
        return json.loads(payload)
    except (ValueError, zlib.error):
        raise ValueError("Invalid compressed match configuration") from None


def load_match_config(value, fix=None):
    """Repair known transfer damage only if the value itself is unreadable.

    fix: "start-end:text;start-end:text" with positions in the stored value.
    A repaired value must still pass the zlib checksum; an intact new value
    never uses the fix.
    """
    try:
        return decode_match_config(value)
    except ValueError:
        if not fix:
            raise
    edits = []
    for part in fix.strip().split(";"):
        span, replacement = part.split(":", 1)
        start, end = map(int, span.split("-"))
        edits.append((start, end, replacement))
    for start, end, replacement in sorted(edits, reverse=True):
        value = value[:start] + replacement + value[end:]
    return decode_match_config(value)


def settings(require_live=True, gid=None):
    # Fail closed. A verified account and appropriate permission for the
    # source are both prerequisites; no public proxy or automatic crawler.
    if require_live and not live_allowed(gid):
        return None
    raw = load_match_config(os.environ["GH_MATCH_CONFIG"], os.environ.get("GH_MATCH_CONFIG_FIX"))
    validate_config(raw)
    origin = os.environ.get("GH_FRONTEND_ORIGIN","https://bjarne2502.github.io")
    if origin not in ("https://bjarne2502.github.io","http://localhost:8000","http://127.0.0.1:8000"):
        raise ValueError("Invalid frontend origin")
    uids = set(x.strip() for x in os.environ["GH_ALLOWED_UIDS"].split(",") if x.strip())
    if not uids:
        raise ValueError("No allowed accounts")
    key = os.environ["GH_FIREBASE_WEB_API_KEY"]
    return raw,origin,uids,key


def authorize(header, key, uids, opener=None):
    if not isinstance(header,str) or not header.startswith("Bearer "):
        return False
    token = header[7:]
    if not 20 <= len(token) <= 8192 or not re.fullmatch(r"[A-Za-z0-9._-]+",token):
        return False
    # Firebase's authenticated getAccountInfo endpoint validates the ID
    # token; the API key must be from the existing Firebase project.
    # No service-account key in Vercel and no JWT payload-only checks.
    body = json.dumps({"idToken":token}).encode()
    url = "https://identitytoolkit.googleapis.com/v1/accounts:lookup?" + urlencode({"key":key})
    req = Request(url,data=body,headers={"Content-Type":"application/json"},method="POST")
    try:
        with (opener or build_opener(NoRedirect())).open(req, timeout=6) as reply:
            result = json.loads(reply.read(200_001))
        users = result.get("users") or []
        return len(users)==1 and users[0].get("localId") in uids and users[0].get("disabled") is not True
    except (OSError,ValueError,TypeError,AttributeError):
        return False


def fetch_or_cache(gid, config, reader_factory=ClubFetcher, private_test=False, quick=False):
    global _last_fetch,_inflight
    now = time.monotonic()
    key=(gid,"test",os.environ.get("GH_PRIVATE_TEST_UNTIL")) if private_test else (gid,"quick" if quick else "live")
    with _lock:
        item = _cache.get(key)
        if item and now-item[0] < CACHE_SECONDS:
            return 200,{**item[1],"cached":True}
        if private_test and key in _test_attempts:
            return 429,{"error":"Der private Einzeltest wurde bereits ausgeführt."}
        if _inflight or now-_last_fetch < (0 if quick else 5):
            return 429,{"error":"Bitte kurz warten und erneut versuchen."}
        _inflight = True
        _last_fetch = now
        if private_test:
            _test_attempts.add(key)
    try:
        if private_test:
            if not private_test_active(gid):
                return 503,{"error":"Das Zeitfenster des privaten Tests ist abgelaufen."}
            # Only the first confirmed club, at most four plan pages.
            # Keep all grounds for exact pitch disambiguation.
            config={**config,"club_urls":{gid:config["club_urls"][gid][:1]}, "club_candidates":{}, "verified_club_paths":{}, "cup_calendar_enabled":False}
        if quick:
            # Several grounds in a row: the clubs' own schedules only. Home cup
            # games are part of them; just neutral venues need the calendar.
            config={**config,"cup_calendar_enabled":False}
        result = lookup_ground(gid,config,reader_factory().get)
        for d in result.get("diagnostics",[])[:8]:
            # Public club pages and generic reasons only.
            print("lookup",gid,d.get("stage"),d.get("club",""),d.get("reason",""),d.get("message","")[:80],flush=True)
        if private_test:
            result={**result,"scope":"private-test","warnings":[
                *result.get("warnings",[]),
                "Begrenzter privater Test: nur ein zugeordneter Verein geprüft."]}
        # Cache both successful and failed bounded lookups; no background
        # refresh and no repeated source requests after a blocked response.
        with _lock:
            _cache[key] = (time.monotonic(),result)
            while len(_cache)>MAX_CACHE:
                del _cache[min(_cache,key=lambda k:_cache[k][0])]
        return 200,{**result,"cached":False}
    finally:
        with _lock:
            _inflight = False


class handler(BaseHTTPRequestHandler):
    def _reply(self,status,body=None,origin=None):
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","private, no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Robots-Tag","noindex, nofollow, noarchive")
        self.send_header("Vary","Origin")
        if origin:
            self.send_header("Access-Control-Allow-Origin",origin)
            self.send_header("Access-Control-Allow-Methods","GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers","Authorization")
            self.send_header("Access-Control-Max-Age","600")
        self.end_headers()
        if body is not None:
            self.wfile.write(json.dumps(body,ensure_ascii=False).encode("utf-8"))

    def _config(self, require_live=True, gid=None):
        try:
            return settings(require_live=require_live,gid=gid)
        except (ValueError,KeyError,TypeError) as err:
            # Length and fingerprint only: enough to spot a damaged paste.
            value=os.environ.get("GH_MATCH_CONFIG","")
            print("config rejected:",type(err).__name__,str(err)[:80] if isinstance(err,ValueError) else "",
                  "length",len(value),"sha256",hashlib.sha256(value.encode()).hexdigest()[:12],
                  "parts"," ".join(hashlib.sha256(value[i:i+200].encode()).hexdigest()[:8] for i in range(0,len(value),200)),flush=True)
            return None

    def _query(self):
        params=parse_qs(urlparse(self.path).query,strict_parsing=True)
        gid=params["ground"][0]
        if len(params["ground"])!=1 or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}",gid):
            raise ValueError("Invalid ground")
        if set(params)=={"ground"}:
            return gid,""
        if set(params)=={"ground","check"} and params["check"]==["1"]:
            return gid,"check"
        if set(params)=={"ground","quick"} and params["quick"]==["1"]:
            return gid,"quick"
        raise ValueError("Invalid query")

    def do_OPTIONS(self):
        try:
            gid,check=self._query()
        except (ValueError,KeyError,IndexError):
            return self._reply(400,{"error":"Ungültige Anfrage."})
        s=self._config(require_live=False)
        if not s:
            return self._reply(503,{"error":"Live-Suche noch nicht eingerichtet."})
        origin=self.headers.get("Origin")
        if origin != s[1]:
            return self._reply(403,{"error":"Nicht zugelassener Ursprung."})
        return self._reply(204,origin=origin)

    def do_GET(self):
        try:
            gid,check=self._query()
        except (ValueError,KeyError,IndexError):
            return self._reply(400,{"error":"Ungültige Ground-ID."})
        s=self._config(require_live=False)
        if not s:
            return self._reply(503,{"error":"Live-Suche noch nicht eingerichtet."})
        config,origin,uids,key=s
        if self.headers.get("Origin") != origin:
            return self._reply(403,{"error":"Nicht zugelassener Ursprung."})
        if check!="check" and not live_allowed(gid):
            return self._reply(503,{"error":"Live-Suche noch nicht eingerichtet oder Testzeit abgelaufen."},origin)
        # Origin is a browser protection, not authentication.
        if not authorize(self.headers.get("Authorization"),key,uids):
            return self._reply(401,{"error":"Anmeldung erforderlich oder Konto nicht freigegeben."},origin)
        if check=="check":
            # Explicit, authenticated preflight: does not call the match-data
            # source, expose account identifiers or return private ground data.
            return self._reply(200,{"schema_version":1,"mode":"connection-check",
                "authenticated":True,"live_enabled":live_allowed(gid),
                "ground_configured":configured_ground(config,gid)},origin)
        if not configured_ground(config,gid):
            return self._reply(404,{"error":"Dieser Ground ist nicht Teil der aktiven Ground-Datei."},origin)
        try:
            status,body=fetch_or_cache(gid,config,private_test=(
                os.environ.get("GH_LIVE_ENABLED")!="1"),quick=check=="quick")
            return self._reply(status,body,origin)
        except Exception:
            # Do not log account tokens, environment variables, or private data.
            return self._reply(502,{"error":"Spielplansuche vorübergehend nicht verfügbar."},origin)

    def log_message(self,*args):
        pass
