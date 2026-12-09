"""Bot clic : à l'heure choisie, ouvre un site puis exécute une liste de tâches
(chercher un texte à l'écran, cliquer, écrire du texte, appuyer sur une touche, attendre).

Lancer : raccourci « Bot clic » du Bureau, ou `pyw bot_clic.pyw`.
Aucune bibliothèque à installer : uniquement Python standard + la reconnaissance
de texte (OCR) intégrée à Windows.
"""
import base64
import ctypes
import datetime as dt
import json
import os
import queue
import struct
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import unicodedata
import webbrowser
from ctypes import wintypes
from tkinter import ttk, messagebox

# Coordonnées en vrais pixels de l'écran (sinon décalage avec le zoom Windows 125 %, 150 %...)
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

DOSSIER = os.path.dirname(os.path.abspath(__file__))
FICHIER_CONFIG = os.path.join(DOSSIER, "config.json")
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

DEFAUT = {
    "url": "https://codtino.github.io/bouton-rouge/",
    "heure": 22,
    "minute": 25,
    "attente": 5,
    "tous_les_jours": True,
    "etapes": [{"type": "clic", "x": 189, "y": 78, "nombre": 10, "pause": 0.2}],
    # Surveillance : si le site affiche un message d'attente, le bot se met en pause
    "surveillance": {"actif": True, "phrases": None, "pause": 5},  # phrases None = liste par défaut
}

# ---------------------------------------------------------------- souris / clavier

class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _UNION)]


KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x2, 0x4
TOUCHES_ETENDUES = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E}

TOUCHES = {
    "Entrée": [0x0D],
    "Tab": [0x09],
    "Maj+Tab": [0x10, 0x09],
    "Échap": [0x1B],
    "Espace": [0x20],
    "Retour arrière": [0x08],
    "Suppr": [0x2E],
    "Flèche haut": [0x26],
    "Flèche bas": [0x28],
    "Flèche gauche": [0x25],
    "Flèche droite": [0x27],
    "Page bas": [0x22],
    "Page haut": [0x21],
    "Ctrl+A (tout sélectionner)": [0x11, 0x41],
    "Ctrl+C (copier)": [0x11, 0x43],
    "Ctrl+V (coller)": [0x11, 0x56],
    "F5 (recharger)": [0x74],
}


def _clavier(vk=0, scan=0, flags=0):
    i = INPUT(type=1)
    i.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


def _envoyer(*entrees):
    tableau = (INPUT * len(entrees))(*entrees)
    user32.SendInput(len(entrees), tableau, ctypes.sizeof(INPUT))


def position_souris():
    p = POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def souris_dans_coin():
    x, y = position_souris()
    l, h = user32.GetSystemMetrics(0) - 1, user32.GetSystemMetrics(1) - 1
    return (x in (0, l)) and (y in (0, h))


def cliquer(x, y):
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.03)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.02)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def appuyer(vks):
    for vk in vks:
        _envoyer(_clavier(vk=vk, flags=KEYEVENTF_EXTENDEDKEY if vk in TOUCHES_ETENDUES else 0))
    for vk in reversed(vks):
        _envoyer(_clavier(vk=vk, flags=KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in TOUCHES_ETENDUES else 0)))


def taper(texte):
    """Tape le texte caractère par caractère (accents et emojis compris)."""
    for ch in texte:
        if ch == "\r":
            continue
        if ch == "\n":
            appuyer([0x0D])
        else:
            data = ch.encode("utf-16-le")
            for k in range(0, len(data), 2):
                code = int.from_bytes(data[k:k + 2], "little")
                _envoyer(_clavier(scan=code, flags=KEYEVENTF_UNICODE),
                         _clavier(scan=code, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        time.sleep(0.015)


def ouvrir_navigateur(url):
    if os.path.exists(CHROME):
        subprocess.Popen([CHROME, "--new-window", "--start-maximized", url])
    else:
        webbrowser.open(url, new=1)

# ---------------------------------------------------------------- scanner de texte (OCR Windows)

for _f in ("GetDC", "CreateCompatibleDC", "CreateCompatibleBitmap", "SelectObject"):
    getattr(user32 if _f == "GetDC" else gdi32, _f).restype = ctypes.c_void_p
user32.GetDC.argtypes = [ctypes.c_void_p]
user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         ctypes.c_void_p, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
gdi32.DeleteDC.argtypes = [ctypes.c_void_p]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


IMAGE_ECRAN = os.path.join(tempfile.gettempdir(), "bot_clic_ecran.bmp")


def capturer_ecran(chemin=IMAGE_ECRAN):
    """Capture de l'écran principal en BMP (vrais pixels)."""
    l, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    ecran = user32.GetDC(None)
    memoire = gdi32.CreateCompatibleDC(ecran)
    image = gdi32.CreateCompatibleBitmap(ecran, l, h)
    ancien = gdi32.SelectObject(memoire, image)
    gdi32.BitBlt(memoire, 0, 0, l, h, ecran, 0, 0, 0x00CC0020)  # SRCCOPY
    info = BITMAPINFOHEADER(40, l, h, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = ctypes.create_string_buffer(l * h * 4)
    gdi32.GetDIBits(memoire, image, 0, h, pixels, ctypes.byref(info), 0)
    gdi32.SelectObject(memoire, ancien)
    gdi32.DeleteObject(image)
    gdi32.DeleteDC(memoire)
    user32.ReleaseDC(None, ecran)
    with open(chemin, "wb") as f:
        f.write(b"BM" + struct.pack("<IHHI", 54 + len(pixels.raw), 0, 0, 54))
        f.write(bytes(info))
        f.write(pixels.raw)
    return chemin


OCR_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$m = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $m.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime] | Out-Null
$f = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:BOT_CLIC_IMAGE)) ([Windows.Storage.StorageFile])
$s = Await ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$d = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
$b = Await ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$e = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$r = Await ($e.RecognizeAsync($b)) ([Windows.Media.Ocr.OcrResult])
$i = 0
foreach ($l in $r.Lines) { foreach ($w in $l.Words) { $q = $w.BoundingRect; "$i`t$([int]$q.X)`t$([int]$q.Y)`t$([int]$q.Width)`t$([int]$q.Height)`t$($w.Text)" }; $i++ }
$s.Dispose()
"""


def lire_ecran():
    """Capture l'écran et renvoie les mots lus : [(ligne, x, y, largeur, hauteur, texte), ...]."""
    capturer_ecran()
    env = dict(os.environ, BOT_CLIC_IMAGE=IMAGE_ECRAN)
    commande = base64.b64encode(OCR_PS.encode("utf-16-le")).decode()
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", commande],
                       capture_output=True, env=env, timeout=60, creationflags=0x08000000)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip()[:300] or "la reconnaissance de texte a échoué")
    mots = []
    for ligne in r.stdout.decode("utf-8", "replace").splitlines():
        champs = ligne.split("\t", 5)
        if len(champs) == 6:
            mots.append((int(champs[0]), *map(int, champs[1:5]), champs[5]))
    return mots


def normaliser(s):
    """minuscules, sans accents : « Réserver » == « reserver »."""
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


def lettres(s):
    """Seulement lettres et chiffres, sans accents ni majuscules : « Ven. 13 nov. » -> « ven13nov »."""
    return "".join(c for c in normaliser(s) if c.isalnum())


def trouver_texte(recherche, mots):
    """Toutes les positions (centre x, centre y) où le texte apparaît, de haut en bas.
    Les espaces, la ponctuation, les accents et les majuscules sont ignorés."""
    cible = lettres(recherche)
    if not cible:
        return []
    lignes = {}
    for m in mots:
        lignes.setdefault(m[0], []).append(m)
    trouves = []
    for ligne in lignes.values():
        texte, mot_de = "", []  # mot_de[k] = numéro du mot d'où vient la lettre k
        for j, m in enumerate(ligne):
            l = lettres(m[5])
            texte += l
            mot_de += [j] * len(l)
        k = texte.find(cible)
        while k != -1:
            premier, dernier = mot_de[k], mot_de[k + len(cible) - 1]
            boites = ligne[premier:dernier + 1]
            x1 = min(b[1] for b in boites)
            y1 = min(b[2] for b in boites)
            x2 = max(b[1] + b[3] for b in boites)
            y2 = max(b[2] + b[4] for b in boites)
            trouves.append(((x1 + x2) // 2, (y1 + y2) // 2))
            k = texte.find(cible, k + 1)
    return sorted(trouves, key=lambda p: (p[1], p[0]))


TEXTE_LU = os.path.join(tempfile.gettempdir(), "bot_clic_texte_lu.txt")


def scanner(recherche):
    mots = lire_ecran()
    # Garde ce qui a été lu, pour pouvoir le montrer si le texte n'est pas trouvé
    lignes = {}
    for m in mots:
        lignes.setdefault(m[0], []).append(m)
    with open(TEXTE_LU, "w", encoding="utf-8") as f:
        f.write(f"Texte lu à l'écran le {dt.datetime.now():%d/%m à %H:%M:%S}  (position x, y : texte)\n\n")
        for l in lignes.values():
            f.write(f"({l[0][1]}, {l[0][2]})  " + " ".join(m[5] for m in l) + "\n")
    return trouver_texte(recherche, mots)

# ---------------------------------------------------------------- boutons de Chrome (accessibilité Windows)

user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
for _f in ("IsWindowVisible", "IsIconic", "GetWindowTextLengthW", "GetClassNameW"):
    getattr(user32, _f).argtypes = [ctypes.c_void_p] + ([ctypes.c_wchar_p, ctypes.c_int] if _f == "GetClassNameW" else [])
kernel32 = ctypes.windll.kernel32
kernel32.OpenProcess.restype = ctypes.c_void_p
kernel32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_wchar_p, ctypes.POINTER(wintypes.DWORD)]
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

ROLES = {"Button": "Bouton", "Hyperlink": "Lien", "ListItem": "Élément de liste", "TabItem": "Onglet",
         "ComboBox": "Champ / liste", "Edit": "Champ de texte", "CheckBox": "Case à cocher",
         "RadioButton": "Choix", "MenuItem": "Menu", "DataItem": "Case"}
TOUS_TYPES = "N'importe quel type"


def est_chrome(h):
    if not h or not user32.IsWindowVisible(h):
        return False
    classe = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(h, classe, 64)
    if classe.value != "Chrome_WidgetWin_1":
        return False
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    proc = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not proc:
        return False
    chemin = ctypes.create_unicode_buffer(520)
    taille = wintypes.DWORD(520)
    ok = kernel32.QueryFullProcessImageNameW(proc, 0, chemin, ctypes.byref(taille))
    kernel32.CloseHandle(proc)
    return bool(ok) and chemin.value.lower().endswith("\\chrome.exe")


def fenetres_chrome():
    """Toutes les fenêtres Chrome visibles."""
    trouvees = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, wintypes.LPARAM)
    def chaque(h, _):
        if est_chrome(h) and user32.GetWindowTextLengthW(h) > 0:
            trouvees.append(h)
        return True
    user32.EnumWindows(chaque, 0)
    return trouvees


for _f in ("ShowWindow", "SetForegroundWindow", "BringWindowToTop"):
    getattr(user32, _f).argtypes = [ctypes.c_void_p] + ([ctypes.c_int] if _f == "ShowWindow" else [])
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]


def mettre_devant(h):
    """Met la fenêtre au premier plan, agrandie (Windows ne le permet pas toujours sans cette astuce)."""
    user32.ShowWindow(h, 3)  # SW_MAXIMIZE (restaure aussi une fenêtre réduite)
    devant = user32.GetForegroundWindow()
    fil_devant = user32.GetWindowThreadProcessId(devant, None) if devant else 0
    mon_fil = kernel32.GetCurrentThreadId()
    if fil_devant and fil_devant != mon_fil:
        user32.AttachThreadInput(mon_fil, fil_devant, True)
    user32.BringWindowToTop(h)
    user32.SetForegroundWindow(h)
    if fil_devant and fil_devant != mon_fil:
        user32.AttachThreadInput(mon_fil, fil_devant, False)
    return user32.GetForegroundWindow() == h


