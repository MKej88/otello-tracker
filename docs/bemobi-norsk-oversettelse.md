# Norsk oversettelse av Bemobi-dokumenter

Nye, gjeldende CVM-dokumenter legges i behandlingskø når den daglige workflowen
registrerer dem. Original-URL-en endres aldri. Workflowen henter PDF-en, bruker
`pypdf` til vanlig tekstuttrekk, oppdager språk fra innholdet, oversetter
portugisisk tekst i nummererte deler og validerer tall, prosenter, valuta og datoer.
Den norske PDF-en lagres innholdsadressert i den eksisterende
`SOURCE_ARCHIVE`-bøtten. Dokumenter uten lesbar tekst feiler trygt med beskjed om
at OCR er nødvendig. PDF-er med lesbar tekst behandles uten OCR.

## Produksjonsoppsett

Kjør migrasjon `0033`. Worker-konfigurasjonen binder Cloudflare Workers AI som
`AI`. Det kreves ingen separat API-nøkkel eller ekstern oversettelsestjeneste.
Standardmodellen er `@cf/google/gemma-4-26b-a4b-it`. Et dokument kan ha opptil
120 oversettelsesdeler på normalt inntil 4 000 tegn hver.
Workers AI-priser, gratiskvote og modelltilgang kan endres hos Cloudflare.
Modellen kan derfor overstyres med Worker-variabelen `BEMOBI_TRANSLATION_MODEL`.
Hvis AI-bindingen mangler, fortsetter all vanlig nyhetsinnhenting mens
oversettelsessteget hoppes over.

## Kø og historikk

Halvtimekjøringen behandler ett dokument om gangen etter markedsdata og NAV.
Nattkjøringen bruker samme kø. Hver arbeidsøkt lagrer normalt opptil seks nye
deler. Etter 16 modellkall eller 150 sekunder kan den avslutte tidligere ved
neste lagrede del. En økt med lagret fremdrift lar dokumentet stå i kø uten å
bruke et feilforsøk. Ved gjenopptak kontrolleres kilde, modell og lagret tekst
før hver del gjenbrukes.

