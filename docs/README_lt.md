<p align="center">
  <img src="../raso_sync/public/raso_icon.svg" alt="Raso Sync Logo" width="200" style="width:200px; height:auto;" />
</p>

[English](../README.md) | Lietuvių

Raso Sync – tai Frappe programa, automatiškai sinchronizuojanti ERPNext pagrindinius duomenis su RASO POS pardavimų duomenimis.
Nustatykite ją vieną kartą ir palikite, nes fono darbai, siuntimo eilė ir konfigūruojamas grafikas užtikrins nenutrūkstamą duomenų judėjimą abiem kryptimis.

![RASO duomenų skydelis su pardavimų ir Z ataskaitų metrikomis](./screenshots/dashboard_lt.png)
*RASO duomenų skydelis su pardavimų ir Z ataskaitų metrikomis*

> **Atsakomybės atsisakymas:** Šis atvirojo kodo projektas nėra susijęs su UAB „RASO“ (Žirmūnų g. 67A, 09112 Vilnius, Lietuva), nėra jos remiamas, ar patvirtintas. Pavadinimas „RASO“ naudojamas tik siekiant nurodyti suderinamumą su „RASO Retail“ POS programine įranga.

> **Kodėl tai egzistuoja:** Projektas gimė iš poreikio integruoti RASO Retail ir ERPNext. Komercinės ERP kainodaros dažnai nustatomos pagal duomenų bazės dydį, kai 1 GB slenksčio peržengimas per mėnesį gali kainuoti pora šimtų eurų daugiau, o sinchronizuojant savo duomenis gali būti taikomi papildomi mokesčiai. Tai sukūrėme atvirojo kodo alternatyvą, kuri veikia jūsų pačių serveriuose. Jokių sinchronizavimo mokesčių ir duomenų bazės dydžio apribojimų, o tai leidžia visiškai išnaudoti Raso Retail galimybes.

## Funkcijos

- Automatizavimas pagal planuoklį
- Fono darbai duomenų gavimo, siuntimo ir pilnos sinchronizacijos procesams
- Nustatymų puslapis POS integracijos elgsenai ir sinchronizavimo intervalams
- Duomenų skydelis su pardavimų ir Z ataskaitų metrikomis
- Suderinimo ataskaita, lyginanti Z ataskaitas su importuotom pardavimo sąskaitomis
- Būsenos puslapis, rodantis paskutinio importo/eksporto laikus su nuorodomis diagnostikai
- Nuolaidų akcijos skiltis Prekė ir Prekės kaina formose
- Darbuotojų susiejimas su pardavimų vadybininku
- Galimybė siųsti naujus darbuotojo duomenis su prisijungimu prie POS
- Mokėjimo būdų susiejimas
- Klaidų žurnalo vedimas

![Nuolaidų akcijos skiltis Prekės kainodaros skiltyje](./screenshots/item_discount_campaigns_lt.png)
*Nuolaidų akcijos skiltis: bazinė kaina kasoje ir prekę apimančios nuolaidų akcijos*


## Sinchronizuojamų duomenų tipai

- Vienpusė sinchronizacija iš ERPNext į RASO:
  - Klientas
  - Prekių grupė
  - Prekė
  - Prekės kaina
  - Produktų nuolaidos
  - Grupių nuolaidos ir pardavimo draudimai
- POS pardavimų, sąskaitų ir grąžinimų importavimas į ERPNext doktipus
- Z ataskaitų importavimas


## Naudojimas

Yra du talpinimo būdai:
- Savarankiškas talpinimas kai programa įdiegiama savo Frappe/ERPNext instaliacijoje. Konteinerizuotai aplinkai rekomenduojamas [Frappe Docker](https://github.com/frappe/frappe_docker). Serverį, atnaujinimus ir atsargines kopijas valdote jūs. Paprasčiausiai redaguokite `apps.json` failą, ir pridėkite `{ "url": "https://github.com/martynas2200/raso-sync-erpnext", "branch": "version-16" }`.
- Naudoti [Frappe Cloud](https://frappecloud.com/) paslaugas, tam reikia Private Bench, kadangi bus naudojamos pritaikytos frappe programos.
- Abiem atvejais RASO serverio užkardoje reikia leisti Frappe serverį, kitaip MSSQL duomenų bazė nepasiekiama.
- Jei reikia Frappe vertimo į lietuvių kalbą ir atitikties funkcionalumo kaip i.SAF, papildomai įdiekite [Atitiktis Lietuvai](https://github.com/martynas2200/lithuania-compliance-erpnext/).


## Prisidėjimas

Apie klaidas, pasiūlymus ar kilusius klausimus rašykite [GitHub Issues](https://github.com/martynas2200/raso-sync-erpnext/issues) skiltyje. Kviečiame taip pat prisidėti.
