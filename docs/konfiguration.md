# Konfiguration der NZB Search Bridge

Kopiere [`.env.example`](../.env.example) nach `.env` und [`people.example.json`](../people.example.json) nach `people.json`. Passe die Zugangsdaten, Indexer-IDs und Netzwerkadressen an deine Installation an. Die optionalen Einstellungen kannst du für den Einstieg übernehmen.

## Einmalige Einrichtung

| Variable | Wert in der Vorlage | Bedeutung |
| --- | --- | --- |
| `PROWLARR_URL` | `http://prowlarr:9696` | Pflichtfeld. Basis-URL von Prowlarr, erreichbar aus der Bridge. Die Bridge hängt selbst `/<Indexer-ID>/api` an. Ein in Prowlarr konfigurierter Basispfad gehört zur URL. |
| `PROWLARR_API_KEY` | leer | Pflichtfeld. API-Key deiner Prowlarr-Instanz für Anfragen der Bridge an Prowlarr. |
| `PROWLARR_INDEXER_IDS` | `1,2` | Pflichtfeld. Kommagetrennte Prowlarr-IDs der aktivierten Usenet-Indexer, die die Bridge abfragen soll. Erlaubt sind 1 bis 16 unterschiedliche positive IDs. |
| `NZB_GRAB_URL` | `http://nzb-search:8080` | Pflichtfeld. Von AIOStreams erreichbarer HTTP(S)-Ursprung der Bridge mit Schema, Host und bei Bedarf Port. Die Bridge erzeugt daraus ihre Links unter `/nzb/`. Der Wert enthält keinen Pfad. |
| `MEDIA_NETWORK` | `media` | Name des bereits vorhandenen externen Docker-Netzes in Compose. Fehlt der Wert oder bleibt er leer, verwendet Compose `media`. |
| `PROWLARR_REDIRECT_HOSTS` | leer | Bei Bedarf eine kommagetrennte Liste erlaubter Download-Ursprünge für NZB-Weiterleitungen. Ein Hostname allein steht für HTTPS auf Port 443. Für HTTP oder abweichende Ports gib Schema und Port an. |

Wenn Prowlarr, die Bridge und AIOStreams im selben Docker-Netz `media` laufen, kannst du `PROWLARR_URL=http://prowlarr:9696` und `NZB_GRAB_URL=http://nzb-search:8080` übernehmen, sofern die Dienstnamen so auflösbar sind. In AIOStreams trägst du im Newznab-Preset **Custom** die vollständige URL `http://nzb-search:8080/api` ein. Die Compose-Datei veröffentlicht keinen Host-Port. Läuft AIOStreams außerhalb des Netzes, müssen Preset-URL und Abruf-Ursprung von dort erreichbar sein, etwa über einen vorhandenen Reverse-Proxy.

Für Treasure Maps setze `PROWLARR_REDIRECT_HOSTS=file.treasure-maps.com`. Bei einem NZB-Abruf folgt die Bridge der von Prowlarr gelieferten Weiterleitung intern und liefert die NZB-Datei an AIOStreams.

Ersetze in `people.json` die Beispielwerte durch unterschiedliche zufällige Schlüssel mit 24 bis 128 Zeichen aus `A–Z`, `a–z`, `0–9`, `_` oder `-`. Sie müssen sich auch vom Prowlarr-Key unterscheiden. Im Feld **API Key** des AIOStreams-Presets steht der persönliche Schlüssel aus `people.json`. Der Prowlarr-Key bleibt in der Bridge.

`daily_limit` in `people.json` bestimmt die Zahl angenommener Erstanfragen pro Person und Kalendertag. `null` erlaubt unbegrenzte Suchen, `0` sperrt neue Suchen. Mehrere Geräte mit demselben persönlichen Schlüssel teilen den Zähler. Der JSON-Name der Person hält den Zähler auch beim Wechsel ihres Schlüssels stabil. Varianten, Indexer-Anfragen und interne Seiten kosten keine weitere Einheit. Aus dem Suchcache gelieferte Newznab-Folgeseiten und NZB-Abrufe sind ebenfalls ohne weitere Buchung.

