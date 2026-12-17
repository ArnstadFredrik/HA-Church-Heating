# GOAL.md — målet med Kirkevarme

## Overordnet mål

Kirker skal alltid være **varme når mennesker kommer**, uten at noen må
tenke på det — og uten å varme et tomt bygg. Varmestyringen skal være
selvgående, selvlærende og trygg, med kirkebetjeningen fullt informert når
noe avviker.

## Konkrete mål

1. **Pålitelig planstyring** — varme på/av styres av kirkekalenderen
   (ChurchHub/LabOra), presist til minuttet, med frysvern som aldri
   kompromitteres (øko/frost 10 °C som sikkerhetsnett).
2. **Lære oppvarmingstiden** — integrasjonen måler og utvinner hvor lang
   tid hver oppvarming tar (varmestyrte og manuelle), under ulike
   forhold (utetemp, vind, utgangstemperatur), og bygger en modell pr sted.
3. **Forutsi, ikke bare reagere** — med modellen + værprognose skal
   integrasjonen estimere oppvarmingstid for kommende arrangementer og
   til slutt **automatisk velge oppstartstidspunkt** (auto-lead) slik at
   tempen er nådd når arrangementet starter.
4. **Ærlige estimater** — hvis kirken fysisk ikke når 21 °C (kurven flater
   ut på 18–19 °C), skal modellen si det (`estimert_maks_temp`) i stedet
   for å love umulige tider.
5. **Ro i systemet** — varsling kun ved reelle hendelser: manuelle
   endringer, leveringsfeil (med grønnsgrense for kort flaks), og
   bekreftelse når alt er i drift igjen.
6. **Lav terskel for drift** — auto-dashbord, norske tekster, HACS-
   installasjon, ingen manuelle filkopieringer.

## Prinsipper

- **Mål → data → modell → handling → verifikasjon**: hver oppvarming gir
  et datapunkt; datapunktene forbedrer estimatet; estimatet styrer
  handlingen; faktisk resultat kalibrerer modellen.
- **Frysvern veier tyngst**: usikkerhet i modellen skal aldri gi lavere
  temperatur enn frostvernet.
- **Stillhet er en funksjon**: ingen varsler når ingenting er galt.
- **Alt som kan testes, testes** uten HA-instans (stdlib-moduler + dev/).
