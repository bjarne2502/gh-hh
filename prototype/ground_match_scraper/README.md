# Spielstätten-Prototyp (Groundhopping Hamburg)

Kleiner, manuell gestarteter Machbarkeitstest, getrennt von der produktiven App.
Keine Firebase-Zugangsdaten, keine Spielpläne und keine Grounddaten im Repository.
Keine zeitgesteuerte Aktualisierung, kein vollständiger Hamburger Spielkalender.

## Installieren und testen

Python 3.10+; auf Windows ggf. zusätzlich `tzdata` installieren.

```bash
python -m pip install lxml tzdata
python -m unittest -v test_ground_matches.py
```

Der Prototyp liest genau eine öffentliche Mannschaftsseite (die bereits sichtbare Tabelle
„Nächste Spiele“), danach maximal fünf öffentliche Spiel-Detailseiten mit Pausen zwischen
Anfragen. Er liest weder verschleierte Ergebnisdaten aus noch umgeht er Zugangsbeschränkungen.
Bei 401, 403 oder 429 wird die Abfrage abgebrochen. Nur einen einzelnen privaten
Machbarkeitstest starten; eine systematische Nutzung oder Veröffentlichung erfordert vorher
die Klärung der [DFB-Nutzungsbedingungen](https://www.dfb.de/nutzungsbedingungen) und
der erforderlichen Erlaubnis.

Optionaler Live-Einzeltest mit selbst gewählter Mannschafts-URL:

```bash
python ground_matches.py --team-url "https://www.fussball.de/mannschaft/..." --grounds /pfad/grounds-hamburg-details.json --limit 4 --output local-report.json
```

Alternativ komplett offline auf bereits lokal gespeicherten HTML-Dateien:

```bash
python ground_matches.py --plan-html team.html --details-dir details --grounds /pfad/grounds-hamburg-details.json --limit 4 --output local-report.json
```

Die Detaildateien müssen als `<Spiel-ID>.html` in `details` liegen. Den lokalen
Bericht nicht veröffentlichen; er enthält Spielplandaten.

## Verhalten und Grenzen

* Mannschaftstyp aus dem Seitenkopf; A-Junioren/-innen, Herren, Frauen, Senioren
  und Ü-Altersklassen. B-Jugend und jünger nicht unterstützt.
* Termin aus den sichtbaren Tabellenzeilen; zukünftige Termine in Europe/Berlin,
  eindeutige Spiel-ID, bekannte Absagekennzeichen und fehlende Anstoßzeiten filtern.
* Spielstättenname, Adresse, Untergrund aus dem Spielkopf. Zuordnung derzeit
  ausschließlich bei eindeutig gleichem Namen und normalisierter Straßenadresse plus PLZ.
  Abweichende Namen, mehrere Plätze an einer Adresse, unbekannte Plätze und fehlende
  Spielstätten bleiben zur manuellen Prüfung; keine Abschätzung aus dem Heimverein.
* Bericht nach Ground-ID, maximal fünf geprüfte Treffer, mit Quelllink und einer
  separaten Prüfliste. `complete: false` ist absichtlich immer gesetzt: Das sind
  **keine vollständigen nächsten fünf Spiele pro Ground**, sondern Stichprobendaten.
* Dynamische Detailinformationen, weitere Absagestatus, gemischte Mannschaftstypen,
  vollständige Staffelerfassung, eindeutige Spielstätten-Aliasse und Aktualisierung
  nach Spielverlegungen müssen vor einem produktiven Betrieb noch gelöst werden.
* Die produktive `index.html` und Firebase bleiben unverändert.