## Optionale Einstellungen

| Variable | Standard | Bedeutung |
| --- | --- | --- |
| `NZB_TIMEZONE` | `Europe/Berlin` | IANA-Zeitzone für die Tagesgrenze der persönlichen Suchlimits. |
| `NZB_METADATA_URL` | `https://v3-cinemeta.strem.io` | Basis-URL eines Cinemeta-kompatiblen Dienstes für IMDb-Metadaten. |
| `NZB_METADATA_TIMEOUT` | `4` | Zeitbudget der Metadatenauflösung in Sekunden, Bereich 1–15. Cinemeta und gegebenenfalls TMDb teilen dieses Budget. |
| `NZB_TMDB_TOKEN` | leer | Optionales TMDb-Lesezugriffstoken für Übersetzungen, Alternativtitel und die Auflösung von TMDb- oder TVDB-IDs. |
| `NZB_VARIANTS` | `8` | Höchstzahl der Suchvarianten inklusive der nativen Grundabfrage, Bereich 1–16. Der Standard erlaubt bis zu sieben Ergänzungen. Mit `1` bleibt es bei der Grundabfrage. |
| `NZB_PAGES` | `2` | Höchstzahl interner Prowlarr-Seiten je Ergänzungsvariante und Indexer, Bereich 1–4. |
| `NZB_PAGE_SIZE` | `250` | Angefragte Trefferzahl pro interner Ergänzungsseite und Indexer, Bereich 1–500. Eine niedrigere gemeldete Indexer-Obergrenze hat Vorrang. |
| `NZB_PARALLELISM` | `4` | Größe des gemeinsamen Thread-Pools für Prowlarr-Suchseiten und Indexer-Fähigkeitsabfragen, Bereich 1–16. |
| `NZB_ACTIVE_SEARCHES` | `4` | Zahl gleichzeitig bearbeiteter Erstanfragen über alle Personen, Bereich 1–16. Ist die Kapazität belegt, erhält eine weitere Erstanfrage HTTP 503. |
| `PROWLARR_TIMEOUT` | `8` | HTTP-Timeout in Sekunden für Prowlarr-Suchseiten, Fähigkeitsabfragen und NZB-Abrufe, Bereich 1–60. |
| `NZB_SEARCH_TIMEOUT` | `18` | Gemeinsames Zeitbudget in Sekunden für die Sammlung von Grundabfrage und Ergänzungen, Bereich 1–60. Der Ablauf beendet das Warten auf weitere Suchseiten. Bereits laufende HTTP-Aufrufe können weiterlaufen. Die Metadatenauflösung hat ihr eigenes Budget und kann über die Suchfrist hinaus andauern. |

Die Bridge fragt je Indexer zunächst eine Seite der nativen Grundabfrage ab. Deren Seitengröße richtet sich nach dem von AIOStreams angefragten Limit und der verfügbaren Indexer-Obergrenze. Bei Suchen mit Medien-ID und verwertbarem Titel können Ergänzungen folgen. Reine Textsuchen gehen direkt an Prowlarr. Native Treffer stehen am Anfang und bleiben verfügbar, wenn die Metadatenauflösung scheitert.

## Pfade im Container

| Variable | Standard | Bedeutung |
| --- | --- | --- |
| `NZB_DB` | `/data/nzb-search.sqlite3` | SQLite-Datei für Tageszähler und NZB-Abrufzuordnungen. Compose bindet das persistente Volume an `/data` ein. |
| `NZB_PEOPLE` | `/config/people.json` | Pfad zur Personenkonfiguration. Compose bindet `./people.json` schreibgeschützt an diesem Pfad ein. Die Datei muss für die Container-UID `10001` lesbar sein. |
