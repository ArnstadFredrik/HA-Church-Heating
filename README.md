# Kirkevarme (church_heating)

Custom Home Assistant-integrasjon som styrer varmen i kirkebygg ut fra en
ICS-kalenderfeed (f.eks. ChurchHub/LabOra Planner).

Hendelser i feeden med et sted i `LOCATION`-feltet mappes til climate-entiteter
(f.eks. DeviReg Smart), slik at:

- **Varmen skrus opp til komforttemperatur** `lead_hours` timer før
  arrangementet starter (default 2 t).
- **Varmen skrus ned til øko/frost-temperatur** når arrangementet er ferdig
  (default 10 °C — DeviReg holder frostvernet).
- **Alle hendelser på mappede steder** styrer varmen — gudstjenester,
  konserter, begravelser, trosopplæring osv. Hendelser uten sted (møter,
  tjenesteuke, beredskap) ignoreres.

## Installasjon (HACS)

1. Legg til repoet som custom repository i HACS (kategori: Integration).
2. Installer «Kirkevarme» og restart Home Assistant.
3. Legg til integrasjonen (Innstillinger → Enheter og tjenester → Legg til)
   og lim inn ICS-URL-en.
4. Åpne **Konfigurer** på entryet → *Legg til sted* for hvert bygg:
   - **Sted**: tekst fra LOCATION-feltet i feeden (case-insensitiv delstreng,
     f.eks. `Bakke` matcher «Bakke kirke»).
   - **Climate-entitet**: DeviReg-termostaten for bygget.
   - **Komforttemperatur**: ønsket temp under arrangement (default 21 °C).
   - **Øko-temperatur**: temp utenfor arrangement (default 10 °C).
   - **Oppvarming starter**: timer før arrangement (default 2 t).

## Hvordan det fungerer

- Én config entry per feed. Feeden hentes med valgt intervall (default 30 min).
- Koordinatoren beregner komfort/øko-vindu per sted og **planlegger en timer
  på nøyaktig neste modusskifte**, så oppvarmingen starter presist uansett
  poll-intervall.
- Setpunkt sendes bare når ønsket (modus, temp) avviker fra siste kommando —
  DeviReg rapporterer romtemperatur, ikke setpunkt, så ingen state-sjekk.
- **Eksterne endringer oppdages**: state-listener på hver climate-entitet
  sammenligner rapportert setpunkt/hvac med siste kommando. Egen kommando
  åpner et 15 min pending-apply-vindu (ekko/overføring ignoreres);
  avvik utenfor vinduet varsles i UI + companion apps + fyrer
  `church_heating_manual_change`. Manuell endring **respekteres** —
  normal plan gjenopptas ved neste modusskifte.
- **Leveringsvarsling**: hvis climate-entiteten er utilgjengelig, mangler
  eller en kommando feiler (f.eks. DeviReg frakoblet), varsles brukeren i
  UI + companion apps + `church_heating_delivery_issue` — én gang per
  feil-episode, med «i drift igjen»-bekreftelse når det ordner seg.
  Retry skjer automatisk hvert 60. sekund inntil leveringen lykkes.
- **Ingen varsel ved restart uten endring**: sist kommanderte tilstand
  persisteres til disk og gjenopprettes ved oppstart. Er ønsket tilstand
  lik den gemte (og nyere enn 24 t), sendes ingen modusskifte-varsel.
  Varer HA nede lenger enn 24 t — eller tilstanden har faktisk endret
  seg — varsles det som normalt.
- Flere overlappende hendelser på samme sted: varm til den **sist** slutter.
- **Tette arrangementer**: vinduer som møtes/overlapper (f.eks. arrangement
  onsdag 12–16 og torsdag 12–16 med 24 t lead) flettes til ett uavbrutt
  komfortvindu — varmen skrus aldri av i mellomrommet og på igjen, den
  løper fra første vindu åpner til den siste hendelsen slutter. Regresjonstester
  for scenarioet ligger i `dev/test_schedule_logic.py`.
- Null-lengde-hendelser og avlyste hendelser (`STATUS:CANCELLED`) ignoreres.
- **Auto-lead-forberedelser**: valgfri vær-entitet pr sted (f.eks.
  `weather.bakke_kirke`). Ved hver komfortstart måles utetemp + innetemp;
  når innetempen når komfortmålet registreres oppvarmingstiden (rullerende
  60 målinger, persistert). Sensorer: **estimert oppvarmingstid** (lineær
  regresjon mot utetemp, ≥3 målinger kreves) og **oppvarmingsdata**
  (antall målinger + siste). Grunnlaget for automatisk lead-tid på sikt.
- **Grønnsgrense for «utilgjengelig»-varsler**: korte DeviReg-blipp og
  sakenhetsregistrering under HA-oppstart varsler ikke — varsel sendes
  først når klima-entiteten har vært utilgjengelig i over N minutter
  (standard 5, justerbar 1–60 under Feedinnstillinger). Kommer den
  tilbake innenfor grønnsgrensen, holdes det helt stille. Lengre utfall
  varsles, og «i drift igjen»-bekreftelse sendes ved gjenoppretting.
