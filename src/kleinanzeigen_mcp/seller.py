"""Verkäuferblock einer Anzeigenseite auswerten (reine Textverarbeitung, ohne Browser, daher testbar)."""
import re
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional

PROFILE_URL = "https://www.kleinanzeigen.de/s-bestandsliste.html?userId={}"

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_TYPES = {"privater nutzer": "privat", "gewerblicher nutzer": "gewerblich"}
_SINCE = re.compile(r"Aktiv\s+seit\s+(\d{2}\.\d{2}\.\d{4})", re.I)
_ADS = re.compile(r"(\d[\d.]*)\s+Anzeigen?\s+online", re.I)
_USER_ID = re.compile(r"userId=(\d+)")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


class _Collector(HTMLParser):
    """Sammelt Name, Abzeichen und Detailzeilen anhand der Klassen im Verkäuferblock."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: List[Dict[str, Any]] = []
        self.name: List[str] = []
        self.badges: List[str] = []
        self.details: List[str] = []
        self.all_text: List[str] = []
        self.user_id: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: List[Any]) -> None:
        a = dict(attrs)
        classes = set((a.get("class") or "").split())
        if tag == "a" and self.user_id is None:
            m = _USER_ID.search(a.get("href") or "")
            if m:
                self.user_id = m.group(1)
        if tag in _VOID:
            return
        kind = None
        if "userprofile-vip" in classes:
            kind = "name"
        elif "userbadge" in classes:
            kind = "badge"
        elif "userprofile-vip-details-text" in classes:
            kind = "detail"
        self.stack.append({"tag": tag, "kind": kind, "buf": []})

    def handle_endtag(self, tag: str) -> None:
        # tolerant: bis zum passenden öffnenden Tag zurückgehen
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                for el in self.stack[i:][::-1]:
                    text = _clean("".join(el["buf"]))
                    if text and el["kind"] == "name":
                        self.name.append(text)
                    elif text and el["kind"] == "badge":
                        self.badges.append(text)
                    elif text and el["kind"] == "detail":
                        self.details.append(text)
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        self.all_text.append(data)
        for el in self.stack:
            if el["kind"]:
                el["buf"].append(data)


def parse_seller_html(html: str) -> Dict[str, Any]:
    """Liest Name, Art (privat/gewerblich), Aktiv-seit-Datum, Abzeichen, Zahl der Anzeigen und Nutzer-ID.

    Fehlende Angaben fehlen im Ergebnis (nie erfunden). Ein leerer Block liefert {}.
    """
    if not html or not html.strip():
        return {}
    c = _Collector()
    c.feed(html)
    c.close()
    out: Dict[str, Any] = {}
    if c.name:
        out["name"] = c.name[0]
    for d in c.details:
        t = _TYPES.get(d.lower())
        if t:
            out["typ"] = t
            continue
        m = _SINCE.search(d)
        if m:
            out["aktiv_seit"] = m.group(1)
    badges = [b for i, b in enumerate(c.badges) if b not in c.badges[:i]]
    if badges:
        out["abzeichen"] = badges
    m = _ADS.search(_clean(" ".join(c.all_text)))
    if m:
        out["anzeigen_online"] = int(m.group(1).replace(".", ""))
    if c.user_id:
        out["nutzer_id"] = c.user_id
        out["profil"] = PROFILE_URL.format(c.user_id)
    return out


def format_seller(seller: Dict[str, Any]) -> List[str]:
    """Zeilen für die Detailausgabe; Listen werden mit Komma verbunden."""
    lines = []
    for key, value in seller.items():
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(v) for v in value)
        lines.append(f"  {key}: {value}")
    return lines
