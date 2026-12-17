# IDEA.md — idéliste og backlog

Idéer samlet underveis. Sjekk `GOAL.md` for retningen før du plukker.

## Auto-lead (hovedkandidat — dataene er på plass)

- [ ] Ny modus pr sted: **«auto»** — bruk vindu/rate-modellen + værprognose
      til å beregne oppstartstidspunkt pr arrangement (erstatt fast
      lead_hours). `anbefalt_oppstart`-attributten er allerede beregnet.
- [ ] Sikkerhetsmargin: legg til X % (eller 30 min) buffer på estimatet;
      bruk konfidens (lav/middels/høy) til å velge margin.
- [ ] Igjenstart-logikk: gjenberegn underveis i oppvarmingen — hvis
      faktisk klimbingsrate avviker fra estimatet, juster (kirken som
      varmet raskere kan få forlenget øko-tid; den som henger etter,
      skal ikke gi opp).
- [ ] Kalibrering: lagre «estimert vs. faktisk» pr økt og vis avviket i
      «oppvarmingsdata»-sensoren — læringsløkken Fredrik ønsket.
- [ ] Varsle (kun én gang pr arrangement) hvis modellen sier målet ikke
      kan nås i tide — så betjeningen kan handle tidlig.

## Modellforbedringer

- [ ] Merk minede økter med **arrangementstype** (gudtjeneste vs konsert
      vs begravelser — ulik oppvarmet grunnflate/oppholdstid).
- [ ] Eksponentiell tilnærming (T(t) = T_∞ + (T₀ − T_∞)·e^(−kt)) som
      alternativ til lineær rate — bedre for den flate halen.
- [ ] Inntemp-målingskvalitet: vekt målinger etter hvor stabilt DeviReg
      rapporterer (blipp-perioder gir støy).
- [ ] Vindretning + nedbør som faktorer hvis vær-entiteten leverer det.
- [ ] Per-sted kalibrerte konstanter (isolasjonsklasse) som kan justeres
      i UI når modellen er stabil.
- [ ] Estimert maks-temp som varsling: hvis estimatet ligger under
      komfortmålet over tid, foreslå (ikke endre selv) lavere
      komforttemperatur til Fredrik.

## Varmestyring

- [ ] Flere climate-entiteter per sted (flere rom/varmekretser) med
      snitt-temp som styrsignal.
- [ ] «Natte-senk»-prosent: mellomnivå mellom øko og komfort for
      lange arrangementsserier.
- [ ] Manuell «forleng komfort»-knapp (autorolasjon/arbeid utover
      arrangementstid).
- [ ] Energioversikt pr sted (DeviReg leverer energisensorer — kobles
      inn i dashboaret og i modellen: gradtimer vs kWh).

## Dashbord / UX

- [ ] Graf: inntemp vs utetemp vs varmevinduer for siste 7 dager.
- [ ] «Læringsstatus»-visning: hvor mange økter, konfidens-trend,
      regresjonskoeffisienter.
- [ ] Godkjenningsflyt for auto-lead: vis planlagt auto-oppstart i
      dashboaret før den tas i bruk.

## Teknisk

- [ ] Konfigurerbar recorder-periode for mining (nå fast 10 dager).
- [ ] Flaskesikkerhet: selvdagtest at Store-persistens tåler
      versjonsskifte av datapunktformatet.
- [ ] Engelsk/norsk enhetstesting mot flere ekte feeds (sample_feed.ics
      utvides med kanttilfeller).
