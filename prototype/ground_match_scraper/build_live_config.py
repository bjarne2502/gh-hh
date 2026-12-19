"""Generate the private Vercel configuration from the user's local ground file."""
import argparse
import json
import re
from pathlib import Path
from ground_matches import active_grounds
from club_live import validate_config, club_label, MAX_CANDIDATES
from ground_matches import norm, address_key

def make_config(data, clubs, aliases=None, include_candidates=False, known=None, enable_cups=False):
    if not isinstance(data,dict) or not isinstance(data.get("grounds"),list):
        raise ValueError("Ground JSON fehlt")
    # Keep every active ground for safe multi-pitch comparison, even though
    # only a few grounds may have confirmed club mappings initially.
    minimal=[{"id":g["id"],"n":g["n"],"ug":g.get("ug"),"url":True,
              "det":{"adr":(g.get("det") or {}).get("adr","")}}
             for g in active_grounds(data["grounds"])]
    config={"version":1,"grounds":minimal,"club_urls":clubs,
            "venue_aliases":aliases or {"version":1,"aliases":[]}}
    if enable_cups:
        config["cup_calendar_enabled"] = True
    if include_candidates:
        # Only the labels needed for on-demand resolution, not team details.
        config["club_candidates"] = {}
        config["club_urls"] = {gid:list(urls) for gid,urls in clubs.items()}
        for g in active_grounds(data["grounds"]):
            gid = g["id"]
            raw = [v.get("n","") for v in (g.get("det") or {}).get("vereine",[]) if isinstance(v,dict)]
            raw = raw or g.get("v") or []
            labels = []
            fallback = []
            seen = set()
            for v in raw:
                if not isinstance(v,str):
                    continue
                # Former or future users are only fallback candidates, never a
                # confirmed association; returned fixtures still need an exact venue.
                alternate = bool(re.match(r"^(?:ehemals|zukünftig|früher|vormals)\s+", v, re.I))
                label = club_label(re.sub(r"^(?:ehemals|zukünftig|früher|vormals)\s+", "", v, flags=re.I))
                if re.fullmatch(r"Hamburg(?:-[A-Za-zÄÖÜäöüß-]+)?",label,re.I):
                    continue
                k = norm(label)
                if not label or k in seen:
                    continue
                seen.add(k)
                # Reuse an explicitly confirmed club ID across its other grounds.
                # Actual pitches are always verified against each fixture.
                url = (known or {}).get(k) if not alternate else None
                if url:
                    urls = config["club_urls"].setdefault(gid,[])
                    if url not in urls and len(urls) < 2:
                        urls.append(url)
                    continue
                # Explicit verified public spelling for this particular club.
                if k == norm("Altonaer FC 1893"):
                    label = "Altona 93"
                (fallback if alternate else labels).append(label)
            config["club_candidates"][gid] = (labels or fallback)[:MAX_CANDIDATES]
        # Nearby pitches at the exact same street address are a useful
        # fallback; the actual fixture venue must still match the selected pitch.
        snapshot = {gid:list(labels) for gid,labels in config["club_candidates"].items()}
        urls_snapshot = {gid:list(urls) for gid,urls in config["club_urls"].items()}
        for g in minimal:
            gid = g["id"]
            if snapshot.get(gid) or urls_snapshot.get(gid):
                continue
            key = address_key(g["det"]["adr"])
            if not key or not key[1]:
                continue
            related = [other["id"] for other in minimal if other["id"] != gid and address_key(other["det"]["adr"]) == key]
            labels = list(dict.fromkeys(label for other in related for label in snapshot.get(other,[])))
            urls = list(dict.fromkeys(url for other in related for url in urls_snapshot.get(other,[])))
            config["club_candidates"][gid] = labels[:MAX_CANDIDATES]
            if urls:
                config["club_urls"][gid] = urls[:2]
    validate_config(config)
    return config

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--grounds",required=True,type=Path)
    p.add_argument("--club-map",required=True,type=Path,help="Map ground IDs to confirmed club page URLs")
    p.add_argument("--aliases",type=Path)
    p.add_argument("--all", action="store_true", help="Enable on-demand resolution for all active grounds")
    p.add_argument("--cup-calendar", action="store_true", help="Enable bounded on-demand cup calendar lookup")
    p.add_argument("--known",type=Path,help="Private map of normalized club labels to confirmed URLs")
    p.add_argument("--output",required=True,type=Path)
    args=p.parse_args()
    config=make_config(json.loads(args.grounds.read_text()),json.loads(args.club_map.read_text()),
                        json.loads(args.aliases.read_text()) if args.aliases else None,
                        include_candidates=args.all, known=json.loads(args.known.read_text()) if args.known else None, enable_cups=args.cup_calendar)
    value=json.dumps(config,ensure_ascii=False,separators=(",",":"))
    if len(value.encode())>55000:
        raise ValueError("Private Konfiguration ist für die Vercel-Umgebungsvariablen zu groß")
    args.output.write_text(value,encoding="utf-8")
    print(f"{len(config['grounds'])} Grounds, {len(config['club_urls'])} zugeordnete Grounds; {len(value.encode())} Bytes")

if __name__=="__main__":
    main()
