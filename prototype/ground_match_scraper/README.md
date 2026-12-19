# Spielstätten- und Spielplanprototyp (Groundhopping Hamburg)

Experiment im separaten Branch, ohne Änderungen am produktiven Deployment oder an
Firestore. Keine Spielplan-HTML, Spielplandaten, Grounddaten oder Zugangsdaten
werden in Git veröffentlicht. Neben dem Offline-Import ist eine private,
standardmäßig deaktivierte Live-Schnittstelle vorbereitet.

## Installation und Tests

Python 3.10+ (`tzdata` insbesondere unter Windows); Node.js 22+ für die JS-Tests.

```bash
cd prototype/ground_match_scraper
python -m pip install -r requirements.txt
python -m unittest -v
node --test ground-match-preview.test.mjs
```

Der Prototyp begrenzt einen manuellen Online-Test auf **eine** öffentliche
Mannschaftsseite und maximal fünf Spiel-Detailseiten mit Pausen zwischen Anfragen.
Er entschlüsselt keine verschleierten Ergebnisdaten und umgeht keine
Zugangsbeschränkungen. Bei 401, 403 oder 429 wird die Abfrage abgebrochen.
Für systematische Nutzung oder Veröffentlichung muss vorab die erforderliche
Erlaubnis und die Vereinbarkeit mit den [DFB-Nutzungsbedingungen](https://www.dfb.de/nutzungsbedingungen)
geklärt werden. Es gibt keinen eingebauten Massencrawler und keine Zeitsteuerung.

Optionaler Live-Einzeltest mit selbst gewählter Mannschafts-URL:

```bash
python ground_matches.py --team-url "https://www.fussball.de/mannschaft/..." --grounds /pfad/grounds-hamburg-details.json --limit 4 --output local-report.json
```

## Mehrere lokale Spielpläne

Komplett offline können gespeicherte Vereins- und Mannschaftsseiten
zusammengeführt werden. Die Detaildateien müssen als `<Spiel-ID>.html` in
`details` liegen. Fehlende Dateien werden im Bericht aufgeführt. Ohne
`--limit` werden im Offline-Modus alle verfügbaren lokalen Dateien verarbeitet.

```bash
python ground_matches.py --plan-html teamA.html --plan-html teamB.html --plan-html club.html --details-dir details --grounds /pfad/grounds-hamburg-details.json --output local-report.json
```

Das Skript berücksichtigt reguläre Herren- und Frauenmannschaften sowie A-Junioren/A-Juniorinnen (U19),
keine jüngeren Jugend- oder Senioren-/Ü-Mannschaften. Es filtert
bekannte Absagestatus und vergangene bzw. zeitlich noch nicht bestimmte Spiele.
Es dedupliziert über die Spiel-ID. Haben zwei Snapshots widersprüchliche
Anstoßzeiten oder Spielstatus, wird die Begegnung zur Prüfung zurückgestellt.
Es sortiert nach Anstoßzeit und liefert die ersten fünf **gefundenen** Spiele je
Ground-ID, keine Garantie über das tatsächlich vollständige Spielangebot.

## Eindeutige Plätze

Adresse (Straße, Hausnummer falls vorhanden, PLZ), Groundname und Untergrund
werden verglichen. Verschiedene bekannte Hausnummern, widersprechende
Untergründe und abweichende Platznummern werden nicht automatisch gleichgesetzt.
Übliche Schreibvarianten wie „Pl. 2“/„Platz 2“ und generische Präfixe wie
„Sportanlage“ sind zulässig. Keine automatische Schätzung anhand Heimverein,
Entfernung oder der Annahme „kein Platzsuffix = Platz 1“.

Unklare Fälle kommen mit Kandidaten und einer Vorlage `alias_template` in
`review`. Nach eigenständiger Bestätigung kann der Nutzer eine **private**
Aliasdatei anlegen. Beispiel mit fiktiven Daten:

```json
{
  "version": 1,
  "aliases": [
    {"name": "Beispielstraße Pl. 1", "address": "Beispielstraße 12, 22529 Hamburg", "ground_id": "ep123456"}
  ]
}
```

Diese Datei per `--aliases /pfad/aliases.json` übergeben. Widersprüchliche
Aliasse, unbekannte Ground-IDs und inkompatible Adressen werden abgelehnt.
Aliasdatei bleibt lokal. Die Codebasis liefert **keine** geratenen Zuordnungen.

## UI-Vorschau

Der Branch enthält den neuen Abschnitt „Nächste Spiele in diesem Ground“ in
`index.html`. Starte den Branch lokal aus der Repository-Wurzel:

```bash
git checkout prototype/ground-match-scraper
python -m http.server 8000
```

Öffne http://localhost:8000, melde dich mit der bestehenden App an (localhost
muss ggf. in Firebase als autorisierte Auth-Domain konfiguriert sein), öffne einen
Ground und importiere `local-report.json`. Alternativ kann die App mit ihrem
bestehenden lokalen Vorschauverfahren und eigenen Grounddaten getestet werden.
Für den Import selbst ist weder ein neues Firebase-Dokument noch ein Upload
erforderlich.

