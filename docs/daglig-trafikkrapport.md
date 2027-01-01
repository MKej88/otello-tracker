# Daglig trafikkrapport

Produksjonsworkeren sender rapporten til mottakeren som allerede er satt opp for driftsstatus. Utsendingen kjøres kl. 06.00 i `Europe/Oslo`. To UTC-tidspunkt dekker sommer- og vintertid, og workeren velger det som tilsvarer kl. 06.00. Rapportdøgnet er foregående kalenderdag i Oslo.

## Aktivering

1. Aktiver Cloudflare Web Analytics for `otellotracker.com` med automatisk innsetting av måleskriptet. Etter deploy skal produksjonssiden laste skriptet og kunne sende målinger til eget domene på `/cdn-cgi/rum`.
2. Sett GitHub-variabelen `CLOUDFLARE_RUM_SITE_TAG` i miljøet `production` til nettstedets **Site Tag** fra Web Analytics (`site_tag` i nettstedets API-data). Deploy gjenbruker den eksisterende `CLOUDFLARE_ACCOUNT_ID`. Variabelendringen leses ved neste deploy.
3. Legg et Cloudflare API-token med lesetilgang **Account → Analytics → Read**, avgrenset til denne kontoen, i produksjonsworkerens hemmelighet `TRAFFIC_ANALYTICS_TOKEN`. Bruk et eksisterende token hvis det allerede har disse rettighetene og er avgrenset til formålet. Skriv aldri tokenet i koden eller i GitHub-variabelen.
4. Etter deploy og innsamling, kontroller at utsendingen kommer fram kl. 06.00. Workerloggen har linjen `Daily traffic email: sent` ved vellykket levering til e-postbindingen. D1 lagrer utsendingsstatus per rapportdato under nøkkel `traffic_email_v1:ÅÅÅÅ-MM-DD`.

## Feilsøking

For rapportdatoer med Analytics-avvik kan D1-raden i `runtime_state` ha feltet `analytics_diagnostic` ved siden av utsendingsstatusen. Sjekk `code` og tiden brukt på Analytics-kallet i `duration_ms`.

| Kode | Betydning |
| --- | --- |
| `timeout` | Analytics-kallet nådde tidsgrensen på 20 sekunder. |
| `http_error` | Cloudflare svarte med en HTTP-feil. Se `http_status`, for eksempel 401 eller 403 ved avvist tilgang. |
| `graphql_error` | GraphQL meldte feil. Rapporten kan fortsatt inneholde tilgjengelige tall. |
| `missing_data` | Kontoen eller deler av dataene mangler. En tom liste for et døgn regnes som null trafikk. |
| `invalid_response` | Svaret kunne ikke leses eller tolkes, for eksempel ved ugyldig JSON eller overskredet størrelsesgrense. |
| `request_error` | Kallet feilet på en annen måte, for eksempel ved en nettverksfeil. |

Diagnostikken inneholder bare faste koder, eventuell HTTP-status og varighet.

## Tall og kildebegrensninger

- Besøk bruker Cloudflares mål på ankomster fra eksterne nettsteder eller direkte lenker. Dette er ikke en telling av unike personer. Inngangssider grupperes på Cloudflares rapporterte sti og antall besøk.
- Mest besøkte sider grupperes på Cloudflares rapporterte sti. Interne faner som bare er skilt med URL-fragmenter, kan bli slått sammen av Analytics. Rapporten viser tilgjengelige stier og oppretter ikke fiktive sidetall.
- Trafikkilder og inngangssider vises som besøk. Land, enheter og ukestrenden vises som sidevisninger. Trendens sju kalenderdøgn sammenlignes med de foregående sju døgnene. Kilden kan bruke utvalg.
- «Største endring» sammenligner stier som forekommer i begge perioder. Den vises ved minst 20 sidevisningers endring og minst 20 prosent forskjell fra samme ukedag forrige uke.
- Manglende binding eller innstillinger lar jobben stå som `not_configured`. En utilgjengelig Analytics-kilde gir en kort e-post med datastatus. Uavklart e-postlevering får status `delivery_uncertain` uten automatisk gjentakelse, siden bindingen kan ha akseptert meldingen før svaret gikk tapt.

[Kilde for Cloudflare-målene](https://developers.cloudflare.com/web-analytics/data-metrics/high-level-metrics/)  
[Oppsett av Cloudflare Web Analytics](https://developers.cloudflare.com/web-analytics/get-started/)