[Arbeidsflyt 22](https://github.com/MKej88/otello-tracker/actions/workflows/bemobi-translation-history.yml)
velger gjeldende, ubehandlede CVM-dokumenter fra de siste 24 månedene.
Den sjekker inntil 12 om gangen og fyller opp en buffer på inntil 24.
Historiske dokumenter legges i kø først etter at kilden og det lagrede
eksemplaret er verifisert. Dokument 306 og 8624 har både uendret original og
en behandlingskopi uten utfyllingsbyte etter PDF-slutten. Lesekontrollen
sjekker begge mot manifestet og de offisielle dokumentene.

Den manuelle funksjonen `queue_translation_backfill` kan nullstille
forsøkstelleren. Bruk [arbeidsflyt 23](https://github.com/MKej88/otello-tracker/actions/workflows/bemobi-diagnostics.yml)
med `fem-dokumenter` eller `oversettelsesarkiv` for å følge køen med lesetilgang.

## Produksjonskontroll av fem dokumenter i [#983](https://github.com/MKej88/otello-tracker/issues/983)

[Kontrollen før retting](https://github.com/MKej88/otello-tracker/actions/runs/49883399758/job/153724888343) sammenlignet offisiell CVM-identitet, PDF- og teksthash, mellomlagret tekst, gjengitt norsk PDF, tall og sammendrag. Alle fem var merket som ferdige. Én norsk PDF hadde en motstridende prosent med bokstaver selv om alle sifre stemte.

Alle fem [offentlige PDF-er](https://otellotracker.com/#nyheter) ble lastet ned, åpnet og sammenholdt med de offisielle dokumentene. Sidetallene under «Kildesider» er sidene i PDF-filene fra CVM, regnet fra første side. Sammendragene er kontrollert mot de oppgitte faktaene. Dette er en stikkprøve av den språklige kvaliteten.

| Dokument og norsk PDF | CVM-protokoll | Kildesider | Kontrollert i sammendraget |
| --- | --- | --- | --- |
| [7538, 112 sider](https://otellotracker.com/api/bemobi-translations/883.pdf) | 1588729 | 26, 29, 36, 90 | Nettoinntekter 1 505 434 mot 1 234 504, kontanter 287 345 og mulige forpliktelser 122 682. Alle beløp i tusen BRL. Kjøp av 49 % av 7AZ for inntil 25 mill. BRL |
| [7537, 17 sider](https://otellotracker.com/api/bemobi-translations/881.pdf) | 1589034 | 11–18, 21 | TPV 4,6 mrd. BRL, opp 58 %. Inntektsvekst 15 % organisk og 31 % med Paytime, justert EBITDA-vekst 27 % og 38 %, kontantkonvertering rundt 80 % |
| [5282, 4 sider](https://otellotracker.com/api/bemobi-translations/882.pdf) | 1577237 | 1–2 | SPX-fondene beholdt 239 567 aksjer, rundt 0,28 % av aksjene |
| [1475, 29 sider](https://otellotracker.com/api/bemobi-translations/824.pdf) | 1562202 | 18, 23, 28 | Erverv av 49 % for inntil 25 mill. BRL, etterpå 100 % eierskap. Bokført egenkapital 24 875 798 BRL og foreslått kostnadsramme 40 000 BRL |
| [292, 22 sider](https://otellotracker.com/api/bemobi-translations/906.pdf) | 1556176 | 22–32 | TPV 3,9 mrd. BRL, opp 54 %. Inntektsvekst 15 % og 30 %, justert EBITDA-vekst 24 % og 33 %, kontantkonvertering 81,5 % |

Den strenge tekstsammenligningen av sammendragene ga henholdsvis 5, 2, 2, 7 og 2 avvik. I 7538, 5282 og 1475 delte mønsteret tusentall med mellomrom og skilte valutaen fra enkelte beløp i originalen. I 7537 og 292 stod «R$» etter «4,6 milliarder» og «3,9 milliarder», mens kilden bruker «R$ 4,6» og «R$3,9». Mønsteret talte også «R$,» som en verdi. Alle disse avvikene ble vurdert manuelt. Ved separat lesing av den kanoniske CVM-kopien av 292 traff tallmønsteret to ganger på «4. kvartal 2025» der portugisisk bruker «4º trimestre de 2025». Begge gjelder Qualicorp og angir samme kvartal. Arkivkontrollen mot den verifiserte R2-originalen fant null manglende og null ekstra tall i alle fem PDF-er.

I dokument 1475 skrev CVM «49% (quarenta e nove por cento)». Den første norske PDF-en hadde «49% (førtifem prosent». [#1267](https://github.com/MKej88/otello-tracker/pull/1267) sammenholder slike uttrykk med tallord i originalen. Før publisering ble kilden bekreftet, den forrige PDF-en gjenskapt byte for byte og begge filene lest tilbake fra R2.

Halvtimekjøringen 16. desember 2026 kl. 20.30 norsk tid publiserte «49% (førtini prosent)».
[Etterkontrollen](https://github.com/MKej88/otello-tracker/actions/runs/49885496986/job/153732317758) bekreftet tidligere versjon, ny PDF, gjengivelse fra lagret tekst og tallkontroll. Den offentlige PDF-en har fortsatt 29 sider. Den gamle filen er bevart i arkivet.

| Norsk PDF 1475 | SHA-256 |
| --- | --- |
| Tidligere utgave | `acb840f28a1ca13699ba9f38a72234b377a50ed84092623c1a8bb2b2a09f0b2b` |
| Korrigert utgave | `e9918267e6c9391f7762b5556bc00b6d698c5e65bb5bc5693eaf25b1ecfe78e9` |

Ved etterkontrollen var fire eldre dokumenter fortsatt merket som feilet (251, 252, 253 og 296). For dokument 250 var del 19 av 66 verifisert og del 20 utilgjengelig. [#1266](https://github.com/MKej88/otello-tracker/pull/1266) åpner for ett gjenopptak når akkurat dette forsøket er eldre enn seks timer og dokumentidentitet, hash og del 19 er verifisert på nytt.

## Arkivkontroll av dokument 306 og 8624

[Kontrollen 16. desember](https://github.com/MKej88/otello-tracker/actions/runs/49888825585/job/153744026566) åpnet begge norske PDF-er med riktig kildeidentitet, men klarte ikke å bekrefte R2-parene. Begge er portugisiske tabellskjemaer på én side. Samme binærfil gir forskjellige linjeskift mellom tabellceller i pypdf 7.1.0 og 7.3.0. Dette ble gjenskapt for begge originalene og begge behandlingskopiene med de låste leserversjonene fra henholdsvis november og desember.

| Dokument | SHA-256 av sidetekst med pypdf 7.1.0 | SHA-256 av sidetekst med pypdf 7.3.0 |
| --- | --- | --- |
| [306](https://otellotracker.com/api/bemobi-translations/893.pdf) | `1eee8d4bef0ff7254ece56b49fb966f99822001d0eeed76e057d7a5558ef7dc4` | `ac8bb9acedc582e6247cdfa500ec9319fa46bd75deb8e6a995e769190a3cdcb6` |
| [8624](https://otellotracker.com/api/bemobi-translations/872.pdf) | `0c1734d23cf84e2e8bd0af4541568f57f69a45b688c9f1d7a997087910878343` | `391712af2ca8060c38052814ed8923315c85c3b3a60b7ec3c5b15022e8db773d` |

Hashene gjelder listen av sidetekster kodet som JSON i UTF-8. Først kontrolleres blant annet identitet, dato, filstørrelser, filhasher, PDF-prefikser og at original og kopi gir samme sidetekst. Bare for disse to skjemaene kan leseren deretter gjenskape det gamle linjeskiftet mellom celler. Ord og tall må stå i samme rekkefølge. Begge filene må hver for seg gi eksakt teksthash fra arkivmanifestet.

Den norske utgaven har «1. kvartal 2026» i 306 og «3. kvartal 2026» i 8624. Originalene bruker «1º Trimestre» og «3º Trimestre». Det strenge tallmønsteret teller det norske ordenstallet som én ekstra forekomst. Lesediagnostikken rapporterer `quarter_ordinal_equivalent` separat når både kvartal, år og alle øvrige tall i rekkefølge stemmer. Dette påvirker ikke publiseringskravene.

[Etterkontrollen av #1271](https://github.com/MKej88/otello-tracker/actions/runs/49891272184/job/153752764802) bekreftet R2-parene og samsvar med CVM for 306 og 8624. Begge viste ett ekstra ordenstall med `quarter_ordinal_equivalent` satt. Den bevarte utgaven av 1475 ble også bekreftet. [Neste ordinære speiling](https://github.com/MKej88/otello-tracker/actions/runs/49926894976/job/153880004201) lyktes.

## Regnskapstabeller og kjøreforløp 17. desember

[Kontroll kl. 06.03 norsk tid](https://github.com/MKej88/otello-tracker/actions/runs/49980445987/job/154060073469) viste 145 ferdige dokumenter. Dokument 251 var ferdig, og 252 hadde nådd del 18 av 56. Dokument 253 og 296 ventet fortsatt på ordinær behandling. Lesekontrollen følger nå også disse dokumentene etter at de forsvinner fra feillisten.

Dokument 250 brukte sitt ene gjenopptak 16. desember kl. 23.30 norsk tid. Del 19 var lagret. Første gruppe i tallgjenopprettingen for del 20 ble avvist på grunn av tegnsetting i svaret. Diagnostikken identifiserer gruppen, men lagrer ingen svartekst som kan vise nøyaktig hvilket felt som feilet.

[Årsregnskapet fra CVM](https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?Tela=ext&descTipo=IPE&CodigoInstituicao=1&numProtocolo=1349482&numSequencia=874208&numVersao=1) ga 66 deler ved lokal gjenskaping. Alle 16 feltene i første gruppe kan oversettes med faste regnskapsuttrykk. En lokal prøve som lot øvrige felt stå uendret, bevarte alle 27 tallradene i del 20. Ukjente uttrykk krever fortsatt modellbehandling i drift. Endringen gir ingen nye forsøk og endrer ingen krav til tall eller rekkefølge.

[Lesekontrollen etter #1272](https://github.com/MKej88/otello-tracker/actions/runs/49982057912/job/154065281995) åpnet den norske PDF-en for dokument 251 (80 sider). Kildeidentitet, gjengivelse fra lagret tekst, tall og samsvar mellom prosent og tallord ble bekreftet. Ingen tallforekomster manglet eller var lagt til. Den strenge sammenligningen av sammendraget fant derimot 10 av 14 ulike tekstverdier uten direkte treff.

### Sammenligning av tall i sammendrag

Lesediagnostikken beholder den strenge sammenligningen og teller også antall ulike tallstørrelser uten direkte treff etter justering for skrivemåte (`summary_unmatched_magnitudes`). Sammenligningen ser bort fra plasseringen av R$ og BRL, punktum mellom tusengrupper og tegnsetting etter beløp. Mellomrom mellom tusengrupper godtas bare i norsk sammendrag, slik at to kolonner i en kildetabell ikke slås sammen. Desimalkomma, prosent og datoer beholdes uten avrunding.

I lokal sammenligning mot CVM ga 7538, 7537, 5282, 1475 og 292 henholdsvis 12, 9, 2, 8 og 10 ulike tallstørrelser. Alle forekom i sine respektive kilder. Dette er en hjelp til manuell kontroll. Et treff sier ikke om fortegn, valuta, skala, regnskapspost eller periode er riktig. Ingen tall fra sammendraget sendes til loggen, og resultatet påvirker ikke publisering.

### Ett nytt forsøk for dokument 250 etter #1272

[Lesediagnosen 17. desember](https://github.com/MKej88/otello-tracker/actions/runs/49986119360/job/154078549808) bekreftet fortsatt samme tallfeil fra 16. desember kl. 23.33 norsk tid, tredje forsøk, med verifisert del 19 av 66. Del 20 var utilgjengelig.

Den ordinære køen får prøve akkurat denne feilen én gang til innen den eksisterende fristen 30. desember kl. 01.00 norsk tid. Køen må være ledig for gjenopptak, og modelltesten må lykkes. Før oppdateringen kontrolleres CVM-identiteten, arkivert original mot begge tidligere hasher, oppdelingen, teksthashen for del 20 og den lagrede oversettelsen av del 19. Kildeteksten i del 20 er den som ble brukt til å kontrollere regnskapsuttrykkene i #1272.

Oppdateringen kontrollerer tilstanden på nytt og lagrer en permanent engangsmarkør samtidig som én ordinær behandling blir tilgjengelig. Første behandling starter tidligst neste halvtimekjøring. Lesediagnosen viser separat om den opprinnelige feilen fortsatt matcher, om køen er ledig, om kildeteksten i del 20 stemmer og om engangsmarkøren er satt. Vellykket oversettelse krever egen etterkontroll av den ferdige PDF-en.
