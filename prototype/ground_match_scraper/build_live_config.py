"""Generate the private Vercel configuration from the user's local ground file."""
import argparse
import json
from pathlib import Path
from ground_matches import active_grounds
from club_live import validate_config

def make_config(data, clubs, aliases=None):
    if not isinstance(data,dict) or not isinstance(data.get("grounds"),list):
        raise ValueError("Ground JSON fehlt")
    # Keep every active ground for safe multi-pitch comparison, even though
    # only a few grounds may have confirmed club mappings initially.
    minimal=[{"id":g["id"],"n":g["n"],"ug":g.get("ug"),"url":True,
              "det":{"adr":(g.get("det") or {}).get("adr","")}}
             for g in active_grounds(data["grounds"])]
    config={"version":1,"grounds":minimal,"club_urls":clubs,
            "venue_aliases":aliases or {"version":1,"aliases":[]}}
    validate_config(config)
    return config

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--grounds",required=True,type=Path)
    p.add_argument("--club-map",required=True,type=Path,help="Map ground IDs to confirmed club page URLs")
    p.add_argument("--aliases",type=Path)
    p.add_argument("--output",required=True,type=Path)
    args=p.parse_args()
    config=make_config(json.loads(args.grounds.read_text()),json.loads(args.club_map.read_text()),
                        json.loads(args.aliases.read_text()) if args.aliases else None)
    value=json.dumps(config,ensure_ascii=False,separators=(",",":"))
    if len(value.encode())>55000:
        raise ValueError("Private Konfiguration ist für die Vercel-Umgebungsvariablen zu groß")
    args.output.write_text(value,encoding="utf-8")
    print(f"{len(config['grounds'])} Grounds, {len(config['club_urls'])} zugeordnete Grounds; {len(value.encode())} Bytes")

if __name__=="__main__":
    main()
