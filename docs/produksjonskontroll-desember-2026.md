# Tilbakekjøp og Bemobi-utdeling i desember 2026

Kontrollert 16. desember kl. 19.55–19.56 norsk tid etter [utrulling av #1263](https://github.com/MKej88/otello-tracker/actions/runs/49876392441).
Det offentlige API-et og sidene endres løpende. Tallene nedenfor gjelder kontrolltidspunktet.

## Tilbakekjøp [#1256](https://github.com/MKej88/otello-tracker/issues/1256)

[Programmet](https://otellotracker.com/#tilbakekjop) startet 8. juni og ble fullført 14. desember.
[Sluttmeldingen fra Oslo Børs](https://newsweb.oslobors.no/message/688954) er knyttet til én nyhet (910), én sluttmarkør og aksjetallene i NAV (kildedokument 10122).
Kontrollen omfattet nettleserbredder på 390 og 1 400 piksler. Sluttverdiene, kildelenken og prognosearkivet var tilgjengelige ved begge bredder, uten horisontal rulling av siden.

| Kontroll | Resultat |
| --- | --- |
| [Kjøpsoversikt](https://otellotracker.com/api/buybacks/dashboard) og [oversiktskort](https://otellotracker.com/api/buybacks/overview-status) | 2 192 046 av 2 192 046 aksjer, 100 %, 0 igjen, 39 010 195 kr, oppgitt snitt 17,80 kr |
| Siste periode 7.–14. desember | 156 934 aksjer, 2 895 292 kr, oppgitt snitt 18,45 kr |
| [Historikk](https://otellotracker.com/api/dashboard/history-events) og tidsserie | Bekreftet slutt 14. desember. 26 ulike rapporteringsdatoer, og siste økning er 156 934 aksjer |
| Prognose | Avsluttet, ingen beregnet sluttdato eller aktiv sperre. Historisk pristak 25 kr |
| [NAV og kontanter](https://otellotracker.com/api/dashboard/bootstrap) | 73 790 829 utstedte minus 7 379 050 egne gir 66 411 779 utestående aksjer. Økonomisk NAV på 1 565,7763 mill. kr gir 23,5768 kr per aksje |

Kontantbroen går fra rapporten 30. juni. I mill. kr gir 105,5406744 i rapportert beholdning, 18,5080174 fra Bemobi, 6,2373350 fra patentoppgjør, −35,0526898 i tilbakekjøp og −13,8970112 i estimert drift en økonomisk kontantbeholdning på 81,3363258.
Programmet begynte før rapportdatoen. Et ekstra fradrag for hele programbeløpet ville gitt dobbeltelling.
D1-regresjonstesten i `backend/tests/test_cloudflare_newsweb_ingestion.py` leser sluttmeldingen to ganger og kontrollerer én kontantbevegelse på −2 895 292 kr og ett nytt sett aksjetall.

## Bemobi JCP 4T26 [#1233](https://github.com/MKej88/otello-tracker/issues/1233)

[Lesekontroll i produksjon](https://github.com/MKej88/otello-tracker/actions/runs/49876392486/job/153700211187) fant én BMOB3-hendelse (21) fra [Bemobi IR](https://filemanager-cdn.mziq.com/published/deed72f2-beae-4c6f-b423-db57178bae31/dfa9a0f1-7853-44d6-8b74-a358ae6a3cb0) (dokument 9932). Tre meldinger ble kontrollert, ingen krevde manuell gjennomgang.
[Cash](https://otellotracker.com/#cash) og [Bemobi](https://otellotracker.com/#bemobi) viste vedtaket og kilden ved begge skjermbredder. Vedtaket erstattet Q4-prognosen. Det var ingen separat fordring til og med 16. desember og ingen tidlig kontantbevegelse.

| Grunnlag | Brutto i BRL | Netto i BRL |
| --- | ---: | ---: |
| Vedtak 11. desember | 24 000 000 | 19 800 000 |
| Per aksje, publisert standardskatt 17,5 % | 0,28767439 | 0,23733137 |
| Modell ved 32 719 588 aksjer, publisert nettosats | 9 412 587,52 | 7 765 384,65 |

Kontantsidens separate scenario med 15 % kildeskatt gir 8 000 699,39 BRL. Det skal ikke legges til NAV-fordringen.
Faktisk bankbetaling og Otello-spesifikk skatt er ubekreftet.

I [arbeidsflyt 23](https://github.com/MKej88/otello-tracker/actions/workflows/bemobi-diagnostics.yml) kan kontrollen `oppgjor-jcp` gjentas med lesetilgang.
`JCP_4T26_EX_DATE` sammenholder den daterte fordringen fra 17. desember med beholdning, valutakurs, dagsestimat og full NAV.
`JCP_4T26_PROGRESS` bruker nattkjøringens daterte avstemming, som kan ligge etter dagsestimatet.
Kontroller 30. desember at fordringen er tatt ut, brutto utbetaling og separat skatt er ført én gang og kontantbroen og NAV stemmer. Hold saken åpen til begge datoene er bekreftet i produksjon.

### Ex-dato 17. desember

[Kontroll kl. 06.03 norsk tid](https://github.com/MKej88/otello-tracker/actions/runs/49980457439/job/154060096063) bekreftet én hendelse (21), ingen fordring til og med 16. desember og ingen kontantføring før betalingsdato. Den daterte fullstendige NAV-beregningen for 17. desember, dagsestimatet og [offentlig sammensetning](https://otellotracker.com/api/dashboard/bootstrap) viste samme fordring én gang.

- 32 719 588 aksjer ga 9 412 587,52 BRL brutto og 7 765 384,65 BRL netto etter publisert sats.
- BRL/NOK 1,7573 datert 17. desember ga 13 646 110,44 kr, eller 0,20548 kr per utestående Otello-aksje.
- NAV hadde kvalitetsstatus `DEGRADED`. Komponentene og summen stemte. Dagskontrollen `JCP_4T26_EX_DATE` var verifisert. Nattkontrollen dekket til og med 16. desember.
- Begge skjermbredder (390 og 1 400 piksler) viste fortsatt vedtaket med kilde på Cash og Bemobi. Tilbakekjøpet var fullført med samme sluttsaldo og 26 ulike kjøpsdatoer.

Gjenstående produksjonskontroll er overgangen til modellert betaling med egen skattepost 30. desember. Bankoppgjør og selskapsspesifikk skatt er fortsatt ubekreftet.