def fenetre_chrome(preferee=None):
    """La fenêtre Chrome du bot si elle existe encore, sinon celle au premier plan, sinon la plus haute."""
    if preferee and est_chrome(preferee) and not user32.IsIconic(preferee):
        return preferee
    devant = user32.GetForegroundWindow()
    if est_chrome(devant):
        return devant
    trouvees = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, wintypes.LPARAM)
    def chaque(h, _):
        if est_chrome(h) and not user32.IsIconic(h) and user32.GetWindowTextLengthW(h) > 0:
            trouvees.append(h)
            return False
        return True
    user32.EnumWindows(chaque, 0)
    return trouvees[0] if trouvees else None


UIA_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$cs = @'
using System; using System.Text; using System.Collections.Generic;
using System.Windows.Automation; using System.Runtime.InteropServices;
public static class BotUia {
  [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
  static readonly ControlType[] Types = { ControlType.Button, ControlType.Hyperlink, ControlType.MenuItem, ControlType.ListItem,
    ControlType.RadioButton, ControlType.CheckBox, ControlType.TabItem, ControlType.ComboBox, ControlType.Edit, ControlType.DataItem };
  // chaque élément avec le rectangle de la zone de page qui le contient (la partie visible de la page)
  static List<KeyValuePair<AutomationElement, System.Windows.Rect>> Elements(long hwnd) {
    SetProcessDPIAware();
    var w = AutomationElement.FromHandle(new IntPtr(hwnd));
    var cr = new CacheRequest(); cr.TreeFilter = Automation.RawViewCondition;
    cr.Add(AutomationElement.NameProperty); cr.Add(AutomationElement.ControlTypeProperty);
    cr.Add(AutomationElement.BoundingRectangleProperty); cr.Add(AutomationElement.IsOffscreenProperty);
    var conds = new Condition[Types.Length];
    for (int i = 0; i < Types.Length; i++) conds[i] = new PropertyCondition(AutomationElement.ControlTypeProperty, Types[i]);
    var res = new List<KeyValuePair<AutomationElement, System.Windows.Rect>>();
    using (cr.Activate()) {
      var pages = w.FindAll(TreeScope.Descendants, new PropertyCondition(AutomationElement.ClassNameProperty, "Chrome_RenderWidgetHostHWND"));
      foreach (AutomationElement p in pages) {
        var pr = p.Cached.BoundingRectangle;
        if (pr.IsEmpty || pr.Width < 50) continue;
        foreach (AutomationElement e in p.FindAll(TreeScope.Descendants, new OrCondition(conds))) {
          var c = e.Cached;
          if (string.IsNullOrWhiteSpace(c.Name) || c.BoundingRectangle.IsEmpty) continue;
          res.Add(new KeyValuePair<AutomationElement, System.Windows.Rect>(e, pr));
        }
      }
    }
    return res;
  }
  // fois > 1 : plusieurs lectures espacées de 300 ms, séparées par une ligne « # » (pour voir si ça bouge)
  public static string Lister(long hwnd, int fois) {
    var sb = new StringBuilder();
    for (int k = 0; k < fois; k++) {
      if (k > 0) { System.Threading.Thread.Sleep(300); sb.Append("#\n"); }
      foreach (var kv in Elements(hwnd)) {
        var c = kv.Key.Cached; var r = c.BoundingRectangle; var p = kv.Value;
        sb.Append(c.ControlType.ProgrammaticName.Replace("ControlType.", "")).Append('\t')
          .Append(c.Name.Replace('\t', ' ').Replace('\n', ' ').Replace('\r', ' ').Trim()).Append('\t')
          .Append((int)r.X).Append('\t').Append((int)r.Y).Append('\t').Append((int)r.Width).Append('\t').Append((int)r.Height).Append('\t')
          .Append(c.IsOffscreen ? 1 : 0).Append('\t')
          .Append((int)p.X).Append('\t').Append((int)p.Y).Append('\t').Append((int)p.Width).Append('\t').Append((int)p.Height).Append('\n');
      }
    }
    return sb.ToString();
  }
  // Tous les textes affichés par la page (pour repérer un message du site, ex. « attendez quelques secondes »)
  public static string Textes(long hwnd) {
    SetProcessDPIAware();
    var w = AutomationElement.FromHandle(new IntPtr(hwnd));
    var cr = new CacheRequest(); cr.TreeFilter = Automation.RawViewCondition;
    cr.Add(AutomationElement.NameProperty); cr.Add(AutomationElement.BoundingRectangleProperty);
    var sb = new StringBuilder();
    using (cr.Activate()) {
      var pages = w.FindAll(TreeScope.Descendants, new PropertyCondition(AutomationElement.ClassNameProperty, "Chrome_RenderWidgetHostHWND"));
      foreach (AutomationElement p in pages) {
        if (p.Cached.BoundingRectangle.IsEmpty) continue;
        foreach (AutomationElement e in p.FindAll(TreeScope.Descendants, new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Text))) {
          var n = e.Cached.Name;
          if (!string.IsNullOrWhiteSpace(n) && !e.Cached.BoundingRectangle.IsEmpty) sb.Append(n.Replace('\n', ' ').Replace('\r', ' ').Trim()).Append('\n');
        }
      }
    }
    return sb.ToString();
  }
  // Ce qui se trouve VRAIMENT sous chaque point (x,y;x,y;...) : noms de l'élément et de ses parents.
  // Sert à vérifier que rien ne cache le bouton (barre du bas, bord d'une liste...).
  public static string Toucher(string points) {
    SetProcessDPIAware();
    var sb = new StringBuilder(); var marcheur = TreeWalker.RawViewWalker;
    foreach (var pt in points.Split(';')) {
      var xy = pt.Split(',');
      try {
        var e = AutomationElement.FromPoint(new System.Windows.Point(double.Parse(xy[0]), double.Parse(xy[1])));
        for (int n = 0; e != null && n < 12; n++) {
          sb.Append((e.Current.Name ?? "").Replace('\t', ' ').Replace('\n', ' ').Replace('\r', ' ').Trim()).Append('\n');
          e = marcheur.GetParent(e);
        }
      } catch (Exception) { }
      sb.Append("#\n");
    }
    return sb.ToString();
  }
  public static string Defiler(long hwnd, int index) {
    var els = Elements(hwnd);
    if (index < 0 || index >= els.Count) return "absent";
    object p;
    if (els[index].Key.TryGetCurrentPattern(ScrollItemPattern.Pattern, out p)) { ((ScrollItemPattern)p).ScrollIntoView(); return "ok"; }
    return "impossible";
  }
}
'@
# compilé une seule fois, puis réutilisé (bien plus rapide)
$dll = Join-Path ([IO.Path]::GetTempPath()) "bot_clic_uia_$($env:BOT_CLIC_VERSION).dll"
if (-not (Test-Path $dll)) {
  Add-Type -TypeDefinition $cs -ReferencedAssemblies UIAutomationClient, UIAutomationTypes, WindowsBase -OutputAssembly $dll -OutputType Library
}
Add-Type -Path $dll
if ($env:BOT_CLIC_ACTION -eq 'defiler') { [BotUia]::Defiler([long]$env:BOT_CLIC_HWND, [int]$env:BOT_CLIC_INDEX) }
elseif ($env:BOT_CLIC_ACTION -eq 'toucher') { [BotUia]::Toucher($env:BOT_CLIC_POINTS) }
elseif ($env:BOT_CLIC_ACTION -eq 'textes') { [BotUia]::Textes([long]$env:BOT_CLIC_HWND) }
else { [BotUia]::Lister([long]$env:BOT_CLIC_HWND, [int]$env:BOT_CLIC_FOIS) }
"""


UIA_VERSION = __import__("hashlib").sha1(UIA_PS.encode()).hexdigest()[:12]  # change si le code C# change


def _uia(hwnd, action="lister", index=0, fois=1, points=""):
    env = dict(os.environ, BOT_CLIC_HWND=str(hwnd), BOT_CLIC_ACTION=action, BOT_CLIC_INDEX=str(index),
               BOT_CLIC_FOIS=str(fois), BOT_CLIC_VERSION=UIA_VERSION, BOT_CLIC_POINTS=points)
    commande = base64.b64encode(UIA_PS.encode("utf-16-le")).decode()
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", commande],
                       capture_output=True, env=env, timeout=60, creationflags=0x08000000)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip()[:300] or "lecture de la page impossible")
    return r.stdout.decode("utf-8", "replace")


def zone_visible(b):
    """Partie du bouton réellement visible (dans la page et sur l'écran) : (x1, y1, x2, y2), ou None."""
    x1 = max(b["x"], b["px"], 0)
    y1 = max(b["y"], b["py"], 0)
    x2 = min(b["x"] + b["l"], b["px"] + b["pl"], user32.GetSystemMetrics(0))
    y2 = min(b["y"] + b["h"], b["py"] + b["ph"], user32.GetSystemMetrics(1))
    return (x1, y1, x2, y2) if x2 - x1 >= 6 and y2 - y1 >= 6 else None


def point_clic(b):
    """Centre de la partie visible du bouton, ou None s'il est trop caché (il faut faire défiler)."""
    z = zone_visible(b)
    if b["hors_ecran"] or not z:
        return None
    x1, y1, x2, y2 = z
    # au moins la plus grande partie du bouton doit être visible, sinon on fait défiler la page
    if (y2 - y1) < min(b["h"], 20) or (x2 - x1) < min(b["l"], 20):
        return None
    return (x1 + x2) // 2, (y1 + y2) // 2


def lister_instantanes(hwnd, fois=1):
    """`fois` lectures de la page, à 300 ms d'écart : [[{role, nom, x, y, l, h, cache, index, ...}, ...], ...]."""
    lectures, boutons = [], []
    for ligne in _uia(hwnd, fois=fois).splitlines():
        if ligne == "#":
            lectures.append(boutons)
            boutons = []
            continue
        c = ligne.split("\t")
        if len(c) == 11:
            b = {"role": c[0], "nom": c[1], "x": int(c[2]), "y": int(c[3]), "l": int(c[4]), "h": int(c[5]),
                 "hors_ecran": c[6] == "1", "px": int(c[7]), "py": int(c[8]), "pl": int(c[9]), "ph": int(c[10]),
                 "index": len(boutons)}
            b["cache"] = point_clic(b) is None  # caché ou à moitié sorti de la page
            boutons.append(b)
    lectures.append(boutons)
    return lectures


def lister_boutons(hwnd):
    """Éléments cliquables de la page : [{role, nom, x, y, l, h, cache, index}, ...]."""
    return lister_instantanes(hwnd)[0]


def mots(s):
    """Les mots (sans chiffres) d'un nom : les nombres qui changent (stats, prix...) ne comptent pas."""
    return [m for m in "".join(c if c.isalpha() else " " for c in normaliser(s)).split() if len(m) > 1]


def correspondances(boutons, nom, role):
    """Boutons qui portent ce nom. Du plus sûr au plus souple :
    1. le même nom ; 2. un nom qui le contient ;
    3. un nom qui contient tous ses mots, même si des chiffres ont changé ou si du texte s'est ajouté
       (ex. « Échange en attente avec … ») - le plus proche d'abord."""
    cible = lettres(nom)
    bons = [b for b in boutons if role in (None, b["role"])]
    if not cible:  # nom sans lettre ni chiffre (← → …) : on compare les symboles tels quels
        return [b for b in bons if normaliser(b["nom"]).strip() == normaliser(nom).strip()]
    exacts = [b for b in bons if lettres(b["nom"]) == cible]
    if exacts:
        return exacts
    contient = [b for b in bons if cible and cible in lettres(b["nom"])]
    if contient:
        return contient
    voulus = mots(nom)
    if not voulus:
        return []
    proches = []
    for b in bons:
        siens = mots(b["nom"])
        reste = list(siens)
        try:
            for m in voulus:
                reste.remove(m)
        except ValueError:
            continue  # un mot manque : ce n'est pas lui
        proches.append((len(reste), b))
    return [b for _, b in sorted(proches, key=lambda p: (p[0], p[1]["index"]))]


def toucher(hwnd, points):
    """Pour chaque point : les noms de ce qui est vraiment dessous (l'élément puis ses parents)."""
    texte = _uia(hwnd, "toucher", points=";".join(f"{x},{y}" for x, y in points))
    return [bloc.strip("\n").split("\n") for bloc in texte.split("#\n")][:len(points)]


PHRASES_ATTENTE = ["quelques secondes", "patientez", "veuillez patienter", "attendez", "veuillez attendre",
                   "trop de requêtes", "trop rapide", "réessayez dans", "ralentissez"]
TEXTES_PAGE = os.path.join(tempfile.gettempdir(), "bot_clic_textes_page.txt")


def textes_page(hwnd):
    """Tous les textes affichés par la page Chrome."""
    return [t for t in _uia(hwnd, "textes").splitlines() if t.strip()]


def message_attente(textes, phrases):
    """Le premier texte de la page qui contient une des phrases surveillées, sinon None."""
    voulues = [lettres(p) for p in phrases if lettres(p)]
    for t in textes:
        lt = lettres(t)
        if any(p in lt for p in voulues):
            return t
    return None


MOUSEEVENTF_WHEEL = 0x0800


def molette(x, y, crans):
    """Tourne la molette au-dessus de (x, y) : crans > 0 = descendre la liste."""
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    for _ in range(abs(crans)):
        user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, ctypes.c_uint32(-120 if crans > 0 else 120).value, 0)
        time.sleep(0.04)


