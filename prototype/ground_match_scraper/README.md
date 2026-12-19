# Spielstätten- und Spielplanprototyp (Groundhopping Hamburg)

Experiment im separaten Branch, ohne Änderungen am produktiven Deployment oder an
Firestore. Keine Spielplan-HTML, Spielplandaten, Grounddaten oder Zugangsdaten
werden in Git veröffentlicht. Der Import ist eine Vorschau, **keine Live-Suche**.

## Installation und Tests

Python 3.10+ (`tzdata` insbesondere unter Windows); Node.js 22+ für die JS-Tests.

```bash
cd prototype/ground_match_scraper
python -m pip install lxml tzdata
python -m unittest -v test_ground_matches.py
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

Das Skript filtert A-Junioren/-innen, Herren, Frauen, Senioren und Ü-Altersklassen,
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

## Noch offen

Vollständige Staffelerfassung einschließlich Gast- und neutraler Spielstätten,
ein verlässlicher aktueller Datenzugang für systematische Abfragen,
Spielverlegungen/Aktualisierung, manuelle Aliasbestätigung und Prüfung der
verbleibenden Venue-Varianten. Erst anschließend wäre ein zentraler, authentifizierter
Datenspeicher mit regelmäßiger Aktualisierung sinnvoll.