- **Ettervarme (delay off) pr sted**: komfort beholdes et valgbart antall
  minutter etter arrangementslutt (standard 60, justerbar 0–720 i «Legg
  til/Rediger sted»). Flettes automatisk med påfølgende vinduer — ingen
  øko-bru mellom ettervarme og neste arrangements lead-vindu.
- **Økter uten temp nådd registreres også**: hvis innetempen ikke når
  komfortmålet før vinduet slutter (eller 36 t maks øktid), lagres
  målingen med `reached: false` og sluttårsak — og holdes utenom
  estimatregresjonen, som kun bruker målinger der temp ble nådd.
- **Læringsmodell for oppvarmingstid (v0.10.0)**: integrasjonen utvinner
  selv oppvarmingsøkter fra **recorder-historikken** til stedets klima-
  og vær-entiteter (siste 10 dager, hver 12. time) — både varmestyrte og
  manuelle oppvarminger, i tillegg til egne målinger. Rate-modellen
  estimér klimbing i **8→20-vinduet** (°C/time), justert lineært mot
  utetemp (≥3 økter) og med vind-faktor (≥6 økter). Fra platåøkter
  (temp flater ut) estimeres **maksimal oppnåelig temperatur** pr sted,
  og målet begrenses dit — kirken som flater ut på 18,5 °C får ikke
  løfter om 21 °C på 30 min. «Estimert oppvarmingstid»-sensoren viser
  modellen når ≥3 økter finnes (attributter: rate, estimert maks,
  grunnlag, kilde-fordeling), ellers den gamle regresjonen.
- **Utetemp-historikk pr måling**: ved øktslutt hentes vær-entitetens
  `temperature`-historikk fra HA recorder for øktvinduet, og datapunktet
  berikes med `outdoor_avg`/`outdoor_min`/`outdoor_max`. Estimatoren
  bruker økt-gjennomsnittet (mer representativt enn start-snapshotet).
- **Værprognose → estimat for kommende oppvarminger (v0.10.2)**:
  time-for-time-prognose hentes fra vær-entiteten (hver poll), og ny
  sensor **«{sted} neste oppvarming»** viser estimert varighet for neste
  arrangements oppvarming med prognose-temp og -vind ved oppstartstid
  som faktorer (inntemp antatt = øko-temp). Attributter: anbefalt
  oppstartstidspunkt (arrangementsstart − estimat) — grunnlaget for
  auto-lead. Uten prognosekilde brukes nåværende vær.
- Heldagshendelser med sted teller som at bygget er i bruk hele perioden.

## Sensorer

Per sted (fire entiteter):

- **`{sted} varme`** — status: `komfort` / `øko`; attributter med aktiv
  hendelse, neste hendelse og konfigurasjon
- **`{sted} neste arrangement`** — navn på neste hendelse; attributter med
  start, slutt, kategori og når oppvarmingen starter
- **`{sted} måltemperatur`** — ønsket setpunkt nå (°C)
- **`{sted} neste endring`** — timestamp for neste planlagte modusskifte
  (device class `timestamp`, plotter fint i dashbord)

## Varsling ved på/av

Ved hvert modusskifte fyrer integrasjonen en HA-event
`church_heating_transition` (med sted, modus, temp, aktiv/neste hendelse) —
nyttig for egne automasjoner — og sender en persistent notification
(«🔥 Varmen er skrudd PÅ på Bakke …» / «❄️ … skrudd NED …»). Varsling kan
slås av i *Feedinnstillinger*. Notification-ID-en er per sted, så kortet
oppdateres i stedet for å dupliseres (og ved HA-restart).

**Companion apps:** samtidig pushes varselet til alle registrerte
companion apps (`mobile_app_*`-tjenester). Varselet bruker `tag` per sted,
så det erstatter seg selv på telefonen i stedet for å stable seg.

## Kalendere

To kalender-entiteter per feed (vises i HAs kalenderkort og kan brukes i
automasjoner):

- **«Kirkearrangementer»** — de ekte feed-hendelsene. Beskrivelsen inneholder
  varmeplanen pr arrangement: mappet sted, når komforten starter (lead-tid),
  komfort/øko-temperatur. Umappede steder merkes «Ingen varmestyring».
- **«Varmeplan»** — syntetiske hendelser som viser selve oppvarmingsvinduet:
  fra `lead_hours` før arrangementsstart til slutt («🔥 Bakke – komfort 21 °C»).

## Enheter på integrasjonssiden

Per feed-oppføring vises nå **enheter (devices)** i stedet for en flat liste
med entiteter:

- **«Kirkevarme-feed»** — kalenderne (Kirkearrangementer + Varmeplan)
- **Én enhet per sted** (f.eks. «Bakke») — stedets fire sensorer samlet,
  nestet under feed-enheten

Flere feeds (én per lokasjon) er også støttet: legg til integrasjonen på
nytt med neste feed-URL, så får du en oppføring per bygg med egne steder.

## Utvikling

Lokal verifisering krever ingen HA-instans:

```bash
python3 -m py_compile custom_components/church_heating/*.py
python3 dev/test_schedule_logic.py
```

Tidslogikken bor i `schedule.py`/`ics.py` (kun stdlib, ingen HA-importer) og
testes frittstående mot en ekte samlet feed i `dev/sample_feed.ics`.