def cible(boutons, e):
    trouves = correspondances(boutons, e["nom"], e.get("role"))
    n = e.get("occurrence", 1)
    return trouves[n - 1] if len(trouves) >= n else None


def points_a_essayer(b):
    """Quelques points dans la partie visible du bouton : centre, puis haut, puis bas."""
    x1, y1, x2, y2 = zone_visible(b)
    cx = (x1 + x2) // 2
    return [(cx, (y1 + y2) // 2), (cx, y1 + (y2 - y1) // 4), (cx, y2 - (y2 - y1) // 4)]


def zone_molette(b_ou_page, e):
    """Où placer la souris pour faire défiler la liste : point choisi dans la tâche, sinon
    au-dessus du bouton (en restant dans la page), sinon au milieu de la page."""
    if e.get("zone_x") is not None:
        return e["zone_x"], e["zone_y"]
    b = b_ou_page
    x = min(max(b["x"] + b["l"] // 2, b["px"] + 10), b["px"] + b["pl"] - 10)
    y = b["py"] + b["ph"] // 2
    return x, y


PAGE_SUIVANTE = {"→", "›", "»", ">", "suivant", "suivante", "page suivante", "next", "next page"}
PAGE_PRECEDENTE = {"←", "‹", "«", "<", "precedent", "precedente", "page precedente", "previous", "prev"}


def cliquer_page(hwnd, nav, vue_avant):
    """Clique sur un bouton de page (← / →). True si la page a vraiment changé."""
    p = trouver_bouton({"nom": nav["nom"], "role": nav["role"], "occurrence": 1, "defiler_liste": False}, hwnd)
    if not p:
        return False
    cliquer(*p)
    time.sleep(1.2)
    return tuple(x["nom"] for x in lister_boutons(hwnd)) != vue_avant  # bouton grisé = rien ne change


def trouver_bouton(e, hwnd, journal=None):
    """Où cliquer pour le bouton de la tâche. None s'il est introuvable.
    - attend qu'il ne bouge plus (fenêtre qui s'ouvre en glissant, page qui charge…) ;
    - vérifie qu'il est VRAIMENT sous la souris (pas caché par une barre ou le bord d'une liste) ;
    - sinon fait défiler : d'abord automatiquement, puis à la molette, dans la liste qui le contient ;
    - s'il n'existe pas encore (liste qui se charge en défilant), descend puis remonte la liste pour le chercher."""
    note = journal or (lambda _m: None)
    chercher_liste = e.get("defiler_liste", True)
    defile_auto, signature, phase, mode, pages = 0, None, "haut", "avant", 0
    for essai in range(60):
        avant, apres = lister_instantanes(hwnd, fois=2)  # deux lectures à 300 ms d'écart
        b = cible(apres, e)
        if not b:
            if not chercher_liste or not apres:
                return None
            # Pas (encore) dans la page. On cherche page par page :
            #  - on remonte la liste, puis on la descend (une liste peut se charger en défilant) ;
            #  - au bout, on passe à la page suivante (→) ; quand il n'y en a plus, on revient en arrière (←).
            vue = tuple(x["nom"] for x in apres)
            bloque = vue == signature  # rien de nouveau depuis le dernier coup de molette
            signature = vue
            if bloque:
                if phase == "haut":
                    phase = "bas"
                else:
                    noms_nav = PAGE_SUIVANTE if mode == "avant" else PAGE_PRECEDENTE
                    nav = next((x for x in apres if normaliser(x["nom"]).strip() in noms_nav), None)
                    if nav and pages < 15 and cliquer_page(hwnd, nav, vue):
                        pages += 1
                        phase, signature = "haut", None
                        note("page " + ("suivante" if mode == "avant" else "précédente"))
                        continue
                    if mode == "avant":
                        mode = "arriere"
                        continue
                    return None  # toutes les pages ont été vues : il n'y est pas
            molette(*zone_molette(apres[0], e), crans=5 if phase == "bas" else -5)
            note("je fais défiler la liste pour le chercher…")
            time.sleep(0.5)
            continue
        p = point_clic(b)
        if p is not None:
            b0 = cible(avant, e)
            p0 = point_clic(b0) if b0 else None
            if not (p0 and abs(p0[0] - p[0]) <= 3 and abs(p0[1] - p[1]) <= 3):
                continue  # il bouge encore (animation) : on relit
            # il ne bouge plus : est-ce bien lui qui est sous la souris ?
            if user32.GetForegroundWindow() != hwnd:
                mettre_devant(hwnd)
                time.sleep(0.3)
            essais = points_a_essayer(b)
            for pt, noms in zip(essais, toucher(hwnd, essais)):
                if any(lettres(n) == lettres(b["nom"]) for n in noms if n):
                    return pt
            note("le bouton est caché par autre chose, je fais défiler")
        # caché, à moitié sorti, ou recouvert : on le fait venir à l'écran
        if defile_auto < 1:
            _uia(hwnd, "defiler", b["index"])
            defile_auto += 1
            time.sleep(0.6)
            continue
        if not chercher_liste:
            return None
        # le défilement automatique ne suffit pas (liste dans une fenêtre) : molette, vers le bouton
        centre_page = b["py"] + b["ph"] // 2
        molette(*zone_molette(b, e), crans=2 if b["y"] + b["h"] // 2 > centre_page else -2)
        time.sleep(0.5)
    return None

# ---------------------------------------------------------------- réglages

def charger_config():
    cfg = json.loads(json.dumps(DEFAUT))
    fichier = {}
    try:
        with open(FICHIER_CONFIG, encoding="utf-8") as f:
            fichier = json.load(f)
    except Exception:
        pass
    cfg.update(fichier)
    # Ancienne version du bot (un seul clic) -> devient la première tâche de la liste
    if "etapes" not in fichier and fichier.get("x") is not None:
        cfg["etapes"] = [{"type": "clic", "x": fichier["x"], "y": fichier["y"],
                          "nombre": fichier.get("clics", 1), "pause": fichier.get("intervalle", 0.2)}]
    for k in ("x", "y", "clics", "intervalle"):
        cfg.pop(k, None)
    return cfg


def decalage(e):
    dx, dy = e.get("dx", 0), e.get("dy", 0)
    return f" {dx:+d},{dy:+d}" if dx or dy else ""


def texte_tours(e):
    """« (tours 1 à 2) » si la tâche n'est faite qu'à certains tours de sa boucle."""
    n, d = e.get("tour_nombre", 0), e.get("tour_debut", 1)
    if not n and d <= 1:
        return ""
    if not n:
        return f"   (à partir du tour {d})"
    if n == 1:
        return f"   (tour {d} seulement)"
    return f"   (tours {d} à {d + n - 1})"


def decrire(e):
    return _decrire(e) + texte_tours(e)


def _decrire(e):
    t = e["type"]
    if t == "clic":
        fois = f" ×{e['nombre']}" if e["nombre"] > 1 else ""
        if e.get("variable"):
            return f"🖱  Clic{fois} sur [{e['variable']}]{decalage(e)}"
        return f"🖱  Clic{fois} à ({e['x']}, {e['y']})"
    if t == "texte" and e.get("par_tour"):
        v = valeurs(e)
        return f"⌨  Écrire à chaque tour : " + ", ".join(f"« {x[:15]} »" for x in v[:3]) + (f" … ({len(v)})" if len(v) > 3 else "")
    if t == "bouton" and e.get("liste"):
        v = e["liste"]
        return f"🔘  À chaque tour : " + ", ".join(f"« {x['nom'][:15]} »" for x in v[:3]) + (f" … ({len(v)})" if len(v) > 3 else "")
    if t == "texte":
        apercu = e["texte"].replace("\n", " ⏎ ")
        return f"⌨  Écrire « {apercu[:45]}{'…' if len(apercu) > 45 else ''} »"
    if t == "touche":
        return f"⏎  Touche {e['touche']}"
    if t == "attente":
        return f"⏱  Attendre {e['secondes']:g} s"
    if t == "chercher":
        n = f" (n°{e['occurrence']})" if e["occurrence"] > 1 else ""
        return f"🔍  Chercher « {e['texte']} »{n} → [{e['variable']}]"
    if t == "bouton":
        n = f" (n°{e['occurrence']})" if e["occurrence"] > 1 else ""
        quoi = ROLES.get(e.get("role"), "Élément") if e.get("role") else "Élément"
        return f"🔘  {quoi} « {e['nom']} »{n}"
    if t == "boucle":
        if e["fois"] == -1:
            return "🔁  Répéter (un tour par valeur des tâches qui changent) :"
        return "🔁  Répéter sans fin (jusqu'à l'arrêt) :" if not e["fois"] else f"🔁  Répéter {e['fois']} fois :"
    if t == "fin_boucle":
        return "⏹  Fin de la boucle"
    return t


def paires_boucles(etapes):
    """{début: fin, fin: début} pour chaque boucle bien fermée."""
    pile, paires = [], {}
    for i, e in enumerate(etapes):
        if e["type"] == "boucle":
            pile.append(i)
        elif e["type"] == "fin_boucle" and pile:
            d = pile.pop()
            paires[d], paires[i] = i, d
    return paires


def valeurs(e):
    """Les valeurs qui changent à chaque tour (boutons ou lignes de texte), [] pour une tâche fixe."""
    if e["type"] == "bouton" and e.get("liste"):
        return e["liste"]
    if e["type"] == "texte" and e.get("par_tour"):
        return [l for l in e["texte"].splitlines() if l.strip()]
    return []


def boucle_parente(etapes, i):
    """n° de la tâche « Répéter » qui contient directement la tâche i (None si hors boucle)."""
    pile = []
    for k, e in enumerate(etapes[:i]):
        if e["type"] == "boucle":
            pile.append(k)
        elif e["type"] == "fin_boucle" and pile:
            pile.pop()
    return pile[-1] if pile else None

# ---------------------------------------------------------------- fenêtre d'une tâche

class DialogueEtape(tk.Toplevel):
    TITRES = {"clic": "Clic", "texte": "Écrire du texte", "touche": "Appuyer sur une touche",
              "attente": "Attendre", "chercher": "Chercher un texte à l'écran",
              "bouton": "Cliquer sur un bouton du site", "boucle": "Boucle"}
    FIXE = "la position fixe ci-dessous"

    def __init__(self, app, etape):
        super().__init__(app.root)
        self.app = app
        self.e = dict(etape)
        self.resultat = None
        self.title(self.TITRES[self.e["type"]])
        self.transient(app.root)
        self.resizable(False, True)
        # Le contenu est dans une zone qui défile : OK / Annuler restent toujours visibles en bas,
        # même si la fenêtre est plus haute que l'écran.
        self._canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        self._defil = ttk.Scrollbar(self, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._defil.set)
        self._canvas.grid(row=0, column=0, sticky="nsew")
        self._defil.grid(row=0, column=1, sticky="ns")
        ttk.Separator(self).grid(row=1, column=0, columnspan=2, sticky="we")
        barre = ttk.Frame(self, padding=(14, 8))
        barre.grid(row=2, column=0, columnspan=2, sticky="we")
        self.rowconfigure(0, weight=1)
        f = ttk.Frame(self._canvas, padding=14)
        self._canvas.create_window(0, 0, window=f, anchor="nw")
        t = self.e["type"]
        gris = {"foreground": "#888", "justify": "left"}

        if t == "clic":
            variables = app.noms_variables()
            ttk.Label(f, text="Cliquer sur :").grid(row=0, column=0, sticky="w")
            self.v_cible = tk.StringVar(value=f"[{self.e['variable']}]" if self.e.get("variable") else self.FIXE)
            ttk.Combobox(f, textvariable=self.v_cible, values=[self.FIXE] + [f"[{v}]" for v in variables],
                         state="readonly", width=30).grid(row=0, column=1, columnspan=3, sticky="w", pady=3)
            ttk.Label(f, text="Position X :").grid(row=1, column=0, sticky="w")
            self.v_x = tk.StringVar(value="" if self.e.get("x") is None else str(self.e["x"]))
            ttk.Entry(f, textvariable=self.v_x, width=7).grid(row=1, column=1, sticky="w", pady=3)
            ttk.Label(f, text="Y :").grid(row=1, column=2, sticky="e")
            self.v_y = tk.StringVar(value="" if self.e.get("y") is None else str(self.e["y"]))
            ttk.Entry(f, textvariable=self.v_y, width=7).grid(row=1, column=3, sticky="w", padx=(4, 0))
            ttk.Button(f, text="Choisir sur l'écran…", command=self.choisir).grid(
                row=2, column=1, columnspan=3, sticky="we", pady=(2, 6))
            ttk.Label(f, text="Décalage X / Y :").grid(row=3, column=0, sticky="w")
            self.v_dx = tk.StringVar(value=str(self.e.get("dx", 0)))
            self.v_dy = tk.StringVar(value=str(self.e.get("dy", 0)))
            ttk.Spinbox(f, from_=-2000, to=2000, textvariable=self.v_dx, width=6).grid(row=3, column=1, sticky="w", pady=3)
            ttk.Spinbox(f, from_=-2000, to=2000, textvariable=self.v_dy, width=6).grid(row=3, column=3, sticky="w", padx=(4, 0))
            ttk.Label(f, text="Nombre de clics :").grid(row=4, column=0, sticky="w")
            self.v_n = tk.StringVar(value=str(self.e.get("nombre", 1)))
            ttk.Spinbox(f, from_=1, to=10000, textvariable=self.v_n, width=7).grid(row=4, column=1, columnspan=3, sticky="w", pady=3)
            ttk.Label(f, text="Pause entre clics (s) :").grid(row=5, column=0, sticky="w")
            self.v_p = tk.StringVar(value=str(self.e.get("pause", 0.2)))
            ttk.Spinbox(f, from_=0.05, to=10, increment=0.05, textvariable=self.v_p, width=7).grid(row=5, column=1, columnspan=3, sticky="w", pady=3)
            ttk.Label(f, text="[nom] = position trouvée par une tâche « Chercher » placée avant.\n"
                              "Décalage : pour cliquer à côté du texte (ex. X +200 = 200 px à droite).",
                      **gris).grid(row=6, column=0, columnspan=4, sticky="w", pady=(6, 0))
        elif t == "texte":
            ttk.Label(f, text="Texte à écrire (les retours à la ligne = touche Entrée) :").grid(row=0, column=0, sticky="w")
            self.zone = tk.Text(f, width=46, height=6, wrap="word", font=("Segoe UI", 10))
            self.zone.grid(row=1, column=0, pady=4)
            self.zone.insert("1.0", self.e.get("texte", ""))
            self.zone.focus_set()
            ttk.Label(f, text="Le texte est écrit là où se trouve le curseur :\n"
                              "mets d'abord une tâche « Clic » sur la zone de texte.", **gris).grid(row=2, column=0, sticky="w")
            self.v_par_tour = tk.BooleanVar(value=bool(self.e.get("par_tour")))
            ttk.Checkbutton(f, text="Dans une boucle : un texte différent à chaque tour\n"
                                    "(une ligne par tour : ligne 1 au tour 1, ligne 2 au tour 2…)",
                            variable=self.v_par_tour).grid(row=3, column=0, sticky="w", pady=(8, 0))
        elif t == "touche":
            ttk.Label(f, text="Touche :").grid(row=0, column=0, sticky="w")
            self.v_t = tk.StringVar(value=self.e.get("touche", "Entrée"))
            ttk.Combobox(f, textvariable=self.v_t, values=list(TOUCHES), state="readonly", width=28).grid(row=0, column=1, pady=3, padx=(6, 0))
        elif t == "attente":
            ttk.Label(f, text="Attendre (secondes) :").grid(row=0, column=0, sticky="w")
            self.v_s = tk.StringVar(value=str(self.e.get("secondes", 2)))
            ttk.Spinbox(f, from_=0.1, to=3600, increment=0.5, textvariable=self.v_s, width=8).grid(row=0, column=1, pady=3, padx=(6, 0))
        elif t == "chercher":
            ttk.Label(f, text="Texte à chercher :").grid(row=0, column=0, sticky="w")
            self.v_txt = tk.StringVar(value=self.e.get("texte", ""))
            champ = ttk.Entry(f, textvariable=self.v_txt, width=30)
            champ.grid(row=0, column=1, columnspan=2, sticky="we", pady=3)
            champ.focus_set()
            ttk.Label(f, text="Garder la position sous le nom :").grid(row=1, column=0, sticky="w")
            self.v_var = tk.StringVar(value=self.e.get("variable") or app.nouveau_nom())
            ttk.Entry(f, textvariable=self.v_var, width=18).grid(row=1, column=1, columnspan=2, sticky="w", pady=3)
            ttk.Label(f, text="S'il apparaît plusieurs fois, prendre le n° :").grid(row=2, column=0, sticky="w")
            self.v_occ = tk.StringVar(value=str(self.e.get("occurrence", 1)))
            ttk.Spinbox(f, from_=1, to=50, textvariable=self.v_occ, width=5).grid(row=2, column=1, sticky="w", pady=3)
            ttk.Label(f, text="Chercher pendant au plus (s) :").grid(row=3, column=0, sticky="w")
            self.v_del = tk.StringVar(value=str(self.e.get("delai", 10)))
            ttk.Spinbox(f, from_=0, to=600, textvariable=self.v_del, width=5).grid(row=3, column=1, sticky="w", pady=3)
            ttk.Label(f, text="S'il n'est pas trouvé :").grid(row=4, column=0, sticky="w")
            self.v_abs = tk.StringVar(value="Passer à la suite" if self.e.get("si_absent") == "continuer" else "Arrêter le bot")
            ttk.Combobox(f, textvariable=self.v_abs, values=["Arrêter le bot", "Passer à la suite"],
                         state="readonly", width=18).grid(row=4, column=1, columnspan=2, sticky="w", pady=3)
            ttk.Button(f, text="🔍 Tester le scanner…", command=self.tester_scanner).grid(
                row=5, column=0, columnspan=2, sticky="we", pady=(8, 2))
            ttk.Button(f, text="📄 Voir le texte lu", command=self.voir_texte_lu).grid(
                row=5, column=2, sticky="we", pady=(8, 2), padx=(4, 0))
            self.v_res = tk.StringVar()
            ttk.Label(f, textvariable=self.v_res, foreground="#0a6", justify="left").grid(row=6, column=0, columnspan=3, sticky="w")
            ttk.Label(f, text="Les ordres « n° » vont de haut en bas, puis de gauche à droite.\n"
                              "Majuscules, accents, espaces et ponctuation ne comptent pas.", **gris).grid(row=7, column=0, columnspan=3, sticky="w", pady=(4, 0))
        elif t == "bouton":
            ttk.Button(f, text="📋 Lister les boutons de la page Chrome…", command=self.lister).grid(
                row=0, column=0, columnspan=3, sticky="we")
            ttk.Label(f, text="Filtrer :").grid(row=1, column=0, sticky="w", pady=(6, 0))
            self.v_filtre = tk.StringVar()
            self.v_filtre.trace_add("write", lambda *_: self.remplir())
            ttk.Entry(f, textvariable=self.v_filtre).grid(row=1, column=1, columnspan=2, sticky="we", pady=(6, 0))
            cadre = ttk.Frame(f)
            cadre.grid(row=2, column=0, columnspan=3, sticky="we", pady=4)
            # extended : cliquer-glisser, Maj+clic ou Ctrl+clic pour en choisir plusieurs
            self.boite = tk.Listbox(cadre, width=62, height=12, activestyle="none", font=("Segoe UI", 9),
                                    selectmode="extended", exportselection=False)
            barre = ttk.Scrollbar(cadre, orient="vertical", command=self.boite.yview)
            self.boite.configure(yscrollcommand=barre.set)
            self.boite.pack(side="left", fill="both")
            barre.pack(side="left", fill="y")
            self.boite.bind("<<ListboxSelect>>", lambda _: self.choisi())
            self.boite.bind("<Double-1>", lambda _: self.valider())
            self.boutons, self.affiches, self.multi = [], [], []
            self.boite.insert("end", "  Clique sur « Lister les boutons » avec ta page ouverte dans Chrome.")

            ttk.Label(f, text="Nom du bouton :").grid(row=3, column=0, sticky="w")
            self.v_nom = tk.StringVar(value=self.e.get("nom", ""))
            self.champs_un = [ttk.Entry(f, textvariable=self.v_nom, width=40)]
            self.champs_un[0].grid(row=3, column=1, columnspan=2, sticky="we", pady=3)
            ttk.Label(f, text="Type :").grid(row=4, column=0, sticky="w")
            self.v_role = tk.StringVar(value=ROLES.get(self.e.get("role"), TOUS_TYPES))
            self.champs_un.append(ttk.Combobox(f, textvariable=self.v_role, values=[TOUS_TYPES] + sorted(set(ROLES.values())),
                                               state="readonly", width=20))
            self.champs_un[1].grid(row=4, column=1, sticky="w", pady=3)
            ttk.Label(f, text="S'il y en a plusieurs, prendre le n° :").grid(row=5, column=0, sticky="w")
            self.v_occ = tk.StringVar(value=str(self.e.get("occurrence", 1)))
            self.champs_un.append(ttk.Spinbox(f, from_=1, to=50, textvariable=self.v_occ, width=5))
            self.champs_un[2].grid(row=5, column=1, sticky="w", pady=3)
            ttk.Label(f, text="Chercher pendant au plus (s) :").grid(row=6, column=0, sticky="w")
            self.v_del = tk.StringVar(value=str(self.e.get("delai", 10)))
            ttk.Spinbox(f, from_=0, to=600, textvariable=self.v_del, width=5).grid(row=6, column=1, sticky="w", pady=3)
            ttk.Label(f, text="S'il n'est pas trouvé :").grid(row=7, column=0, sticky="w")
            self.v_abs = tk.StringVar(value="Passer à la suite" if self.e.get("si_absent") == "continuer" else "Arrêter le bot")
            ttk.Combobox(f, textvariable=self.v_abs, values=["Arrêter le bot", "Passer à la suite"],
                         state="readonly", width=18).grid(row=7, column=1, sticky="w", pady=3)
            self.v_res = tk.StringVar()
            ttk.Label(f, textvariable=self.v_res, foreground="#0a6", justify="left").grid(row=8, column=0, columnspan=3, sticky="w")
            ttk.Label(f, text="Pour en prendre plusieurs : clique et glisse dans la liste (ou Ctrl+clic).\n"
                              "Le bot retrouve chaque bouton par son nom, même s'il a bougé,\n"
                              "et fait défiler la page s'il est plus bas.", **gris).grid(row=9, column=0, columnspan=3, sticky="w", pady=(4, 0))
            mp = ttk.LabelFrame(f, text=" Si plusieurs boutons sont sélectionnés ", padding=(10, 4))
            mp.grid(row=10, column=0, columnspan=3, sticky="we", pady=(8, 0))
            self.v_mode_multi = tk.StringVar(value="tour" if self.e.get("liste") else "suite")
            ttk.Radiobutton(mp, text="Une tâche par bouton, à la suite", value="suite",
                            variable=self.v_mode_multi).pack(anchor="w")
            ttk.Radiobutton(mp, text="Une seule tâche qui change à chaque tour de boucle\n"
                                     "(1er bouton au tour 1, 2e au tour 2…)", value="tour",
                            variable=self.v_mode_multi).pack(anchor="w")
            # -- bouton pas à l'écran (liste qui défile, cartes chargées en descendant…)
            dl = ttk.LabelFrame(f, text=" Si le bouton n'est pas à l'écran ", padding=(10, 4))
            dl.grid(row=11, column=0, columnspan=3, sticky="we", pady=(8, 0))
            self.v_defiler = tk.BooleanVar(value=self.e.get("defiler_liste", True))
            ttk.Checkbutton(dl, text="Faire défiler la liste (molette) pour le chercher",
                            variable=self.v_defiler).grid(row=0, column=0, columnspan=2, sticky="w")
            self.zone_mol = (self.e.get("zone_x"), self.e.get("zone_y"))
            self.v_zone = tk.StringVar()
            ttk.Label(dl, text="Où tourner la molette :").grid(row=1, column=0, sticky="w", pady=(2, 0))
            zl = ttk.Frame(dl)
            zl.grid(row=1, column=1, sticky="w", pady=(2, 0))
            ttk.Label(zl, textvariable=self.v_zone, width=18).pack(side="left")
            ttk.Button(zl, text="Choisir…", command=self.choisir_zone).pack(side="left", padx=(4, 0))
            ttk.Button(zl, text="Auto", width=5, command=lambda: self.poser_zone(None)).pack(side="left", padx=(4, 0))
            self.poser_zone(self.zone_mol if self.zone_mol[0] is not None else None)
            ttk.Label(dl, text="Auto = sur le bouton, ou au milieu de la page. Choisis un point DANS la liste\n"
                               "si le bot fait défiler la mauvaise partie de la page.",
                      **gris).grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 0))
            if self.e.get("liste"):
                self.v_res.set(f"Change à chaque tour ({len(self.e['liste'])} boutons) : "
                               + ", ".join(f"« {x['nom'][:15]} »" for x in self.e["liste"][:4])
                               + ("…" if len(self.e["liste"]) > 4 else "")
                               + "\nPour changer la liste : liste les boutons et sélectionne-les à nouveau.")
        elif t == "boucle":
            ttk.Label(f, text="Répéter les tâches de la boucle :").grid(row=0, column=0, columnspan=3, sticky="w")
            fois = self.e.get("fois", 3)
            self.v_fois = tk.StringVar(value=str(fois if fois > 0 else 3))
            self.v_mode = tk.StringVar(value={0: "infini", -1: "auto"}.get(fois, "n"))
            ligne_n = ttk.Frame(f)
            ligne_n.grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))
            ttk.Radiobutton(ligne_n, value="n", variable=self.v_mode, command=lambda: basculer_mode()).pack(side="left")
            self.spin_fois = ttk.Spinbox(ligne_n, from_=1, to=100000, textvariable=self.v_fois, width=7)
            self.spin_fois.pack(side="left")
            ttk.Label(ligne_n, text="fois").pack(side="left", padx=(4, 0))
            ttk.Radiobutton(f, text="Un tour par valeur des tâches qui changent à chaque tour\n"
                                    "(ex. 3 dates sélectionnées = 3 tours)", value="auto", variable=self.v_mode,
                            command=lambda: basculer_mode()).grid(row=2, column=0, columnspan=3, sticky="w", pady=(2, 0))
            ttk.Radiobutton(f, text="Sans fin (jusqu'à ce que j'arrête le bot)", value="infini", variable=self.v_mode,
                            command=lambda: basculer_mode()).grid(row=3, column=0, columnspan=3, sticky="w", pady=(2, 0))

            def basculer_mode():
                self.spin_fois.configure(state="normal" if self.v_mode.get() == "n" else "disabled")
            basculer_mode()
            ttk.Label(f, text="Les tâches entre « Répéter » et « Fin de la boucle » sont répétées.\n"
                              "Utilise ▲ / ▼ pour faire entrer ou sortir des tâches de la boucle.\n"
                              "Pour arrêter une boucle sans fin : souris dans un coin de l'écran.",
                      **gris).grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 0))

        # -- dans une boucle : ne faire la tâche qu'à certains tours
        tb = ttk.LabelFrame(f, text=" Dans une boucle ", padding=(10, 4))
        tb.grid(row=13, column=0, columnspan=4, sticky="we", pady=(12, 0))
        self.v_certains = tk.BooleanVar(value=bool(self.e.get("tour_nombre", 0)) or self.e.get("tour_debut", 1) > 1)
        self.v_tdeb = tk.StringVar(value=str(self.e.get("tour_debut", 1)))
        self.v_tnb = tk.StringVar(value=str(self.e.get("tour_nombre") or 1))
        ligne = ttk.Frame(tb)
        ligne.grid(row=1, column=0, sticky="w", pady=(2, 0))
        ttk.Label(ligne, text="à partir du tour").pack(side="left")
        s1 = ttk.Spinbox(ligne, from_=1, to=100000, textvariable=self.v_tdeb, width=5)
        s1.pack(side="left", padx=4)
        ttk.Label(ligne, text=", nombre de fois :").pack(side="left")
        s2 = ttk.Spinbox(ligne, from_=1, to=100000, textvariable=self.v_tnb, width=5)
        s2.pack(side="left", padx=4)

        def basculer_tours():
            for s in (s1, s2):
                s.configure(state="normal" if self.v_certains.get() else "disabled")
        ttk.Checkbutton(tb, text="Faire cette tâche seulement à certains tours de la boucle",
                        variable=self.v_certains, command=basculer_tours).grid(row=0, column=0, sticky="w")
        basculer_tours()

        ttk.Button(barre, text="Annuler", command=self.destroy).pack(side="right")
        ttk.Button(barre, text="OK", command=self.valider).pack(side="right", padx=(0, 6))
        ttk.Label(barre, text="Entrée = OK", foreground="#888").pack(side="left")
        self.bind("<Escape>", lambda _: self.destroy())
        # Entrée valide (sauf dans une zone de texte, où elle sert à aller à la ligne)
        self.bind("<Return>", lambda ev: None if isinstance(ev.widget, tk.Text) else self.valider())
        self.bind("<MouseWheel>", self._molette)
        self._ajuster_hauteur(f, barre)

        self.grab_set()
        self.wait_window()

    def _ajuster_hauteur(self, f, barre):
        """Hauteur de la fenêtre = son contenu, mais jamais plus que l'écran (le reste défile)."""
        self.update_idletasks()
        w, h = f.winfo_reqwidth(), f.winfo_reqheight()
        maxi = self.winfo_screenheight() - barre.winfo_reqheight() - 140  # place pour la barre des tâches
        self._canvas.configure(width=w, height=min(h, maxi), scrollregion=(0, 0, w, h))
        if h <= maxi:
            self._defil.grid_remove()
        self.update_idletasks()
        if self.winfo_rooty() + self.winfo_reqheight() > self.winfo_screenheight() - 60:
            self.geometry(f"+{max(0, self.winfo_rootx())}+10")

    def _molette(self, ev):
        if isinstance(ev.widget, (tk.Listbox, tk.Text)) or not self._defil.winfo_ismapped():
            return  # la liste des boutons a sa propre molette
        self._canvas.yview_scroll(-1 if ev.delta > 0 else 1, "units")

    def choisir(self):
        def recu(pos):
            self.grab_set()
            if pos:
                self.v_x.set(str(pos[0]))
                self.v_y.set(str(pos[1]))
                self.v_cible.set(self.FIXE)
        self.grab_release()
        self.app.compte_a_rebours(lambda: self.app.voile_position(recu, (self,)), (self,))

    def tester_scanner(self):
        texte = self.v_txt.get().strip()
        if not texte:
            self.v_res.set("Écris d'abord le texte à chercher.")
            return

        def scanner_puis_montrer():
            try:
                trouves = scanner(texte)
                erreur = None
            except Exception as ex:
                trouves, erreur = [], str(ex)
            self.app.root.deiconify()
            self.deiconify()
            self.lift()
            self.grab_set()
            if erreur:
                self.v_res.set(f"Erreur : {erreur}")
            elif not trouves:
                self.v_res.set(f"« {texte} » n'a pas été trouvé à l'écran.\n"
                               "Clique sur « Voir le texte lu » pour voir ce que le scanner a lu.")
            else:
                liste = ", ".join(f"n°{i + 1} ({x}, {y})" for i, (x, y) in enumerate(trouves[:6]))
                self.v_res.set(f"Trouvé {len(trouves)} fois : {liste}\n(les points rouges montrent où)")
                self.app.montrer_reperes(trouves)
        self.grab_release()
        self.v_res.set("")
        self.app.compte_a_rebours(scanner_puis_montrer, (self,))

    # -- liste des boutons de la page
    def lister(self):
        def lire_page():
            hwnd = fenetre_chrome()
            erreur = None
            try:
                self.boutons = lister_boutons(hwnd) if hwnd else []
            except Exception as ex:
                self.boutons, erreur = [], str(ex)
            self.app.root.deiconify()
            self.deiconify()
            self.lift()
            self.grab_set()
            if erreur:
                self.v_res.set(f"Erreur : {erreur}")
            elif not hwnd:
                self.v_res.set("Aucune fenêtre Chrome trouvée.")
            elif not self.boutons:
                self.v_res.set("Aucun bouton lu. Attends que la page soit chargée et réessaie.")
            else:
                self.v_res.set(f"{len(self.boutons)} éléments trouvés. Choisis le bon dans la liste.")
            self.remplir()
        self.grab_release()
        self.v_res.set("")
        self.app.compte_a_rebours(lire_page, (self,))

    def remplir(self):
        if not hasattr(self, "boite") or not self.boutons:
            return
        filtre = lettres(self.v_filtre.get())
        self.affiches = [b for b in self.boutons if filtre in lettres(b["nom"])]
        self.boite.delete(0, "end")
        for b in self.affiches:
            nom = b["nom"] if len(b["nom"]) <= 70 else b["nom"][:70] + "…"
            plus_bas = "   (plus bas dans la page)" if b["cache"] else ""
            self.boite.insert("end", f"  {ROLES.get(b['role'], b['role'])} — {nom}{plus_bas}")

    def poser_zone(self, pos):
        self.zone_mol = pos if pos else (None, None)
        self.v_zone.set("auto" if not pos else f"({pos[0]}, {pos[1]})")

    def choisir_zone(self):
        def recu(pos):
            self.grab_set()
            if pos:
                self.poser_zone(pos)
        self.grab_release()
        self.app.compte_a_rebours(lambda: self.app.voile_position(recu, (self,)), (self,))

    def numero(self, b):
        """n° de ce bouton parmi ceux qui portent le même nom (et type)."""
        meme = correspondances(self.boutons, b["nom"], b["role"])
        return next((k + 1 for k, m in enumerate(meme) if m["index"] == b["index"]), 1), len(meme)

    def choisi(self):
        s = self.boite.curselection()
        if not s or not self.affiches:
            return
        self.multi = [self.affiches[k] for k in s]
        if len(self.multi) > 1:
            for w in self.champs_un:
                w.configure(state="disabled")
            noms = ", ".join(f"« {b['nom'][:20]} »" for b in self.multi[:4]) + (" …" if len(self.multi) > 4 else "")
            self.v_res.set(f"{len(self.multi)} boutons sélectionnés : {noms}\n"
                           "Choisis en bas : à la suite, ou un bouton différent à chaque tour.")
            return
        self.champs_un[0].configure(state="normal")
        self.champs_un[1].configure(state="readonly")
        self.champs_un[2].configure(state="normal")
        b = self.multi[0]
        self.v_nom.set(b["nom"])
        self.v_role.set(ROLES.get(b["role"], TOUS_TYPES))
        n, total = self.numero(b)
        self.v_occ.set(str(n))
        if total > 1:
            self.v_res.set(f"Il y a {total} « {b['nom'][:30]} » sur la page : c'est le n°{n}.")
        else:
            self.v_res.set("")

    def voir_texte_lu(self):
        if os.path.exists(TEXTE_LU):
            os.startfile(TEXTE_LU)
        else:
            self.v_res.set("Lance d'abord « Tester le scanner ».")

    def valider(self):
        t = self.e["type"]
        try:
            if self.v_certains.get():
                tours = dict(tour_debut=max(1, int(self.v_tdeb.get())), tour_nombre=max(1, int(self.v_tnb.get())))
            else:
                tours = dict(tour_debut=1, tour_nombre=0)
            self.e.update(tours)
            if t == "clic":
                cible = self.v_cible.get()
                variable = None if cible == self.FIXE else cible.strip("[]")
                self.e.update(variable=variable, dx=int(self.v_dx.get() or 0), dy=int(self.v_dy.get() or 0),
                              nombre=max(1, int(self.v_n.get())), pause=max(0.0, float(self.v_p.get().replace(",", "."))))
                if variable is None:
                    self.e.update(x=int(self.v_x.get()), y=int(self.v_y.get()))
                else:
                    self.e.update(x=int(self.v_x.get()) if self.v_x.get().strip() else None,
                                  y=int(self.v_y.get()) if self.v_y.get().strip() else None)
            elif t == "texte":
                self.e["texte"] = self.zone.get("1.0", "end-1c")
                self.e["par_tour"] = self.v_par_tour.get()
                if not self.e["texte"] or (self.e["par_tour"] and not valeurs(self.e)):
                    raise ValueError
            elif t == "touche":
                self.e["touche"] = self.v_t.get()
            elif t == "attente":
                self.e["secondes"] = max(0.1, float(self.v_s.get().replace(",", ".")))
            elif t == "chercher":
                nom = "".join(self.v_var.get().split())
                if not self.v_txt.get().strip() or not nom:
                    raise ValueError
                self.e.update(texte=self.v_txt.get().strip(), variable=nom, occurrence=max(1, int(self.v_occ.get())),
                              delai=max(0.0, float(self.v_del.get().replace(",", "."))),
                              si_absent="continuer" if self.v_abs.get() == "Passer à la suite" else "arreter")
            elif t == "bouton":
                commun = dict(delai=max(0.0, float(self.v_del.get().replace(",", "."))),
                              si_absent="continuer" if self.v_abs.get() == "Passer à la suite" else "arreter",
                              defiler_liste=self.v_defiler.get(), zone_x=self.zone_mol[0], zone_y=self.zone_mol[1])
                if len(self.multi) > 1:
                    choix = [dict(nom=b["nom"], role=b["role"], occurrence=self.numero(b)[0]) for b in self.multi]
                    if self.v_mode_multi.get() == "tour":  # une seule tâche, un bouton différent à chaque tour
                        self.e.update(liste=choix, nom=choix[0]["nom"], role=choix[0]["role"],
                                      occurrence=choix[0]["occurrence"], **commun)
                        self.resultat = self.e
                    else:  # une tâche par bouton, à la suite
                        self.resultat = [dict(type="bouton", **c, **commun, **tours) for c in choix]
                    self.destroy()
                    return
                if self.e.get("liste") and not self.multi:  # liste gardée telle quelle
                    self.e.update(commun)
                else:
                    if not lettres(self.v_nom.get()):
                        raise ValueError
                    role = next((k for k, v in ROLES.items() if v == self.v_role.get()), None)
                    self.e.pop("liste", None)
                    self.e.update(nom=self.v_nom.get().strip(), role=role, occurrence=max(1, int(self.v_occ.get())), **commun)
            elif t == "boucle":
                mode = self.v_mode.get()
                self.e["fois"] = 0 if mode == "infini" else -1 if mode == "auto" else max(1, int(self.v_fois.get()))
        except ValueError:
            messagebox.showerror("Bot clic", "Un champ est vide ou n'est pas un nombre valide.", parent=self)
            return
        self.resultat = self.e
        self.destroy()