Der Bericht wird ausschließlich im Arbeitsspeicher der Seite gehalten und
beim Neuladen, Entfernen oder beim Wechsel des Auth-Nutzers vergessen. Vergangene
Spiele werden auch in der UI ausgeblendet. Der Datenstand und die Kennzeichnung
„Nicht vollständig“ bleiben sichtbar. Die Quellenlinks führen zu FUSSBALL.DE.

Die Tests prüfen Python-Logik, JS-Berichtsverarbeitung und die Ereignisverdrahtung
mit einer einfachen DOM-Testattrappe; ein echter Browser-/Firebase-Test bleibt
noch erforderlich. Den lokalen Bericht nicht in Git committen oder veröffentlichen.

## Private Live-Suche (Vercel Hobby)

Die öffentliche Vereinsseite liefert Mannschafts-IDs; der sichtbare
Vereinsspielplan bietet einen Spielstättenfilter. Die Suche fragt lediglich
bestätigte Vereinszuordnungen und bei Bedarf bis zu drei öffentliche
Vereinssuchen anhand der privaten Vereinsnamen des ausgewählten Grounds ab,
nicht sämtliche Hamburger Staffeln. Sie berücksichtigt bis zu zwei Vereine, maximal 40 Mannschaften je
Verein, vier Spielplanseiten je Verein, 63 Tage Vorschau und ein Abfragebudget
von 45 Sekunden. Strikte Zuordnung über die Spielstätte, nicht allein über den
Heimverein. Die ersten fünf gefundenen zukünftigen Spiele werden ausgegeben,
auch wenn die Erfassung nicht vollständig ist. Fremde Vereine, spätere Termine
und Spiele jenseits der Seitenlimits können fehlen. Bei unklarer Spielstätte
wird kein Treffer geraten. Bei 401/403/429 werden weitere Abrufe gestoppt.

Voraussetzung für die Inbetriebnahme: geeignete Erlaubnis zur automatisierten
Nutzung und Anzeige der Quelldaten entsprechend den DFB-Nutzungsbedingungen.
Kein automatischer Crawler, kein Zeitplan, keine öffentlichen Datenexports.

### Pokalsuche und U19

