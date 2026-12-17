# Kirkevarme (church_heating)

Custom Home Assistant-integrasjon som styrer varmen i kirkebygg ut fra en
ICS-kalenderfeed (f.eks. ChurchHub/LabOra Planner) — med **læringsmodell for
oppvarmingstid**, vær- og vindjustering, prognose-estimater for kommende
arrangementer, et auto-generert dashbord og et **web-administrasjonsgrensesnitt**
i sidepanelet.

> Dokumentasjonen gjelder **v0.11.0**. Se `AGENTS.md` (for AI-utviklere),
> `GOAL.md` (prosjektets mål) og `IDEA.md` (idéliste).

## Web-administrasjon («Kirkevarme-admin»)

Integrasjonen registrerer et **panel i sidepanelet** («Kirkevarme-admin»,
radiator-ikon) med et webgrensesnitt for å gjennomgå og administrere
integrasjonen:

- **Tilstand nå** pr sted: modus, setpunkt, neste arrangement og neste endring
- **Steder og konfigurasjon**: climate/vær-entiteter, komfort/øko, lead, ettervarme
- **Alle registrerte oppvarminger**: starttid, inntemp start→slutt, varighet,
  utetemp (inkl. snitt), vind, komfortmål, kilde (målt/minet), `reached` og
  sluttårsak — med **slett-knapp** per registrering (f.eks. feilregistreringer
  fra restarts eller konfigurasjonsendringer)
- **Slett alle minedede økter** pr feed, **tving gjenberegning**

Web-UI-en kjører i HA-prosessen (aiohttp-views på `/api/church_heating/` +
statiske filer på `/church_heating/www/`) og krever innlogging i HA. Samme
tekniske mønster som `samsung-frametv-artchanger`.

## Slik fungerer det

Hendelser i feeden med et sted i `LOCATION`-feltet mappes til climate-entiteter
(f.eks. DeviReg Smart):

- **Varmen skrus opp til komforttemperatur** `lead_hours` timer før
  arrangementet starter (default 2 t).
- **Varmen skrus ned til øko/frost-temperatur** når arrangementet er ferdig
  (default 10 °C — DeviReg holder frostvernet), pluss valgfri **ettervarme**
  (se under).
- **Alle hendelser på mappede steder** styrer varmen — gudstjenester,
  konserter, begravelser osv. Hendelser uten sted (møter, tjenesteuke,
  beredskap) ignoreres. Avlyste (`STATUS:CANCELLED`) og null-lengde-
  hendelser hoppes over.
- Flere overlappende/tette arrangementer flettes til **ett uavbrutt
  komfortvindu** — varmen skrus aldri av og på i mellomrommet.
- Koordinatoren planlegger en **timer på nøyaktig neste modusskifte**, så
  oppvarmingen starter presist uansett poll-intervall.
- Setpunkt sendes bare når ønsket (modus, temp) avviker fra siste kommando.

## Installasjon (HACS)

1. Legg til repoet som custom repository i HACS (kategori: Integration).
2. Installer «Kirkevarme» og restart Home Assistant.
3. Legg til integrasjonen (Innstillinger → Enheter og tjenester → Legg til)
   og lim inn ICS-URL-en.
4. Åpne **Konfigurer** på entryet → *Legg til sted* for hvert bygg:

| Felt | Beskrivelse | Standard |
|---|---|---|
| **Sted** | Tekst fra LOCATION-feltet (case-insensitiv delstreng — `Bakke` matcher «Bakke kirke») | — |
| **Climate-entitet** | DeviReg-termostaten for bygget | — |
| **Vær-entitet** | (valgfritt) vær for stedet — kreves for oppvarmingslæring og prognose-estimater | — |
| **Komforttemperatur** | Ønsket temp under arrangement | 21 °C |
| **Øko/frost-temperatur** | Temp utenfor arrangement | 10 °C |
| **Oppvarming starter** | Timer før arrangement | 2 t |
| **Ettervarme** | Minutter komforten holdes etter arrangementslutt | 60 min (0–720) |

