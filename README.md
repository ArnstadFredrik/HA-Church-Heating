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
- Flere overlappende hendelser på samme sted: varm til den **sist** slutter.
- Null-lengde-hendelser og avlyste hendelser (`STATUS:CANCELLED`) ignoreres.
- Heldagshendelser med sted teller som at bygget er i bruk hele perioden.

## Sensorer

Per sted: status (`komfort` / `øko`), aktiv hendelse, neste hendelse,
neste planlagte endring, og konfigurerte temperaturer.

## Utvikling

Lokal verifisering krever ingen HA-instans:

```bash
python3 -m py_compile custom_components/church_heating/*.py
python3 dev/test_schedule_logic.py
```

Tidslogikken bor i `schedule.py`/`ics.py` (kun stdlib, ingen HA-importer) og
testes frittstående mot en ekte samlet feed i `dev/sample_feed.ics`.
