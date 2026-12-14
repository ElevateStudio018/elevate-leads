# Elevate Leads – fas 1

Hittar svenska serviceföretag (bygg, hantverk, städ, flytt, trädgård m.fl.) som saknar hemsida eller har en
dålig hemsida, sparar dem i en egen databas, poängsätter dem och låter dig granska och exportera dem.
Ingen e-postutskick – det kommer i nästa fas.

## Snabbstart på Windows

**Alternativ A – Docker Desktop (rekommenderas, PostgreSQL)**
1. Installera Docker Desktop och starta det.
2. Packa upp mappen och dubbelklicka `start-docker.bat`
   (eller kör `docker compose up -d --build` i mappen).
3. Öppna http://localhost:8000 och tryck **Starta insamlingen**.

Stoppa med `docker compose down` – datan ligger kvar.

**Alternativ B – utan Docker (SQLite)**
1. Installera Python 3.11 eller nyare från python.org (kryssa i ”Add python.exe to PATH”).
2. Dubbelklicka `start.bat`. Webbläsaren öppnas på http://localhost:8000.

Vill du ändra något (takt, PageSpeed-nyckel m.m.): kopiera `.env.example` till `.env`.

## Vad händer när du trycker Starta

1. **SCB:s företagsregister** (öppen bulkfil) laddas ner. Verksamma bolag i målbranscherna läses in
   (SNI 41–43, 81.2, 81.3, 49.42). Avregistrerade enligt SCB hoppas över direkt.
2. **OpenStreetMap** – hantverkare och serviceföretag på kartan, ofta med e-post och telefon.
   Här kommer även enskilda firmor och företag som bara har Facebook in.
3. **Bolagsverkets bulkfil** – status för alla organisationsnummer (avregistrerad, konkurs, likvidation).
4. **Domänlistan** för .se och .nu (Internetstiftelsen).
5. **Analys per företag** – Stockholm, Göteborg och Malmö först, sedan Uppsala, större städer och resten
   av landet: hitta hemsidan, bedöma den, hämta e-post, poängsätta.

Källorna tar en kvart till en halvtimme beroende på uppkopplingen. Analysen av hela landet tar flera timmar; den går i bakgrunden och kan
stoppas när som helst. Varje företag sparar sitt eget steg i databasen, så efter ett avbrott (även om
datorn stängs av) fortsätter den där den slutade. Källorna hämtas om var sjunde dag.

## Testkörning med riktiga företag

```
python -m app.cli testkorning --antal 60
```

Kör hela flödet på ett slumpat urval från olika branscher och regioner i en **separat databas**
(`data/testkorning.db`), så att testet aldrig räknas in i leadmålet. En rapport med träffandel, e-post,
poäng och en grov prognos för hela landet hamnar i `data/testrapporter/`.
Vill du testa egna företag: `--fran-csv lista.csv` (kolumner `namn;ort;hemsida`).

## Så bedöms företagen

**Hemsidan (0–100, högre = större förbättringspotential)**
- Ingen hemsida: 100 · Bara sociala medier: 95 · Domän utan fungerande sida: 90
- Annars summeras brister, t.ex. ingen mobilanpassning (25), ramar/Flash (15), copyright-år äldre än sex
  år (12), saknar HTTPS (10), tabellbaserad layout (10), mycket lite innehåll (10), otydliga tjänster (8),
  inget kontaktformulär (6), inget telefonnummer (6), gratisversion av hemsidebyggare (10) m.fl.
- Sidor som byggs helt med JavaScript bedöms försiktigt (max 40) eftersom innehållet inte syns i koden.

**Kundrelevans (0–100):** bransch, bolagsform, typ av e-postadress, telefon och region.

**Lead-score** = 65 % hemsida + 35 % relevans.

| Prioritet | När |
|---|---|
| Högsta | Ingen hemsida, bara sociala medier, ur funktion, eller hemsidepoäng ≥ 70 |
| Hög | 45–69: flera tydliga brister |
| Medelhög | 25–44: mindre förbättringsmöjligheter |
| Exkluderas | under 25: modern och komplett hemsida |

**Kvalificerat lead** kräver: relevant bransch, minst en verifierad e-postadress, ingen hemsida eller tydlig
förbättringspotential, inte dubblett, inte spärrat, inte stor kedja och inga tydliga belägg för att
verksamheten har upphört. Varje företag får en motivering i klartext.

## E-post

- Bara adresser som faktiskt står på en hämtad sida (mailto-länkar, text, maskerade adresser som
  ”info [at] firma.se”, Cloudflare-skyddade adresser) eller i källdata (OSM, egna listor).
- Varje adress sparas med käll-URL, textutdrag och datum.
- Kontroll: format, att domänen tar emot e-post (MX). Bort sorteras no-reply, webbhotell och webbyråers
  adresser i sidfoten. Ingen adress gissas och inga servrar ”pingas”.
- Bästa adress väljs automatiskt (egen domän och rolladress som info@/kontakt@ först).

## Hemsidor hittas utan Google

Bolagsnamnet blir troliga domännamn (”Helléns Plåtslageri AB” → hellensplatslageri.se, hellensplat.se …)
som slås upp i den officiella domänlistan och via DNS för .com. Varje kandidat hämtas och **måste
bekräftas** – organisationsnummer, telefonnummer eller företagsnamnet ska stå på sidan. Annars räknas den
inte som företagets.

## Företagsstatus