Under **Feedinnstillinger**: oppdateringsintervall (standard 30 min),
varsling ved på/av, og **grønnsgrense** for «utilgjengelig»-varsler
(standard 5 min, 1–60).

## Sensorer

Sju entiteter per sted, samlet på én enhet («Bakke») under feed-enheten:

| Sensor | Viser | Viktige attributter |
|---|---|---|
| **`{sted} varme`** | Status: `komfort` / `øko` | `current_temperature` (aktuell temp), aktiv/neste hendelse, konfigurasjon |
| **`{sted} neste arrangement`** | Navnet på neste hendelse i feeden | start, slutt, kategori, når oppvarmingen starter |
| **`{sted} måltemperatur`** | Ønsket setpunkt akkurat nå (°C) | — |
| **`{sted} neste endring`** | Tidspunkt for neste planlagte modusskifte (timestamp) | neste modus, neste hendelse |
| **`{sted} estimert oppvarmingstid`** | Estimert timer til komfort **hvis vi startet nå** — basert på faktisk inntemp og vær **nå**. Enhet **timer**, avrundet til nærmeste 0,5 h (`device_class: duration` — brukere kan selv velge min/t i UI). Oppdatert 0.10.10: HA-ens enhetskonvertering håndteres, gamle entiteter migreres til timer automatisk | `rate_per_time` (°C/t), `estimat_minutter` (råverdi), `estimert_maks_temp`, `konfidens` (lav/middels/høy), `modell_grunnlag`, `minet_fra_historikk`, `vind_justert`, `utetemp_justert` |
| **`{sted} neste oppvarming`** | Estimert varighet for **neste arrangements** oppvarming, med **værprognose** (temp + vind ved oppstartstidspunktet) som faktor; inntemp antatt = øko-temp. Attributten **`anbefalt_oppstart`** = arrangementsstart − estimat (grunnlaget for auto-lead) | arrangement + start, `varmeplan_start`, `prognose_utetemp/vind_ved_oppstart`, `kilde` (prognose/vær-nå), `konfidens` |
| **`{sted} oppvarmingsdata`** | Antall registrerte oppvarmingsøkter (både selvregistrerte og minede) | `målinger` (de fem siste med utetemp, inntemp, varighet, `reached`, `kilde`), `uten_temp_nådd`, pågående økt |

### «Estimert tid (nå)» vs. «Neste oppvarming (prognose)»

- **(nå)** svarer på *«hvis vi startet oppvarmingen akkurat nå?»* — bruker
  faktisk inntemp og nåværende vær. Oppdateres kontinuerlig; bra til å
  sammenligne med en pågående oppvarming (modellens selvvurdering).
- **(prognose)** svarer på *«hva krever oppvarmingen til neste arrangement?»*
  — bruker værprognose ved oppstartstidspunktet og antar at kirken ligger på
  øko-temp når oppvarmingen begynner. `anbefalt_oppstart` er tallet
  auto-lead vil styre etter.
- Divergerer de to systematisk over tid, er det modellfeil — sammenligningen
  (estimert vs. faktisk) er læringsgrunnlaget.

## Læringsmodellen

Integrasjonen bygger sin egen erfargingsbase for hver sted:

1. **Egne målinger**: ved hver komfortstart snapshot'es utetemp (vær-entitet)
   og inntemp (DeviReg). Når inntempen når målet — eller vinduet slutter —
   registreres varigheten, med `reached` (temp nådd eller ikke) og
   sluttårsak. Økter der målet ikke ble nådd holdes utenom regresjonen.
   Ved øktslutt berikes punktet med utetemp-snitt/min/maks fra recorder.
2. **Historikk-utvinning**: hvert 12. time spørres HA recorder om klima- og
   vær-entitetenes historikk (siste 10 dager). Inntemp-serien analyseres:
   lavpunkt → stigning → platå/stop = én økt. Dette fanger **både
   varmestyrte og manuelle** oppvarminger. Minede økter dedupliseres mot
   egne målinger.
