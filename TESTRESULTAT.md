# Testresultat – 13 december 2026

Testerna är gjorda i separata databaser och räknas inte in i leadmålet på 10 000.

## 1. Automatiska tester – 14 av 14 godkända

De körs både mot PostgreSQL 16 och SQLite (`python -m pytest`). Webbplatserna i testerna är simulerade.

| Område | Vad som kontrolleras |
|---|---|
| SCB-import | Bara målbranscher; ej verksamma, fel bolagsform och bostadsrättsföreningar hoppas över; reklamspärr markeras; spärrad kund (JJ El & Entreprenad AB) blir aldrig lead |
| Bolagsverket | Avregistrerad, pågående konkurs och likvidation exkluderas. Avslutat förfarande och rekonstruktion exkluderas inte. **Okänd status exkluderas aldrig** |
| Hemsidehittare | Rätt sajt hittas från namnet. En sajt som tillhör ett annat företag avvisas, även när domänen liknar namnet. Allmänna namn kräver att orten bekräftas |
| Hemsideanalys | Gammal sajt (tabell-layout, FrontPage, copyright 2012, ingen viewport) får Högsta. Modern sajt exkluderas |
| E-post | Mailto, maskerade adresser ([at]/[dot]) och Cloudflare-skydd hittas. No-reply, bildfilnamn, platshållare och webbyråns adress i sidfoten sorteras bort |
| Sociala medier | Företag med bara Facebook och e-post i OpenStreetMap blir lead med prioritet Högsta |
| Parkerad domän och robots.txt | Parkerad sida klassas som ”ur funktion”. En sajt som nekar i robots.txt analyseras inte |
| Dubbletter | Samma företag från två källor slås ihop. Samma telefon med olika namn hamnar i granskningskön |
| Återupptagning | Efter en simulerad krasch plockas det avbrutna företaget upp igen och slutförs |
| Gränssnitt | Alla sidor svarar. Filter, sökning, CSV-export (semikolon, UTF-8 med BOM), manuell in-/exkludering, spärrlista och CSV-import fungerar |
| Spärrlistan | Varianter matchas, t.ex. ”Haninge Bygg Team”, ”Dödsboakuten i Stockholm AB” och ”Västkust Bygg och Montage AB”. Liknande men andra företag (”Alvesta Städ AB”) spärras inte |

## 2. Riktig data: hemsidehittaren mot den riktiga domänlistan

Internetstiftelsens zonfil för .se och .nu från 13 december 2026, med 1 663 850 domäner, lästes in på 29 sekunder. Därefter testades riktiga företag från olika branscher och städer (Göteborg, Malmö, Uppsala, Stockholm, Västerås, Örebro m.fl.).

- **Företag med känd hemsida: 8 av 8 hittades** enbart utifrån bolagsnamnet. Bland dem fanns svåra fall som Helléns Plåtslageri AB → hellensplat.se, Täta Tak Entreprenad Sverige AB → tatatak.se och BTP Sweden AB → btp.se.
- **50 riktiga företag utan känd hemsida:** för 39 av dem (78 %) finns minst en trolig domän registrerad.
- Att en domän finns är inte detsamma som att den tillhör företaget. Det avgörs i den riktiga körningen, där varje sajt hämtas och måste innehålla org.nr, telefon eller företagsnamnet.

## 3. Skaltest på PostgreSQL

| Mätning | Resultat |
|---|---|
| Syntetisk SCB-fil med 400 000 rader | 75 866 företag i målgruppen importerade på 5 min |
| Samma fil en gång till | 2,5 min, inga dubbletter |
| Översikt, leadlista, sökning och sida 500 vid 76 000 företag | 0,05–0,26 s |

## 4. Inte genomfört här: live-test mot riktiga källor och sajter

Testmiljön når inte SCB, Bolagsverket, OpenStreetMap eller företagens webbplatser, eftersom nätverket är spärrat. Live-testet görs med ett kommando på datorn där systemet körs:

```
python -m app.cli testkorning --antal 60
```

Kommandot väljer 60 riktiga företag från olika branscher och regioner och kör hela flödet i en separat databas. Rapporten hamnar i `data/testrapporter/` och visar:

- hur stor andel som fick bekräftad hemsida, e-post och kvalificering
- en prognos för hur många kvalificerade leads hela landet bör ge

## Riktig insamling 14 december 2026

- Cirka 205 riktiga .se/.nu-domäner besöktes i webbläsare, och 101 riktiga företag sparades. Resten var parkerade, till salu, trasiga, omdirigerade eller inte företag.
- 90 företag har en e-postadress som lästes av på deras egen webbplats, med käll-URL.
- Kvalificerade efter lätt analys: 3. Ej kvalificerade: 83 utan tydliga brister i den lätta analysen (väntar på full analys), 10 utan e-post, 4 utanför målbranscherna och 1 stor kedja (Assemblin).
- Dubbletter: importen kördes två gånger och gav 0 nya poster andra gången. Spärrlistan gav 0 träffar bland de 101, och spärren är testad separat (`tests/test_webbesok.py`).
- Aktivitetsstatus: "Ej bekräftad" för alla, eftersom Bolagsverkets fil inte gick att hämta.
- Tester: 15 av 15 godkända på PostgreSQL 16 och SQLite.
