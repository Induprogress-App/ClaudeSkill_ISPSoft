# Delta DVP-EH3 w ISPSoft – ograniczenia i wskazówki

Plik czyta Claude przed pisaniem lub zmianą kodu dla projektów ze sterownikiem EH3 (kod CPU 25 w nagłówku).
Sprawdzone 2026-12-02 na projekcie maszyny do worków kieszeniowych (ISPSoft 3.22 → kompilacja w 3.24, LD,
102 networki, kroki STL). Przy każdym wpisie: **[sprawdzone]** = potwierdzone kompilacją w ISPSoft,
**[do potwierdzenia]** = wniosek z programu/dokumentacji.

## Narzędzie isp_codec.py na EH3
- **encode gubi 40-bajtowy ogon pliku .isp** → ISPSoft pokazuje „This file is broken" **[sprawdzone]**.
  W nagłówku pole 0x94 to długość bloku deflate, a za blokiem są jeszcze 40 bajtów
  (`f401e703d007ff0fffffffffffffffff6400c700dc00ea00eb00ff00f4018303c800e703d007df2e`), których `encode` nie zapisuje
  (zakłada, że blok sięga końca pliku). Obejście: po każdym `encode` dopisać do pliku te bajty z oryginalnego `.isp`
  (od `0x98 + dlugosc(0x94)` do końca). Docelowo poprawić `encode()` w `isp_codec.py` (kopiować ogon jak dla `.pnt`).
- Nagłówek ma też obszar „skompilowanego kodu" (XOR 0x5D, 4058 B) – przenoszony bez zmian i nie szkodzi.
- Pliki w `_autogen` są w **UTF-8** (tylko `.csv` w stronie kodowej projektu, cp1250). Przy własnych skryptach nie czytać
  `.ld` jako cp1250.
- Podmieniając adresy na nazwy w `.ld` **nie składać pliku z samych węzłów** – trzeba zachować tekst między
  `[LD_NODE]` (znaczniki `<ROOTLINK_START>`, `<OUTLINK_START>` itd.). Utrata tych znaczników: kompilacja bez błędów,
  ale „Objective Code" ~4 kroki **[sprawdzone]**. Zawsze porównać liczbę kroków przed/po.
- Kopiowanie sekcji `<DEVICE_CMT>`: komentarze urządzeń (D/M/X/Y…) z projektu są w `_szkielet.txt` między
  `[DEVICE_CMT_START]` i `[DEVICE_CMT_END]`, format `ADRES::komentarz`, UTF-8. `decode` ich nie rozdziela – warto je
  czytać przed nazywaniem zmiennych.
- Usunięcie programu (np. Main) ręcznie: pliki `programy/NAZWA.*`, wpis w `zadania.txt` (`T_PName`),
  `drzewo_projektu.txt` oraz linia `@@PLIK:programy/NAZWA.info@@` w `_szkielet.txt` – inaczej `encode` zgłasza brak pliku.

## Projekt i zadania
- W zadaniu cyklicznym (`T_ID=0`) może być wiele programów (`T_PName`), kolejność linii = kolejność wykonania
  **[sprawdzone]** (29 programów dało identyczny kod wynikowy jak jeden program: 2029 kroków).
- Blok `STL … RET` może być osobnym programem (POU); kolejne bloki mogą być w kolejnych POU **[sprawdzone kompilacją;
  działanie na sterowniku nie testowane]**. Network leży w całości w jednym POU, więc podział na granicy networków jest bezpieczny.
- Przerwanie (np. I301) to osobne zadanie (`T_ID=4`).
- Zakresy z projektu: M2000–M4095, D2000–D11999, P0–P255, S0–S899, T0–T192, C0–C199 (z `info`);
  retain: M500–M999, D200–D999, T240–T255, C100–C199, S500–S899.
- Adresy bez kropki: `X0`, `Y0`, `M40`, `D2000`, `S128`, `T2`, `C243` (inaczej niż w AS: `X0.0`).
- Timery: T0–T199 = 100 ms, T200–T239 = 10 ms (np. `TMR T214 K20` = 0,2 s, `TMR T19 K20` = 2 s) **[do potwierdzenia na sprzęcie]**.

