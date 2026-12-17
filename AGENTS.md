# AGENTS.md — veiledning for AI-utviklere

Veiledning for AI-agenter (Hermes o.l.) som jobber i dette repoet. Les denne
før du endrer kode — den samler fallgruver vi faktisk har truffet.

## Prosjektet i ett avsnitt

Kirkevarme er en HACS-publisert Home Assistant custom integration
(`custom_components/church_heating/`) som styrer kirkevarme fra en
ICS-kalenderfeed: komfort før arrangementer, øko/frost etterpå, per sted
(mapping: LOCATION-tekst → climate-entitet). Den lærer også oppvarmingstid
fra egne målinger og recorder-historikk og estimér varighet med en
vindu/rate-modell. Se `README.md` for brukerdokumentasjon og `GOAL.md`
for målet.

## Arkitektur

| Fil | Ansvar | HA-avhengig? |
|---|---|---|
| `const.py` | Konstanter, defaults | nei |
| `ics.py` | ICS-parser → `Event` | nei |
| `schedule.py` | Vindusberegning (`compute_state`), manuell-endringsvurdering, gammel estimatregresjon | nei |
| `heating_model.py` | Økt-utvinning + vindu/rate-estimat | nei |
| `coordinator.py` | DataUpdateCoordinator: poll, `_apply`, varsling, grønnsgrense, datainnsamling, recorder-mining, prognoser | ja |
| `sensor.py` | 7 sensorer per sted | ja |
| `calendar.py` | 2 kalender-entiteter (events + plan) | ja |
| `config_flow.py` | Options flow (steder, feedinnstillinger) | ja |
| `dashboard.py` | Auto-generert Lovelace-dashbord (`kirke-varme`) | ja |
| `dev/*.py` | Tester + verktøy (ikon, sample-feed) | nei |

**Hovedregel:** all logikk som kan testes (tidsberegning, modeller,
estimatorer) bor i HA-frie moduler med egne tester i `dev/`. HA-filer skal
holdes tynne — koordinering og API-kall.

## Før hver release (sjekkliste)

```bash
python3 -m py_compile custom_components/church_heating/*.py
python3 dev/test_schedule_logic.py
python3 dev/test_heating_model.py
python3 dev/test_names_defined.py
```

1. Oppdater `manifest.json`-versjonen (HACS leverer IKKE nye filer uten
   versjonsbump).
2. Oppdater `README.md` hvis atferd/innstillinger endret seg.
3. Commit → push `main` → tag `v<versjon>` → GitHub-release via API
   (`POST /repos/ArnstadFredrik/HA-Church-Heating/releases`).
4. Verifiser via `api.github.com` (ikke `raw.githubusercontent.com` — CDN
   kan ligge minutter bak).

## Fallgruver (alle reelt truffet)

- **`_attr_*`-oppslag på basisklassen**: sensorer som ikke definerer
  attributtet krasjer i `async_added_to_hass` → ALLE entiteter blir
  «Utilgjengelig» (0.10.9). Bruk eksplisitte klasse-flagg i stedet.
- **AttributeError i `native_value` → «Utilgjengelig»**; `None`-retur gir
  «Ukjent». Feil står i HA-loggen («Error adding entity»).
- **`state_changes_during_period`** (HA 2026.x): tar **én** entity_id
  (str), har verken `significant_changes_only` eller `minimal_response`.
  Kall én og én entitet. Bruk `st.last_updated` (ikke `last_changed`) for
  attributtendringer. `async_add_executor_job` tar ikke kwargs — bruk
  `functools.partial`.
- **HA pinner gammel enhet** i entitetsregisteret
  (`sensor.private.suggested_unit_of_measurement`) når en device-class-
  sensor skifter enhet — nye verdier konverteres tilbake til gammel enhet.
  Nullstill ved behov via `entity_registry.async_update_entity_options`
  (brukervalgt enhet har alltid forrang).
- **Ikke les `_attr_*` fra basen** — samme fallgruve som over.
- **Lovelace feiler stille**: ugyldige kortverdier (f.eks. ukjent
  `initial_view`) faller tilbake til standard uten feil. Valider mot
  HA-dokene. Dashboard-URL må inneholde bindestrek.
- **Options flow skriver til `entry.options`** — les alltid flettet
  `{**entry.data, **entry.options}`; i edit-steps: bygg `{**eksisterende, …}`
  så felter utenfor skjemaet overlever.
- **Degenererte datapunkter** (0-min «temp nådd») filtreres ved lagring,
  ikke ute i modellene.
- **`brand/`-mappen** kreves for integrasjonsikon (HA 2026.3+); HA cacher
  brand-deteksjon ved oppstart — full restart + ev. hard refresh.
- **py_compile fanger ikke NameError i metoder** — kjør
  `dev/test_names_defined.py`.

## Feilsøking mot Fredriks HA (via HA-MCP)

- `system_log__get_logs` med `contains`-filter; lange tracebacks →
  `system_log__get_entries` med `include_traceback=true`.
- `render_template` for å lese sensortilstander/attributter direkte.
- Logger med `contains` er delstreng-søk (ingen regex-alternativer) —
  kjør separate søk per nøkkelord.

## Konvensjoner

- Norsk bokmål i UI-tekster, varseltekster, dokumentasjon og commits.
- Modusverdier: `komfort` / `øko`. Nye brukersynlige tekster skal inn i
  `strings.json` + `translations/nb.json` + `translations/en.json`.
- Versjoner: semantisk-ish — fiks = patch, ny funksjon = minor.
- `single_config_entry: false` — flere feeds er støttet; aldri anta
  én mapping eller én vær-entitet.
