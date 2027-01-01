# OtelloTracker – investoroversikt for Otello

**[Åpne OtelloTracker](https://otellotracker.com)** · [Driftsdokumentasjon](docs/runbook.md) · [Arbeidsflyter](docs/github-actions.md) · [Videre utvikling](ROADMAP.md)

*Dokumentasjonen oppdatert 1. januar 2027.*

OtelloTracker er et uavhengig investorverktøy for **Otello Corporation ASA (OTEC)**.
Det samler offentlige selskaps-, markeds- og makrodata for å følge estimert
substansverdi (NAV), rabatt, kapitalallokering, tilbakekjøp og utviklingen i
Bemobi og øvrige investeringer.

Produksjonsløsningen kjører på **Cloudflare Workers Paid**, med Python-API,
React/TypeScript og Vite, D1-database og R2-arkiv. Brukergrensesnittet er på norsk.

Tallene er indikative og kan være forsinket. Rapporterte selskapsopplysninger,
markedsobservasjoner og modellestimater skal holdes adskilt. Verktøyet er
ikke en offisiell selskapsrapport, kursprognose eller investeringsanbefaling.

## Investorvisninger

| Gruppe | Visninger |
| --- | --- |
| Verdi | **Oversikt** med OTEC, NAV, rabatt, oppside, teoretisk kurs ved ettårsmedianen for NAV-rabatt og kommende hendelser. **NAV** forklarer verdien og endringene. **NAV-sensitivitet** lar deg justere Bemobi-kurs og BRL/NOK. **Historikk** viser kurs og rabatt, med median og persentiler. |
| Kapital | **Tilbakekjøpsprogram** viser kjøp, fremdrift og estimater. **Cash** viser kontanter, kapitalallokering og Bemobi-utdelinger, med annonserte og estimerte beløp adskilt. |
| Bemobi | **Bemobi** viser kurs, eierandel, regnskap og nøkkeltall. **Konsensus** sammenligner offentlige kvartalsestimater per meglerhus med rapporterte tall. **BRL/NOK** viser valutautvikling og beregnet NAV-effekt. **Brasil** viser makrodata, hendelser og Focus-prognoser per prognoseår. |
| Informasjon | **Nyheter** samler selskapsmeldinger, Bemobis offisielle kalender og norske PDF-oversettelser der de finnes. **Datakvalitet** viser kildeferskhet, rapportstatus, oppdateringsjobber, avvik og dokumentbehandling. |

Forsidens **Kurser og oppdatering** viser handelsstatus for Oslo Børs, B3 og
BRL/NOK i norsk tid. Børskalenderne tar hensyn til helligdager og avvikende
sesjoner. For BRL/NOK brukes interbankuken, leverandørens signal om stenging
og brasilianske bankdager. Forsinkede kurser og innhentingsfeil vises separat
fra planlagt stenging. Visningen leser status hvert andre minutt mens siden
er synlig. [Markedsstatus og handelskalendere](docs/markedsstatus.md)

**Kommende hendelser** samler offisielle selskapsdatoer for Otello og Bemobi
og makropubliseringer for Norge, Brasil og USA. Kalenderen skiller mellom
bekreftede og forventede klokkeslett og viser tilgjengelig konsensus der den
kan kobles til hendelsen. Offisielle kalenderkilder oppdateres daglig.
[Arbeidsflyt for forsidekalenderen](.github/workflows/overview-calendar.yml)

**Bemobi siden Oslo Børs stengte** viser kursendring i BRL og teoretisk
OTEC-effekt med fast valutakurs og en omtrentlig Bemobi-referanse rundt
Oslo-stengingen. BRL/NOK vises separat. Kortene beholder siste gyldige
måleperiode frem til neste Oslo-åpning kl. 09:00 og venter deretter på dagens
referanse. [Metode og forbehold](docs/bemobi-etter-oslo.md)

## Arkitektur

`cloudflare/` inneholder produksjonsworkeren, som serverer React/Vite og
Python-API-et under `/api/`. D1 lagrer data og jobbstatus. R2 arkiverer
kilder, PDF-er og logiske snapshots. Worker Cron og Workflows oppdaterer
dataene, Workers AI oversetter dokumenter, og en konfigurert
e-postbinding brukes til rapportene. `backend/` er et lokalt FastAPI- og
SQLite-miljø for utvikling og kontroll av beregningene.
[Produksjonsarkitektur](docs/architecture.md)

## NAV-modellene

Programmet skiller mellom tre nivåer:

1. **CORE NAV** er Bemobi-markedsverdi pluss modellert eller rapportert
   kontantbeholdning.
2. **FULL NAV** legger øvrige nettoeiendeler og forpliktelser til CORE NAV.
3. **Økonomisk NAV** er investorvisningen. Den tar i tillegg hensyn til blant
   annet Life360-investeringen, dokumenterte valutaendringer, estimert drift,
   renteinntekter og økonomisk opsjonsoverheng.

Økonomisk NAV erstatter ikke CORE- og FULL-seriene. Lagene holdes adskilt slik
at det skal være mulig å se hva som er rapportert, og hva som er estimert.
Den konservative NAV-varianten viser alternative modellforutsetninger.

NAV-forklaringen skiller mellom kurs- og valutaeffekt for Bemobi, Life360,
Alliance Venture Spring, rapporterte kontanter, driftskostnader, renteinntekter
og tilbakekjøp. Bekreftede Bemobi-utdelinger vises som fordring frem til
utbetaling; overføringen fra fordring til kontanter skal ikke endre NAV.
Renter på egenkapital og ordinært utbytte skal ikke dobbelttelles i utbyttemodellen.

Se [`docs/economic-nav.md`](docs/economic-nav.md) og
[`docs/option-liability.md`](docs/option-liability.md) for detaljene.

## Viktigste datakilder

| Område | Kilder og bruk |
| --- | --- |
| Otello | Selskapsrapporter og investorinformasjon gir ankere for kontanter, balanse, øvrige nettoeiendeler og opsjoner. NewsWeb brukes til børsmeldinger og tilbakekjøp. Euronext delayed-data brukes til OTEC-markedsdata og gjenoppretting. |
| Bemobi | B3 for BMOB3-kurs og offisiell sluttkurs (COTAHIST), Yahoo Finance for volum og validert kursreserve. CVM og Bemobi IR for selskapsdokumenter, rapporterte tall, utdelinger, eierandel og analytikerdekning. Verifiserte originaler i R2 er reserve ved CVM-svikt. |
| Life360 | Rapporterte beholdningsankere og LIF-kurser fra Yahoo Finance; Life360 IR/LSEG som separat reserve ved transportfeil. Investeringen skal ikke dobbelttelles. |
| Valuta | Norges Bank for daglig BRL/NOK og USD/NOK; Exchangerate.dev for godkjent BRL/NOK-intradag. ECB beholdes som historisk kildegrunnlag, ikke som aktiv innhenting. |
| Brasil | Banco Central do Brasil (BCB), inkludert Focus/Olinda, og IBGE for makroserier og publiseringer. Investing.com brukes kun som sekundær kilde for hendelseskonsensus og publiseringstid der tilgjengelig. |

Ved dokumentert avvisning fra BCB i Cloudflare kan en GitHub Actions-jobb hente
og validere de samme offisielle SGS- og Focus-dataene og speile dem til D1.
Vellykkede direkte SGS-oppslag har forrang. En validert reserve kan dekke
manglende data, og en nyere gyldig Focus-publisering kan brukes fra speilet.
Bruk av reserve merkes med proveniens. Dette er en alternativ kanal til
samme kilde. [Arbeidsflyt for BCB-reserven](.github/workflows/brazil-official-mirror.yml)

CVM-metadata alene får ikke opprette eller endre finansielle fakta. Kilder som
påvirker beregningene skal kunne spores. Forsinkede LAST-observasjoner skal
ikke fremstilles som offisielle sluttkurser. Kildesvikt eller manglende
verifisering skal synliggjøres fremfor å fylle hull med antakelser.

Se [kildehierarki og reserver](docs/kildehierarki-og-reserver.md) for aktiv
innhenting, reservekilder og historisk proveniens.

## Oppdatering og drift

- **Hvert 30. minutt** henter hurtigjobben blant annet kurser og NewsWeb.
  Den følger også opp historiske tilbakekjøpsmeldinger i avgrensede puljer
  med lagret fremdrift. BRL/NOK-intradag valideres mot Norges Bank.
  [Valutaintegrasjonen](docs/exchangerate-dev-brlnok.md)
- **Daglig kl. 03:35 UTC** starter Worker Cron fulloppdateringen for
  foregående kalenderdag. Den håndterer tyngre kilder, avstemming, historikk,
  NAV og R2-arkivering. Hurtigjobben sjekker om planlagt nattkjøring mangler.
  Fast instans-ID hindrer duplikater, og hurtig- og fulloppdatering deler en
  D1-skrivelås. Feilede eller terminerte instanser krever kontrollert oppfølging.
  [Nattkjøring og gjenoppretting](docs/nightly-trigger-recovery.md)
- **Rundt Oslo-stenging** lagres Bemobi-referansen separat. På ordinære
  børsdager forsøkes den hentet hvert minutt kl. 16:37–16:43 norsk tid.
  Lettvektsjobber følger opp kl. 16:47 og 16:55. Tidene justeres for halv
  handelsdag. [Oppfølging etter Oslo-stenging](docs/bemobi-etter-oslo.md)
- **Dokumentbehandling** bruker samme Bemobi-kø i hurtig- og nattjobben.
  Den planlagte GitHub-jobben sjekker det rullerende 24-månedersvinduet hver
  time og legger verifiserte, gjeldende CVM-dokumenter i kø. Workers AI
  behandler lesbar tekst i deler med lagret fremdrift og kontroll av tall
  og datoer. Norsk PDF arkiveres i R2 med lenke til originalen. Skannede
  dokumenter kan kreve OCR, og dekningen kan være ufullstendig.
  [Oversettelsesløpet](docs/bemobi-norsk-oversettelse.md)

### Rapporter, diagnostikk og gjenoppretting

- **Nattrapporten** sendes fra nattjobben som HTML og ren tekst når
  e-postbindingen er konfigurert. Avvik vises først, med investor-NAV,
  kildestatus og kjøringsdetaljer etterpå. Forventede modellestimater
  vises som modellinformasjon. «OK med avvik» beskriver rapporten uten å
  endre lagret jobbstatus. Uavhengige etterkontroller har egen status.
  [Nattrapport](docs/nightly-email-report.md)
- **Daglig trafikkrapport** kjøres kl. 06:00 norsk tid for foregående
  Oslo-døgn. Den bruker Cloudflare Web Analytics når Analytics og
  e-postutsending er konfigurert. Besøk måler ankomster, og faner som
  deler URL-sti kan bli slått sammen. D1 registrerer utsendingsstatus per
  rapportdato som `sent`, `sent_data_unavailable` eller
  `delivery_uncertain`. Ved usikker levering gjentas ikke utsendingen
  automatisk. Manglende konfigurasjon gir `not_configured` i jobben.
  Ved kildeavvik lagres faste feilkoder som `timeout`, `http_error` og
  `graphql_error` i D1 med varighet og eventuell HTTP-status.
  [Trafikkrapport, status og kildebegrensninger](docs/daglig-trafikkrapport.md)
- **Produksjonsdiagnostikk** har planlagt skrivebeskyttet kontroll av
  hurtigjobben, manuell full diagnose og egne kontroller for blant annet
  Oslo-kort og ytelse. Den offentlige Actions-loggen for hurtigjobben
  bruker avgrensede resultatkoder og feilklasser. Rå kildedetaljer ligger
  i D1. [Produksjonsovervåkning](docs/production-monitoring.md)
- **Gjenoppretting** bruker D1 Time Travel som primærmekanisme. Logiske
  R2-snapshots tas søndag og ved månedsslutt og kontrolleres med manifest
  og SHA-256. Worker-rollback og gjenoppretting av databasen er separate
  operasjoner. [Driftsrutiner](docs/runbook.md) · [R2-arkiv](docs/r2-archive.md)

## API

Aktiv API-versjon og utrullet Git-revisjon kan kontrolleres via
[`/api/health`](https://otellotracker.com/api/health). Noen sentrale produksjonsruter er `/api/dashboard/bootstrap` for forsiden,
`/api/dashboard/economic` for økonomisk NAV, `/api/dashboard/runtime-status`
for driftsstatus, `/api/market/status` for handelsstatus og
`/api/overview/events` for kalenderen. Tilgjengelige oversettelser leveres
via `/api/bemobi-translations/{news_id}.pdf`.
[Worker-API](docs/worker-api.md)

Den lokale referanse-API-en i `backend/` har versjon **0.12.1** og et
mindre rutesett. Den dekker finansielle beregninger for utvikling og test.

## Lokal bruk med bare Python

Hvis du bare har Python, kan du kjøre referanse-API-et og Python-testene. Bruk
**Python 3.12**:

```bash
cd backend
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
PYTHONPATH=. python -m uvicorn app.main:app --reload
```

API-et blir tilgjengelig på `http://127.0.0.1:8000`. Interaktiv
API-dokumentasjon finnes på `http://127.0.0.1:8000/docs`.
Ved oppstart opprettes og migreres lokal SQLite automatisk, med kuratert
historikk som referansegrunnlag. Standardstien er `backend/data/otello.db`
når kommandoen kjøres fra `backend/`; den kan overstyres med `DATABASE_PATH`.

Kjør testene i et eget terminalvindu med det samme virtuelle miljøet aktivert:

```bash
cd backend
PYTHONPATH=. python -m pytest -q
```

Dette er den anbefalte lokale arbeidsmåten når bare Python er tilgjengelig. Den
ferdige React-nettsiden og en lokal Cloudflare Worker kan ikke bygges med Python
alene; de krever også Node.js 22 og npm. Det er ikke nødvendig for å arbeide med
eller teste Python-beregningene.

## Lokal bruk av nettsiden

Start først referanse-API-et som beskrevet over. I et nytt terminalvindu kan du
deretter starte nettsiden med Node.js **22.12 eller nyere i 22-serien**:

```bash
cd frontend
npm ci
npm run dev
```

Åpne `http://localhost:3000`. Vite videresender lokale `/api`-kall til
referanse-API-et på `http://localhost:8000`. Fordi referanse-API-et ikke er en
full kopi av produksjonen, kan enkelte produksjonsdata eller statusfelt mangle
lokalt.

Frontend-tester og produksjonsbygg kan kjøres fra `frontend/`:

```bash
npm test
npm run build
```

## Produksjonsutrulling og sikkerhet

Endringer går via pull request og obligatorisk CI: backend, frontend,
D1-paritet, Cloudflare Worker og Docker-regresjon. Etter vellykket CI på
`main` kontrolleres produksjonsporten. Utrulling bruker GitHubs egen
`github.sha`; innsendt `tested_sha` fungerer bare som likhetskontroll.
Manuell utrulling er begrenset til `main`.

Ved aktivert automatisk utrulling sammenlignes faktisk aktiv produksjonsrevisjon
med testet main. Rene dokumentasjonsendringer og eksplisitt tillatte
offline-verktøy kan hoppe over utrulling, men ikke full CI. Ukjent revisjon
eller ukjent endring beholder ordinær utrulling.

Før remote D1-migreringer valideres produksjonskonfigurasjon, Worker-bundle og
nødvendige runtime-forutsetninger. Etter utrulling verifiseres eksakt revisjon
og sentrale API-datakontrakter mot offentlig produksjon. Worker kan rulles
tilbake hvis etterkontrollen feiler. D1-migreringer skal være additive og
bakoverkompatible, siden de ikke rulles tilbake sammen med Worker.

Sikkerhetsarbeidet omfatter CodeQL (Python, JavaScript/TypeScript og Actions),
Zizmor, Python-avhengighetskontroll, dependency review og OpenSSF Scorecard.
Actions er festet til commit-SHA der de brukes i produksjonsarbeidsflyten,
og checkout lagrer ikke Git-legitimasjon. Hemmeligheter skal ligge i GitHub
eller Cloudflare, aldri i Git. Produksjonen bruker sikkerhetsheadere og
WAF-/kostnadsvern for API-et.

Se [arbeidsflytoversikten](docs/github-actions.md),
[deploy-porten](docs/ci-auto-deploy.md) og [arkivet](docs/archive/github-actions/README.md).

## Videre dokumentasjon

- [`docs/architecture.md`](docs/architecture.md) – produksjonsarkitektur
- [`docs/runbook.md`](docs/runbook.md) – drift, feil og gjenoppretting
- [`docs/github-actions.md`](docs/github-actions.md) – nummererte arbeidsflyter
- [`docs/production-monitoring.md`](docs/production-monitoring.md) – driftskontroll og datakvalitet
- [`docs/nightly-email-report.md`](docs/nightly-email-report.md) – nattrapport
- [`docs/kildehierarki-og-reserver.md`](docs/kildehierarki-og-reserver.md) – kildeprioritet og reservekilder
- [`docs/production-performance-followup.md`](docs/production-performance-followup.md) – syntetisk ytelsesovervåkning
- [`docs/migration-history.md`](docs/migration-history.md) – regler for D1-migreringer
- [`docs/economic-nav.md`](docs/economic-nav.md) – økonomisk NAV
- [`docs/option-liability.md`](docs/option-liability.md) – opsjonsmodellen
- [`docs/buyback-forecast.md`](docs/buyback-forecast.md) – tilbakekjøpsmodellen
- [`docs/bemobi-etter-oslo.md`](docs/bemobi-etter-oslo.md) – Bemobi-bevegelse og teoretisk OTEC-effekt etter Oslo-stenging
- [`docs/bemobi-q3-expectations.md`](docs/bemobi-q3-expectations.md) – offentlige kvartalsestimater og rapporterte sammenligningstall
- [`docs/bemobi-norsk-oversettelse.md`](docs/bemobi-norsk-oversettelse.md) – norske PDF-oversettelser via Workers AI
- [`docs/nightly-trigger-recovery.md`](docs/nightly-trigger-recovery.md) – nattkjøring, duplikatvern og gjenoppretting
- [`docs/cloudflare-paid-cost-guard.md`](docs/cloudflare-paid-cost-guard.md) – kostnadsvern
- [`docs/ci-auto-deploy.md`](docs/ci-auto-deploy.md) – automatisk produksjonsdeploy
- [`cloudflare/README.md`](cloudflare/README.md) – Cloudflare-implementasjonen
- [`ROADMAP.md`](ROADMAP.md) – planlagte forbedringer
