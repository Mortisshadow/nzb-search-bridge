# NZB Search Bridge

Die Bridge stellt einen Newznab-Endpunkt für das offizielle AIOStreams-Image bereit. AIOStreams bestimmt anhand der gemeldeten Indexer-Fähigkeiten die Grundabfrage. Die Bridge gibt deren Suchparameter an Prowlarr weiter und ergänzt bei verfügbaren Metadaten gezielte Titelabfragen für deutsche Releases und passende Staffelpacks. AIOStreams übernimmt den Folgenabgleich, SEL, Sortierung, Health Checks und die Wiedergabe mit seiner eingebauten NNTP-Engine. AIOStreams lässt sich über seine offiziellen Image-Tags aktualisieren. [AIOStreams-Usenet-Dokumentation](https://aiostreams.org/guides/usenet/)

## Einrichtung

1. Öffne [GitHub Releases](https://github.com/Mortisshadow/nzb-search-bridge/releases/latest) und lade `nzb-search-image.tar.gz` und `nzb-search-image.tar.gz.sha256` herunter. Hole `compose.yaml`, `.env.example` und `people.example.json` aus demselben Release-Tag. Prüfe auf dem x86-64-Docker-Host das Archiv mit `sha256sum -c nzb-search-image.tar.gz.sha256` und importiere es mit `docker load -i nzb-search-image.tar.gz`.
2. Kopiere `.env.example` nach `.env` und `people.example.json` nach `people.json`. Setze Prowlarr-Basis-URL, Prowlarr-API-Key und die IDs der gewünschten aktivierten Usenet-Indexer. Ersetze beide Beispiel-Keys in `people.json` durch unterschiedliche zufällige URL-sichere Werte mit mindestens 24 Zeichen, etwa mit `openssl rand -hex 24`. Der Container muss `people.json` als UID `10001` lesen können. `daily_limit: null` bedeutet unbegrenzt, `100` erlaubt 100 Erstanfragen pro Tag und `0` sperrt neue Suchen. Der JSON-Name der Person ist der stabile Schlüssel ihres Zählers. Beim Drehen des API-Keys kann er gleich bleiben.
3. Setze `MEDIA_NETWORK` auf ein bestehendes Docker-Netz, über das die Bridge Prowlarr erreicht und AIOStreams die Bridge erreicht. `NZB_GRAB_URL` ist der von AIOStreams erreichbare Ursprung für NZB-Abrufe. Das Compose-Beispiel verwendet `http://nzb-search:8080` und veröffentlicht keinen Port. Bei einem separaten Host stelle der Bridge einen für AIOStreams erreichbaren Ursprung bereit, etwa über einen vorhandenen Reverse-Proxy. Trage die tatsächlichen Download-Ursprünge der Indexer in `PROWLARR_REDIRECT_HOSTS` ein. Für Standard-HTTPS genügt der Hostname. Für HTTP oder abweichende Ports verwende Schema und Port. Bei Treasure Maps ist der Downloadhost `file.treasure-maps.com`. Prowlarr leitet NZB-Abrufe dorthin weiter und die Bridge folgt der erlaubten Weiterleitung intern. Starte die Bridge mit `docker compose up -d` und prüfe mit `docker compose ps`, dass sie gesund ist. [Prowlarr-Newznab-Controller](https://github.com/Prowlarr/Prowlarr/blob/develop/src/Prowlarr.Api.V1/Indexers/NewznabController.cs#L187)
4. Verwende das offizielle Image `ghcr.io/viren070/aiostreams:latest` oder einen offiziellen Release-Tag. Richte darin den Wiedergabedienst **AIOStreams** mit deinem NNTP-Provider ein. Füge pro Nutzerkonfiguration genau einen Newznab-Preset mit diesen Einstellungen hinzu.

   | Einstellung | Wert |
   | --- | --- |
   | Indexer | **Custom** mit derselben vollständigen URL für alle, z. B. `http://nzb-search:8080/api` |
   | API Key | Persönlicher Key aus `people.json` |
   | Services | **AIOStreams** |
   | Search Mode | **Auto** |
   | Season/Episode Search Strategy | **Episode** |
   | Paginate Results | Optional. **Ein** empfiehlt sich, wenn mehrere Indexer mehr als 500 gemeinsame Kandidaten liefern können. Folgeseiten kommen aus dem Bridge-Snapshot und kosten keine weitere Einheit. |
   | Use Multiple Instances | Aus |
   | Timeout | Zum Beispiel 30.000 ms für das Beispiel mit 4 s Metadaten- und 18 s Suchbudget |

   Lass den optionalen Zyclops-Proxy am Bridge-Preset ausgeschaltet, damit die Anfrage direkt zur Bridge geht. Schalte **Precache Next Episode** in limitierten Profilen aus, wenn die automatische Suche nach der nächsten Folge das Limit nicht verwenden soll. Für den internen Docker-Namen muss AIOStreams private URLs zulassen. Setze auf deiner eigenen vertrauenswürdigen AIOStreams-Instanz bei Bedarf `ALLOW_PRIVATE_URLS=true` und starte AIOStreams neu. [Newznab-Preset](https://github.com/Viren070/AIOStreams/blob/v2.38.1/packages/core/src/presets/newznab.ts#L328-L378)
5. Teste den Newznab-Preset mit **Test Connection** und rufe anschließend je einen Film und eine Serienfolge auf. Prüfe, dass ein angezeigter NZB über den Wiedergabedienst **AIOStreams** geöffnet wird. Lade bei späteren AIOStreams-Updates das offizielle Image wie gewohnt. Für ein Bridge-Update importiere das Archiv aus dem neuen Release mit `docker load` und führe `docker compose up -d` im selben Verzeichnis aus. Das bestehende Datenvolume und die unveränderten Personennamen behalten die Tageszähler und NZB-Zuordnungen.

Die [Konfigurationsreferenz](docs/konfiguration.md) erklärt alle Variablen aus `.env.example` mit ihren Standardwerten und zeigt ein Beispiel für ein gemeinsames Docker-Netz.

Die Bridge nutzt standardmäßig Cinemeta für IMDb-Metadaten. Sie kann eine in den nativen Indexer-Treffern gemeinsam ausgewiesene TVDB-/IMDb- oder TMDb-/IMDb-Zuordnung für die Auflösung verwenden. Setze optional `NZB_TMDB_TOKEN` für deutsche Übersetzungen und Alternativtitel sowie für die Auflösung von TVDB- oder TMDb-IDs ohne passende IMDb-Zuordnung im Feed. Native Treffer bleiben auch bei fehlenden Metadaten verfügbar. Der Prowlarr-API-Key liegt ausschließlich in der Bridge. Das SQLite-Volume hält Zähler und NZB-Abruf-Zuordnungen über Neustarts hinweg fest.

Bei mehreren Indexern meldet die Bridge die gemeinsamen Newznab-Suchmöglichkeiten. Reine Textsuchen reicht sie direkt weiter. Die erste Seite der von AIOStreams gewählten Grundabfrage steht vor den Ergänzungen. Die Bridge fragt für Ergänzungen standardmäßig bis zu zwei Seiten à 250 Treffer pro Variante ab. Die Gesamtzahl der Varianten inklusive Grundabfrage ist durch `NZB_VARIANTS` begrenzt. Der Newznab-Endpunkt liefert bis zu 500 Ergebnisse pro Antwort und hält bis zu 1.000 Kandidaten je Suche für Folgeseiten vor. Falls deine `.env` noch `NZB_PAGE_SIZE=50` setzt, verwende `250` oder die vom Indexer unterstützte Seitengröße.

Verwende bei Bedarf `REQUEST_HEADER_OVERRIDES=[nzb_grabs]:{sabnzbd}` in AIOStreams, wenn dein Indexer den SABnzbd-User-Agent für NZB-Abrufe erwartet. Die Einstellung gehört zur AIOStreams-Konfiguration.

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

GitHub Actions baut das Gateway-Image, prüft es mit simulierten Indexern und startet das unveränderte offizielle AIOStreams-Image. Der Durchstich vergleicht den direkten Newznab-Preset mit zwei Bridge-Profilen. Er prüft native Basistreffer, ein zusätzliches deutsches Staffelpack, das Tageslimit sowie Abruf und Folgeauswahl mit einem simulierten NNTP-Server.

Ein gepushter Versions-Tag wie `v0.1.0` löst denselben Build und dieselben Tests aus. Bei Erfolg veröffentlicht der Workflow das getestete Image und seine SHA-256-Prüfsumme als GitHub Release. Für normale CI-Läufe bleibt das Image sieben Tage als Actions-Artefakt verfügbar.

Der Live-Abgleich gegen NZBRelay und AIOStreams mit echten Indexern und einem echten NNTP-Provider ist getrennt beschrieben. Für ihn ist eine x86-64 Linux-LXC mit 2 vCPU, 4 GiB RAM und 20 GiB Speicher eine geeignete Startgröße. Dazu kommen Docker mit Compose und die Berechtigung für Container und ein Bridge-Netz. Die LXC braucht Zugriff auf GitHub-Artefakte, Prowlarr, die Indexer-Downloadhosts, die Metadatenquellen und den NNTP-Provider. [Suchvergleich und Live-Prüfung](docs/suchvergleich.md).
