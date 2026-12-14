# Roadmap

Päivitetty 2026-12-04. Vanha vaiheistus (ALV, SQLite, hakemistovahti) on
`AI_CONTEXT.md`:n kohdassa 3 ja suurelta osin tehty.

## Tehty joulukuussa 2026

- Tiliotteet Enable Bankingista kaikista valtuutetuista pankeista (`w`),
  tilit `rebuild_config.json`:n `bank_accounts`-luettelossa. Holvi on
  tili 1920; omien pankkien väliset siirrot kulkevat tilin 1995 kautta.
  Spotify S4P- ja Google Ireland -tilitykset → 3390 (ALV-ilmoituksen kohta 312).
- Etusivu: verot, kassaennuste 90 pv (pankkipäivät, ALV-erät kauden
  mukaan), ajastetut ostolaskut, liikevaihtorajan valvonta.

## 1. Verotiedot Verohallinnolta (Vero API)

Tavoite: verojen luvut Verohallinnosta eikä pääkirjasta päätellen.
Joulukuussa 2026 pääkirjasta puuttui 260,64 € verotilin veloituksia
(jäännösvero 2025 ja ilmeisesti ALV:n viivästyskorko), jotka OmaVero tiesi.

Polku (self-service, ei hakemusta):
1. Tuotantovarmenne Verohallinnon varmennepalvelusta Esimerkki Oy:n
   Y-tunnuksella. Oma yritys → Suomi.fi-valtuutusta ei tarvita.
2. Ohjelmisto rekisteröidään API-portaaliin; jokaiseen pyyntöön
   ohjelmistokohtainen API-avain ja otsakkeet User-Agent, Content-Type, Accept.
3. Hyväksymistestaus API-portaalissa rajapintakohtaisilla testiskenaarioilla.
4. Tuotantoon.

**Vaihe 1a – lukeminen.** Maksamisen rajapinnat Saldoerittely (balance
specification) ja Tapahtumahaku (transaction search): erääntyneet ja
erääntyvät verot, käyttämättömät maksut, maksujen kohdistus. Korvaa
Verot-paneelin ja kassaennusteen ALV-arvion. Tarkista rajapintojen nimet ja
JSON-skeemat API-portaalista ennen koodia.

**Vaihe 1b – ilmoittaminen (mahdollisesti).** Oma-aloitteisten verojen
(ALV) ilmoitus suoraan `vat_report.py`:n luvuista. Vero API tai
ApitamoPKI. Vain jos lukeminen toimii ensin.

**Vaihe 1c – verot maksettavina erinä.** Saldoerittelyn erääntyvät verot
(summa, viite, eräpäivä) Ostolaskut-näkymään ja kassaennusteeseen samaan
tapaan kuin verkkolaskut: Enter avaa maksutiedot, `a` ajastaa, maksu
kuittaa itsestään tiliotteelta.

## 2. Tulorekisteri: oma palkka

Tavoite: maksaa itselle palkkaa niin, että palkkailmoitus, ennakonpidätys
ja työnantajamaksut hoituvat sovelluksesta.

Selvitettävä ennen koodia:
- Tulorekisterin rajapinta ja varmenne (oma vai sama kuin Vero API:ssa).
- Palkan sivukulut osakas-toimitusjohtajalle: ennakonpidätys
  verokortista, sairausvakuutusmaksu; eläketurva on YEL (Varma) eikä TyEL,
  jos omistusosuus ylittää rajan - varmista nykyisestä Varman
  vakuutuksesta. Työttömyysvakuutusmaksun tarve osaomistajalle.
- Kirjaukset: palkka, ennakonpidätysvelka ja sotu-velka verotilille
  (2920), maksu verotilille 12. päivänä.

Vaiheet: palkkalaskelma → kirjaus → tulorekisteri-ilmoitus (5 pv
maksupäivästä) → ennakonpidätys ja sotu kassaennusteeseen.

## Auki

- Tilinpäätös: vahvista kuittaukset 2941 vs 1755 ja SVOP-päätös
  2061 vs 1755 (`todo.md`).
- Enable Banking -istunnot vanhenevat: Wise noin 2027-03-18, Holvi
  2027-06-01; uusi suostumus viimeistään 14 vrk ennen
  (`enable_banking_auth.py --status [--bank holvi]`).
- Korjausviennit 2026: jäännösvero 2025 100 € (9950 / 2920, maksettu
  3.11.) ja ALV 2025:n viivästyskorko (8770 / 2920, summa OmaVeron
  saldoerittelystä). Lasku "eränumero 1" viittaa myöhempään erään.
