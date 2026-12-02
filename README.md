# NZB Search Bridge

Die Bridge stellt einen Newznab-Endpunkt für das offizielle AIOStreams-Image bereit. Sie fragt die ausgewählten Prowlarr-Usenet-Indexer ab, vereinigt Einzelreleases und passende Staffelpacks und liefert NZBs unter eigenen Abruf-URLs. AIOStreams übernimmt SEL, Sortierung, seine Health Checks und die Wiedergabe mit der eingebauten NNTP-Engine. AIOStreams kann über seine offiziellen Image-Tags aktualisiert werden. [AIOStreams-Usenet-Dokumentation](https://aiostreams.org/guides/usenet/).

## Einrichtung

1. Lade das Image-Artefakt `nzb-search-amd64` aus dem GitHub-Actions-Lauf. Entpacke die ZIP-Datei und importiere auf dem Zielhost `docker load -i nzb-search-image.tar.gz`.
2. Kopiere `.env.example` nach `.env` und `people.example.json` nach `people.json`. Setze Prowlarr-Basis-URL, Prowlarr-API-Key und die IDs der gewünschten aktivierten Usenet-Indexer. Ersetze beide Beispiel-Keys in `people.json` durch unterschiedliche zufällige URL-sichere Werte mit mindestens 24 Zeichen, etwa mit `openssl rand -hex 24`. `daily_limit: null` bedeutet unbegrenzt, `100` erlaubt 100 Erstanfragen pro Tag und `0` sperrt neue Suchen. Der JSON-Name der Person ist der stabile Schlüssel ihres Zählers. Beim Drehen des API-Keys kann er gleich bleiben.
3. Setze `MEDIA_NETWORK` auf das vorhandene gemeinsame Docker-Netz und starte die Bridge mit `docker compose up -d`. `NZB_GRAB_URL` bezeichnet den von AIOStreams erreichbaren Ursprung für NZB-Abrufe. Das Beispiel verwendet `http://nzb-search:8080` und veröffentlicht keinen Port. Bei einem separaten Host verwende eine von AIOStreams erreichbare URL. Trage die Download-Ursprünge der Indexer in `PROWLARR_REDIRECT_HOSTS` ein. Für Standard-HTTPS genügt der Hostname. Für HTTP oder abweichende Ports verwende Schema und Port. Prowlarr leitet Usenet-Grabs weiter. Die Bridge folgt erlaubten Weiterleitungen intern. [Prowlarr-Newznab-Controller](https://github.com/Prowlarr/Prowlarr/blob/develop/src/Prowlarr.Api.V1/Indexers/NewznabController.cs#L187).
4. Verwende das offizielle Image `ghcr.io/viren070/aiostreams:latest` oder einen offiziellen Release-Tag. Richte darin den Wiedergabedienst **AIOStreams** mit deinem NNTP-Provider ein. Füge pro Nutzerkonfiguration genau einen Newznab-Preset mit diesen Einstellungen hinzu.

   | Einstellung | Wert |
   | --- | --- |
   | Indexer | **Custom** mit derselben vollständigen URL für alle, z. B. `http://nzb-search:8080/api` |
   | API Key | Persönlicher Key aus `people.json` |
   | Services | **AIOStreams** |
   | Search Mode | **Auto** |
   | Season/Episode Search Strategy | **Episode** |
   | Paginate Results | Aus. Die Bridge fragt die Prowlarr-Seiten intern ab. |
   | Use Multiple Instances | Aus |
   | Timeout | Zum Beispiel 30.000 ms für das Beispiel mit 4 s Metadaten- und 18 s Suchbudget |

   Lass den optionalen Zyclops-Proxy am Bridge-Preset ausgeschaltet, damit die Anfrage direkt zur Bridge geht. Schalte **Precache Next Episode** in limitierten Profilen aus, wenn die automatische Suche nach der nächsten Folge das Limit nicht verwenden soll. Bei gesperrten privaten Adressen in AIOStreams muss der Bridge-Ursprung für AIOStreams erreichbar sein. [Newznab-Preset](https://github.com/Viren070/AIOStreams/blob/v2.38.1/packages/core/src/presets/newznab.ts#L328-L378).
5. Lade bei späteren AIOStreams-Updates das offizielle Image wie gewohnt. In GitHub Actions ist zur reproduzierbaren Prüfung ein offizieller Release-Tag gesetzt. Eine Aktualisierung dieses Test-Tags erfordert nur einen neuen CI-Lauf.

Die Bridge nutzt standardmäßig Cinemeta für IMDb-Metadaten. Setze optional `NZB_TMDB_TOKEN` für zusätzliche Übersetzungen und Alternativtitel oder zur Auflösung von TMDb-IDs. Bei fehlenden Metadaten sind strukturierte ID-Abfragen weiterhin möglich. Titelvarianten und die Zuordnung unmarkierter Releases können dann fehlen. Der Prowlarr-API-Key bleibt in der Bridge. Das SQLite-Volume hält Zähler und NZB-Abruf-Zuordnungen über Neustarts hinweg fest.

Für Indexer mit großen Treffermengen fragt die Bridge standardmäßig bis zu zwei Seiten à 250 Treffer pro Suchvariante ab. Die primäre Titelsuche und bei Serien die Suche nach der Staffel laufen früh im Suchbudget. Bei der primären Filmsuche mit Titel und Jahr fragt sie Film und TV-HD gemeinsam ab, um falsch kategorisierte Filme zu finden. Der Newznab-Endpunkt liefert bis zu 500 zusammengeführte Ergebnisse pro Antwort. Falls deine `.env` noch `NZB_PAGE_SIZE=50` setzt, verwende `250` oder die vom Indexer unterstützte Seitengröße.

Für die Übernahme eines früheren Datenvolumes behalte die Namen der Personen in `people.json` bei, ersetze `accounts` durch `api_key` und entferne den alten gemeinsamen Token aus der Bridge-Konfiguration. Dieselben Personennamen behalten ihre Tagesbuchungen.

## Zählung

| Anfrage | Einheiten |
| --- | ---: |
| Angenommene Film-Erstanfrage am Bridge-Endpunkt | 1 |
| Angenommene Episoden-Erstanfrage mit Einzelfolgen und Staffelpacks | 1 |
| Prowlarr-Indexer, Varianten und interne Prowlarr-Seiten | 0 zusätzlich |
| `t=caps`, authentifizierter AIOStreams-Verbindungstest oder NZB-Abruf | 0 |
| Newznab-Folgeseite mit `offset>0` | 0. Die Bridge speichert bis zu 64 Ergebnismengen für fünf Minuten. Eine abgelaufene Ergebnisseite erfordert eine neue Erstanfrage. |
| AIOStreams liefert aus seinem Cache und sendet keine Anfrage | 0 |
| AIOStreams sendet erneut eine Erstanfrage, etwa durch Wiederholung, Datums-Fallback oder Hintergrund-Refresh | 1 je angenommener Anfrage |

Das Limit gilt je Person und Kalendertag in `NZB_TIMEZONE`, standardmäßig `Europe/Berlin`. Mehrere Geräte mit demselben Preset-Key teilen den Zähler. Eine angenommene Suche zählt auch bei einem späteren Indexerfehler. Bei erreichtem Limit liefert die Bridge HTTP 429 mit Newznab-Fehler, bevor sie Indexer kontaktiert. Für einen exklusiv limitierten Suchpfad sollten dieselben Indexer in den betreffenden Profilen über den Bridge-Preset eingebunden sein.

## Verifikation

GitHub Actions baut das Gateway-Image, führt die Gateway-Tests mit simulierten Indexern aus und startet das unveränderte offizielle AIOStreams-Image. Der Durchstich verwendet zwei Nutzerkonfigurationen. Er prüft das Limit nach Film und Episode sowie den nativen Abruf und die Folgeauswahl mit einem simulierten NNTP-Server.

Der Live-Abgleich gegen NZBRelay und AIOStreams mit echten Indexern und einem echten NNTP-Provider ist getrennt beschrieben. Für ihn ist eine x86-64 Linux-LXC mit 2 vCPU, 4 GiB RAM und 20 GiB Speicher eine geeignete Startgröße. Dazu kommen Docker mit Compose und die Berechtigung für Container und ein Bridge-Netz. Die LXC braucht Zugriff auf GitHub-Artefakte, Prowlarr, die Indexer-Downloadhosts, die Metadatenquellen und den NNTP-Provider. [Suchvergleich und Live-Prüfung](docs/suchvergleich.md).