Die Vereinspläne berücksichtigen reguläre Herren, Frauen und A-Jugend (U19)
inklusive Pokalspiele. Zusätzlich prüft die Suche bei aktivierter privater
Konfiguration den öffentlichen Matchkalender mit genau der fünfstelligen PLZ
des ausgewählten Grounds, Wettkampftyp Pokale und den vier relevanten
Mannschaftsarten. Damit werden z. B. DFB-Pokal, LOTTO Hamburg-Pokal, Holsten-Pokal
und weitere Pokalwettbewerbe einschließlich neutraler Plätze berücksichtigt.
Pro Klick höchstens fünf Zeitfenster zu maximal 14 Tagen und sechs zusätzliche
Spieldetailseiten, gemeinsam mit der Vereinssuche maximal 45 Sekunden.
Es werden keine Umkreis-Erweiterungen verfolgt. Nur bestätigte Spielstätten
werden angezeigt, auch wenn keine Vereine für den Ground bekannt sind.
Der Pokalkalender kann unvollständig sein; keine regelmäßige Abfrage.

### Private Konfiguration

Die Ground- und Vereinsliste nur lokal bzw. als private Vercel-Variable
verwalten, nie in Git oder den statischen GitHub-Pages-Dateien. Die Clubmap ist
ein JSON-Objekt mit Ground-ID als Schlüssel und einer Liste bestätigter
öffentlicher Vereinsseiten als Wert. Konfiguration generieren:

```bash
python build_live_config.py --grounds /pfad/grounds-hamburg-details.json --club-map /pfad/club-map-private.json --all --cup-calendar --output gh-hh-live-config.json
```

Mit --all sind alle aktiven Grounds freigegeben. Ohne zugehörige Vereinsnamen
oder einen eindeutigen Suchtreffer kann kein Spielplan abgefragt werden.
Ehemalige und zukünftige Nutzer sowie Plätze an derselben genauen Adresse
dienen nur als fallback; die Spielstätte eines Spiels muss exakt passen.
Nur ein Klick des freigegebenen Firebase-Kontos startet eine Abfrage.
Keine zeitgesteuerte Aktualisierung; Wiederholungen können 30 Minuten lang
das private Ergebnis aus dem Arbeitsspeicher verwenden.

### Deployment und Verbindungstest

1. Vercel-Projekt mit GitHub verbinden, Branch
   `prototype/ground-match-scraper`, Root Directory
   `prototype/ground_match_scraper`, ohne Framework-Preset und auf dem
   kostenlosen Hobby-Tarif (bei persönlicher, nichtkommerzieller Nutzung).
   Keine kostenpflichtigen Erweiterungen buchen.
2. Private Vercel-Umgebungsvariablen setzen:
   - `GH_MATCH_CONFIG`: vollständiger Inhalt der generierten JSON-Datei.
   - `GH_ALLOWED_UIDS`: kommagetrennte Firebase-UIDs der freigegebenen Konten
     (nicht die E-Mail-Adressen; aus Firebase Authentication).
   - `GH_FIREBASE_WEB_API_KEY`: Web-API-Key des bestehenden Firebase-Projekts.
   - `GH_FRONTEND_ORIGIN`: `https://bjarne2502.github.io` (Standard), für
     lokalen Test alternativ `http://localhost:8000`.
   - `GH_LIVE_ENABLED`: zunächst nicht setzen bzw. `0`; erst nach Klärung
     der Datennutzung explizit auf `1` setzen und neu deployen.
3. Erst nach geprüfter Bereitstellung im Entwicklungsbranch in `index.html`
   `GH_MATCH_ENDPOINT` auf die exakte eigene HTTPS-Vercel-Adresse mit Pfad
   `/api/upcoming` setzen. Diese URL muss vor der Tokenweitergabe geprüft sein.
   Der Prototyp verwendet inzwischen die geprüfte Adresse
   `https://gh-hh-spielplan.vercel.app/api/upcoming`. Beim ersten Klick prüft
   die Oberfläche per `check=1&ground=...` ausschließlich die Firebase-Anmeldung
   und die Vereinszuordnung, ohne Spielplandaten zu laden. Bei ausgeschalteter
   Live-Suche bleibt es bei diesem Verbindungstest.