Bolagsverket och SCB. Ett företag tas bara bort vid tydliga belägg: avregistrerat, pågående konkurs eller
likvidation, eller ej verksamt enligt SCB. Okänd status visas som ”Ej bekräftad” och stoppar aldrig ett
lead. Källa och kontrolldatum sparas.

## Dubbletter och spärrlista

- Samma organisationsnummer slås ihop automatiskt. Samma egen domän, e-post eller telefon slås ihop om
  namnen liknar varandra; annars hamnar paret under **Dubbletter** för granskning.
- De åtta spärrade kunderna finns förinlagda. Fler läggs till under **Spärrlista**, på företagssidan eller
  med `python -m app.cli sparra "Namn AB"`. Matchningen klarar varianter som ”Bygg Team”/”Byggteam”.

## Källor – vad som används och inte

| Används | Licens / villkor |
|---|---|
| SCB företagsregister, bulkfil | Öppna data (EU:s värdefulla datamängder), avgiftsfri |
| Bolagsverket, bulkfil | Öppna data (EU:s värdefulla datamängder), avgiftsfri |
| Internetstiftelsen .se/.nu-zonfil | CC BY 4.0 |
| OpenStreetMap via Overpass | ODbL, ett fåtal anrop per körning |
| Företagens egna webbplatser | Offentligt publicerat; robots.txt respekteras, 2 s mellan anrop per domän, ärlig user-agent |
| Egna listor (CSV) | Du ansvarar för att källans villkor tillåter användningen |

**Används inte:** Google Maps-skrapning, Hitta, Eniro, Allabolag, Ratsit, Merinfo (villkoren förbjuder
automatisk insamling), Facebook/Instagram, sökmotorskrapning. Google Places API kräver betalkonto och ger
ingen e-post – kopplas bara in med ditt godkännande.

**Valfritt och gratis:** Google PageSpeed-nyckel (`PAGESPEED_API_KEY`) för mobilprestanda.

## Inför utskicksfasen – bra att veta

Jag är inte jurist; detta är vägledning, inte juridisk rådgivning.
- **Enskilda firmor** räknas som fysiska personer enligt 19 § marknadsföringslagen. E-postmarknadsföring
  till dem kräver samtycke i förväg. Varje lead har därför kolumnen *Kallmejl kräver samtycke*.
- **GDPR:** e-post till namngivna personer och enskilda firmor är personuppgifter. Vid första kontakten
  behöver mottagaren få veta varifrån uppgifterna kommer och hur man avregistrerar sig. Källan finns
  sparad per adress.
- **SCB:s reklamspärr** respekteras som standard (kan ändras under Källor & inställningar).

## Kommandon

```
python -m app.cli serve                 # webbgränssnittet
python -m app.cli run                   # kör insamlingen i terminalen (Ctrl+C stoppar snyggt)
python -m app.cli run --antal 200       # analysera högst 200 företag
python -m app.cli kalla scb             # hämta en enskild källa (scb, osm, bolagsverket, zonfil)
python -m app.cli importera-csv fil.csv --kallnamn "Säker Vatten" --kall-url https://…
python -m app.cli statistik
python -m app.cli exportera data/leads.csv [--alla]
python -m app.cli sparra "Företag AB" --orgnr 556xxx-xxxx --doman foretag.se
python -m app.cli testkorning --antal 60
python -m pytest                        # automatiska tester
```

CSV-exporten använder semikolon och UTF-8 med BOM, så den öppnas rätt direkt i svenskt Excel.

## Projektstruktur

```
app/
  sources/      SCB, Bolagsverket, zonfil, OpenStreetMap, CSV-import
  web/          hämtning (robots, takt), hemsidehittare, hemsideanalys, e-post, PageSpeed
  pipeline.py   flödet per företag med återupptagning
  scoring.py    lead-score, prioritet, motivering, kvalificering
  dedup.py      dubbletter och sammanslagning
  status.py     företagsstatus
  main.py       webbgränssnittet (FastAPI)
  cli.py        kommandon
tests/          automatiska tester med simulerade webbplatser
```

## Kända begränsningar

- Företag utan hemsida har sällan en offentlig e-postadress i fria källor. Gruppen ”ingen hemsida” blir
  därför mindre bland de kvalificerade än bland alla företag. Systemet visar detta öppet i tratten.
- Enskilda firmor finns inte i SCB:s öppna bulkfil; de kommer in via OpenStreetMap och egna listor.
  SCB:s API (gratis nyckel) skulle ge fler, men är inte inkopplat än.
- .com-domäner kontrolleras bara för de två mest sannolika namnvarianterna.
- Om 10 000 inte nås med fria källor syns det på översikten – inga uppgifter fylls i för att nå målet.

## Första riktiga insamlingen (14 december 2026)

Filen `webbesok_2026-12-14.json` med 101 riktiga företag finns inte i repot, eftersom repot är publikt. Den följer med i den privata zip-filen. Lägg den i `data/webbesok/`. Alla företag i den är verifierade genom besök på företagets egen webbplats. Kandidaterna kom från Internetstiftelsens .se/.nu-lista, och cirka 205 domäner besöktes. Lägg in dem i din databas med:

    python -m app.cli importera-webbesok

Webbplatserna har bara fått en *lätt analys*. När du trycker på **Starta insamlingen** köas de automatiskt för fullständig analys, och då kan fler kvalificera sig. Kör du importen flera gånger skapas inga dubbletter, och spärrlistan gäller som vanligt.

## Demoversion

`docs/index.html` är en demo av dashboarden med påhittade företag. Den publiceras via GitHub Pages.
