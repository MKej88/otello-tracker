# Markedsstatus på forsiden

«Kurser og oppdatering» leser den lokale Worker-ruten `/api/market/status` hvert
andre minutt mens siden er synlig. Arbeideren bruker lokal børstid for å finne
handelsdagen og konverterer alle viste tider til `Europe/Oslo`.

- **Oslo Børs (OTEC)** bruker Euronexts aksjekalender for Oslo. Ordinær handel
  vises fra 09:00 til 16:30 inkludert *Trading at Last*. Onsdagen før påske
  varer den til 13:10. [Handelskalender og åpningstider](https://www.euronext.com/en/trading/trading-hours-holidays)
- **B3 (BMOB3)** bruker B3s aksjekalender. Ordinær handel inkludert
  sluttauksjonen er 10:00–18:00 i amerikansk vintertid og 10:00–17:00 i
  amerikansk sommertid, lokalt i São Paulo. På askeonsdag er åpningen 13:00.
  B3 kunngjør eventuelle nye endringer i sesongtidene i rundskriv.
  [Handelskalender](https://www.b3.com.br/en_us/solutions/platforms/puma-trading-system/for-members-and-traders/trading-calendar/)
  · [Ordinær sesjon](https://www.b3.com.br/en_us/solutions/platforms/puma-trading-system/for-members-and-traders/trading-hours/equities/)
  · [B3s melding om sesongskiftet i mars 2026](https://borainvestir.b3.com.br/noticias/b3-a-bolsa-do-brasil-muda-horarios-de-negociacao-a-partir-de-9-de-marco-confira/)
- **BRL/NOK** følger Exchangerate.devs interbankuke fra 17:00 søndag til 17:00
  fredag i New York. Et ferskt signal om ekstraordinær stenging fra
  leverandøren har forrang. Tidsplanen viser neste ordinære ukesåpning, og
  ved ekstraordinær stenging viser grensesnittet at neste åpningstid er
  ukjent når leverandørens svar mangler den.
  Brasilianske bankhelligdager og avvikende banktider gir «Begrenset handel»
  innenfor interbankuken. Det gjelder for eksempel nyttårsaften 2026, da
  den brasilianske banktjenesten er begrenset, mens leverandøren rapporterer
  åpent marked for valutaparet.
  [Exchangerate.dev](https://exchangerate.dev/methodology)
  · [BCBs bankregler (CMN 4.880)](https://www.bcb.gov.br/estabilidadefinanceira/exibenormativo?tipo=Resolu%C3%A7%C3%A3o%20CMN&numero=4880)
  · [BCBs helligdagskalender](https://www.bcb.gov.br/estabilidadefinanceira/selicferiados)

Ruten gjør én avgrenset, indeksert lesing av nylig fullførte hurtigjobber på
en cache-miss. Planlagt stenging kommer fra handelskalenderne eller
leverandørens eksplisitte signal. Forsinkede valutakurser og bekreftede
innhentingsfeil vises separat, basert på metadata fra den eksisterende
hurtigjobben. Valideringen av hvilke kurser som kan brukes i NAV følger
fortsatt de eksisterende reglene.
