# Suchvergleich: AIOStreams und NZBRelay

## Quellenstand und Aussagegrenzen

Verglichen sind die Quellstände **Viren070/AIOStreams `f8313a4d6fb02851aeaf08b3056f94bfb455a31c`** und **NZBRelay `9f7142d79a83fdf8e43b457fed993dbf29d4b9f1`**. Die Quellen und die simulierten CI-Feeds belegen die beschriebenen Suchpfade und Fixture-Erwartungen. Trefferquote, Suchdauer und tatsächliche Indexer-Unterstützung sind Gegenstand des Live-Tests.

## Wie die Suchpfade arbeiten

| Bereich | AIOStreams | NZBRelay |
| --- | --- | --- |
| **Direktes Newznab** | `BaseNabAddon` fragt die Fähigkeiten ab und wählt für Filme `movie`, für Serien `tvsearch` (sonst generisches `search`). Bei IDs wird für Serien TVDB bevorzugt, danach IMDb, TMDB und TVDB; Staffel/Folge werden nur gemäß gemeldeter Fähigkeiten angehängt. Eine Titelabfrage entsteht, wenn kein verwendbarer ID-Parameter im Plan ist. [Suchparameter und ID-Auswahl](https://github.com/Viren070/AIOStreams/blob/f8313a4d6fb02851aeaf08b3056f94bfb455a31c/packages/core/src/builtins/base/nab/addon.ts#L88-L197), [Suchfunktion und Fallback](https://github.com/Viren070/AIOStreams/blob/f8313a4d6fb02851aeaf08b3056f94bfb455a31c/packages/core/src/builtins/base/nab/addon.ts#L331-L360) | `searchNewznabIndexers` fragt pro Indexer dessen Fähigkeiten ab, filtert IDs/Parameter und ruft die Indexer parallel auf. Ein Plan mit ID-Tokens wird nur an Indexer geschickt, die die erforderlichen Parameter melden; ohne ID-Tokens wird er als Textsuche ausgeführt. [Capabilities und Filter](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/src/services/newznab.js#L297-L418), [parallele Indexerabfragen](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/src/services/newznab.js#L979-L1074) |
| **Prowlarr** | Der eingebaute Prowlarr-Pfad ruft `/api/v1/indexer`, `/tag` und `/search` auf. Er baut Textabfragen aus Titeln und sendet je Anfrage den passenden Satz Indexer-IDs an Prowlarr; das ist ein anderer Pfad als AIOStreams’ direkt konfigurierter Newznab-Indexer. [Auswahl und Abfrage](https://github.com/Viren070/AIOStreams/blob/f8313a4d6fb02851aeaf08b3056f94bfb455a31c/packages/core/src/builtins/prowlarr/addon.ts#L132-L233), [Prowlarr-API und Suchcache](https://github.com/Viren070/AIOStreams/blob/f8313a4d6fb02851aeaf08b3056f94bfb455a31c/packages/core/src/builtins/prowlarr/api.ts#L81-L178) | Der Relay-Newznab-Pfad ruft einzelne konfigurierte Newznab-Endpunkte auf. In der Stream-Suche werden daneben Manager-Pläne ausgeführt; die Ergebnisse beider Wege fließen in die Aggregation. Für einen fairen Vergleich müssen die tatsächlich befragten Indexer auf beiden Seiten übereinstimmen. [Relay-Aufrufe und Aggregation](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/server.js#L2835-L2850), [Newznab-Requestparameter](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/src/services/newznab.js#L692-L737) |
| **Titel und Anime** | `buildQueries` kann den Primärtitel, alle Titel, Originaltitel, Scene-Titel oder konfigurierte Sprachcodes verwenden. Die Auswahl wird nach Hostname, erkanntem Indexernamen, Add-on-ID und Wildcard aufgelöst. Serienanfragen ergänzen je nach Metadaten Sxx-, Episoden- und absolute Episodenformen; Anime-Treffer können absolute Folgennummern verwenden. [Titelsprachen-Auflösung](https://github.com/Viren070/AIOStreams/blob/f8313a4d6fb02851aeaf08b3056f94bfb455a31c/packages/core/src/builtins/utils/general.ts#L144-L194), [Titelwahl und Query-Erzeugung](https://github.com/Viren070/AIOStreams/blob/f8313a4d6fb02851aeaf08b3056f94bfb455a31c/packages/core/src/builtins/base/debrid.ts#L486-L640) | Relay löst Anime-IDs in westliche IDs und Titellisten auf, lädt lokalisierte TMDb-Titel und erzeugt normalisierte Textpläne. Für Anime können bekannte ASCII-Titelvarianten ergänzend gesucht werden. [Anime-ID-Auflösung](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/server.js#L2172-L2194), [TMDb-Titel und Anime-Pläne](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/server.js#L3072-L3144) |
| **Episoden und Staffel-Packs** | Die Newznab-Option steuert Episode, Staffel, dynamische Auswahl (laufende Staffel bevorzugt Folge) oder Folge mit Staffel-Fallback. Beim Fallback wird die Staffelabfrage nur bei null Episodentreffern ausgeführt. [Strategie](https://github.com/Viren070/AIOStreams/blob/f8313a4d6fb02851aeaf08b3056f94bfb455a31c/packages/core/src/builtins/base/nab/addon.ts#L220-L241), [Fallback-Ablauf](https://github.com/Viren070/AIOStreams/blob/f8313a4d6fb02851aeaf08b3056f94bfb455a31c/packages/core/src/builtins/base/nab/addon.ts#L265-L315) | Relay erstellt zusätzlich bis zu drei Staffel-Pack-Textpläne. Standardformen sind „Sxx Complete“, „Season N“ und eine Anime-/Titelalias-Variante; die einfache Sxx-Abfrage ist, wenn kein Alias vorliegt, als Fallback markiert. Ergebnisse werden auf Titel, Staffel und Pack-Abdeckung geprüft. [Pack-Pläne](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/server.js#L3147-L3219), [Pack- und Episodenklassifikation](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/src/utils/episodeMatching.js#L95-L117), [Pack-Erkennung](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/src/utils/episodeMatching.js#L186-L255) |
| **Cache und Duplikate** | Prowlarr-Suchergebnisse werden mit URL, Abfrage, Indexer-IDs, Limit und Offset als Schlüssel gespeichert; vorhandene Treffer werden sofort geliefert und im Hintergrund erneuert. Newznab dedupliziert außerdem identische NZB-URLs; spätere AIOStreams-Filter können weitere Duplikate behandeln. [Prowlarr-Cache](https://github.com/Viren070/AIOStreams/blob/f8313a4d6fb02851aeaf08b3056f94bfb455a31c/packages/core/src/builtins/prowlarr/api.ts#L140-L174), [Newznab-Ergebnisabbildung](https://github.com/Viren070/AIOStreams/blob/f8313a4d6fb02851aeaf08b3056f94bfb455a31c/packages/core/src/builtins/newznab/addon.ts#L64-L112) | Die Zusatzsuche für Packs nutzt Single-Flight und Snapshots: Standard-TTLs sind 12 h für Treffer, 30 min für leere Antworten, 60 min für partielle Ergebnisse und 2 min bis zum erneuten Versuch nach Fehlern. Sie läuft standardmäßig im Hintergrund, kann bei fehlenden Episodentreffern kurz abgewartet werden und wird erneut genutzt, falls die Episodenkandidaten später herausgefiltert werden. Der finale Ergebnisstrom durchläuft zusätzlich die konfigurierbare Deduplizierung. [Cache-Zustände und TTLs](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/src/services/seasonPackSearch.js#L1-L28), [Hintergrundsuche und Rescue](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/server.js#L3869-L3915), [Filter-Rescue und Dedupe](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/server.js#L4190-L4219), [Dedupe-Schritt](https://gitlab.com/UmbraMortis/nzbrelay/-/blob/9f7142d79a83fdf8e43b457fed993dbf29d4b9f1/server.js#L3932-L3950) |

Relay erstellt die Pack-Pläne in `server.js`, ruft `seasonPackSearch.getOrStart` auf und kann die Snapshots auch nach der ersten Filterung nutzen. Die Bridge verwendet die vom offiziellen AIOStreams-Preset gesendete Abfrage als Basis. Sie fügt Treffer aus den zusätzlichen Abfragen in `plan_supplements` an, bevor AIOStreams die gemeinsame Liste verarbeitet.

## Simulierte Fixture-Beispiele aus diesem Projekt

Die folgenden Ergebnisse verwenden künstliche Releases. Der Test hält die Indexer-Antworten fest und ändert die ausgeführte Suchvariante. Der Primärtitel-Lauf dient jeweils als Vergleich für die Zusatzabfragen.

| Eingabe | Erwartete Query-/Merge-Wirkung laut Fixture | Was das nicht belegt |
| --- | --- | --- |
| `tvdbId=42`, TVDB-Staffel 2, Folge 7, Titel `Example Show` | Die native `tvsearch` mit TVDB-ID und `season=2, ep=7` läuft zuerst. Bei aufgelösten Metadaten kommen Titelabfragen für Folge und Staffel sowie `Example Show S02 German` hinzu. | Ob alle beteiligten Indexer die Parameter unterstützen und tatsächlich Pack-Treffer liefern. |
| Film `Example`, Jahr 2021, IMDb `tt9` | Ein `movie`-Plan mit `imdbid=9` und eine Textvariante `Example 2021`. | Ob die Textsuche den Film vom gleichnamigen Remake trennt. |
| Anime `Show`, absolut Folge 15 | Eine Queryvariante `Show 15` ist vorgesehen. | Ob der Indexer absolute Anime-Nummerierung verwendet. |
| Film `The Example` / `Das Beispiel`, 2021 | Die Anfrage mit Primärtitel bleibt im Feed leer. `Das Beispiel 2021` liefert `Das.Beispiel.2021.GERMAN.1080p-GROUP`. | Ob der lokalisierte Titel für echte Indexer in AIOStreams' Metadaten verfügbar ist. |
| Anime `星の旅` / `Star Journey`, S02E03, absolut Folge 15 | `星の旅 S02E03` bleibt im Feed leer. `Star Journey 15` liefert `[Fansub] Star Journey - 15v2 [1080p]` innerhalb der ersten acht Varianten. | Ob reale Animefolgen dieselbe Zählweise verwenden. |
| `Example.Show.S02E07.1080p.WEB-DL`, `...2160p...`, `...S02.COMPLETE` sowie Kopie über zweiten Indexer | Gleicher Titel und Größe über Indexer hinweg bzw. doppelte GUID werden zusammengeführt; abweichende Auflösung und Staffel-Pack bleiben; `S03E01` wird ausgeschlossen. | Reale Release-Titelkonventionen, Größenangaben oder Nutzbarkeit der NZBs. |

Die zugrunde liegenden Erwartungen stehen in [Query-Fixtures](../tests/test_search.py#L28-L49) und [Merge-Fixtures](../tests/test_search.py#L52-L82). Die Merge-Regeln selbst stehen in [merge_releases](../nzb_search/search.py#L224-L290).

## Isolierter Episodentest in GitHub Actions

Der Workflow [Episode API budget](../.github/workflows/episode.yml) zählt bei einem simulierten Newznab-Endpunkt Suchanfragen, NZB-Abrufe und Abfragen der unterstützten Funktionen (`caps`) getrennt. Das Messfenster beginnt nach der Einrichtung und unmittelbar vor der Suche nach **Copper Valley S02E07**. Die Zähler umfassen weder Metadaten noch den Datenverkehr zum simulierten NNTP-Provider.

Der Job `fixture` spricht den Mock direkt an. Alle weiteren Jobs setzen für jeden Clientpfad eine frische Prowlarr-Instanz mit einem einzigen Indexer vom Typ Generic Newznab dazwischen. Bei AIOStreams bedeutet `direct`, dass die Bridge entfällt. Alle Dienste laufen in internen Docker-Netzen. Die externen Dienste für Metadaten, Newznab und NNTP sind simuliert.

Vor der Messung fordert der Test für einen Beispieltreffer die Weiterleitung von Prowlarr an, prüft HTTP 301 und vergleicht den vollständigen Ziel-Link mit der Vorgabe des Feeds. Die Kontrollanfrage folgt der Weiterleitung nicht. Diese Vorbereitung kann bereits die Abfrage der Fähigkeiten auslösen.

| Job mit Prowlarr | Vom Feed vorgegebenes NZB-Ziel | Erwartetes Ergebnis |
|---|---|---|
| `prowlarr` | Indexer selbst mit Serien-ID, Release und eigenem API-Schlüssel | Anfrage behält diese Parameter unverändert |
| `files` | Separater Container mit zufälligem Ticket pro Release | Am Downloadhost kommt ausschließlich der vorgesehene Ticket-Parameter an |
| `expired` | Gleicher Ticket-Aufbau, Downloadhost antwortet mit HTTP 410 | Kein ausgelieferter NNTP-Artikel und bei Sonarr kein Auftrag in SABnzbd |

Der separate Downloadhost akzeptiert als NZB-Anfrage nur einen GET auf den genauen Ticket-Link. Die Prüfungen suchen nach einem angekündigten Request-Body, Schlüsseln, Ticket-Kopien und bekannten Markern für interne Dienst-URLs, Serie, Release, Dateinamen und Artikel-ID in Headern. Alle Schlüssel und Tickets sind synthetisch. Die Auswertung erfasst keine vollständigen HTTP-Mitschnitte und sagt nichts über unbekannte oder verschlüsselte Felder aus.

Der Mock prüft den Zielhost, die Serienzuordnung aller Suchen und mindestens eine erweiterte TV-Abfrage mit passender IMDb-ID, Staffel und Episode. Er zählt getrennt für Suche und NZB-Abruf, ob der Indexerschlüssel im Parameter `apikey` steht und ob ein `X-Api-Key`-Header ankommt. Der Test prüft Header und URL-Parameter auf die bekannten internen Testschlüssel im Klartext und nach einmaliger URL-Dekodierung. Er prüft außerdem auf `Authorization`, `Proxy-Authorization`, `Cookie`, `Referer`, `Forwarded`, `X-Forwarded-For` und `X-Real-IP`. Der Bericht enthält Zähler und Prüfergebnisse, keine vollständigen Anfragen.

- AIOStreams startet für jeden Versuch frisch, direkt oder mit der Bridge. Die NZB bleibt gleich. Bei verfügbarem Artikel prüft der Test die ersten 64 Bytes. Der Job `fixture` prüft zusätzlich bei fehlendem Artikel die Fehlerweiterleitung und bestätigt am Provider, dass keine Artikeldaten geliefert wurden.
- Sonarr übergibt das Einzelrelease an SABnzbd. Der Test misst denselben Auftrag zweimal, zuerst in der pausierten Warteschlange und dann nach Abschluss. Beide Zeilen sind kumulativ. Der Runner vergleicht die vollständige Datei mit den synthetischen Testdaten.

Die Zähler im Actions-Bericht messen die Last an dieser Schnittstelle. Eine erfolgreiche Datenübertragung lässt sich erst durch die separaten Prüfungen am Provider und am Client bestätigen. Kein Test spielt ein Video ab.

## Wiederholbarer Vergleich in einer Test-LXC

### Vorbereitung

1. Eine isolierte Test-LXC mit **Ubuntu 24.04, 2 vCPU, 4 GB RAM und 20 GB Speicher** bereitstellen. Sie benötigt Netzwerkzugriff auf beide Testdienste, denselben Prowlarr-/Indexerbestand und die freigegebenen Newznab-Endpunkte. Zugangsdaten bleiben in der jeweiligen Testkonfiguration und gehören weder in Screenshots noch ins Protokoll.
2. Beide Referenzsysteme mit den oben genannten Revisionen starten. Die Bridge als Newznab-Preset im offiziellen AIOStreams-Image einbinden. Jeweils getrennte Konfigurations- und Cache-Verzeichnisse verwenden. AIOStreams als Referenz mit einem direkten Newznab-Preset auf Prowlarrs `/<indexer-id>/api` testen. Das eingebaute Prowlarr-Preset über `/api/v1/search` kann als weitere Referenz dienen. NZBRelay und die Bridge auf denselben Manager-Indexerbestand konfigurieren.
3. Für jede Quelle eine Zuordnungstabelle der aktiven Indexer anlegen: **Prowlarr-ID**, Relay-`dedupeKey`/Endpunkt, angezeigter Indexername und aktivierter Status. Nur identische Indexer-Identitäten in den Ergebnisvergleich aufnehmen; wenn IDs nicht systemübergreifend gleich sind, beide IDs samt Zuordnung festhalten.
4. Ein festes, datenschutzfreies Medienmanifest speichern. Pro Eintrag genau dieselbe ID, Typ, Primärtitel, Aliasliste, Jahr und Staffel/Folge für beide Seiten verwenden. Die Suite sollte mindestens Film mit Jahr, Serienepisode, laufende Staffel, Staffelpack, Animealias/absolute Folge und datumsbasierte Serie enthalten. IDs und Titellisten nicht zwischen Läufen aus Metadaten neu auflösen lassen.

### Ablauf

1. Uhrzeit, Revision, Konfiguration, aktive Indexer, Suchmodus und Cachezustand dokumentieren. Eine Prozessneustart-Runde als **App-Kaltstart** ausführen; sie leert nicht zwingend Prowlarr- oder Indexer-Caches. Den zweiten Aufruf mit identischem Inhalt als **Warmwiederholung** erfassen. Cachezustände nicht als gleichwertig annehmen, sondern für jede Seite einzeln protokollieren.
2. Je Medienfall dieselbe Anfrage an alle drei Systeme senden. Bei Serien Episode, Staffelpack und gegebenenfalls Anime- oder Datumsvarianten einzeln erfassen. Queryform, aufgerufene Indexer-IDs, Fähigkeiten, Seitenzahl, Timeout und Teilfehler zusammen mit der Ergebnisliste protokollieren.
3. Ergebnisse je Indexer anhand von Indexer-Identität, Titel, Größe und Erscheinungsdatum abgleichen. NZB-URLs nicht ungeschützt exportieren; für den Vergleich reicht ein lokaler Hash der URL oder GUID. Gleiche Releases mit abweichenden Metadaten separat markieren.
4. Mindestens drei Wiederholungen pro Fall durchführen, dabei eine Kaltstart- und zwei Warmwiederholungen. Live-Treffer können sich ändern; deshalb Zeitstempel, Indexerantwortstatus und Cachezustand jeder Runde aufbewahren.

### Pro Ergebnis und Lücke protokollieren

| Feld | Aufzeichnung |
| --- | --- |
| Fall / Anfrage | Fixture-ID; `movie`/`series`; Primärtitel und Alias; Jahr; Staffel/Folge; Anime-/Airdate-Flag |
| Implementierung / Lauf | AIOStreams, NZBRelay oder Bridge, jeweils mit Revision, Zeitstempel, Cachezustand, Dauer und Ergebnisstatus |
| Indexer | Prowlarr-ID falls vorhanden; Relay-`dedupeKey`; Endpunktname; gleiche Identität bestätigt: ja/nein |
| Suchplan | Planrang; `t`; ID-Parameter; `q`; `season`/`ep`; Kategorie; Capabilitiesquelle; tatsächlich gesendet/übersprungen und Grund |
| Release | Originaltitel; Größe; Alter/Datum; Indexername; lokaler Hash von GUID/Download-URL; Kennzeichnung Episode/Range/Staffelpack |
| Abgleich | Pro System gefunden oder fehlend, mit Grund und gegebenenfalls Deduplizierungsschlüssel. Festhalten, welche alternativen Auflösungen und Schnitte separat bleiben. |

### Wiedergabe prüfen

1. Rufe mit Person B eine Episode mit benachbarten Folgen im selben Staffelpack auf. Prüfe, dass ein Einzelrelease und das Pack in derselben Stream-Liste stehen. Starte beide nacheinander und prüfe im AIOStreams-Dashboard die ausgewählte Datei und den erfolgreichen NNTP-Abruf. Bei einem Pack mit S02E06 und S02E07 muss die Suche nach S02E07 die Datei von Folge 7 starten.
2. Wiederhole die Suche mit einem zweiten Gerät desselben Kontos und löse gleichzeitig eine Suche von Person A aus. Verwende für den Versuch ein kleines Tageslimit. Prüfe, dass die zweite Buchung am Limit abgewiesen wird, der Admin weiter suchen kann und der hinterlegte NZB-Abruf auch nach einem Neustart funktioniert.
3. Vergleiche die von AIOStreams gelieferten Stream- und NZB-URLs mit dem konfigurierten Bridge-Ursprung. Prüfe die Logs und Antwortdaten auf Prowlarr-Zugangsdaten, ohne die Schlüssel in das Protokoll zu kopieren.

Damit lassen sich **fehlende Treffer** von **nicht abgefragten Indexern**, **unterstützten Parametern**, **Filterentscheidungen** und **Deduplizierung** unterscheiden. Eine Ergebniszahl allein ist kein ausreichender Vergleich.
