# egun_bot

Beobachtet eigene Suchen auf [eGun](https://www.egun.de) und meldet Schnäppchen per Telegram.
Der Bot liest nur die öffentliche Trefferliste. Er meldet sich nicht an, bietet nicht und kauft nicht.

Es gibt zwei Arten der Beobachtung, die sich kombinieren lassen:

- **`[[search]]`**: Du kennst Produkt und Preisgrenze. Kommt ohne Sprachmodell aus.
- **`[[market]]`**: Du hast nur eine grobe Idee. Der Bot ermittelt den üblichen Preis je Modell selbst.

## Feste Preisgrenze: `[[search]]`

| Einstellung | Meldung |
|---|---|
| `max_buy_now` | Sofort, wenn der Sofortkaufpreis höchstens so hoch ist. Erneut, wenn sich der Preis innerhalb der Grenze ändert. |
| `max_bid` | Einmal je Auktion, wenn sie in höchstens `ending_within_minutes` Minuten endet und der aktuelle Preis höchstens so hoch ist. |

Niedrige Gebote werden bewusst erst kurz vor Schluss gemeldet, weil sie vorher nichts über den Endpreis aussagen.
Versandkosten sind in den Preisen nicht enthalten.

## Üblicher Preis: `[[market]]`

1. Der Bot lädt einmal am Tag die beendeten Angebote zu deinem Suchbegriff. Als Verkauf zählt, was eGun mit
   "verkauft" kennzeichnet oder was mit mindestens einem Gebot geendet hat. Verkäufe über Preisvorschlag
   zählen nicht, weil der tatsächliche Preis nicht sichtbar ist.
2. Ein Sprachmodell (Claude) liest aus jedem Titel, ob das Angebot zu deiner Beschreibung `wanted` passt,
   welches Modell es ist, ob es neu oder gebraucht ist und ob Zubehör dabei ist. Es erhält nur Titel und
   Zustandsangabe, keine Preise. Jeder Titel wird nur einmal eingeordnet.
3. Der übliche Preis ist der Median der Verkäufe desselben Modells aus den letzten 365 Tagen. Gebrauchtes wird
   nie mit Neupreisen verglichen, Angebote mit Zubehör fließen nicht in den üblichen Preis ein.
4. Gibt es weniger als `min_sales` Verkäufe, dienen die Preisforderungen anderer Angebote als Ersatz. Die Meldung
   sagt das ausdrücklich, denn solche Preise liegen oft zu hoch. Reicht auch das nicht, gibt es keine Meldung.
5. Gemeldet wird, was mindestens `discount_percent` Prozent darunter liegt: Sofortkauf sofort, Auktionen kurz vor
   Schluss.

Eine Übersicht aller Modelle mit üblichen Preisen, nützlich zur Entscheidungsfindung:

```bash
.venv/bin/python -m egun_bot --market
```

Das Sprachmodell kostet Geld pro Nutzung und braucht einen API-Schlüssel aus der
[Claude Console](https://platform.claude.com). Setze dort ein Ausgabenlimit. Das Modell lässt sich mit `model` in
`config.toml` wechseln, `claude-haiku-5-5` ist deutlich billiger als die Voreinstellung.

## Installation auf dem Raspberry Pi

Voraussetzung ist Python 3.11 oder neuer (Raspberry Pi OS ab "Bookworm"). Die Anleitung nimmt den
Benutzer `pi` und den Ordner `/home/pi/egun_bot` an.

1. Projekt holen und Abhängigkeiten installieren. Bei einem privaten Repository fragt Git nach einer Anmeldung.

   ```bash
   cd ~ && git clone https://github.com/dmnc0344/egun_bot.git && cd egun_bot
   ```

   ```bash
   python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
   ```

2. Telegram-Bot anlegen: In Telegram `@BotFather` öffnen, `/newbot` senden und den Anweisungen folgen.
   Das Token in eine nur für dich lesbare Datei `.env` eintragen:

   ```bash
   cp .env.example .env && chmod 600 .env && nano .env
   ```

3. Dem neuen Bot in Telegram eine beliebige Nachricht senden. Danach die eigene Chat-ID anzeigen und
   ebenfalls in `.env` eintragen:

   ```bash
   .venv/bin/python -m egun_bot --chat-id
   ```

   ```bash
   .venv/bin/python -m egun_bot --test-telegram
   ```

4. Suchen festlegen:

   ```bash
   cp config.example.toml config.toml && nano config.toml
   ```

   Für `[[market]]` zusätzlich den API-Schlüssel als `ANTHROPIC_API_KEY` in `.env` eintragen.

5. Probelauf. Er zeigt die Meldungen nur an und merkt sie sich nicht:

   ```bash
   .venv/bin/python -m egun_bot --dry-run
   ```

   Erscheinen zu viele Treffer, die Grenzen oder `exclude` anpassen. Beim ersten echten Start wird jeder
   dieser Treffer einzeln gemeldet.

6. Als Dienst einrichten, der auch nach einem Neustart läuft. Bei anderem Benutzer oder Ordner vorher
   `deploy/egun-bot.service` anpassen.

   ```bash
   sudo cp deploy/egun-bot.service /etc/systemd/system/ && sudo systemctl enable --now egun-bot
   ```

   Protokoll ansehen:

   ```bash
   journalctl -u egun-bot -f
   ```

Nach Änderungen an `config.toml` den Dienst neu starten:

```bash
sudo systemctl restart egun-bot
```

## Hinweise und Grenzen

- `exclude` und `must_contain` prüfen Wortteile im Titel, ohne Groß- und Kleinschreibung zu beachten.
  `exclude = ["montage"]` verwirft also auch "Zielfernrohr mit Montage".
- Das Sprachmodell kann Titel falsch einordnen. Prüfe vor einem Kauf immer das Angebot und die Vergleichsangebote.
- Je Suche werden höchstens 1.000 Angebote geprüft, die am frühesten endenden zuerst. Wird die Grenze
  erreicht, steht eine Warnung im Protokoll.
- Schlägt eine Suche dreimal in Folge fehl, kommt eine Warnung per Telegram. Das geschieht zum Beispiel,
  wenn eGun die Seite umbaut. Dann muss `egun_bot/egun.py` angepasst werden.
- Ist der Raspberry Pi aus oder offline, werden Auktionen, die in dieser Zeit enden, nicht gemeldet.
- Stand 23.12.2026 sperrt die robots.txt von eGun die Suche nicht, und die AGB enthalten keine Regel zu
  automatisierten Abrufen. Beides kann sich ändern. Der Bot fragt höchstens alle 5 Minuten ab und wartet
  3 Sekunden zwischen zwei Seiten.

## Tests

```bash
.venv/bin/pip install pytest && .venv/bin/python -m pytest
```
