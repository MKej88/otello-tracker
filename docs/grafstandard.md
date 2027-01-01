# Grafstandard for OtelloTracker

`DataChart` er den felles React/SVG-komponenten for tidsserier og kategoriske diagrammer. `chartScale.ts` beregner akser, datobrudd og nærmeste observasjon. `ChartPeriodPicker` gir periodevalg samme utforming og markerer aktiv periode for skjermlesere.

## Kartlegging

| Visning | Grafer og endringer |
| --- | --- |
| Oversikt | Bemobi og BRL/NOK etter Oslo-stenging bruker kompakte intradagsgrafer med nullinje. Datoer og klokkeslett vises i Oslo-tid. |
| NAV | Fossediagrammet bruker felles akser, farger og avlesning. NAV-sammensetningen og persentilskalaen har fortsatt egne små skalaer med tilhørende tall og forklaring. |
| Historikk | NAV og OTEC-kurs har felles tidsskala. Rabattgrafen viser persentilbånd, periodemedian og valgbare rullerende medianer. Offisielle hendelser kan fortsatt åpnes fra grafen eller hendelseslisten. |
| Tilbakekjøp | Trinn viser rapportert akkumulert antall aksjer på rapportdatoene. Tempoeksempler er stiplet og vises med et diskret spenn når både lavt og høyt tempo finnes. Handelsvolum vises som daglige stolper i siste rapporterte kjøpsperiode. |
| Bemobi og Konsensus | Kvartalstall bruker stolper og marginer bruker linjer. Historisk verdsettelse har medianlinje. Konsensusgrafen beholder brudd når sammensetningen av meglerhus endres. |
| BRL/NOK | Valutakurs og isolert NAV-effekt bruker kalenderavstand mellom faktiske datoer. Eksisterende glidende snitt, referanse og nullpunkt er tilgjengelige i de respektive visningene. |
| Brasil | Tiårsrente, Focus-medianer og makrohistorikk bruker samme avlesning. Selic-serien viser observerte renteendringer som trinn. |

## Grafoppførsel

Grafen måler bredden på sitt eget kort. Datoetikettene skifter mellom dager, måneder og år etter tidsspennet, og tettheten følger plassen i kortet. Aksene bruker norske tall og klart angitte enheter. Standardhøyden er 300 px på brede kort og 244 px på smale kort. Intradag, kvartalspaneler og små makrografer har egne kompakte høyder.

Peking, trykk og tastatur velger en eksisterende observasjon. Bruk piltastene, Home og End for å forflytte deg, eller Escape for å lukke avlesningen. Siste faktiske observasjon har en ring. Historiske databrudd og kildebytter som er markert i dataene vises som brudd. Grafen oppretter ingen målinger mellom observasjonene.

Volumstolpene bruker daterte Euronext-rader fra det eksisterende oppslaget for kjøpsperioden i begge API-implementasjoner. Rapportert aggregat, dekningskrav og beregnet Safe Harbour-kapasitet følger samme beregningsgrunnlag som før. Et faktisk registrert nullvolum kan vises i grafen. Et manglende handelsdøgn har ingen stolpe.

Grafpakken lastes ved behov. React og SVG er de eneste grafavhengighetene, og volumet kommer i den eksisterende API-responsen.

## Før og etter

Utsnittene er tatt i Chromium med samme datasett før og etter, med syntetiske serier og prosjektets lokale referansedata. Skrivebordsvinduet var 1440 px bredt og mobilvinduet 390 px.

### Tiårsrente på skrivebord

| Før | Etter |
| --- | --- |
| ![Tiårsrente før på skrivebord](grafstandard/yield-desktop-before.png) | ![Tiårsrente etter på skrivebord](grafstandard/yield-desktop-after.png) |

### Tiårsrente på mobil med aktiv avlesning

| Før | Etter |
| --- | --- |
| ![Tiårsrente før på mobil](grafstandard/yield-mobile-before.png) | ![Tiårsrente etter på mobil med avlesning](grafstandard/yield-mobile-after.png) |

### NAV-rabatt på skrivebord

| Før | Etter |
| --- | --- |
| ![NAV-rabatt før](grafstandard/history-desktop-before.png) | ![NAV-rabatt etter](grafstandard/history-desktop-after.png) |

### BRL/NOK på mobil

| Før | Etter |
| --- | --- |
| ![Valutagraf før på mobil](grafstandard/fx-mobile-before.png) | ![Valutagraf etter på mobil](grafstandard/fx-mobile-after.png) |

### Akkumulerte tilbakekjøp og handelsvolum

| Før | Etter |
| --- | --- |
| ![Akkumulert tilbakekjøp før](grafstandard/buyback-desktop-before.png) | ![Trappegraf for akkumulert tilbakekjøp](grafstandard/buyback-desktop-after.png) |
| ![Rapportert kjøpsperiode før](grafstandard/volume-desktop-before.png) | ![Rapportert kjøpsperiode med daglig handelsvolum](grafstandard/volume-desktop-after.png) |
