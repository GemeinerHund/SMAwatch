# SMAwatch: SOX-Trend + Volatility Targeting (S&P 500 zur Info)

Läuft jeden US-Börsentag **2 Stunden nach Handelsstart** (11:30 Uhr New York = ca. 17:30 Uhr deutscher Zeit) als GitHub Action:

- holt den aktuellen Kurs plus die Tagesschlusskurse (Yahoo Finance, Ersatzquelle Stooq)
- vergleicht den Kurs mit dem SMA (n-1 Schlusskurse + aktueller Kurs, wie im Live-Chart):
  S&P 500 (`^GSPC`) und SOX (`^SOX`) jeweils mit dem **160d SMA**
- rechnet die Strategie **„Trend + SOX (1x), sonst Geldmarkt“ mit Volatility Targeting**:
  - SOX > SMA160 → SOX-Quote = min(100 %, 30 % / realisierte 20-Tage-Volatilität des SOX), Rest Geldmarkt
  - SOX < SMA160 → 100 % Geldmarkt
  - Volatilität = Standardabweichung der letzten 20 täglichen Log-Renditen × √252
  - der S&P 500 wird nur noch zur Info angezeigt
- schickt eine Push-Nachricht über **ntfy** aufs Handy, Titel z. B. `SOX 74 % · Geldmarkt 26 %`
  - täglich: SOX-Quote, Trend, Volatilität, Veränderung zu gestern, dazu Stand von SOX und S&P 500
  - wenn der **SOX-Trend dreht** (SOX heute auf der anderen Seite des SMA160 als beim gestrigen Schluss): höchste Priorität mit 🚨
- aktualisiert die Status-Webseite (`docs/`, über GitHub Pages)

An US-Feiertagen kommt keine Nachricht.

## Einrichtung (einmalig, ca. 5 Minuten)

1. **Repo**: öffentliches Repo anlegen und diese Dateien hineinlegen.
   (Öffentlich, weil GitHub Pages bei privaten Repos im Gratis-Plan nicht geht.
   Im Repo liegt nichts Geheimes – das ntfy-Topic ist ein Secret.)
2. **Secret**: Settings → Secrets and variables → Actions → *New repository secret*
   - Name: `NTFY_TOPIC`
   - Wert: dein Topic-Name (lang und zufällig, wie ein Passwort)
3. **Webseite**: Settings → Pages → *Deploy from a branch* → `main` / `/docs` → Save.
   Adresse danach: `https://<dein-user>.github.io/<repo-name>/`
   Tipp: auf dem Handy öffnen → Teilen → „Zum Home-Bildschirm“, dann wirkt sie wie eine App.
4. **Handy**: App **ntfy** installieren (iOS/Android, gratis) → „+“ → Topic
   `<dein-topic>` abonnieren.
5. **Test**: Actions → *200d SMA Watch* → *Run workflow*. Nach ca. 30 Sekunden
   kommt die erste Nachricht, die Webseite ist danach gefüllt.

## Optionen

- **Nur bei Trendwechsel benachrichtigen**: Settings → Secrets and variables →
  Actions → Reiter *Variables* → `ONLY_ON_CROSS` = `true`.
- **Uhrzeit ändern**: Die Cron-Zeiten in `.github/workflows/sma-watch.yml` (UTC) und
  `CHECK_AFTER` (frühester Prüfzeitpunkt New Yorker Zeit, Standard 11:15) anpassen.
- Ein manueller Lauf (*Run workflow*) prüft sofort, egal zu welcher Uhrzeit.

## Hinweise

- Das Topic ist wie ein Passwort: wer es kennt, kann die Nachrichten mitlesen.
  Nicht öffentlich posten.
- GitHub startet geplante Läufe manchmal 5–30 Minuten später.
- Kreuzung = heutiger Kurs auf der anderen Seite des SMA als der gestrige Schlusskurs.
- Schlägt der Datenabruf fehl, kommt eine Warn-Nachricht und GitHub schickt eine E-Mail.