## Zmienne globalne (symbole)
- Dozwolone typy **[sprawdzone]**: `BOOL` (X, Y, M, S), `TIMER` (T), `COUNTER` (C), `WORD` (D 16-bit), `DWORD` (D 32-bit),
  `ARRAY [2] OF WORD/DWORD`. **Nie istnieją:** `INT`, `DINT`, `LWORD` (błąd 200 „Symbol type does not exist").
- Wynik `DIV`/`DDIV` to tablica 2 elementów: wynik i reszta → zmienna `ARRAY [2] OF WORD` (DIV) / `ARRAY [2] OF DWORD`
  (DDIV). W operandzie wynikowym nazwa bez indeksu, w pozostałych miejscach `Nazwa[0]` (iloraz) **[sprawdzone]**.
  Zajmuje 2 słowa (DIV) lub 4 (DDIV) – sprawdzić, czy kolejne rejestry nie mają własnej zmiennej.
- Zmienna typu `DWORD` zajmuje parę rejestrów (D2014 = D2014+D2015). `DMUL` daje wynik 64-bit (4 rejestry), ISPSoft
  akceptuje jako wynik zmienną `DWORD`.
- Adres przypisany do zmiennej: linia `ADRES;TYP;` (np. `D2014;DWORD;`, `X0;BOOL;`, `T2;TIMER;`, `C243;COUNTER;`).
- Symbole działają w instrukcjach impulsowych (`DDRVI`, `DDRVA`, `DZRN`, `DPLSV`) także dla operandów `Y0`,`Y1` **[sprawdzone]**.

## Operandy, które muszą zostać adresami **[sprawdzone – inaczej błąd 110 Data Type does not match]**
- `ZRST` **przyjmuje symbole** (`ZRST SilnikOdbioru1,SilnikOdbioru2` kompiluje się) **[sprawdzone]** – nie trzeba zostawiać adresów.
- Grupy bitów `K4S128`, `K4S130`, `K8M100` (stałe z liczbą cyfr) i wynik `DZCP` (3 kolejne bity, `M30`).
- Timer używany jako argument 32-bitowy (`DMUL T203,K400`) – zmienna `TIMER` nie pasuje do `DWORD`; zostawić `T203`.

## Kompilacja z linii poleceń
- `isp_control.py open PROJEKT.isp --exe "C:\Program Files (x86)\Delta Industrial Automation\ISPSoft 3.24\NewISPSoft.exe"`
  (domyślnego ISPSoft może nie znaleźć), potem `compile --pid N`. **`pid` brać wyłącznie z wyniku własnego `open`**,
  nigdy z `list` po tytule okna: użytkownik może mieć otwarty ten sam plik i wtedy `compile`/`save`/`close` trafią
  w jego okno (zdarzyło się 2026-12-02). Gdy `open` zgłasza ostrzeżenie o niepoprawnym zamknięciu pliku, to okno jest
  nasze (pid w komunikacie): zamknąć je `close --pid N --force` i sprawdzić, czy użytkownik nie ma pliku otwartego.
- Poprawny wynik porównywać z kompilacją oryginału (np. „Objective Code Usage: 2029 Steps").
- ISPSoft 3.24 otwiera projekty zapisane w 3.22 bez problemu.

## Rejestry specjalne EH3 spotykane w programach (z komentarzy projektu) **[do potwierdzenia na sprzęcie]**
- Kanały impulsowe: CH0 = Y0/Y1, CH1 = Y2/Y3, CH2 = Y4/Y5, CH3 = Y6/Y7. Flaga końca impulsów: M1029 (CH0), M1030 (CH1),
  M1036 (CH2). Flaga „impulsy wysyłane": M1336 (CH0), M1337 (CH1). Pozycja bieżąca CH0: D1336/D1337.
- Parametry kanału (częstotliwość startowa, czas przyspieszania, czas hamowania) – wzorzec z programu:
  CH0 D1340/D1343/D1348, CH1 D1352/D1353/D1349, CH2 D1379/D1381/D1350, CH3 D1380/D1382/D1351.
  Komentarze projektu przy D1348–D1351 opisują serię SC (błędne dla EH3).
- Szybkie liczniki: C243 (HHSC2), C252 (HHSC1, X4/X5 ×4); tryb liczenia D1226 / D1227; zerowanie M1274.
- M1000 = zawsze ON, M1002 = impuls pierwszego skanu.
- `STL Sxxx … RET`: SET innego kroku wewnątrz bloku STL wyłącza krok bieżący; kilka SET w jednym bloku = rozgałęzienie
  równoległe (w programie np. S130 → S131 i S136; S131 → S130 i S132).