# ---------------------------------------------------------------- fenêtre principale

class App:
    def __init__(self, root):
        self.root = root
        self.cfg = charger_config()
        self.deja_lance = None  # date du dernier lancement automatique
        self.en_cours = False
        self.actif = False
        self.positions = {}  # positions trouvées par les tâches « Chercher »

        root.title("Bot clic")
        root.resizable(False, False)
        f = ttk.Frame(root, padding=16)
        f.grid()

        # -- quand et où
        ttk.Label(f, text="Site à ouvrir :").grid(row=0, column=0, sticky="w")
        self.v_url = tk.StringVar(value=self.cfg["url"])
        ttk.Entry(f, textvariable=self.v_url, width=46).grid(row=0, column=1, columnspan=3, sticky="we", pady=3)
        ttk.Button(f, text="Ouvrir", width=8, command=lambda: self.v_url.get().strip() and self.ouvrir_site(self.v_url.get().strip())).grid(row=0, column=4, padx=(6, 0))

        ttk.Label(f, text="Heure de lancement :").grid(row=1, column=0, sticky="w")
        self.v_h = tk.StringVar(value=f"{self.cfg['heure']:02d}")
        self.v_m = tk.StringVar(value=f"{self.cfg['minute']:02d}")
        ttk.Combobox(f, textvariable=self.v_h, values=[f"{i:02d}" for i in range(24)], width=4,
                     state="readonly").grid(row=1, column=1, sticky="w", pady=3)
        ttk.Combobox(f, textvariable=self.v_m, values=[f"{i:02d}" for i in range(60)], width=4,
                     state="readonly").grid(row=1, column=2, sticky="w")
        self.v_jours = tk.BooleanVar(value=self.cfg["tous_les_jours"])
        ttk.Checkbutton(f, text="Tous les jours", variable=self.v_jours).grid(row=1, column=3, sticky="w")

        ttk.Label(f, text="Attente chargement (s) :").grid(row=2, column=0, sticky="w")
        self.v_att = tk.StringVar(value=str(self.cfg["attente"]))
        ttk.Spinbox(f, from_=0, to=60, textvariable=self.v_att, width=5).grid(row=2, column=1, columnspan=2, sticky="w", pady=3)

        # -- liste des tâches
        ttk.Label(f, text="Liste des tâches (exécutées dans l'ordre) :", font=("Segoe UI", 10, "bold")).grid(
            row=3, column=0, columnspan=5, sticky="w", pady=(12, 4))
        self.liste = ttk.Treeview(f, columns=("n", "action"), show="headings", height=13, selectmode="extended")
        self.liste.heading("n", text="#")
        self.liste.heading("action", text="Action")
        self.liste.column("n", width=34, anchor="center", stretch=False)
        self.liste.column("action", width=380)
        self.liste.grid(row=4, column=0, columnspan=4, sticky="nsew")
        self.liste.bind("<Double-1>", lambda _: self.modifier())
        self.liste.bind("<Delete>", lambda _: self.supprimer())
        # cliquer-glisser dans la liste pour sélectionner plusieurs tâches
        self.liste.bind("<ButtonPress-1>", self.glisser_debut, add="+")
        self.liste.bind("<B1-Motion>", self.glisser)
        self.liste.tag_configure("boucle", foreground="#7a3db8")

        c = ttk.Frame(f)
        c.grid(row=4, column=4, sticky="n", padx=(6, 0))
        for txt, cmd in (("+ Bouton", lambda: self.ajouter("bouton")),
                         ("+ Chercher", lambda: self.ajouter("chercher")),
                         ("+ Clic", lambda: self.ajouter("clic")),
                         ("+ Texte", lambda: self.ajouter("texte")),
                         ("+ Touche", lambda: self.ajouter("touche")),
                         ("+ Attente", lambda: self.ajouter("attente")),
                         ("+ Boucle", self.ajouter_boucle)):
            ttk.Button(c, text=txt, width=11, command=cmd).pack(fill="x", pady=1)
        ttk.Separator(c).pack(fill="x", pady=5)
        for txt, cmd in (("Modifier", self.modifier), ("Supprimer", self.supprimer),
                         ("▲ Monter", lambda: self.deplacer(-1)), ("▼ Descendre", lambda: self.deplacer(1))):
            ttk.Button(c, text=txt, width=11, command=cmd).pack(fill="x", pady=1)

        # -- surveillance : message d'attente du site -> pause
        surv = self.cfg.get("surveillance") or {}
        sv = ttk.LabelFrame(f, text=" ⏸ Si le site affiche un message d'attente ", padding=(10, 4))
        sv.grid(row=5, column=0, columnspan=5, sticky="we", pady=(10, 0))
        self.v_surv = tk.BooleanVar(value=surv.get("actif", True))
        ttk.Checkbutton(sv, text="Mettre le bot en pause tant que la page affiche un texte contenant :",
                        variable=self.v_surv).grid(row=0, column=0, columnspan=4, sticky="w")
        self.v_phrases = tk.StringVar(value=" ; ".join(surv.get("phrases") or PHRASES_ATTENTE))
        ttk.Entry(sv, textvariable=self.v_phrases, width=70).grid(row=1, column=0, columnspan=4, sticky="we", pady=3)
        ttk.Label(sv, text="Reprendre").grid(row=2, column=0, sticky="w")
        self.v_pause = tk.StringVar(value=str(surv.get("pause", 5)))
        ttk.Spinbox(sv, from_=3, to=600, textvariable=self.v_pause, width=5).grid(row=2, column=1, sticky="w", padx=4)
        ttk.Label(sv, text="s après la disparition du message").grid(row=2, column=2, sticky="w")
        ttk.Button(sv, text="Tester sur la page…", command=self.tester_surveillance).grid(row=2, column=3, sticky="e")
        ttk.Label(sv, text="Phrases séparées par « ; ». Majuscules et accents ne comptent pas.\n"
                           "« Tester » montre si le message est détecté, et tous les textes lus sur la page.",
                  foreground="#888", justify="left").grid(row=3, column=0, columnspan=4, sticky="w")
        sv.columnconfigure(2, weight=1)

        # -- lancement
        b = ttk.Frame(f)
        b.grid(row=6, column=0, columnspan=5, pady=(12, 4), sticky="we")
        self.btn_actif = ttk.Button(b, text="▶ Activer le bot", command=self.basculer)
        self.btn_actif.pack(side="left", expand=True, fill="x", padx=(0, 4))
        ttk.Button(b, text="Tester maintenant", command=self.lancer).pack(side="left", expand=True, fill="x", padx=(4, 0))

        self.v_statut = tk.StringVar(value="Bot en pause.")
        ttk.Label(f, textvariable=self.v_statut, foreground="#555").grid(row=7, column=0, columnspan=5, sticky="w")
        ttk.Label(f, text="Astuce : la fenêtre doit rester ouverte (tu peux la réduire).\n"
                          "Pendant l'exécution, mets la souris dans un coin de l'écran pour arrêter.",
                  foreground="#888", justify="left").grid(row=8, column=0, columnspan=5, sticky="w", pady=(8, 0))

        self.rafraichir()
        self.tic()

    # ---- réglages
    def lire(self):
        try:
            self.cfg.update(
                url=self.v_url.get().strip(),
                heure=int(self.v_h.get()),
                minute=int(self.v_m.get()),
                attente=max(0.0, float(self.v_att.get().replace(",", "."))),
                tous_les_jours=self.v_jours.get(),
            )
            phrases = [p.strip() for p in self.v_phrases.get().split(";") if p.strip()]
            self.cfg["surveillance"] = {"actif": self.v_surv.get(),
                                        "phrases": None if phrases == PHRASES_ATTENTE else phrases,
                                        "pause": max(3.0, float(self.v_pause.get().replace(",", ".")))}
        except ValueError:
            messagebox.showerror("Bot clic", "« Attente chargement » ou la durée de pause n'est pas un nombre valide.")
            return False
        self.sauver()
        return True

    def sauver(self):
        with open(FICHIER_CONFIG, "w", encoding="utf-8") as fh:
            json.dump(self.cfg, fh, indent=2, ensure_ascii=False)

    def noms_variables(self):
        noms = []
        for e in self.cfg["etapes"]:
            if e["type"] == "chercher" and e["variable"] not in noms:
                noms.append(e["variable"])
        return noms

    def nouveau_nom(self):
        k = 1
        while f"position{k}" in self.noms_variables():
            k += 1
        return f"position{k}"

    # ---- liste
    def rafraichir(self, choisir=None, jusqua=None):
        self.liste.delete(*self.liste.get_children())
        niveau = 0
        for i, e in enumerate(self.cfg["etapes"]):
            if e["type"] == "fin_boucle":
                niveau = max(0, niveau - 1)
            retrait = "      " * niveau  # les tâches dans une boucle sont décalées
            tags = ("boucle",) if e["type"] in ("boucle", "fin_boucle") else ()
            self.liste.insert("", "end", iid=str(i), values=(i + 1, retrait + decrire(e)), tags=tags)
            if e["type"] == "boucle":
                niveau += 1
        n = len(self.cfg["etapes"])
        if choisir is not None and 0 <= choisir < n:
            fin = choisir if jusqua is None else min(jusqua, n - 1)
            self.liste.selection_set([str(k) for k in range(choisir, fin + 1)])
            self.liste.see(str(choisir))

    def selection(self):
        s = self.liste.selection()
        return int(s[0]) if s else None

    def selections(self):
        return sorted(int(s) for s in self.liste.selection())

    def glisser_debut(self, ev):
        ligne = self.liste.identify_row(ev.y)
        self._ancre = ligne or None

    def glisser(self, ev):
        ligne = self.liste.identify_row(ev.y)
        if getattr(self, "_ancre", None) and ligne:
            a, b = sorted((int(self._ancre), int(ligne)))
            self.liste.selection_set([str(k) for k in range(a, b + 1)])

    def inserer(self, nouvelles):
        """Ajoute des tâches juste après la sélection (ou à la fin)."""
        s = self.selections()
        i = len(self.cfg["etapes"]) if not s else s[-1] + 1
        self.cfg["etapes"][i:i] = nouvelles
        self.sauver()
        self.rafraichir(i, i + len(nouvelles) - 1)

    def ajouter(self, type_):
        modele = {"type": type_}
        if type_ == "clic":
            noms = self.noms_variables()
            if noms:  # par défaut : cliquer sur la dernière position cherchée
                modele["variable"] = noms[-1]
        d = DialogueEtape(self, modele)
        if d.resultat:
            self.inserer(d.resultat if isinstance(d.resultat, list) else [d.resultat])

    def ajouter_boucle(self):
        """Entoure les tâches sélectionnées d'une boucle (ou ajoute une boucle vide)."""
        s = self.selections()
        etapes = self.cfg["etapes"]
        # si une tâche sélectionnée change à chaque tour : par défaut, un tour par valeur
        auto = any(valeurs(etapes[k]) for k in s)
        d = DialogueEtape(self, {"type": "boucle", "fois": -1 if auto else 3})
        if not d.resultat:
            return
        if s:
            debut, fin = s[0], s[-1]
            etapes.insert(fin + 1, {"type": "fin_boucle"})
            etapes.insert(debut, d.resultat)
            self.sauver()
            self.rafraichir(debut, fin + 2)
        else:
            self.inserer([d.resultat, {"type": "fin_boucle"}])

    def modifier(self):
        i = self.selection()
        if i is None:
            return
        etapes = self.cfg["etapes"]
        if etapes[i]["type"] == "fin_boucle":  # modifier la fin = modifier le début de la boucle
            i = paires_boucles(etapes).get(i, i)
            if etapes[i]["type"] == "fin_boucle":
                return
        d = DialogueEtape(self, etapes[i])
        if d.resultat:
            etapes[i:i + 1] = d.resultat if isinstance(d.resultat, list) else [d.resultat]
            self.sauver()
            self.rafraichir(i)

    def supprimer(self):
        s = set(self.selections())
        if not s:
            return
        paires = paires_boucles(self.cfg["etapes"])
        s |= {paires[k] for k in list(s) if k in paires}  # début et fin d'une boucle partent ensemble
        self.cfg["etapes"] = [e for k, e in enumerate(self.cfg["etapes"]) if k not in s]
        self.sauver()
        self.rafraichir(min(min(s), len(self.cfg["etapes"]) - 1))

    def deplacer(self, sens):
        i = self.selection()
        if i is None or not 0 <= i + sens < len(self.cfg["etapes"]):
            return
        e = self.cfg["etapes"]
        e[i], e[i + sens] = e[i + sens], e[i]
        self.sauver()
        self.rafraichir(i + sens)

    # ---- outils écran
    def compte_a_rebours(self, ensuite, cacher=()):
        """Cache les fenêtres du bot, laisse 3 s pour afficher la bonne fenêtre, puis lance `ensuite`."""
        for w in cacher:
            w.withdraw()
        self.root.withdraw()
        bandeau = tk.Toplevel(self.root)
        bandeau.overrideredirect(True)
        bandeau.attributes("-topmost", True)
        bandeau.geometry(f"+{user32.GetSystemMetrics(0) // 2 - 150}+30")
        lbl = tk.Label(bandeau, bg="#e11d2e", fg="white", font=("Segoe UI", 14, "bold"), padx=20, pady=10)
        lbl.pack()

        def decompte(n):
            if n == 0:
                bandeau.destroy()
                self.root.after(150, ensuite)  # le bandeau a disparu avant la capture
                return
            lbl.config(text=f"Affiche la bonne fenêtre… {n}")
            self.root.after(1000, lambda: decompte(n - 1))
        decompte(3)

    def voile_position(self, callback, cacher=()):
        voile = tk.Toplevel(self.root)
        voile.attributes("-fullscreen", True)
        voile.attributes("-topmost", True)
        voile.attributes("-alpha", 0.35)
        voile.configure(bg="black", cursor="crosshair")
        tk.Label(voile, text="Clique à l'endroit voulu  (Échap pour annuler)",
                 bg="black", fg="white", font=("Segoe UI", 20, "bold")).pack(pady=40)

        def fini(pos):
            voile.destroy()
            self.root.deiconify()
            for w in cacher:
                w.deiconify()
                w.lift()
            callback(pos)

        voile.bind("<Button-1>", lambda _: fini(position_souris()))
        voile.bind("<Escape>", lambda _: fini(None))
        voile.focus_force()

    def montrer_reperes(self, points, duree=2500):
        for n, (x, y) in enumerate(points[:20], 1):
            r = tk.Toplevel(self.root)
            r.overrideredirect(True)
            r.attributes("-topmost", True)
            r.geometry(f"26x26+{x - 13}+{y - 13}")
            tk.Label(r, text=str(n), bg="#e11d2e", fg="white", font=("Segoe UI", 9, "bold")).pack(fill="both", expand=True)
            r.after(duree, r.destroy)

    # ---- exécution
    def basculer(self):
        if not self.actif:
            if not self.lire():
                return
            if not self.cfg["etapes"]:
                messagebox.showwarning("Bot clic", "Ajoute d'abord au moins une tâche.")
                return
        self.actif = not self.actif
        self.btn_actif.config(text="⏸ Mettre en pause" if self.actif else "▶ Activer le bot")
        self.tic()

    def lancer(self):
        if self.en_cours or not self.lire():
            return
        if not self.cfg["etapes"]:
            messagebox.showwarning("Bot clic", "Ajoute d'abord au moins une tâche.")
            return
        etapes = self.cfg["etapes"]
        paires = paires_boucles(etapes)
        orphelines = [k + 1 for k, e in enumerate(etapes) if e["type"] in ("boucle", "fin_boucle") and k not in paires]
        if orphelines:
            messagebox.showwarning("Bot clic", "Boucle mal fermée (tâche n°" + ", ".join(map(str, orphelines)) + ").\n"
                                   "Chaque « Répéter » doit avoir sa « Fin de la boucle » en dessous.")
            return
        self.en_cours = True
        self._alerte = None
        self.surveiller()
        self.positions = {}
        self.tours = {}  # n° de tâche « Répéter » -> tour en cours
        self.fois = {}   # n° de tâche « Répéter » -> nombre de tours (0 = sans fin)
        self.root.iconify()
        if self.cfg["url"]:
            self.v_statut.set("Ouverture du site…")
            self.ouvrir_site(self.cfg["url"])
            delai = int(self.cfg["attente"] * 1000)
        else:
            delai = 1000
        self.root.after(delai, lambda: self.executer(0, 0))

    def ouvrir_site(self, url):
        """Ouvre le site dans LA fenêtre Chrome du bot (toujours la même) ; en crée une seulement si besoin."""
        h = self.cfg.get("fenetre")
        if h and est_chrome(h) and mettre_devant(h):
            time.sleep(0.3)
            appuyer([0x11, 0x4C])  # Ctrl+L : barre d'adresse
            time.sleep(0.15)
            taper(url)
            appuyer([0x0D])
            return
        avant = set(fenetres_chrome())
        ouvrir_navigateur(url)

        def reperer(essais):  # on retient la nouvelle fenêtre pour la réutiliser la prochaine fois
            nouvelles = [w for w in fenetres_chrome() if w not in avant]
            if nouvelles:
                self.cfg["fenetre"] = nouvelles[0]
                self.sauver()
            elif essais > 0:
                self.root.after(300, lambda: reperer(essais - 1))
        reperer(20)

    def executer(self, i, rep):
        etapes = self.cfg["etapes"]
        if (i, rep) != (0, 0) and souris_dans_coin():
            return self.fin("Arrêté (souris dans un coin).")
        if self.si_pause(lambda: self.executer(i, rep)):  # message d'attente du site : on patiente
            return
        if i >= len(etapes):
            return self.fin(f"Terminé : {len(etapes)} tâche(s) à {dt.datetime.now():%H:%M}.")
        e = etapes[i]
        t = e["type"]
        tours = "".join(f" [tour {self.tours[k]}{'' if not self.fois[k] else '/' + str(self.fois[k])}]"
                        for k in sorted(self.tours))
        self.v_statut.set(f"Tâche {i + 1}/{len(etapes)}{tours} : {decrire(e)}")
        delai = 150
        if t != "fin_boucle" and (e.get("tour_nombre") or e.get("tour_debut", 1) > 1):
            parent = boucle_parente(etapes, i)
            if parent is not None and parent in self.tours:
                tour, d, n = self.tours[parent], e.get("tour_debut", 1), e.get("tour_nombre", 0)
                if tour < d or (n and tour >= d + n):  # pas son tour : on saute la tâche
                    suivante = paires_boucles(etapes)[i] + 1 if t == "boucle" else i + 1
                    return self.root.after(10, lambda: self.executer(suivante, 0))
        if t == "boucle":
            self.tours[i] = 1
            self.fois[i] = e["fois"]
            if e["fois"] == -1:  # un tour par valeur des tâches qui changent (la plus longue liste)
                fin = paires_boucles(etapes)[i]
                self.fois[i] = max([len(valeurs(etapes[k])) for k in range(i + 1, fin)
                                    if boucle_parente(etapes, k) == i] + [1])
            return self.executer(i + 1, 0)
        if t == "fin_boucle":
            debut = paires_boucles(etapes)[i]
            fois = self.fois[debut]
            if not fois or self.tours[debut] < fois:  # encore un tour : on repart après « Répéter »
                self.tours[debut] += 1
                return self.root.after(50, lambda: self.executer(debut + 1, 0))
            del self.tours[debut]
            return self.executer(i + 1, 0)
        v = valeurs(e)
        if v:  # tâche qui change à chaque tour : on prend la valeur de ce tour
            parent = boucle_parente(etapes, i)
            tour = self.tours.get(parent, 1)
            choix = v[(tour - e.get("tour_debut", 1)) % len(v)]
            e = dict(e, texte=choix) if t == "texte" else dict(e, **choix)
            self.v_statut.set(f"Tâche {i + 1}/{len(etapes)}{tours} : {_decrire(dict(e, liste=None, par_tour=False))}")
        if t == "clic":
            if e.get("variable"):
                if e["variable"] not in self.positions:
                    return self.fin(f"Tâche {i + 1} : la position [{e['variable']}] n'a pas été trouvée avant.")
                x, y = self.positions[e["variable"]]
            else:
                x, y = e["x"], e["y"]
            cliquer(x + e.get("dx", 0), y + e.get("dy", 0))
            if rep + 1 < e["nombre"]:
                self.root.after(max(10, int(e["pause"] * 1000)), lambda: self.executer(i, rep + 1))
                return
            delai = max(150, int(e["pause"] * 1000))
        elif t == "texte":
            taper(e["texte"])
        elif t == "touche":
            appuyer(TOUCHES[e["touche"]])
        elif t == "attente":
            delai = int(e["secondes"] * 1000)
        elif t == "chercher":
            return self.chercher(i, e, time.time() + e["delai"])
        elif t == "bouton":
            return self.bouton(i, e, time.time() + e["delai"])
        self.root.after(delai, lambda: self.executer(i + 1, 0))

    def en_fond(self, fonction, suite):
        """Lance `fonction` dans un fil à part (la fenêtre ne fige pas), puis `suite(resultat, erreur)`."""
        resultat = queue.Queue()

        def travail():
            try:
                resultat.put((fonction(), None))
            except Exception as ex:
                resultat.put((None, str(ex)))
        threading.Thread(target=travail, daemon=True).start()

        def attendre():
            if souris_dans_coin():
                return self.fin("Arrêté (souris dans un coin).")
            try:
                suite(*resultat.get_nowait())
            except queue.Empty:
                self.root.after(100, attendre)
        attendre()

    # ---- surveillance des messages d'attente du site
    def phrases_surveillees(self):
        return (self.cfg.get("surveillance") or {}).get("phrases") or PHRASES_ATTENTE

    def surveiller(self):
        """Pendant l'exécution, lit les textes de la page toutes les ~2 s (dans un fil à part).
        Quand un message d'attente est vu, il est noté dans self._alerte avec l'heure."""
        if not (self.cfg.get("surveillance") or {}).get("actif"):
            return
        jeton = object()
        self._jeton_surv = jeton
        phrases = self.phrases_surveillees()

        def boucle():
            while self.en_cours and self._jeton_surv is jeton:
                try:
                    h = fenetre_chrome(self.cfg.get("fenetre"))
                    msg = message_attente(textes_page(h), phrases) if h else None
                    if msg:
                        self._alerte = (msg, time.time())
                except Exception:
                    pass
                time.sleep(1.0)
        threading.Thread(target=boucle, daemon=True).start()

    def alerte_active(self):
        """Le message d'attente, s'il a été vu il y a moins de « pause » secondes."""
        a = getattr(self, "_alerte", None)
        if not a:
            return None
        pause = max(3.0, float((self.cfg.get("surveillance") or {}).get("pause", 5)))
        return a[0] if time.time() - a[1] < pause else None

    def si_pause(self, reprendre):
        """Si le site affiche un message d'attente : met le bot en pause et rappelle `reprendre` plus tard."""
        msg = self.alerte_active()
        if not msg:
            return False
        self.v_statut.set(f"⏸ Pause : le site dit « {msg[:50]} » - je reprends quand il disparaît")
        self.root.after(500, reprendre)
        return True

    def tester_surveillance(self):
        if not self.lire():
            return

        def lire_maintenant():
            h = fenetre_chrome(self.cfg.get("fenetre"))
            try:
                textes = textes_page(h) if h else []
            except Exception as ex:
                textes = []
                messagebox.showerror("Bot clic", f"Lecture impossible : {ex}")
            self.root.deiconify()
            with open(TEXTES_PAGE, "w", encoding="utf-8") as fh:
                fh.write("Textes lus sur la page Chrome (copie la phrase du message pour la surveiller) :\n\n")
                fh.write("\n".join(textes))
            msg = message_attente(textes, self.phrases_surveillees())
            if msg:
                messagebox.showinfo("Bot clic", f"✅ Message d'attente détecté :\n\n« {msg} »\n\nLe bot se mettra en pause.")
            elif messagebox.askyesno("Bot clic", f"Aucun message d'attente sur la page ({len(textes)} textes lus).\n\n"
                                                 "Voir tous les textes lus ?"):
                os.startfile(TEXTES_PAGE)
        self.compte_a_rebours(lire_maintenant)

    def bouton(self, i, e, limite):
        hwnd = fenetre_chrome(self.cfg.get("fenetre"))

        def suite(pos, erreur):
            # le site affiche un message d'attente : on ne clique pas, on refera cette tâche après la pause
            if self.si_pause(lambda: self.bouton(i, e, time.time() + e["delai"])):
                return
            if erreur:
                return self.fin(f"Erreur en lisant la page : {erreur}")
            if pos:
                cliquer(*pos)
                self.v_statut.set(f"Tâche {i + 1} : clic sur « {e['nom'][:40]} » en ({pos[0]}, {pos[1]})")
                return self.root.after(300, lambda: self.executer(i + 1, 0))
            if time.time() < limite:
                self.v_statut.set(f"Tâche {i + 1} : j'attends le bouton « {e['nom'][:40]} »…")
                return self.root.after(700, lambda: self.bouton(i, e, limite))
            if e.get("si_absent") == "continuer":
                return self.root.after(150, lambda: self.executer(i + 1, 0))
            self.fin(f"Tâche {i + 1} : bouton « {e['nom'][:40]} » introuvable sur la page.")

        if not hwnd:
            return suite(None, None)
        self._note = None

        def montrer_note():  # ce que fait la recherche (défilement, pages…), affiché dans la fenêtre
            if self.en_cours and self._note:
                self.v_statut.set(f"Tâche {i + 1} : « {e['nom'][:30]} » - {self._note}")
            if self.en_cours and not getattr(self, "_fini_bouton", True):
                self.root.after(300, montrer_note)
        self._fini_bouton = False

        def suite_et_fin(pos, erreur):
            self._fini_bouton = True
            suite(pos, erreur)
        montrer_note()
        self.en_fond(lambda: trouver_bouton(e, hwnd, journal=lambda s: setattr(self, "_note", s)), suite_et_fin)

    def chercher(self, i, e, limite):
        """Scanne l'écran (dans un fil à part pour ne pas figer la fenêtre) jusqu'à trouver le texte."""
        resultat = queue.Queue()

        def travail():
            try:
                resultat.put((scanner(e["texte"]), None))
            except Exception as ex:
                resultat.put(([], str(ex)))
        threading.Thread(target=travail, daemon=True).start()

        def attendre():
            if souris_dans_coin():
                return self.fin("Arrêté (souris dans un coin).")
            try:
                trouves, erreur = resultat.get_nowait()
            except queue.Empty:
                return self.root.after(100, attendre)
            if erreur:
                return self.fin(f"Erreur du scanner : {erreur}")
            if len(trouves) >= e["occurrence"]:
                self.positions[e["variable"]] = trouves[e["occurrence"] - 1]
                x, y = self.positions[e["variable"]]
                self.v_statut.set(f"Tâche {i + 1} : « {e['texte']} » trouvé en ({x}, {y}) → [{e['variable']}]")
                return self.root.after(150, lambda: self.executer(i + 1, 0))
            if time.time() < limite:
                self.v_statut.set(f"Tâche {i + 1} : je cherche « {e['texte']} »…")
                return self.root.after(700, lambda: self.chercher(i, e, limite))
            if e.get("si_absent") == "continuer":
                return self.root.after(150, lambda: self.executer(i + 1, 0))
            self.fin(f"Tâche {i + 1} : « {e['texte']} » introuvable à l'écran.")
        attendre()

    def fin(self, msg):
        self.en_cours = False
        if self.actif and not self.cfg["tous_les_jours"]:
            self.actif = False
            self.btn_actif.config(text="▶ Activer le bot")
        self.v_statut.set(msg)
        self.root.deiconify()

    # ---- horloge
    def tic(self):
        if hasattr(self, "_tic"):
            self.root.after_cancel(self._tic)
        maintenant = dt.datetime.now()
        if self.actif:
            cible = maintenant.replace(hour=self.cfg["heure"], minute=self.cfg["minute"], second=0, microsecond=0)
            if (maintenant.hour, maintenant.minute) == (cible.hour, cible.minute) \
                    and self.deja_lance != maintenant.date() and not self.en_cours:
                self.deja_lance = maintenant.date()
                self.lancer()
            elif not self.en_cours:
                if cible <= maintenant or self.deja_lance == maintenant.date():
                    cible += dt.timedelta(days=1)
                self.v_statut.set(f"Bot actif — prochain lancement : {cible:%d/%m à %H:%M}")
        elif not self.en_cours and not self.v_statut.get().startswith(("Terminé", "Arrêté", "Tâche", "Erreur")):
            self.v_statut.set("Bot en pause.")
        self._tic = self.root.after(1000, self.tic)


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