4. Der Vercel-Hobby-Dienst wurde manuell aus dem geprüften Quellcode bereitgestellt.
   Die Website kann mit deaktivierter Live-Suche für den Anmeldungstest
   angebunden werden. Es sind keine neuen Firestore-Regeln erforderlich.

Die Schnittstelle prüft vorhandene Firebase-ID-Tokens gegen das Firebase-Projekt
und eine explizite UID-Freigabeliste. CORS beschränkt den Browserursprung.
Backend und Browser halten erfolgreiche Suchergebnisse 30 Minuten im
Arbeitsspeicher; der Servercache und das Anfragelimit gelten pro Instanz und
sind nicht dauerhaft. Die Funktion darf bei Hobby-Kontingenten ausfallen;
ein kostenloser Betrieb bei beliebig hoher Auslastung ist nicht garantiert.

## Noch offen

Git-Autodeployment (GitHub-Verknüpfung) und Ende-zu-Ende-Test mit echtem Firebase-Konto,
Nutzungsfreigabe der Quelle, Vereinszuordnungen für weitere Grounds,
mehrere Stadion-/Platzvarianten und die Vollständigkeit außerhalb des
begrenzten Suchbereichs. Tests nutzen lokale Fixtures und eine DOM-Testattrappe;
sie ersetzen keinen produktiven Browser- oder Deployment-Test.

## Aktivierte Erweiterungen

- U19/A-Junioren und A-Juniorinnen, einschließlich Nachwuchsliga und Pokal.
- Pokalkalender nach exakter Ground-PLZ, mit Prüfung der tatsächlichen Spielstätte.
- Weiterhin nur private, authentifizierte Abfrage per Klick; keine zeitgesteuerten Abfragen oder Hintergrundsuche.

### Bestätigte Vereinsseiten und Spielstätten

In der privaten Konfiguration kann `verified_club_paths` die exakten Vereinsnamen aus `club_candidates` auf bestätigte relative Vereinsseiten (`slug/-/id/ID`) abbilden. Bestätigte Links werden vor der dynamischen Vereinssuche berücksichtigt; das bestehende Zwei-Vereine-Limit gilt weiterhin. `venue_aliases` erlaubt explizit geprüfte Platznamen. Abweichende Adressen müssen individuell mit `confirmed_address_variant: true` bestätigt werden und in derselben PLZ auf einen eindeutig benannten Platz verweisen. `confirmed_grass_variant: true` ist nur für bestätigten Hybridrasen zulässig. Keine privaten Zuordnungen in Git speichern.

Für gesondert belegte Aliasfälle mit abweichendem Namen und ggf. abweichender Adresse kann `reviewed_target` mit dem exakten `name` und `address` des Ground-Datensatzes (zusätzlich zur Ground-ID) und `source_surface` (kanonische Oberfläche) hinterlegt werden. Eine abweichende Adresse erfordert weiterhin `confirmed_address_variant: true`. Die PLZ, Platznummern, Oberfläche und Kollisionen mit anderen Grounds werden geprüft; keine automatische unscharfe Zuordnung. Ohne ausreichenden Beleg bleibt ein Platz offen.

### Privates Suchprotokoll

Die Hauptseite konfiguriert das Suchprotokoll erst nach Anmeldung. Es dokumentiert nur tatsächlich manuell gestartete Abfragen, einschließlich Fehler, Hinweise, leere Trefferlisten und Abbrüche. Speicherung erfolgt lokal pro Konto/Browser (bis zu 500 oder 1 Mio. Zeichen), ohne Firestore, Tokens, Mannschafts-/Spielpläne oder Hintergrundabfragen. Ein CSV-Export ist möglich; auf einem anderen Gerät ist das Protokoll nicht verfügbar. Serverdiagnosen enthalten begrenzte, authentifizierte Metadaten zu Vereinssuche, Spielplan, Pokalsuche und möglichen Spielstätten-Konflikten. Keine rohen Ausnahmeantworten oder Zugangsdaten protokollieren.