3. **Estimat** (`heating_model.py`, ren og testbar logikk):
   `tid = (måltemp − inntemp) / rate(utetemp, vind)` der rate er
   klimbingshastigheten i **8→20 °C-vinduet** (°C/time), justert lineært
   mot utetemp (≥3 økter) og med vind-faktor (≥6 økter). Kun økter som
   dekker **≥60 % av vinduet** teller — del-slices (restarts,
   konfigurasjonsendringer, varme oppstarter) lagres som data men gir
   oppblåste rater og holdes utenom estimatet (v0.10.14).
4. **Platå-deteksjon**: økter der tempen flater ut gir
   **estimert maksimal oppnåelig temperatur** pr sted. Målet i estimatet
   begrenses dit — en kirke som flater ut på 18,5 °C får aldri et
   21 °C-estimat på 30 minutter. Under vinterforhold er dette ofte det
   viktigste tallet av alle.

Grunnlaget lagres i HA Store (rullerende 200 punkter) og overlever restart.

## Automatisk dashbord

Integrasjonen lager et Lovelace-dashbord **«Kirkevarme»** (URL: `kirke-varme`,
sidepanel-ikon):

- **Hovedside**: tile per sted (status + aktuell temp), neste arrangementer
  og kalender med **oppvarmingsplanen i 7-dagers listevisning**
- **Én side per sted**: termostat + aktuell temp, status, neste arrangement,
  estimater (nå + prognose), oppvarmingsmålinger og historikk
- **Arrangementer**: oversikt over feed-hendelsene

Dashboaret genereres og oppdateres automatisk av integrasjonen.

## Varsling og robusthet

- **På/av-varsling**: ved hvert modusskifte fyres `church_heating_transition`
  + persistent notification + push til alle companion apps (tag per sted).
  Kan slås av i Feedinnstillinger.
- **Manuelle endringer oppdages og varsles** (UI + companion apps +
  `church_heating_manual_change`) — og **respekteres**: normal plan
  gjenopptas ved neste modusskifte. Egen kommando åpner et 15 min
  pending-vindu så ekko/overføring ikke varsles.
- **Leveringsfeil varsles**: climate-entiteten utilgjengelig/mangler eller
  kommando feiler → varsel (én per episode) + 60 s retry inntil levering.
  **Grønnsgrense**: korte blipp (< 5 min, justerbart) gir ingen varsler.
  Ved gjenoppretting sendes «i drift igjen»-bekreftelse umiddelbart
  (`church_heating_delivery_issue`/`_ok`).
- **Ingen varsel ved restart uten endring**: sist kommanderte tilstand
  persisteres og gjenopprettes ved oppstart (gyldig i 24 t).

## Kalendere

- **«Varmeplan»** — syntetiske hendelser som viser selve oppvarmingsvinduet
  («🔥 Bakke – komfort 21 °C»). Dette er kalenderen dashboaret viser.
- **«Kirkearrangementer»** — de ekte feed-hendelsene med varmeplan i
  beskrivelsen.

## Enheter på integrasjonssiden

- **«Kirkevarme-feed»** — kalenderne
- **Én enhet per sted** (f.eks. «Bakke») — stedets sju sensorer samlet,
  nestet under feed-enheten

Flere feeds (én per lokasjon) er støttet: legg til integrasjonen på nytt med
neste feed-URL.

## Utvikling

Lokal verifisering krever ingen HA-instans:

```bash
python3 -m py_compile custom_components/church_heating/*.py
python3 dev/test_schedule_logic.py     # tidslogikk, vinduer, estimat-regresjon
python3 dev/test_heating_model.py      # økt-utvinning + vindu/rate-modellen
python3 dev/test_names_defined.py      # statisk navnesjekk (NameError-felle)
```

Tidslogikken bor i `schedule.py`/`ics.py` og modellen i `heating_model.py`
(kun stdlib, ingen HA-importer) og testes frittstående — `dev/sample_feed.ics`
er en ekte samlet feed. Ikonet genereres med `dev/make_icon.py` (Pillow).
