"""Auswertung von Inseraten: Datum, Preis, Modellgeneration, Grafikkarte, Arbeitsspeicher.

Reine Funktionen ohne Netzwerkzugriff (gut testbar). FILTER_OVERLAY v2.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_MAX_AGE_DAYS = 183  # 6 Monate


def today_berlin() -> date:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Europe/Berlin")).date()
    except Exception:  # keine tzdata im Container: UTC reicht für Tagesgenauigkeit
        return datetime.now(timezone.utc).date()


# ---------------------------------------------------------------- Datum

_DATE_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")


def parse_listing_date(text: Optional[str], today: Optional[date] = None) -> Optional[date]:
    """'Heute, 18:56' / 'Gestern, 09:10' / '05.12.2026' -> date, sonst None."""
    if not text:
        return None
    today = today or today_berlin()
    t = text.strip()
    low = t.lower()
    if low.startswith("heute"):
        return today
    if low.startswith("gestern"):
        return today - timedelta(days=1)
    m = _DATE_RE.search(t)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------- Preis

def parse_price(text: Optional[str]) -> Dict[str, Any]:
    """'1.190 € VB' -> {'price': 1190, 'negotiable': True}. Kein Preis -> price None."""
    out: Dict[str, Any] = {"price": None, "negotiable": False}
    if not text:
        return out
    out["negotiable"] = bool(re.search(r"\bVB\b", text))
    if re.search(r"zu\s+verschenken", text, re.I):
        out["price"] = 0
        return out
    m = re.search(r"(\d{1,3}(?:\.\d{3})*|\d+)(?:,(\d{1,2}))?\s*€", text)
    if m:
        value = int(m.group(1).replace(".", ""))
        if m.group(2):
            value = value + int(m.group(2).ljust(2, "0")) / 100
        out["price"] = value
    return out


def parse_money(text: Optional[str]) -> Optional[float]:
    if not text:
        return None
    m = re.search(r"(\d{1,3}(?:\.\d{3})*|\d+)(?:,(\d{1,2}))?", text)
    if not m:
        return None
    value = float(m.group(1).replace(".", ""))
    if m.group(2):
        value += int(m.group(2).ljust(2, "0")) / 100
    return value


# ---------------------------------------------------------------- Gerät und Generation

_PRODUCTS = [
    ("iMac Pro", re.compile(r"\bimac\s*pro\b", re.I)),
    ("Mac Pro", re.compile(r"\bmac\s*pro\b", re.I)),
    ("Mac mini", re.compile(r"\bmac\s*mini\b", re.I)),
    ("Mac Studio", re.compile(r"\bmac\s*studio\b", re.I)),
    ("iMac", re.compile(r"\bimac\b", re.I)),
    ("MacBook Pro", re.compile(r"\bmacbook\s*pro\b", re.I)),
    ("MacBook Air", re.compile(r"\bmacbook\s*air\b", re.I)),
    ("MacBook", re.compile(r"\bmacbook\b", re.I)),
]
_YEAR_RE = re.compile(r"(?<![\d.,])(20(?:0[6-9]|1\d|2[0-6]))(?![\d])")
_YEAR_CTX_RE = re.compile(
    r"\b(?:modell\w*|baujahr|jahrgang|erscheinungsjahr|late|mid|early|ende|mitte|anfang)\b\s*[:\-]?\s*(?:\w+\s+)?(20(?:0[6-9]|1\d|2[0-6]))",
    re.I,
)
_NOT_MODEL_YEAR = re.compile(
    r"\b(?:gekauft|kaufdatum|kaufjahr|kauf|erworben|rechnung|garantie|gewährleistung|apple\s*care|seit|bis|ab|neu|akku|batterie)\b",
    re.I,
)
_MODEL_YEAR_LEAD = re.compile(r"(?:modell\w*|baujahr|jahrgang|erscheinungsjahr|model\s*year)\W*$", re.I)
_YEAR_NEAR_PRODUCT_RE = re.compile(
    r"(?:imac|mac\s*mini|macbook\s*(?:pro|air)?|mac\s*pro)\s*(?:\d{1,2}[,.]\d)?[^\n.;]{0,40}?\(?(20(?:0[6-9]|1\d|2[0-6]))\)?",
    re.I,
)
_CHIP_RE = re.compile(r"(?<![A-Za-z0-9])M([1-5])(?:\s?(Pro|Max|Ultra))?(?![A-Za-z0-9])")


def detect_product(title: str, description: str = "") -> Optional[str]:
    for text in (title, description):
        for name, rx in _PRODUCTS:
            if rx.search(text or ""):
                return name
    return None


def _model_year(text: str, rx: "re.Pattern[str]" = _YEAR_RE) -> Optional[str]:
    """Erstes Jahr, das ein Modelljahr sein kann (nicht 'gekauft 2022', 'ab 2020' …)."""
    for m in rx.finditer(text or ""):
        year_start = m.start(m.lastindex or 1)
        window = re.split(r"[.\n;!?]", text[max(0, year_start - 30): year_start])[-1]
        if _NOT_MODEL_YEAR.search(window) and not _MODEL_YEAR_LEAD.search(window):
            continue
        return m.group(m.lastindex or 1)
    return None


def detect_generation(title: str, description: str = "") -> Tuple[Optional[str], str]:
    """Liefert (Generation, Quelle). Quelle: 'Text' (steht im Inserat), 'Modell' (folgt aus dem Gerät),
    'abgeleitet' (aus Prozessor/Kernen geschlossen) oder ''."""
    product = detect_product(title, description)
    if not product:
        return None, ""
    title = title or ""
    description = description or ""
    both = f"{title}\n{description}"
    low = both.lower()

    if product == "iMac Pro":
        return "iMac Pro (2017)", "Modell"

    chip = None
    for text_ in (title, description):
        for cm in _CHIP_RE.finditer(text_):
            after = text_[cm.end(): cm.end() + 12]
            if re.match(r"\s*(?:SSD|NVMe|Schraube|Gewinde)", after, re.I):
                continue
            chip = cm
            break
        if chip:
            break
    if chip and not re.search(r"\bi[3579]\b|intel|xeon", low) and product in ("iMac", "Mac mini", "Mac Studio", "MacBook Pro", "MacBook Air", "MacBook"):
        label = f"M{chip.group(1)}" + (f" {chip.group(2)}" if chip.group(2) else "")
        return f"{product} {label}", "Text"

    if product == "Mac Pro":
        if re.search(r"2019|\b7[,.]1\b|\b580\s?x\b|xeon\s*w\b", low):
            return "Mac Pro 2019", "Text" if "2019" in low else "abgeleitet"
        if re.search(r"2013|trash|mülleimer|\bd[357]00\b|\b6[,.]1\b", low):
            return "Mac Pro 2013", "Text"
        if re.search(r"2009|2010|2012|\b[45][,.]1\b", low):
            return "Mac Pro 2009–2012", "Text"
        return None, ""

    year = _model_year(title) or _model_year(description, _YEAR_CTX_RE) or _model_year(description, _YEAR_NEAR_PRODUCT_RE)
    if year:
        return f"{product} {year}", "Text"

    if product == "iMac":
        if re.search(r"\bi9\b", low) and re.search(r"10[\s-]*(core|kern)|10\s*x|10-core", low):
            return "iMac 2020", "abgeleitet"
        if re.search(r"\bi9\b", low) and re.search(r"8[\s-]*(core|kern)|8\s*x\s*3|3,6\s*ghz|3\.6\s*ghz", low):
            return "iMac 2019", "abgeleitet"
        if re.search(r"\bi7\b", low) and re.search(r"3[,.]8\s*ghz", low) and re.search(r"8[\s-]*(core|kern)", low):
            return "iMac 2020", "abgeleitet"
        if re.search(r"\bi7\b", low) and re.search(r"4[,.]2\s*ghz", low):
            return "iMac 2017", "abgeleitet"
    return None, ""


# ---------------------------------------------------------------- Arbeitsspeicher

_RAM_SIZES = {4, 8, 12, 16, 18, 24, 32, 36, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024}
_RAM_KEY = re.compile(
    r"(?<![\d.,])(\d{1,4})\s?GB\s*(?:DDR\d\w*\s*)?(?:ECC\s*)?(?:gemeinsame[rn]?\s+|unified\s+)?(?:RAM|Arbeitsspeicher|Hauptspeicher|Memory)\b"
    r"|\b(?:RAM|Arbeitsspeicher|Hauptspeicher|Unified\s+Memory)\b\s*[:\-–]?\s*(\d{1,4})\s?GB"
    r"|(?<![\d.,])(\d{1,4})\s?GB\s*(?:LP)?DDR\d",
    re.I,
)
# Aufzählungen ("64 / 96 / 128 GB"), Höchstwerte ("max. 64 GB", "aufrüstbar bis 64GB") sind keine Ausstattung der Anzeige
_RAM_BEFORE_AMBIG = re.compile(
    # Wort unmittelbar vor der Zahl: "max. 64 GB", "bis zu 64 GB", "erweiterbar auf 64 GB", "aufrüstbar bis 64GB"
    r"(?:(?<![mM]\d[\s-])(?<![mM]\d)\b(?:max\.?|maximal\w*|bis\s+zu|up\s+to|upgrade\s+to)\s*(?:konfiguration|ausbau|ram|arbeitsspeicher|speicher)?\s*:?\s*$)"
    r"|(?:\b(?:erweiterbar|aufr[üu]stbar|upgradef[äa]hig|ausbaubar)\s+(?:auf|bis(?:\s+zu)?|max\.?)\s*$)"
    # Aufzählung: "16 GB / 32 GB", "16GB oder 32GB", "16-32GB"
    r"|(?:\d-$)", re.I)
# Zahl direkt vor "/", "oder", "or": Buchstabe davor ("G8", "i7", "T14") oder "Gen 4" sind Modellnummern, keine RAM-Größe
_RAM_LIST_PREV = re.compile(
    r"(?<![\w.,])(?<!Gen\s)(?<!Gen)(\d{1,4})(\s*gb)?(\s*(?:RAM|(?:LP)?DDR\d\w*))?\s*(?:/|\boder\b|\bor\b)\s*$", re.I)
_RAM_LIST_BEFORE_PREV = re.compile(r"(?<![\w.,])\d{1,4}\s*(?:gb)?\s*(?:/|\boder\b|\bor\b)\s*$", re.I)
_GPU_BEFORE = re.compile(r"(?:RTX|GTX|GT|RX|Radeon|Quadro|Arc)\s?[A-Z]?\d{3,4}\w*\s*(?:Ti|Super|XTX|XT|M)?\s*(?:Ti|Super)?\s*$", re.I)
_RAM_AFTER_AMBIG = re.compile(r"^\s*(?:/|\boder\b|\bor\b)\s*\d{1,4}\s?gb\s*(?:RAM|(?:LP)?DDR\d)", re.I)  # "16 GB RAM / 32 GB RAM"


def _ram_ambiguous(text: str, m: "re.Match[str]", value: int) -> bool:
    before = text[max(0, m.start() - 40): m.start()]
    after = text[m.end(): m.end() + 40]
    prev = _RAM_LIST_PREV.search(before)       # "64 / 96 / 128 GB RAM": die Zahl davor ist selbst eine RAM-Größe
    if prev:
        pv = int(prev.group(1))
        # Liste von RAM-Größen in beliebiger Reihenfolge; ab 128 GB davor ist es meist Speicher ("512GB/16GB RAM", "256GB/8GB RAM")
        size_ok = (pv in _RAM_SIZES and pv <= 96) or (pv == 128 and value > pv)
        has_unit = bool(prev.group(2) or prev.group(3))
        head = before[:prev.start()]
        if size_ok and has_unit:
            # "RTX 4060 8GB / 32GB RAM": die Zahl davor ist der Grafikspeicher, keine RAM-Alternative
            if not _GPU_BEFORE.search(head):
                return True
        elif size_ok:
            # bloße Zahl ("16 / 32 GB RAM", "64 / 96 / 128 GB RAM"): Liste, wenn davor weitere Listenglieder stehen
            # oder der Treffer mit Leerzeichen vor GB geschrieben ist und aufsteigt; "Surface Pro 8 / 16GB RAM" bleibt unberührt
            tight = re.search(r"\d/\s*$", prev.group(0)) is not None                    # "16/32GB RAM"
            worded = re.search(r"\b(?:oder|or)\s*$", prev.group(0), re.I) is not None   # "16 oder 32GB RAM"
            if _RAM_LIST_BEFORE_PREV.search(head) or (
                    pv < value and (tight or worded or re.match(r"\d{1,4}\s+GB", m.group(0), re.I))):
                return True
    return bool(_RAM_BEFORE_AMBIG.search(before) or _RAM_AFTER_AMBIG.search(after))
_RAM_BARE = re.compile(
    r"(?<![\d.,])(\d{1,4})\s?GB(?!\s*(?:SSD|HDD|NVMe|Flash|Fusion|Festplatte|Speicher|VRAM|Grafik|HBM|GDDR))", re.I
)


_RAM_KIT = re.compile(
    r"(?<![\d.,])([2-8])\s?[x×]\s?(\d{1,3})\s?GB\s*(?:(?:LP)?DDR\d|RAM\b)"
    r"|\b(?:RAM|Arbeitsspeicher)\s*[:\-–]?\s*(?<![\d.,])([2-8])\s?[x×]\s?(\d{1,3})\s?GB", re.I)


def detect_ram_gb(title: str, description: str = "", product: Optional[str] = None) -> Optional[int]:
    """RAM aus dem Text. Eine bloße Zahl im Titel ('64GB') zählt nur bei Apple-Geräten als RAM (sonst oft Speicher)."""
    for text in (title or "", description or ""):
        for m in _RAM_KIT.finditer(text):          # "2x 8GB DDR4" = 16 GB
            v = int(m.group(1) or m.group(3)) * int(m.group(2) or m.group(4))
            if v in _RAM_SIZES and not _ram_ambiguous(text, m, v):
                return v
        for m in _RAM_KEY.finditer(text):
            v = int(m.group(1) or m.group(2) or m.group(3))
            if v in _RAM_SIZES and not _ram_ambiguous(text, m, v):
                return v
    if product:
        for m in _RAM_BARE.finditer(title or ""):
            v = int(m.group(1))
            if v in _RAM_SIZES and v <= 128 and not _ram_ambiguous(title or "", m, v):
                return v
    return None


# ---------------------------------------------------------------- Grafikkarte

# Standard-VRAM je GPU-Name (nur eindeutige Fälle)
_VRAM_BY_NAME = {
    "radeon pro 555": 2, "radeon pro 555x": 4, "radeon pro 560": 4, "radeon pro 560x": 4,
    "radeon pro 570": 4, "radeon pro 570x": 4, "radeon pro 575": 4, "radeon pro 575x": 4,
    "radeon pro 580": 8, "radeon pro 580x": 8,
    "radeon pro vega 48": 8, "radeon pro vega 56": 8, "radeon pro vega 64": 16,
    "radeon pro vega 20": 4, "radeon pro vega 16": 4, "radeon pro vega ii": 32,
    "radeon pro 5300": 4, "radeon pro 5300m": 4, "radeon pro 5600m": 8, "radeon pro 5700": 8, "radeon pro 5700 xt": 16,
    "radeon pro w5700x": 16, "radeon pro w5500x": 8, "radeon pro w6800x": 32, "radeon pro w6900x": 32,
}
_GPU_PATTERNS = [
    re.compile(r"(?:Radeon\s+)?Pro\s+Vega\s*(II|\d{2})", re.I),
    re.compile(r"Vega\s*(48|56|64|20|16)\b", re.I),
    re.compile(r"Radeon\s+Pro\s+(W\d{4}X?|5[3-7]\d{2}(?:\s?XT|M)?|5[5-8]\d(?:X)?)\b", re.I),
    re.compile(r"\bPro\s+(5[5-8]\d(?:X)?)\b", re.I),          # nur Apple: Radeon Pro 555 ... 580
    re.compile(r"\b(5[3-7]00)(\s?XT)?\b", re.I),                 # nur Apple: Radeon Pro 5300 ... 5700 (iMac 2019/2020)
    re.compile(
        r"\b((?:GeForce\s+)?(?:GTX|RTX|GT)\s?\d{3,4}(?:\s?Ti)?(?:\s?(?:Super|M))?|Quadro\s+\w+\d+|RX\s?\d{3,4}(?:\s?(?:XTX|XT|M))?"
        r"|Radeon\s+(?:\d{3}M|\d{4}S)|Arc\s+[AB]\d{3}M?|Iris\s+Xe)\b", re.I),
]
_APPLE_ONLY_GPU = {3, 4}
_VRAM_EXPL = re.compile(
    r"(?<![\d.,])(\d{1,2})\s?GB\s*(?:VRAM|Grafik\w*|GDDR\d?\w*|HBM\d?\w*|Videospeicher)|"
    # Schlüsselwort und Zahl unmittelbar beieinander ("VRAM: 8 GB", "Grafikspeicher 16GB"), nicht "Grafik: Radeon 780M, 32GB, 1TB"
    r"(?:VRAM|Grafikspeicher|Videospeicher|Grafik\w*)\s*[:=\-–]?\s*(?<![\d.,])(\d{1,2})\s?GB(?!\s*(?:RAM|(?:LP)?DDR|SSD|HDD|Flash|Speicher|Arbeitsspeicher|NVMe))",
    re.I,
)
_VRAM_NEAR = re.compile(r"(?<![\d.,])(\d{1,2})\s?GB(?!\s*(?:RAM|(?:LP)?DDR|SSD|HDD|Flash|Fusion|Speicher|Arbeitsspeicher|NVMe))", re.I)
_GPU_INTEGRATED = re.compile(r"^(?:Radeon\s+(?:\d{3}M|\d{4}S)|Iris\s+Xe)$", re.I)   # teilen sich den Arbeitsspeicher


def _norm_gpu(m: "re.Match[str]", idx: int) -> str:
    if idx == 0:
        return "Radeon Pro Vega " + m.group(1).upper()
    if idx == 1:
        return "Radeon Pro Vega " + m.group(1)
    if idx in (2, 3):
        return "Radeon Pro " + re.sub(r"\s+", " ", m.group(1)).upper().replace(" XT", " XT")
    if idx == 4:
        return "Radeon Pro " + m.group(1) + (" XT" if m.group(2) else "")
    name = re.sub(r"\s+", " ", m.group(1)).strip()
    name = re.sub(r"^GeForce\s+", "", name, flags=re.I)
    name = re.sub(r"\b(RTX|GTX|GT|RX)\s?(\d)", lambda x: x.group(1).upper() + " " + x.group(2), name, flags=re.I)
    return name


def detect_gpu(title: str, description: str = "", product: Optional[str] = None) -> Dict[str, Any]:
    """{'gpu': str|None, 'vram_gb': int|None, 'vram_min': int|None, 'status': 'belegt'|'Modell'|'offen'}"""
    text = f"{title or ''}\n{description or ''}"
    gpu = None
    span = None
    for idx, rx in enumerate(_GPU_PATTERNS):
        m = rx.search(text)
        if m:
            if idx in _APPLE_ONLY_GPU and not product:
                continue  # nackte Zahlen wie "5600" (DDR5-5600) sind ohne Apple-Gerät keine Grafikkarte
            if idx == 4 and not re.search(r"imac|radeon|amd|grafik|gpu|xt", text, re.I):
                continue
            if idx == 5 and re.match(r"(?:GeForce\s+)?(?:GT|RX)\b|(?:GeForce\s+)?GT\s?\d|RX\s?\d", m.group(1), re.I) \
                    and not re.search(r"nvidia|geforce|radeon|amd|gpu|grafik|vram|rtx|gtx|xfx|sapphire|powercolor|asrock|msi|gigabyte|asus|zotac|palit|gainward|inno3d|pny", text, re.I) \
                    and not re.match(r"\s*\d{1,2}\s?GB", text[m.end():]):
                continue  # "Ford Mustang GT 500", "Lexus RX 450" sind keine Grafikkarten
            gpu, span = _norm_gpu(m, idx), m.span()
            break
    if gpu is None and product:
        m = re.search(r"Radeon(?:\s+Pro)?", text, re.I)
        if m:
            gpu, span = re.sub(r"\s+", " ", m.group(0)).strip(), m.span()

    vram = None
    m = _VRAM_EXPL.search(text)
    if m:
        vram = int(m.group(1) or m.group(2))
    if vram is None and span:
        window = text[span[1]: span[1] + 16]
        mm = _VRAM_NEAR.search(window)
        if mm and not re.match(r"\s*(?:SSD|RAM|DDR|HDD)", window[mm.end():], re.I):
            vram = int(mm.group(1))
    if vram is not None and not (1 <= vram <= 64):
        vram = None
    if gpu and _GPU_INTEGRATED.match(gpu):
        vram = None   # integrierte Grafik hat keinen eigenen Grafikspeicher; eine Zahl im Text ist der Arbeitsspeicher
    table = _VRAM_BY_NAME.get(gpu.lower()) if gpu else None
    if vram is None and table:
        vram = table


    if vram is not None:
        return {"gpu": gpu, "vram_gb": vram, "vram_min": None, "status": "belegt"}
    if product == "iMac Pro":  # jede iMac Pro hat Vega 56 (8 GB) oder Vega 64 (16 GB)
        return {"gpu": gpu or "Vega 56 oder 64", "vram_gb": None, "vram_min": 8, "status": "Modell"}
    return {"gpu": gpu, "vram_gb": None, "vram_min": None, "status": "offen"}


def vram_passes(item: "Listing", min_vram: int, strict: bool) -> bool:
    if item.vram_gb is not None:
        return item.vram_gb >= min_vram
    if item.vram_min is not None:
        return item.vram_min >= min_vram
    return not strict


def ram_passes(item: "Listing", min_ram: int, strict: bool) -> bool:
    if item.ram_gb is not None:
        return item.ram_gb >= min_ram
    return not strict


# ---------------------------------------------------------------- Prozessor

_CPU_NAME = [
    re.compile(r"\bApple\s+M([1-5])(?:\s?(Pro|Max|Ultra))?\b|(?<![A-Za-z0-9])M([1-5])(?:\s?(Pro|Max|Ultra))?(?![A-Za-z0-9])"),
    re.compile(r"(?:Intel\s+)?Core\s*(?:Ultra\s*[3579]|i[3579])(?:[-\s]?\d{4,5}[A-Z]{0,2})?", re.I),
    re.compile(r"(?<![A-Za-z0-9])i[3579][-\s]\d{4,5}[A-Z]{0,2}(?![A-Za-z0-9])", re.I),
    re.compile(r"(?<![A-Za-z0-9])i[3579](?![A-Za-z0-9-])", re.I),
    re.compile(r"Xeon(?:\s*W)?(?:[-\s]?[A-Z]?\d{4}\w*)?", re.I),
    re.compile(r"Ryzen\s*\d(?:\s*\d{4}\w*)?", re.I),
    re.compile(r"Core\s*2\s*Duo|Core\s*Duo|Pentium|Celeron|PowerPC\s*G[345]", re.I),
]
_CPU_CORES = re.compile(r"\b(\d{1,2})[\s-]*(?:Core|Kern(?:e)?)\b|\b(\d{1,2})\s?x\s*\d[,.]\d", re.I)
_CPU_WORD_CORES = {"dual": 2, "quad": 4, "hexa": 6, "octa": 8}
_CPU_GHZ = re.compile(r"(\d[,.]\d{1,2})\s?GHz", re.I)


def detect_cpu(title: str, description: str = "") -> Optional[str]:
    text = f"{title or ''}\n{description or ''}"
    name = None
    apple_ctx = bool(re.search(r"apple|mac|ipad|\bm[1-5]\b\s*(?:chip|prozessor|pro|max|ultra)", text, re.I))
    for rx in _CPU_NAME:
        m = rx.search(text)
        if m and rx is _CPU_NAME[3] and not re.search(r"imac|mac|intel|ghz|core", text, re.I):
            continue
        if m and rx is _CPU_NAME[0] and (not apple_ctx or re.match(r"\s*(?:SSD|NVMe|Schraube|Gewinde)", text[m.end(): m.end() + 12], re.I)):
            continue
        if m:
            if rx is _CPU_NAME[0]:
                n = m.group(1) or m.group(3)
                suffix = m.group(2) or m.group(4)
                name = f"Apple M{n}" + (f" {suffix}" if suffix else "")
            else:
                name = re.sub(r"\s+", " ", m.group(0)).strip()
                name = re.sub(r"^Intel\s+", "", name, flags=re.I)
                name = re.sub(r"^core\b", "Core", name, flags=re.I)
            break
    if not name:
        return None
    cores = None
    m = _CPU_CORES.search(text)
    if m:
        cores = int(m.group(1) or m.group(2))
    else:
        m = re.search(r"\b(dual|quad|hexa|octa)[\s-]*core", text, re.I)
        if m:
            cores = _CPU_WORD_CORES[m.group(1).lower()]
    parts = [name]
    if cores and not name.startswith("Apple"):
        parts.append(f"{cores}-Core")
    g = _CPU_GHZ.search(text)
    if g and not name.startswith("Apple"):
        parts.append(g.group(1).replace(".", ",") + " GHz")
    return " · ".join(parts)


# ---------------------------------------------------------------- Gesuche

_WANTED = re.compile(r"^\W*(?:ich\s+)?(?:suche|suchen|gesucht|gesuch|kaufe|wir\s+kaufen|wir\s+suchen)\b|\bankauf\b|\bgesuch\b", re.I)


def is_wanted_title(title: str) -> bool:
    """Titel, die ein Gesuch oder einen Ankauf sind, obwohl sie als Angebot eingestellt wurden (z. B. 'SUCHE ANKAUF SODIMM')."""
    return bool(_WANTED.search(title or ""))


# ---------------------------------------------------------------- Datensatz

@dataclass
class Listing:
    adid: str
    url: str
    title: str
    description: str = ""
    price: Optional[float] = None
    negotiable: bool = False
    old_price: Optional[float] = None
    location: str = ""
    listing_date: Optional[date] = None
    age_days: Optional[int] = None
    shipping: Optional[bool] = None
    shipping_cost: Optional[float] = None
    buy_now: bool = False
    product: Optional[str] = None
    generation: Optional[str] = None
    generation_source: str = ""
    cpu: Optional[str] = None
    gpu: Optional[str] = None
    vram_gb: Optional[int] = None
    vram_min: Optional[int] = None
    gpu_status: str = "offen"
    ram_gb: Optional[int] = None
    ram_src: str = "Text"   # "Attribut" = vom Verkäufer als Merkmal eingetragen, "Text" = aus dem Anzeigentext gelesen
    cpu_src: str = "Text"
    gpu_src: str = "Text"
    attrs: Dict[str, str] = field(default_factory=dict)  # Kategorie-Merkmale der Anzeige (Detailseite)
    enriched: bool = False

    def analyse(self, today: Optional[date] = None) -> None:
        """Gerät, Generation, CPU, GPU, RAM aus Titel, Volltext und Kategorie-Merkmalen bestimmen."""
        self.product = detect_product(self.title, self.description)
        self.generation, self.generation_source = detect_generation(self.title, self.description)
        self.cpu = detect_cpu(self.title, self.description)
        g = detect_gpu(self.title, self.description, self.product)
        self.gpu, self.vram_gb, self.vram_min, self.gpu_status = g["gpu"], g["vram_gb"], g["vram_min"], g["status"]
        self.ram_gb = detect_ram_gb(self.title, self.description, self.product)
        self._apply_attrs()
        if self.listing_date is not None:
            self.age_days = (today or today_berlin()).toordinal() - self.listing_date.toordinal()

    def _apply_attrs(self) -> None:
        """Merkmale der Kategorie (z. B. 'RAM (GB)', 'Prozessor', 'Erscheinungsjahr') haben Vorrang vor dem Textfund."""
        for label, value in self.attrs.items():
            low = label.lower()
            if re.match(r"(?:ram|arbeitsspeicher)\b(?!-?\s*typ)", low):
                m = re.search(r"(\d+)\s?GB", value, re.I) or (
                    re.search(r"gb", label, re.I) and re.match(r"\s*(\d+)\s*$", value))
                if m and int(m.group(1)) in _RAM_SIZES:
                    self.ram_gb = int(m.group(1))
                    self.ram_src = "Attribut"
            elif re.match(r"prozessor|cpu", low) and value:
                self.cpu = value
                self.cpu_src = "Attribut"
            elif re.match(r"grafik|gpu", low) and value and not self.gpu:
                self.gpu = value
                self.gpu_src = "Attribut"
            elif re.match(r"erscheinungsjahr|baujahr|modelljahr", low) and not self.generation:
                m = re.search(r"20\d\d|19\d\d", value)
                if m:
                    self.generation = f"{self.product + ' ' if self.product else ''}{m.group(0)}"
                    self.generation_source = "Attribut"


# Merkmale, die schon in eigene Spalten eingeflossen sind (keine doppelte Spalte)
_CONSUMED = re.compile(r"^((?:ram|arbeitsspeicher)\b(?!-?\s*typ)|prozessor|cpu|grafik|gpu|erscheinungsjahr|baujahr|modelljahr)", re.I)


def fmt_price(item: Listing) -> str:
    if item.price is None:
        return "k. A."
    p = f"{item.price:,.0f}".replace(",", ".") if float(item.price).is_integer() else f"{item.price:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return p + " €" + (" VB" if item.negotiable else "")


def fmt_age(age: Optional[int]) -> str:
    if age is None:
        return "?"
    if age <= 0:
        return "heute"
    if age == 1:
        return "1 Tag"
    if age < 60:
        return f"{age} Tage"
    return f"{round(age / 30.4)} Mon."


def _fmt_ship(it: Listing) -> Optional[str]:
    if it.shipping_cost:
        return "+ " + f"{it.shipping_cost:.2f}".replace(".", ",") + " €"
    if it.shipping:
        return "möglich"
    if it.shipping is False:
        return "nur Abholung"
    return None


def _star(src: str) -> str:
    """'*' = aus dem Anzeigentext gelesen (kann falsch sein); ohne '*' hat der Verkäufer es als Merkmal eingetragen."""
    return "" if src == "Attribut" else "*"


def _fmt_vram(it: Listing) -> Optional[str]:
    if it.vram_gb:
        return f"{it.vram_gb} GB*"
    if it.vram_min:
        return f"≥ {it.vram_min} GB (Modell)"
    return "offen" if it.gpu else None


def _leading_number(text: str) -> Optional[float]:
    """Führende Zahl; Speichergrößen werden auf GB normiert (1 TB = 1024 GB), damit '1 TB' nach '256 GB' sortiert."""
    m = re.match(r"\s*(\d{1,3}(?:\.\d{3})+|\d+)(?:[,.](\d+))?\s*([A-Za-z]{0,3})", text or "")
    if not m:
        return None
    value = float(m.group(1).replace(".", "") + ("." + m.group(2) if m.group(2) else ""))
    unit = m.group(3).upper()
    if unit == "TB":
        value *= 1024
    elif unit == "MB":
        value /= 1024
    return value


# ---------------------------------------------------------------- Tabellenmodell (für md und html)

@dataclass
class Column:
    key: str
    label: str
    kind: str = "text"      # age | date | price | title | text
    num: bool = False        # numerisch sortieren
    filter: str = "list"     # list (Excel-Auswahl) | range | none
    coverage: float = 1.0    # Anteil der Zeilen mit Wert
    distinct: int = 0
    visible: bool = True
    core: bool = False


def build_table(items: List[Listing], attr_min_coverage: float = 0.25, max_attr_columns: int = 12):
    """Spalten und Zeilen für md und html. Spalten richten sich nach den Daten:
    nur was mindestens eine Anzeige hergibt, Kategorie-Merkmale nach Abdeckung sortiert."""
    n = max(1, len(items))
    base: List[Tuple[Column, Any]] = [
        (Column("age", "Alter", "age", num=True, filter="range", core=True), lambda i: (fmt_age(i.age_days) if i.age_days is not None else None, i.age_days)),
        (Column("date", "Eingestellt", "date", num=True, filter="none", core=True), lambda i: (i.listing_date.strftime("%d.%m.%Y") if i.listing_date else None, i.listing_date.toordinal() if i.listing_date else None)),
        (Column("price", "Preis", "price", num=True, filter="range", core=True), lambda i: (fmt_price(i) if i.price is not None else None, i.price)),
        (Column("gen", "Generation", "text"), lambda i: ((i.generation + (" (abgeleitet)" if i.generation_source == "abgeleitet" else "")) if i.generation else None, None)),
        (Column("type", "Gerät", "text"), lambda i: (i.product, None)),
        (Column("cpu", "Prozessor", "text"), lambda i: ((i.cpu + _star(i.cpu_src)) if i.cpu else None, None)),
        (Column("gpu", "Grafikkarte", "text"), lambda i: ((i.gpu + _star(i.gpu_src)) if i.gpu else None, None)),
        (Column("vram", "VRAM", "text", num=True), lambda i: (_fmt_vram(i), i.vram_gb if i.vram_gb else i.vram_min)),
        (Column("ram", "RAM", "text", num=True), lambda i: ((f"{i.ram_gb} GB" + _star(i.ram_src)) if i.ram_gb else None, i.ram_gb)),
    ]
    tail: List[Tuple[Column, Any]] = [
        (Column("ship", "Versand", "text", num=True, core=True), lambda i: (_fmt_ship(i), i.shipping_cost or (0 if i.shipping else None))),
        (Column("loc", "Standort", "text", core=True), lambda i: (i.location or None, None)),
        (Column("title", "Inserat", "title", filter="none", core=True), lambda i: (i.title, None)),
    ]
    # Kategorie-Merkmale
    counts: Dict[str, int] = {}
    # Merkmale gibt es nur bei einzeln abgerufenen Anzeigen: Abdeckung darauf beziehen
    n_attr = max(1, sum(1 for it in items if it.enriched)) if any(it.enriched for it in items) else n
    for it in items:
        for label, value in it.attrs.items():
            if value and not _CONSUMED.match(label):
                counts[label] = counts.get(label, 0) + 1
    attr_labels = sorted(counts, key=lambda l: (-counts[l], l))
    attr_cols: List[Tuple[Column, Any]] = []
    for label in attr_labels:
        key = "a:" + label
        attr_cols.append((Column(key, label, "text", num=False), (lambda lab: (lambda i: (i.attrs.get(lab) or None, _leading_number(i.attrs.get(lab) or ""))))(label)))

    columns: List[Column] = []
    cells: List[Dict[str, Tuple[Optional[str], Optional[float]]]] = [dict() for _ in items]
    ordered = base + attr_cols + tail
    shown_attrs = 0
    for col, getter in ordered:
        values = [getter(it) for it in items]
        for row, v in zip(cells, values):
            row[col.key] = v
        filled = [v for v in values if v[0] not in (None, "")]
        col.coverage = len(filled) / (n_attr if col.key.startswith("a:") else n)
        col.distinct = len({v[0] for v in filled})
        if not filled and not col.core:
            continue
        if col.key.startswith("a:"):
            col.num = bool(filled) and all(v[1] is not None for v in filled)
            constant = col.coverage >= 0.8 and col.distinct == 1
            col.visible = col.coverage >= attr_min_coverage and not constant and shown_attrs < max_attr_columns
            shown_attrs += 1 if col.visible else 0
        columns.append(col)
    # Spalten mit nur einem Wert bei allen Zeilen sind keine Information pro Zeile
    for col in columns:
        if not col.core and col.coverage >= 0.8 and col.distinct == 1:
            col.visible = False
    return columns, cells


def markdown_table(items: List[Listing]) -> str:
    """Markdown-Tabelle; Spalten nach Datenlage, gleichbleibende Merkmale unter der Tabelle."""
    columns, cells = build_table(items, max_attr_columns=6)
    cols = [c for c in columns if c.visible and c.key != "date"]
    constant = [c for c in columns if not c.visible and c.coverage >= 0.8 and c.distinct == 1]

    def esc(s: Optional[str]) -> str:
        return str(s if s not in (None, "") else "–").replace("|", "/").replace("\n", " ")

    header = [esc(c.label) for c in cols]
    # Datum steht kompakt bei Alter
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(cols)]
    for it, row in zip(items, cells):
        out = []
        for c in cols:
            text = row[c.key][0]
            if c.key == "age" and it.listing_date:
                text = f"{text} ({it.listing_date.strftime('%d.%m.')})" if text != "heute" else "heute"
            if c.key == "title":
                label = (it.title or it.adid)[:70].replace("[", "(").replace("]", ")")
                text = f"[{label}]({it.url})"
            out.append(esc(text))
        lines.append("| " + " | ".join(out) + " |")
    if constant and items:
        lines.append("")
        def only_value(c: Column) -> Any:
            return next(row[c.key][0] for row in cells if row[c.key][0] not in (None, ""))
        lines.append("Bei allen Inseraten, die es angeben, gleich: " + "; ".join(f"{c.label} = {only_value(c)}" for c in constant))
    return "\n".join(lines)
