#!/usr/bin/env python3
"""isp_control - sterowanie otwartym oknem Delta ISPSoft bez GUI i bez ruszania myszy.

Polecenia:
  list                          lista okien ISPSoft (pid, tytul)
  open PROJEKT.isp              nowa instancja ISPSoft z projektem (wypisuje pid)
  close --pid N | --title T     zamkniecie okna ISPSoft ([--nie-zapisuj] odpowiada Nie na pytanie o zapis, [--force] konczy proces)
  compile [--pid N | --title T] kompilacja projektu otwartego w oknie i odczyt panelu Compile Message
  read    [--pid N | --title T] odczyt panelu Compile Message bez kompilacji
  save [--pid N | --title T]    zapis projektu (ikona Save), sprawdzany po zmianie pliku .isp na dysku
  st-open NAZWA                 otwiera w oknie blok funkcyjny / program ST z drzewa projektu (dwuklik)
  st-get [--blok N] [--od A --do B]            odczyt kodu ST z otwartego edytora (cale albo zakres linii)
  st-replace OD DO [--plik|--tekst|--usun]     zamiana linii OD..DO na nowe (DO = OD-1: wstawienie przed linia OD)
  online --potwierdzam          tryb online; gdy kod w sterowniku jest inny, wgrywa projekt (uwaga: do sterownika przypisanego
                                w ISPSoft - symulatora albo PRAWDZIWEGO) i odpowiada na pytania ISPSoft
  offline                       wyjscie z trybu online
  status                        tryb ISPSoft z paska stanu: offline | online | online-stop | online-edit
  run | stop --potwierdzam      RUN / STOP sterownika w trybie online (pytania ISPSoft obsluguje sam)
  online-edit [on|off] --potwierdzam   wlacza/wylacza Online Edit Mode (potem st-replace); online-update --potwierdzam wgrywa zmiany do sterownika
  modbus-read ADRES [ILE]       odczyt Modbus TCP: Dn (rejestry; --float/--dint), Mn/SMn/Sn/Yn (cewki); --host --port
  modbus-write ADRES WARTOSC    zapis Modbus TCP (host inny niz lokalny wymaga --potwierdzam)

Dziala tylko w Windows, tylko biblioteka standardowa. Okno nie musi byc na wierzchu ani widoczne
(moze byc zminimalizowane): polecenie Compile jest wysylane jako wiadomosci myszy do paska narzedzi,
a lista komunikatow jest czytana z pamieci procesu ISPSoft.
Kod wyjscia: 0 = bez bledow, 1 = sa bledy kompilacji, 2 = blad narzedzia (brak okna, brak reakcji).
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import struct
import sys
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    user32.SetProcessDPIAware()
except Exception:
    pass

kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.VirtualAllocEx.restype = ctypes.c_void_p
kernel32.VirtualAllocEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, wt.DWORD]
kernel32.VirtualFreeEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD]
kernel32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
kernel32.WriteProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
kernel32.IsWow64Process.argtypes = [wt.HANDLE, ctypes.POINTER(wt.BOOL)]
kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
kernel32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, ctypes.c_void_p]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, ctypes.c_void_p]

WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
LVM_GETITEMCOUNT, LVM_DELETEALLITEMS, LVM_GETITEMTEXTW = 0x1004, 0x1009, 0x1073
PROCESS_ALL = 0x1F0FFF
MEM_COMMIT_RESERVE, MEM_RELEASE, PAGE_RW = 0x3000, 0x8000, 4

# Przycisk Compile na pasku "PLC": punkt w wspolrzednych klienta paska (ustalone w ISPSoft 3.24).
COMPILE_X, COMPILE_Y = 133, 10
# Ikona Save (dyskietka) na pasku "Standard", wspolrzedne klienta paska (ISPSoft 3.24).
SAVE_X, SAVE_Y = 66, 11
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
WM_LBUTTONDBLCLK = 0x0203


class Blad(Exception):
    pass


def tekst_okna(h):
    n = user32.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(h, buf, n + 1)
    return buf.value


def klasa_okna(h):
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(h, buf, 128)
    return buf.value


def pid_okna(h):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    return pid.value


WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def dzieci(h):
    """Wszystkie okna potomne (rekurencyjnie)."""
    wynik = []

    def cb(hh, _):
        wynik.append(hh)
        return True

    user32.EnumChildWindows(h, WNDENUMPROC(cb), 0)
    return wynik


def okna_ispsoft():
    """Glowne okna ISPSoft: okna najwyzszego poziomu z paskami narzedzi (TdxBarControl)."""
    kandydaci = []

    def cb(hh, _):
        if "ISPSoft" in tekst_okna(hh):
            kandydaci.append(hh)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    wynik = []
    for h in kandydaci:
        if any(klasa_okna(d) == "TdxBarControl" for d in dzieci(h)):
            wynik.append(h)
    return wynik


def wybierz_okno(pid=None, tytul=None):
    lista = okna_ispsoft()
    if pid is not None:
        lista = [h for h in lista if pid_okna(h) == pid]
    if tytul:
        lista = [h for h in lista if tytul.lower() in tekst_okna(h).lower()]
    if not lista:
        raise Blad("nie znaleziono okna ISPSoft (pid/tytul nie pasuja albo ISPSoft nie jest uruchomiony)")
    if len(lista) > 1:
        opis = "; ".join("pid %d '%s'" % (pid_okna(h), tekst_okna(h)) for h in lista)
        raise Blad("wiele okien ISPSoft, wskaz --pid albo --title: " + opis)
    return lista[0]


def znajdz_kontrolki(glowne, lista_opcjonalna=False):
    """Zwraca (pasek PLC, lista Compile Message). Lista bywa None, gdy panel jeszcze nie powstal
    (swieze okno ISPSoft tworzy go dopiero przy pierwszej kompilacji) i lista_opcjonalna=True."""
    pasek = None
    lista = None
    for d in dzieci(glowne):
        kl = klasa_okna(d)
        if kl == "TdxBarControl" and tekst_okna(d) == "PLC":
            pasek = d
        elif kl == "TListView":
            # najblizszy nazwany rodzic musi byc panelem "Compile Message" (obok bywa lista z "Transferring Report")
            rodzic = user32.GetParent(d)
            while rodzic and rodzic != glowne:
                nazwa = tekst_okna(rodzic)
                if nazwa:
                    if nazwa == "Compile Message":
                        lista = d
                    break
                rodzic = user32.GetParent(rodzic)
    if not pasek:
        raise Blad("nie znaleziono paska narzedzi PLC w oknie ISPSoft")
    if not lista and not lista_opcjonalna:
        raise Blad("nie znaleziono panelu Compile Message w oknie ISPSoft")
    return pasek, lista


class Lista:
    """Odczyt tekstu pozycji ListView z cudzego procesu."""

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.proc = kernel32.OpenProcess(PROCESS_ALL, False, pid_okna(hwnd))
        if not self.proc:
            raise Blad("brak dostepu do procesu ISPSoft (uruchom z tymi samymi uprawnieniami)")
        wow = wt.BOOL()
        kernel32.IsWow64Process(self.proc, ctypes.byref(wow))
        self.x86 = bool(wow.value)
        self.mem = kernel32.VirtualAllocEx(self.proc, None, 4096, MEM_COMMIT_RESERVE, PAGE_RW)
        if not self.mem:
            raise Blad("nie mozna zarezerwowac pamieci w procesie ISPSoft")

    def zamknij(self):
        if self.mem:
            kernel32.VirtualFreeEx(self.proc, self.mem, 0, MEM_RELEASE)
            self.mem = None
        kernel32.CloseHandle(self.proc)

    def liczba(self):
        return user32.SendMessageW(self.hwnd, LVM_GETITEMCOUNT, 0, None)

    def wyczysc(self):
        user32.SendMessageW(self.hwnd, LVM_DELETEALLITEMS, 0, None)

    def pozycja(self, i, kol=0):
        buf = self.mem + 256
        if self.x86:
            lvitem = struct.pack("<IiiIIIi", 1, i, kol, 0, 0, buf, 500) + b"\0" * 20
        else:
            lvitem = struct.pack("<IiiIIxxxxQi", 1, i, kol, 0, 0, buf, 500) + b"\0" * 28
        kernel32.WriteProcessMemory(self.proc, self.mem, lvitem, len(lvitem), None)
        kernel32.WriteProcessMemory(self.proc, buf, b"\0" * 1000, 1000, None)
        user32.SendMessageW(self.hwnd, LVM_GETITEMTEXTW, i, ctypes.c_void_p(self.mem))
        wyj = ctypes.create_string_buffer(1000)
        kernel32.ReadProcessMemory(self.proc, buf, wyj, 1000, None)
        surowe = wyj.raw
        # kontrolka zwraca tekst w ANSI (cp1250) albo w UTF-16, zaleznie od wersji
        if len(surowe) > 2 and surowe[1:2] == b"\0" and surowe[0:1] != b"\0":
            return surowe.decode("utf-16-le", "replace").split("\0")[0]
        return surowe.split(b"\0")[0].decode("cp1250", "replace")

    def wszystkie(self):
        return [self.pozycja(i) for i in range(self.liczba())]


def kliknij(pasek, x, y):
    lp = (y << 16) | (x & 0xFFFF)
    user32.PostMessageW(pasek, WM_MOUSEMOVE, 0, lp)
    time.sleep(0.15)
    user32.PostMessageW(pasek, WM_LBUTTONDOWN, 1, lp)
    time.sleep(0.1)
    user32.PostMessageW(pasek, WM_LBUTTONUP, 0, lp)


def czekaj_na_wynik(glowne, timeout):
    """Czeka, az lista komunikatow sie pojawi i przestanie zmieniac. Liste szuka za kazdym razem od nowa:
    ISPSoft potrafi utworzyc ja dopiero przy kompilacji albo podmienic na nowa."""
    start = time.time()
    poprzedni = None
    while time.time() - start < timeout:
        time.sleep(1.0)
        hl = znajdz_kontrolki(glowne, lista_opcjonalna=True)[1]
        if not hl:
            continue
        lista = Lista(hl)
        try:
            akt = lista.wszystkie()
        finally:
            lista.zamknij()
        if akt and akt == poprzedni:
            return akt
        poprzedni = akt
    return poprzedni or []


def podsumuj(wiersze):
    bledy = [w for w in wiersze if w.startswith("Error")]
    ostrz = [w for w in wiersze if w.startswith("Warning")]
    return bledy, ostrz


def znajdz_exe(podany=None):
    """Sciezka do NewISPSoft.exe: --exe, zmienna ISPSOFT_DIR, uruchomiony ISPSoft albo najnowszy w Program Files."""
    import glob
    import os
    if podany:
        return podany
    if os.environ.get("ISPSOFT_DIR"):
        return os.path.join(os.environ["ISPSOFT_DIR"], "NewISPSoft.exe")
    for h in okna_ispsoft():
        proc = kernel32.OpenProcess(0x1000, False, pid_okna(h))  # PROCESS_QUERY_LIMITED_INFORMATION
        if proc:
            buf = ctypes.create_unicode_buffer(1024)
            n = wt.DWORD(1024)
            ok = kernel32.QueryFullProcessImageNameW(proc, 0, buf, ctypes.byref(n))
            kernel32.CloseHandle(proc)
            if ok:
                return buf.value
    for baza in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if baza:
            znalezione = sorted(glob.glob(os.path.join(baza, "Delta Industrial Automation", "ISPSoft*", "NewISPSoft.exe")))
            if znalezione:
                return znalezione[-1]
    raise Blad("nie znaleziono NewISPSoft.exe (podaj --exe albo ustaw ISPSOFT_DIR)")


def dialogi_procesu(pid):
    wynik = []

    def cb(hh, _):
        if pid_okna(hh) == pid and user32.IsWindowVisible(hh) and klasa_okna(hh) == "#32770":
            wynik.append(hh)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return wynik


def tekst_dialogu(dlg):
    return " | ".join(t for t in (tekst_okna(c) for c in dzieci(dlg) if klasa_okna(c) in ("Static", "Button")) if t)


def cmd_open(a):
    import os
    import subprocess
    plik = os.path.abspath(a.plik)
    if not os.path.isfile(plik):
        raise Blad("brak pliku projektu: " + plik)
    exe = znajdz_exe(a.exe)
    if not os.path.isfile(exe):
        raise Blad("brak pliku programu: " + exe)
    # projekt jako argument wiersza polecen (pelna sciezka z .isp); subprocess sam poprawnie cytuje spacje
    # start zminimalizowany i bez aktywacji: aktywne okno ignoruje wiadomosci myszy wysylane do paska narzedzi,
    # a przy okazji nowe okno nie zabiera fokusu uzytkownikowi
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 7  # SW_SHOWMINNOACTIVE
    proc = subprocess.Popen([exe, plik], startupinfo=si)
    pid = proc.pid
    nazwa = os.path.splitext(os.path.basename(plik))[0].lower()
    start = time.time()
    glowne = None
    zaladowany = None
    while time.time() - start < a.timeout:
        time.sleep(0.5)
        for d in dialogi_procesu(pid):
            raise Blad("ISPSoft pokazal okno '%s': %s (pid %d zostaje uruchomiony)"
                       % (tekst_okna(d), tekst_dialogu(d), pid))
        if glowne is None:
            try:
                glowne = wybierz_okno(pid=pid)
            except Blad:
                continue
        if zaladowany is None and nazwa in tekst_okna(glowne).lower():
            zaladowany = time.time()
        if zaladowany and time.time() - zaladowany > 2.0:  # chwila na ewentualny dialog po zaladowaniu
            print("otwarto: pid %d  hwnd %d  %s" % (pid, glowne, tekst_okna(glowne)))
            return 0
    raise Blad("projekt nie otworzyl sie w %d s (tytul okna: '%s', pid %d)"
               % (a.timeout, tekst_okna(glowne) if glowne else "-", pid))


def cmd_close(a):
    """Zamyka okno ISPSoft (WM_CLOSE jak krzyzyk). Nie zamyka bez wskazania --pid albo --title."""
    if a.pid is None and not a.title:
        raise Blad("podaj --pid albo --title okna do zamkniecia (zeby nie zamknac okna uzytkownika przez pomylke)")
    glowne = wybierz_okno(a.pid, a.title)
    pid = pid_okna(glowne)
    tytul = tekst_okna(glowne)
    proc = kernel32.OpenProcess(0x100001, False, pid)  # SYNCHRONIZE | PROCESS_TERMINATE
    if not proc:
        raise Blad("brak dostepu do procesu ISPSoft pid %d" % pid)
    try:
        if a.force:
            kernel32.TerminateProcess(proc, 1)
            kernel32.WaitForSingleObject(proc, 5000)
            print("zakonczono przymusowo: pid %d  %s (niezapisane zmiany przepadly)" % (pid, tytul))
            return 0
        user32.PostMessageW(glowne, 0x0010, 0, None)  # WM_CLOSE
        odpowiedziano = False
        start = time.time()
        while time.time() - start < a.timeout:
            if kernel32.WaitForSingleObject(proc, 500) == 0:
                print("zamknieto: pid %d  %s" % (pid, tytul))
                return 0
            for d in dialogi_procesu(pid):
                if a.nie_zapisuj:
                    przycisk = user32.GetDlgItem(d, 7)  # IDNO ("Nie") - zamkniecie bez zapisu
                    if przycisk:
                        user32.SendMessageW(przycisk, 0x00F5, 0, None)  # BM_CLICK
                        odpowiedziano = True
                    if odpowiedziano:  # po odpowiedzi czekamy juz tylko na koniec procesu (mignie puste okno)
                        time.sleep(0.5)
                        continue
                raise Blad("ISPSoft pyta o decyzje przed zamknieciem ('%s': %s) - okno zostaje otwarte; "
                           "zapisz projekt w ISPSoft albo uzyj --force (niezapisane zmiany przepadna)"
                           % (tekst_okna(d), tekst_dialogu(d)))
        raise Blad("okno nie zamknelo sie w %d s (pid %d)" % (a.timeout, pid))
    finally:
        kernel32.CloseHandle(proc)


# ---------------------------------------------------------------------------------------------
# Edycja kodu ST w otwartym oknie (blok funkcyjny / program ST). Edytor to TSynEdit: caly tekst czyta sie
# przez WM_GETTEXT i ustawia przez WM_SETTEXT. Nie trzeba kursora, klawiatury ani schowka. Ustawienie tekstu
# resetuje kursor, przewiniecie i historie cofania edytora; kompilator widzi zmiane od razu.
# Kazda zmiana jest weryfikowana odczytem; przy rozbieznosci wraca oryginal.
# ---------------------------------------------------------------------------------------------

def edytor_st(glowne, blok=None):
    """Zwraca (nazwa bloku, uchwyt TSynEdit) otwartego edytora ST."""
    ramki = [d for d in dzieci(glowne) if klasa_okna(d) == "TChildFrm"]
    if blok:
        ramki = [d for d in ramki if tekst_okna(d).lower() == blok.lower()]
    znalezione = []
    for r in ramki:
        eds = [d for d in dzieci(r) if klasa_okna(d) == "TSynEdit"]
        if not eds:
            continue

        def pole(h):
            rc = wt.RECT()
            user32.GetWindowRect(h, ctypes.byref(rc))
            return (rc.right - rc.left) * (rc.bottom - rc.top)

        znalezione.append((tekst_okna(r), max(eds, key=pole)))
    if not znalezione:
        raise Blad("brak otwartego edytora ST%s (otworz go: st-open NAZWA)" % (" o nazwie '%s'" % blok if blok else ""))
    if len(znalezione) > 1:
        raise Blad("kilka otwartych edytorow ST, wskaz --blok: " + ", ".join(n for n, _ in znalezione))
    return znalezione[0]


def tekst_edytora(ed):
    n = user32.SendMessageW(ed, 0x000E, 0, None)  # WM_GETTEXTLENGTH
    buf = ctypes.create_unicode_buffer(n + 2)
    user32.SendMessageW(ed, 0x000D, n + 1, ctypes.cast(buf, ctypes.c_void_p))  # WM_GETTEXT
    return buf.value


def ustaw_tekst(ed, tekst):
    """Ustawia caly tekst edytora (WM_SETTEXT) i sprawdza odczytem. Zwraca True, gdy tekst zgadza sie z podanym."""
    buf = ctypes.create_unicode_buffer(tekst)
    user32.SendMessageW(ed, 0x000C, 0, ctypes.cast(buf, ctypes.c_void_p))  # WM_SETTEXT
    start = time.time()
    while time.time() - start < 5.0:
        if tekst_edytora(ed) == tekst:
            break
        time.sleep(0.1)
    return tekst_edytora(ed) == tekst


def zastap_linie(ed, od, do, nowe, oznacz=False):
    """Zamienia linie od..do (numeracja od 1) na liste nowych linii. do = od-1 oznacza wstawienie przed linia od.
    Pusta lista nowych linii usuwa zakres. Zwraca (stary, nowy) tekst; przy bledzie przywraca oryginal."""
    oryginal = tekst_edytora(ed)
    linie = oryginal.split("\r\n")
    n = len(linie)
    if not (1 <= od <= n) or not (od - 1 <= do <= n):
        raise Blad("zakres linii %d-%d poza tekstem (linii: %d)" % (od, do, n))
    wynik = "\r\n".join(linie[:od - 1] + list(nowe) + linie[do:])
    if not ustaw_tekst(ed, wynik):
        ustaw_tekst(ed, oryginal)
        raise Blad("edytor nie przyjal nowego tekstu - przywrocono oryginal")
    if oznacz:
        user32.SendMessageW(ed, 0x0102, 0x20, 0)  # WM_CHAR spacja na poczatku linii 1 (kursor po SETTEXT w kolumnie 1)
        for _ in range(20):  # edytor przetwarza wiadomosc z opoznieniem
            time.sleep(0.1)
            if tekst_edytora(ed) == " " + wynik:
                break
        if tekst_edytora(ed) != " " + wynik:
            ustaw_tekst(ed, oryginal)
            raise Blad("nie udalo sie oznaczyc zmiany w edytorze - przywrocono oryginal")
        wynik = " " + wynik
    return oryginal, wynik


def drzewo_projektu(glowne):
    """Zwraca uchwyt drzewa projektu (TTreeView z korzeniem 'Project [...]')."""
    for d in dzieci(glowne):
        if klasa_okna(d) == "TTreeView":  # bez warunku widocznosci: okno zminimalizowane ma ukryte formularze
            drz = Drzewo(d)
            try:
                if drz.korzen_projektu():
                    return d
            finally:
                drz.zamknij()
    raise Blad("nie znaleziono drzewa projektu")


class Drzewo:
    """Odczyt elementow TreeView z cudzego procesu (proces 32-bitowy)."""

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.proc = kernel32.OpenProcess(PROCESS_ALL, False, pid_okna(hwnd))
        if not self.proc:
            raise Blad("brak dostepu do procesu ISPSoft")
        wow = wt.BOOL()
        kernel32.IsWow64Process(self.proc, ctypes.byref(wow))
        if not wow.value:
            raise Blad("odczyt drzewa zaimplementowano tylko dla 32-bitowego ISPSoft")
        self.mem = kernel32.VirtualAllocEx(self.proc, None, 4096, MEM_COMMIT_RESERVE, PAGE_RW)

    def zamknij(self):
        kernel32.VirtualFreeEx(self.proc, self.mem, 0, MEM_RELEASE)
        kernel32.CloseHandle(self.proc)

    def korzen_projektu(self):
        """Element 'Project [...]' (najwyzszy poziom albo dziecko pierwszego elementu, np. 'NWCONFIG') albo 0."""
        h = self.nastepny(0, 0)  # TVGN_ROOT
        while h:
            if self.tekst(h).lower().startswith("project ["):
                return h
            c = self.nastepny(h, 4)  # TVGN_CHILD: w swiezej instancji korzen projektu moze byc dzieckiem 'NWCONFIG'
            while c:
                if self.tekst(c).lower().startswith("project ["):
                    return c
                c = self.nastepny(c, 1)
            h = self.nastepny(h, 1)  # TVGN_NEXT
        return 0

    def nastepny(self, h, kod):
        return user32.SendMessageW(self.hwnd, 0x110A, kod, ctypes.c_void_p(h)) & 0xFFFFFFFF  # TVM_GETNEXTITEM

    def tekst(self, h):
        buf = self.mem + 256
        tv = struct.pack("<IIIIIIIIII", 1, h, 0, 0, buf, 500, 0, 0, 0, 0)  # TVIF_TEXT
        kernel32.WriteProcessMemory(self.proc, self.mem, tv, len(tv), None)
        kernel32.WriteProcessMemory(self.proc, buf, b"\0" * 1000, 1000, None)
        user32.SendMessageW(self.hwnd, 0x113E, 0, ctypes.c_void_p(self.mem))  # TVM_GETITEMW
        wyj = ctypes.create_string_buffer(1000)
        kernel32.ReadProcessMemory(self.proc, buf, wyj, 1000, None)
        r = wyj.raw
        if r[1:2] == b"\0" and r[0:1] != b"\0":
            return r.decode("utf-16-le", "replace").split("\0")[0]
        return r.split(b"\0")[0].decode("cp1250", "replace")

    def szukaj(self, nazwa):
        """Pierwszy element o tekscie 'nazwa' albo 'nazwa [typ,jezyk]'. Pomija galaz API (setki pozycji)."""
        nazwa = nazwa.lower()

        def idz(h):
            while h:
                t = self.tekst(h)
                tl = t.lower()
                if tl == nazwa or tl.startswith(nazwa + " ["):
                    return h, t
                if tl != "apis":
                    c = self.nastepny(h, 4)  # TVGN_CHILD
                    if c:
                        wyn = idz(c)
                        if wyn:
                            return wyn
                h = self.nastepny(h, 1)  # TVGN_NEXT
            return None

        return idz(self.nastepny(0, 0))

    def prostokat(self, h):
        user32.SendMessageW(self.hwnd, 0x1114, 0, ctypes.c_void_p(h))  # TVM_ENSUREVISIBLE
        time.sleep(0.3)
        kernel32.WriteProcessMemory(self.proc, self.mem, struct.pack("<I", h) + b"\0" * 12, 16, None)
        if not user32.SendMessageW(self.hwnd, 0x1104, 1, ctypes.c_void_p(self.mem)):  # TVM_GETITEMRECT
            raise Blad("nie mozna pobrac polozenia elementu drzewa")
        wyj = ctypes.create_string_buffer(16)
        kernel32.ReadProcessMemory(self.proc, self.mem, wyj, 16, None)
        return struct.unpack("<iiii", wyj.raw)


def sciezka_projektu(glowne):
    """Sciezka pliku .isp odczytana z korzenia drzewa projektu ('Project [E:\\\\...\\\\X.isp]')."""
    drz = Drzewo(drzewo_projektu(glowne))
    try:
        korzen = drz.tekst(drz.korzen_projektu())
    finally:
        drz.zamknij()
    pocz, kon = korzen.find("["), korzen.rfind("]")
    if pocz < 0 or kon < pocz:
        raise Blad("nie mozna odczytac sciezki projektu z drzewa ('%s')" % korzen)
    return korzen[pocz + 1:kon]


def cmd_save(a):
    """Zapisuje projekt (ikona Save na pasku Standard) i sprawdza po zmianie pliku na dysku."""
    import os
    glowne = wybierz_okno(a.pid, a.title)
    sciezka = sciezka_projektu(glowne)
    if not os.path.isfile(sciezka):
        raise Blad("projekt nie ma jeszcze pliku na dysku (%s) - zapisz go najpierw w ISPSoft (Save As)" % sciezka)
    pasek = None
    for d in dzieci(glowne):
        if klasa_okna(d) == "TdxBarControl" and tekst_okna(d) == "Standard":
            pasek = d
    if not pasek:
        raise Blad("nie znaleziono paska narzedzi Standard")
    przed = os.stat(sciezka)
    kliknij(pasek, a.x, a.y)
    start = time.time()
    while time.time() - start < a.timeout:
        time.sleep(0.5)
        po = os.stat(sciezka)
        if po.st_mtime_ns != przed.st_mtime_ns or po.st_size != przed.st_size:
            time.sleep(1.0)  # chwila na dokonczenie zapisu
            po = os.stat(sciezka)
            print("zapisano: %s (%d B, %s)" % (sciezka, po.st_size, time.strftime("%H:%M:%S", time.localtime(po.st_mtime))))
            return 0
        for d in dialogi_procesu(pid_okna(glowne)):
            raise Blad("ISPSoft pokazal okno '%s': %s" % (tekst_okna(d), tekst_dialogu(d)))
    raise Blad("plik %s nie zmienil sie w %d s (projekt bez zmian albo przycisk Save w innym miejscu - sprawdz --x/--y)"
               % (sciezka, a.timeout))


def cmd_st_open(a):
    glowne = wybierz_okno(a.pid, a.title)
    drz = Drzewo(drzewo_projektu(glowne))
    try:
        znaleziony = drz.szukaj(a.nazwa)
        if not znaleziony:
            raise Blad("w drzewie projektu nie ma elementu '%s'" % a.nazwa)
        h, tekst = znaleziony
        if "ld" in tekst.lower().split("[")[-1]:
            raise Blad("'%s' to program LD - edytor LD nie jest tekstowy, st-open obsluguje tylko ST" % tekst)
        l, t, r, b = drz.prostokat(h)
    finally:
        drz.zamknij()
    x, y = (l + r) // 2, (t + b) // 2
    lp = (y << 16) | (x & 0xFFFF)
    for kom, wp in ((WM_MOUSEMOVE, 0), (WM_LBUTTONDOWN, 1), (WM_LBUTTONUP, 0), (WM_LBUTTONDBLCLK, 1), (WM_LBUTTONUP, 0)):
        user32.PostMessageW(drzewo_projektu(glowne), kom, wp, lp)
        time.sleep(0.1)
    czysta = tekst.split(" [")[0]
    start = time.time()
    while time.time() - start < 15:
        time.sleep(0.5)
        try:
            nazwa, _ed = edytor_st(glowne, czysta)
            print("otwarto edytor: %s" % nazwa)
            return 0
        except Blad:
            pass
        for d in dialogi_procesu(pid_okna(glowne)):
            raise Blad("ISPSoft pokazal okno '%s': %s" % (tekst_okna(d), tekst_dialogu(d)))
    raise Blad("edytor '%s' nie otworzyl sie w 15 s" % czysta)


def _zakres(a, n):
    od = a.od or 1
    do = a.do or n
    if not (1 <= od <= do <= n):
        raise Blad("zly zakres linii %d-%d (tekst ma %d linii)" % (od, do, n))
    return od, do


def cmd_st_get(a):
    glowne = wybierz_okno(a.pid, a.title)
    nazwa, ed = edytor_st(glowne, a.blok)
    linie = tekst_edytora(ed).split("\r\n")
    od, do = _zakres(a, len(linie))
    wyj = ["%4d: %s" % (i, linie[i - 1]) for i in range(od, do + 1)]
    print("[%s, linii: %d]" % (nazwa, len(linie)))
    for w in wyj:
        print(w)
    if a.out:
        with open(a.out, "w", encoding="utf-8", newline="") as f:
            f.write("\r\n".join(linie[od - 1:do]) + "\r\n")
    return 0


def _nowe_linie(a):
    if a.plik:
        with open(a.plik, encoding="utf-8") as f:
            tresc = f.read().replace("\r\n", "\n")
        if tresc.endswith("\n"):
            tresc = tresc[:-1]
        return tresc.split("\n")
    if a.tekst is not None:
        return a.tekst.replace("\\n", "\n").split("\n")
    if a.usun:
        return []
    raise Blad("podaj nowe linie: --plik, --tekst albo --usun (usuniecie zakresu)")


def cmd_st_replace(a):
    nowe = _nowe_linie(a)
    glowne = wybierz_okno(a.pid, a.title)
    nazwa, ed = edytor_st(glowne, a.blok)
    stary, nowy = zastap_linie(ed, a.od, a.do, nowe, oznacz=czy_online(glowne))
    sl, nl = stary.count("\r\n") + 1, nowy.count("\r\n") + 1
    print("[%s] zamieniono linie %d-%d (%d nowych); linii w bloku: %d -> %d" % (nazwa, a.od, a.do, len(nowe), sl, nl))
    return 0


# ---------------------------------------------------------------------------------------------
# Tryb online i wgrywanie programu do sterownika przypisanego w ISPSoft (symulator albo prawdziwy!)
# ---------------------------------------------------------------------------------------------
# Przycisk Online Mode na pasku "PLC", wspolrzedne klienta paska (ISPSoft 3.24).
ONLINE_X, ONLINE_Y = 173, 12


def okna_procesu(pid):
    """Widoczne okna najwyzszego poziomu procesu: dialogi (#32770) i okno transferu (TForm_UpDownloader)."""
    wynik = []

    def cb(hh, _):
        if pid_okna(hh) == pid and user32.IsWindowVisible(hh) and klasa_okna(hh) in (
                "#32770", "TForm_UpDownloader", "TForm_OnlineEditSendChangeDialog", "TMessageForm"):
            wynik.append(hh)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return wynik


def _kliknij_przycisk(okno, nazwy):
    """Klika pierwszy przycisk okna o jednej z podanych nazw (bez &); zwraca nazwe albo None."""
    for d in dzieci(okno):
        t = tekst_okna(d).replace("&", "")
        if t in nazwy and user32.IsWindowEnabled(d):
            kliknij(d, 15, 10)
            return t
    return None


def _tryb_ze_zrzutu(glowne):
    """Rozpoznaje tryb ISPSoft z paska stanu (tekst paska jest rysowany przez DevExpress, wiec nie da sie go odczytac
    wiadomosciami ani UI Automation): analiza kolorow zrzutu paska. Zwraca 'offline', 'online' (zielony wskaznik/RUN)
    albo 'online-edit' (czerwony napis On-line Edit). Stan online STOP nie byl badany."""
    gdi = ctypes.WinDLL("gdi32")
    gdi.CreateCompatibleDC.restype = ctypes.c_void_p
    gdi.CreateCompatibleBitmap.restype = ctypes.c_void_p
    gdi.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi.DeleteDC.argtypes = [ctypes.c_void_p]
    gdi.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    gdi.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    gdi.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
    user32.GetDC.restype = ctypes.c_void_p
    user32.GetDC.argtypes = [wt.HWND]
    user32.ReleaseDC.argtypes = [wt.HWND, ctypes.c_void_p]
    user32.PrintWindow.argtypes = [wt.HWND, ctypes.c_void_p, wt.UINT]
    paski = [d for d in dzieci(glowne) if klasa_okna(d) == "TdxStatusBar"]
    if not paski:
        raise Blad("nie znaleziono paska stanu ISPSoft")
    r = wt.RECT()
    user32.GetWindowRect(paski[0], ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top

    class BMI(ctypes.Structure):
        _fields_ = [("s", wt.DWORD), ("w", wt.LONG), ("h", wt.LONG), ("p", wt.WORD), ("b", wt.WORD), ("c", wt.DWORD),
                    ("i", wt.DWORD), ("x", wt.LONG), ("y", wt.LONG), ("u", wt.DWORD), ("m", wt.DWORD)]

    dc = user32.GetDC(0)
    mdc = gdi.CreateCompatibleDC(dc)
    bm = gdi.CreateCompatibleBitmap(dc, w, h)
    gdi.SelectObject(mdc, bm)
    user32.PrintWindow(paski[0], mdc, 2)
    bi = BMI(ctypes.sizeof(BMI), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = (ctypes.c_ubyte * (w * h * 4))()
    gdi.GetDIBits(mdc, bm, 0, h, buf, ctypes.byref(bi), 0)
    gdi.DeleteObject(bm)
    gdi.DeleteDC(mdc)
    user32.ReleaseDC(0, dc)
    b = bytes(buf)
    zielone = czerwone = 0
    cx_min, cx_max = w, 0
    for i in range(0, len(b), 4):  # BGRA
        bl, g, rr = b[i], b[i + 1], b[i + 2]
        if g > 100 and rr < 60 and bl < 60:  # zielony wskaznik/napis RUN to (0,132,0)
            zielone += 1
        elif rr > 220 and g < 60 and bl < 60:  # jaskrawa czerwien (ciemne brazy to wygladzanie tekstu)
            czerwone += 1
            x = (i // 4) % w
            cx_min, cx_max = min(cx_min, x), max(cx_max, x)
    if czerwone >= 15:  # czerwony napis: "STOP" jest waski (ok. 30 px), "On-line Edit" szeroki (ok. 65 px)
        return "online-stop" if cx_max - cx_min < 45 else "online-edit"
    return "online" if zielone >= 20 else "offline"


def przygotuj_okno(glowne):
    """Okno widoczne (nawet przykryte albo z fokusem) zostaje bez zmian. Zminimalizowane / ukryte (ISPSoft chowa glowne
    okno po minimalizacji, a jego zrzut jest wtedy czarny) jest przywracane BEZ aktywacji i przesuwane na spod
    kolejnosci okien (pod inne okna); nie jest ponownie minimalizowane."""
    if user32.IsWindowVisible(glowne) and not user32.IsIconic(glowne):
        return False
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.ShowWindow(glowne, 4)  # SW_SHOWNOACTIVATE (przywraca zminimalizowane bez fokusu)
    # HWND_BOTTOM = 1; SWP_NOSIZE|NOMOVE|NOACTIVATE|SHOWWINDOW = 0x1|0x2|0x10|0x40
    user32.SetWindowPos(glowne, 1, 0, 0, 0, 0, 0x53)
    time.sleep(0.8)
    return True


def tryb_ispsoft(glowne):
    """Tryb ISPSoft (offline / online / online-stop / online-edit), patrz przygotuj_okno."""
    przygotuj_okno(glowne)
    return _tryb_ze_zrzutu(glowne)


def czy_online(glowne):
    return tryb_ispsoft(glowne) != "offline"


def cmd_status(a):
    glowne = wybierz_okno(a.pid, a.title)
    print(tryb_ispsoft(glowne))
    return 0


def cmd_online(a):
    """Przechodzi w tryb online; gdy kod w sterowniku jest inny niz w projekcie, wgrywa projekt (Transfer)
    i odpowiada na pytania ISPSoft (kompilacja, zatrzymanie, powrot do RUN) zgodnie z procedura reczna."""
    if not a.potwierdzam:
        raise Blad("polecenie online wgrywa program do sterownika przypisanego w ISPSoft - to moze byc PRAWDZIWY "
                   "sterownik, nie symulator. Sprawdz przypisanie (pasek stanu: 'simAS, [AS200 Simulator]' = symulator) "
                   "i powtorz z --potwierdzam")
    glowne = wybierz_okno(a.pid, a.title)
    pid = pid_okna(glowne)
    if czy_online(glowne):
        print("juz w trybie online (%s) - bez zmian" % tryb_ispsoft(glowne))
        return 0
    pasek, _ = znajdz_kontrolki(glowne, lista_opcjonalna=True)
    kliknij(pasek, ONLINE_X, ONLINE_Y)
    start = time.time()
    ostatnia_akcja = time.time()
    transfer_klikniec = 0
    cichych = 0
    while time.time() - start < a.timeout:
        time.sleep(1.0)
        okna = [h for h in okna_procesu(pid)]
        if not okna:
            cichych += 1
            if cichych >= 4 and czy_online(glowne):
                print("tryb online (czas %.0f s%s)" % (time.time() - start,
                                                       ", program wgrany" if transfer_klikniec else ", wgranie niepotrzebne"))
                return 0
            if cichych >= 15:
                raise Blad("brak dialogow, a ISPSoft nie jest w trybie online")
            continue
        cichych = 0
        for h in okna:
            if klasa_okna(h) == "#32770":
                tekst = tekst_dialogu(h)
                niskie = tekst.lower()
                if "not consistent" in niskie or "download it again" in niskie or "compile" in niskie:
                    odp = _kliknij_przycisk(h, ("Tak", "Yes", "OK"))  # "Program has not been compiled yet..." ma OK/Anuluj
                elif "run mode" in niskie or "running state" in niskie or "stop plc" in niskie:
                    odp = _kliknij_przycisk(h, ("OK", "Tak", "Yes"))
                else:
                    raise Blad("nieznany dialog ISPSoft '%s': %s" % (tekst_okna(h), tekst))
                print("dialog: %s -> %s" % (tekst[:70].replace("\n", " "), odp))
                ostatnia_akcja = time.time()
            else:  # okno transferu: pierwszy raz Transfer, potem ponowienie, gdy dlugo bez ruchu
                nazwy = ("Transfer",) if transfer_klikniec == 0 else ("Transfer", "Transfer again")
                if transfer_klikniec == 0 or time.time() - ostatnia_akcja > a.ponow:
                    if transfer_klikniec <= 3 and _kliknij_przycisk(h, nazwy):
                        transfer_klikniec += 1
                        ostatnia_akcja = time.time()
                        print("klik Transfer (%d)" % transfer_klikniec)
    raise Blad("tryb online nie zostal osiagniety w %d s (sprawdz okno ISPSoft)" % a.timeout)


# Przyciski Online Edit Mode i Online update na pasku "PLC" (wspolrzedne klienta paska, ISPSoft 3.24).
ONLINE_EDIT_X, ONLINE_UPDATE_X = 242, 265


def _wymagaj_online(glowne):
    if not czy_online(glowne):
        raise Blad("ISPSoft nie jest w trybie online (najpierw: online --potwierdzam)")


def cmd_online_edit(a):
    """Online Edit Mode: 'on' (domyslnie) wlacza, 'off' wylacza; stan sprawdzany po pasku stanu, wiec polecenie jest
    idempotentne. Potem st-get / st-replace zmieniaja program dopiero po online-update."""
    if not a.potwierdzam:
        raise Blad("online-edit zmienia program w przypisanym sterowniku (symulator albo PRAWDZIWY) - powtorz z --potwierdzam")
    glowne = wybierz_okno(a.pid, a.title)
    pid = pid_okna(glowne)
    chce = "online-edit" if a.tryb == "on" else "online"
    stan = tryb_ispsoft(glowne)
    if stan == "offline":
        raise Blad("ISPSoft nie jest w trybie online (najpierw: online --potwierdzam)")
    if stan == chce:
        print("bez zmian: %s" % stan)
        return 0
    pasek, _ = znajdz_kontrolki(glowne, lista_opcjonalna=True)
    kliknij(pasek, ONLINE_EDIT_X, ONLINE_Y)
    start = time.time()
    while time.time() - start < a.timeout:
        time.sleep(1.0)
        for h in okna_procesu(pid):
            if klasa_okna(h) == "#32770":
                raise Blad("ISPSoft pokazal dialog '%s': %s" % (tekst_okna(h), tekst_dialogu(h)))
        if tryb_ispsoft(glowne) == chce:
            print("tryb: %s" % chce)
            return 0
    raise Blad("tryb nie zmienil sie na %s w %d s (obecnie: %s)" % (chce, a.timeout, tryb_ispsoft(glowne)))


def cmd_online_update(a):
    """Online update: kompilacja (jesli potrzebna), potwierdzenie wgrania, czekanie na 'Update Completed!'."""
    if not a.potwierdzam:
        raise Blad("online-update wgrywa zmiany do przypisanego sterownika (symulator albo PRAWDZIWY) - powtorz z --potwierdzam")
    glowne = wybierz_okno(a.pid, a.title)
    pid = pid_okna(glowne)
    _wymagaj_online(glowne)
    pasek, _ = znajdz_kontrolki(glowne, lista_opcjonalna=True)
    kliknij(pasek, ONLINE_UPDATE_X, ONLINE_Y)
    start = time.time()
    potwierdzono = False
    while time.time() - start < a.timeout:
        time.sleep(1.0)
        for h in okna_procesu(pid):
            kl = klasa_okna(h)
            if kl == "TForm_OnlineEditSendChangeDialog":  # "After each online update ... Yes / No"
                print("dialog: potwierdzenie online update -> %s" % _kliknij_przycisk(h, ("Yes", "Tak")))
                potwierdzono = True
            elif kl == "TMessageForm":  # tekst jest rysowany, wiec rozpoznanie po kolejnosci
                _kliknij_przycisk(h, ("OK",))
                if potwierdzono:
                    print("Update Completed (%.0f s)" % (time.time() - start))
                    return 0
                raise Blad("ISPSoft: 'There is nothing to change!' - program nie jest oznaczony jako zmieniony "
                           "(zmien tekst przez st-replace w trybie Online Edit)")
            elif kl == "#32770":
                tekst = tekst_dialogu(h)
                if "update completed" in tekst.lower():
                    _kliknij_przycisk(h, ("OK",))
                    print("Update Completed (%.0f s)" % (time.time() - start))
                    return 0
                if "nothing to change" in tekst.lower():
                    _kliknij_przycisk(h, ("OK",))
                    raise Blad("ISPSoft: 'There is nothing to change!' - program nie jest oznaczony jako zmieniony")
                if "compile" in tekst.lower():
                    print("dialog: %s -> %s" % (tekst[:60], _kliknij_przycisk(h, ("Yes", "Tak", "OK"))))
                else:
                    raise Blad("nieznany dialog ISPSoft '%s': %s" % (tekst_okna(h), tekst))
    raise Blad("brak potwierdzenia 'Update Completed' w %d s%s" % (a.timeout, "" if potwierdzono else " (dialog potwierdzenia sie nie pojawil)"))


# Przyciski Run (zielony) i Stop (czerwony) na pasku "PLC" (wspolrzedne klienta paska, ISPSoft 3.24).
RUN_X, STOP_X = 20, 43


def _run_stop(a, chce, x, pytania):
    if not a.potwierdzam:
        raise Blad("zmiana RUN/STOP dotyczy przypisanego sterownika (symulator albo PRAWDZIWY, maszyna moze sie zatrzymac) "
                   "- powtorz z --potwierdzam")
    glowne = wybierz_okno(a.pid, a.title)
    pid = pid_okna(glowne)
    stan = tryb_ispsoft(glowne)
    if stan == "offline":
        raise Blad("ISPSoft nie jest w trybie online (najpierw: online --potwierdzam)")
    if (chce == "online-stop") == (stan == "online-stop"):
        print("bez zmian: %s" % stan)
        return 0
    pasek, _ = znajdz_kontrolki(glowne, lista_opcjonalna=True)
    kliknij(pasek, x, ONLINE_Y)
    start = time.time()
    while time.time() - start < a.timeout:
        time.sleep(1.0)
        for h in okna_procesu(pid):
            if klasa_okna(h) == "#32770":
                tekst = tekst_dialogu(h)
                if any(p in tekst.lower() for p in pytania):
                    print("dialog: %s -> %s" % (tekst[:60], _kliknij_przycisk(h, ("Tak", "Yes", "OK"))))
                else:
                    raise Blad("nieznany dialog ISPSoft '%s': %s" % (tekst_okna(h), tekst))
        nowy = tryb_ispsoft(glowne)
        if (nowy == "online-stop") == (chce == "online-stop") and not okna_procesu(pid):
            print("tryb: %s" % nowy)
            return 0
    raise Blad("stan nie zmienil sie w %d s (obecnie: %s)" % (a.timeout, tryb_ispsoft(glowne)))


def cmd_stop(a):
    return _run_stop(a, "online-stop", STOP_X, ("stop plc",))


def cmd_run(a):
    return _run_stop(a, "online", RUN_X, ("run", "start"))


def cmd_offline(a):
    """Wychodzi z trybu online (ten sam przycisk Online Mode); nic nie wgrywa."""
    glowne = wybierz_okno(a.pid, a.title)
    pid = pid_okna(glowne)
    if not czy_online(glowne):
        print("juz offline - bez zmian")
        return 0
    pasek, _ = znajdz_kontrolki(glowne, lista_opcjonalna=True)
    kliknij(pasek, ONLINE_X, ONLINE_Y)
    start = time.time()
    while time.time() - start < a.timeout:
        time.sleep(1.0)
        for h in okna_procesu(pid):
            if klasa_okna(h) == "#32770":
                raise Blad("ISPSoft pokazal dialog '%s': %s" % (tekst_okna(h), tekst_dialogu(h)))
        if not czy_online(glowne):
            print("tryb offline")
            return 0
    raise Blad("nie wyszedl z trybu online w %d s" % a.timeout)


# ---------------------------------------------------------------------------------------------
# Modbus TCP (symulator AS albo sterownik): odczyt i zapis rejestrow D i cewek M, S, SM, Y
# ---------------------------------------------------------------------------------------------
# Adresy Modbus serii AS (numerowane od 0): D0..D29999 -> 0..29999 (rejestry), M0.. -> 0.. (cewki),
# SM0.. -> 16384.., S0.. -> 20480.., Y0.0.. -> 40960.. (cewki).
MB_BITY = {"M": 0, "SM": 16384, "S": 20480, "Y": 40960}


def _mb_adres(tekst):
    import re
    m = re.match(r"^(D|M|SM|S|Y)(\d+)$", tekst.upper())
    if not m:
        raise Blad("adres '%s' - obslugiwane: Dn (rejestr), Mn, SMn, Sn, Yn (cewki)" % tekst)
    typ, n = m.group(1), int(m.group(2))
    return ("D", n) if typ == "D" else ("B", MB_BITY[typ] + n)


def _mb_wymiana(a, pdu):
    import socket
    if a.host not in ("127.0.0.1", "localhost", "::1") and not a.potwierdzam:
        raise Blad("host %s nie jest lokalny - to moze byc prawdziwy sterownik; dodaj --potwierdzam" % a.host)
    try:
        s = socket.create_connection((a.host, a.port), 3)
    except OSError as e:
        raise Blad("brak polaczenia Modbus TCP z %s:%d (%s)" % (a.host, a.port, e))
    with s:
        s.settimeout(3)
        s.sendall(struct.pack(">HHHB", 1, 0, len(pdu) + 1, a.unit) + pdu)
        odp = s.recv(512)
    if len(odp) < 9:
        raise Blad("za krotka odpowiedz Modbus")
    pdu_o = odp[7:]
    if pdu_o[0] & 0x80:
        raise Blad("Modbus: wyjatek %d na adresie" % pdu_o[1])
    return pdu_o


def _mb_odczyt_slow(a, adres, n):
    o = _mb_wymiana(a, struct.pack(">BHH", 3, adres, n))
    return list(struct.unpack(">" + "H" * n, o[2:2 + 2 * n]))


def _float_ze_slow(w):  # mlodsze slowo pierwsze (jak w AS)
    return struct.unpack("<f", struct.pack("<HH", w[0], w[1]))[0]


def cmd_modbus_read(a):
    rodzaj, adres = _mb_adres(a.adres)
    if rodzaj == "B":
        o = _mb_wymiana(a, struct.pack(">BHH", 1, adres, a.ile))
        bity = [(o[2 + i // 8] >> (i % 8)) & 1 for i in range(a.ile)]
        import re
        typ, n0 = re.match(r"^([A-Za-z]+)(\d+)$", a.adres).groups()
        print(" ".join("%s%d=%d" % (typ.upper(), int(n0) + i, v) for i, v in enumerate(bity)))
        return 0
    n = a.ile * (2 if a.float or a.dint else 1)
    w = _mb_odczyt_slow(a, adres, n)
    if a.float:
        print(" ".join("%g" % _float_ze_slow(w[i:i + 2]) for i in range(0, n, 2)))
    elif a.dint:
        print(" ".join(str(struct.unpack("<i", struct.pack("<HH", w[i], w[i + 1]))[0]) for i in range(0, n, 2)))
    else:
        print(" ".join(str(x) for x in w))
    return 0


def cmd_modbus_write(a):
    rodzaj, adres = _mb_adres(a.adres)
    if rodzaj == "B":
        if a.wartosc not in ("0", "1"):
            raise Blad("cewka przyjmuje 0 albo 1")
        _mb_wymiana(a, struct.pack(">BHH", 5, adres, 0xFF00 if a.wartosc == "1" else 0))
    else:
        if a.float:
            slowa = struct.unpack("<HH", struct.pack("<f", float(a.wartosc)))
        elif a.dint:
            slowa = struct.unpack("<HH", struct.pack("<i", int(a.wartosc)))
        else:
            slowa = (int(a.wartosc) & 0xFFFF,)
        _mb_wymiana(a, struct.pack(">BHHB", 16, adres, len(slowa), 2 * len(slowa)) + struct.pack(">" + "H" * len(slowa), *slowa))
    print("zapisano %s = %s" % (a.adres.upper(), a.wartosc))
    return 0


def cmd_list(_a):
    for h in okna_ispsoft():
        print("pid %d  hwnd %d  %s" % (pid_okna(h), h, tekst_okna(h)))
    return 0


def cmd_read(a):
    glowne = wybierz_okno(a.pid, a.title)
    _, hl = znajdz_kontrolki(glowne)
    lista = Lista(hl)
    try:
        wiersze = lista.wszystkie()
    finally:
        lista.zamknij()
    return wypisz(wiersze, a.out)


def cmd_compile(a):
    glowne = wybierz_okno(a.pid, a.title)
    pasek, hl = znajdz_kontrolki(glowne, lista_opcjonalna=True)
    if hl:  # wyczysc stary wynik, zeby odroznic nowa kompilacje od poprzedniej
        lista = Lista(hl)
        try:
            lista.wyczysc()
        finally:
            lista.zamknij()
    kliknij(pasek, a.x, a.y)
    wiersze = czekaj_na_wynik(glowne, a.timeout)
    if not wiersze:
        dlg = [tekst_okna(d) + ": " + tekst_dialogu(d) for d in dialogi_procesu(pid_okna(glowne))]
        raise Blad("brak wyniku kompilacji po %d s (okno zablokowane dialogiem albo przycisk Compile w innym miejscu - "
                   "sprawdz --x/--y)%s" % (a.timeout, "; dialogi: " + " / ".join(dlg) if dlg else ""))
    return wypisz(wiersze, a.out)


def wypisz(wiersze, plik):
    for w in wiersze:
        print(w)
    if plik:
        with open(plik, "w", encoding="utf-8", newline="") as f:
            f.write("\r\n".join(wiersze) + "\r\n")
    bledy, _ = podsumuj(wiersze)
    return 1 if bledy else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    po = sub.add_parser("open")
    po.add_argument("plik", help="projekt .isp do otwarcia w nowej instancji ISPSoft")
    po.add_argument("--exe", help="sciezka do NewISPSoft.exe (domyslnie: ISPSOFT_DIR, uruchomiony ISPSoft, Program Files)")
    po.add_argument("--timeout", type=int, default=60)
    pc = sub.add_parser("close")
    pc.add_argument("--pid", type=int)
    pc.add_argument("--title")
    pc.add_argument("--timeout", type=int, default=15)
    pc.add_argument("--nie-zapisuj", dest="nie_zapisuj", action="store_true",
                    help="na pytanie o zapis projektu odpowiedz Nie (zmiany w projekcie przepadna, plik .isp bez zmian)")
    pc.add_argument("--force", action="store_true", help="zakoncz proces bez pytania (niezapisane zmiany przepadna)")
    for nazwa in ("compile", "read"):
        p = sub.add_parser(nazwa)
        p.add_argument("--pid", type=int)
        p.add_argument("--title")
        p.add_argument("--out", help="plik tekstowy na pelny wynik")
        if nazwa == "compile":
            p.add_argument("--timeout", type=int, default=60)
            p.add_argument("--x", type=int, default=COMPILE_X)
            p.add_argument("--y", type=int, default=COMPILE_Y)
    ps = sub.add_parser("save")
    ps.add_argument("--pid", type=int)
    ps.add_argument("--title")
    ps.add_argument("--timeout", type=int, default=30)
    ps.add_argument("--x", type=int, default=SAVE_X)
    ps.add_argument("--y", type=int, default=SAVE_Y)
    for nazwa in ("st-open", "st-get", "st-replace"):
        p = sub.add_parser(nazwa)
        p.add_argument("--pid", type=int)
        p.add_argument("--title")
        if nazwa == "st-open":
            p.add_argument("nazwa", help="nazwa bloku funkcyjnego / programu ST z drzewa projektu, np. FB_Licznik")
        else:
            p.add_argument("--blok", help="nazwa otwartego edytora (potrzebna, gdy otwartych jest kilka)")
        if nazwa == "st-get":
            p.add_argument("--od", type=int, help="pierwsza linia (domyslnie 1)")
            p.add_argument("--do", type=int, help="ostatnia linia (domyslnie ostatnia)")
            p.add_argument("--out", help="zapisz odczytane linie do pliku UTF-8")
        if nazwa == "st-replace":
            p.add_argument("od", type=int, help="pierwsza zamieniana linia (od 1)")
            p.add_argument("do", type=int, help="ostatnia zamieniana linia; do = od-1 oznacza wstawienie przed linia od")
            p.add_argument("--plik", help="plik UTF-8 z nowymi liniami")
            p.add_argument("--tekst", help="nowe linie w parametrze, rozdzielone \\n")
            p.add_argument("--usun", action="store_true", help="usun zakres (bez nowych linii)")
    po = sub.add_parser("online")
    po.add_argument("--pid", type=int)
    po.add_argument("--title")
    po.add_argument("--timeout", type=int, default=180)
    po.add_argument("--ponow", type=int, default=20, help="po ilu sekundach bez ruchu ponowic Transfer (domyslnie 20)")
    po.add_argument("--potwierdzam", action="store_true",
                    help="potwierdzenie, ze przypisany sterownik (symulator albo prawdziwy) moze dostac program")
    for nazwa in ("online-edit", "online-update"):
        p = sub.add_parser(nazwa)
        p.add_argument("--pid", type=int)
        p.add_argument("--title")
        p.add_argument("--timeout", type=int, default=120 if nazwa == "online-update" else 15)
        if nazwa == "online-edit":
            p.add_argument("tryb", nargs="?", choices=("on", "off"), default="on")
        p.add_argument("--potwierdzam", action="store_true", help="potwierdzenie zmiany programu w przypisanym sterowniku")
    for nazwa in ("run", "stop"):
        p = sub.add_parser(nazwa)
        p.add_argument("--pid", type=int)
        p.add_argument("--title")
        p.add_argument("--timeout", type=int, default=20)
        p.add_argument("--potwierdzam", action="store_true", help="potwierdzenie zmiany RUN/STOP przypisanego sterownika")
    pst = sub.add_parser("status")
    pst.add_argument("--pid", type=int)
    pst.add_argument("--title")
    pf = sub.add_parser("offline")
    pf.add_argument("--pid", type=int)
    pf.add_argument("--title")
    pf.add_argument("--timeout", type=int, default=20)
    for nazwa in ("modbus-read", "modbus-write"):
        p = sub.add_parser(nazwa)
        p.add_argument("adres", help="Dn (rejestr), Mn, SMn, Sn, Yn (cewki), numeracja serii AS od 0")
        if nazwa == "modbus-read":
            p.add_argument("ile", type=int, nargs="?", default=1)
        else:
            p.add_argument("wartosc")
        p.add_argument("--float", action="store_true", help="REAL (2 slowa, mlodsze pierwsze)")
        p.add_argument("--dint", action="store_true", help="DINT (2 slowa, mlodsze pierwsze)")
        p.add_argument("--host", default="127.0.0.1")
        p.add_argument("--port", type=int, default=502)
        p.add_argument("--unit", type=int, default=1)
        p.add_argument("--potwierdzam", action="store_true", help="wymagane dla hosta innego niz lokalny")
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    a = ap.parse_args()
    try:
        return {"list": cmd_list, "open": cmd_open, "close": cmd_close, "compile": cmd_compile, "read": cmd_read,
                "save": cmd_save, "st-open": cmd_st_open, "st-get": cmd_st_get, "st-replace": cmd_st_replace,
                "online": cmd_online, "offline": cmd_offline, "status": cmd_status, "run": cmd_run, "stop": cmd_stop, "online-edit": cmd_online_edit,
                "online-update": cmd_online_update, "modbus-read": cmd_modbus_read,
                "modbus-write": cmd_modbus_write}[a.cmd](a)
    except Blad as e:
        print("BLAD: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
