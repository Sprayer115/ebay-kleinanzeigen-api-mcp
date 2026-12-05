"""Tests für die Verkäufer-Auswertung (seller.py) an Verkäuferblöcken echter Anzeigenseiten (Stand 6.12.2026). Ohne Netzwerk."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kleinanzeigen_mcp.seller import format_seller, parse_seller_html  # noqa: E402

# Privater Verkäufer, #viewad-profile-box einer echten Anzeige (nur Link-Ziele für Folgen/Einloggen gekürzt)
PRIVAT = """<div id="viewad-profile-box" class="l-container-row contentbox--vip no-shadow j-sidebar-content">
<div id="viewad-contact" itemprop="seller" itemscope="" itemtype="http://data-vocabulary.org/Person"> <div class="l-container-row"> <ul class="iconlist"> <li>
<i class="iconlist-icon-big"> <a href="/s-bestandsliste.html?userId=59185894" class="badge user-profile-vip-badge">M</a> </i>
<span class="iconlist-text"> <span class="text-body-regular-strong text-force-linebreak userprofile-vip">
<a href="/s-bestandsliste.html?userId=59185894"> Marvin</a> <span id="viewad-super-user-badge" class="userprofile-vip-superuser-badge"></span> </span>
<div class="profile-userbadges">
<span class="userbadge userbadges-profile-rating"> <a href="https://themen.kleinanzeigen.de/x" class="userbadge-tag" target="_blank"> <i class="icon icon-smallest icon-rating-tag-2"></i> TOP&nbsp;Zufriedenheit</a> </span>
<span class="userbadge userbadges-profile-friendliness"> <a href="https://themen.kleinanzeigen.de/y" class="userbadge-tag" target="_blank"> <i class="icon icon-smallest icon-friendliness-tag"></i> Freundlich</a> </span>
<span class="userbadge userbadges-profile-reliability"> <a href="https://themen.kleinanzeigen.de/z" class="userbadge-tag" target="_blank"> <i class="icon icon-smallest icon-reliability-tag"></i> Besonders zuverlässig</a> </span>
</div>
<span class="userprofile-vip-details text-body-regular text-light"> <i class="icon icon-small icon-meins-gray"></i> <span class="userprofile-vip-details-text">Privater Nutzer</span> </span>
<span class="userprofile-vip-details text-body-regular text-light"> <i class="icon icon-small icon-bookmark-gray"></i> <span class="userprofile-vip-details-text">Aktiv seit 22.10.2018</span> </span>
</span> </li> </ul> </div> <hr class="a-horizontal and-grey separator">
<ul class="flexlist"> <li> <a id="poster-other-ads-link" href="/s-bestandsliste.html?userId=59185894"> 5 Anzeigen online </a> </li>
<li class="right-aligned"> <a href="/m-einloggen.html" id="follow-user-button" class="button button-toggle follow-user-button" title="Folgen"> <i class="button-icon icon-follow-user-green"></i> <span>Folgen</span> </a> </li> </ul> </div> </div>"""

# Gewerblicher Verkäufer: Block #viewad-contact echt, die Zeile "16 Anzeigen online" aus dem Text der Profilbox nachgebaut
GEWERBLICH = """<div id="viewad-profile-box"><div id="viewad-contact"> <div class="l-container-row"> <ul class="iconlist"> <li>
<i class="iconlist-icon-big"> <span class="badge user-profile-vip-badge">HS</span> </i>
<span class="iconlist-text"> <span class="text-body-regular-strong text-force-linebreak userprofile-vip"> Handy-Laptop Shop</span>
<div class="profile-userbadges">
<span class="userbadge userbadges-profile-rating"> <a href="https://themen.kleinanzeigen.de/x" class="userbadge-tag"> <i class="icon"></i> TOP&nbsp;Zufriedenheit</a> </span>
<span class="userbadge userbadges-profile-reliability"> <a href="https://themen.kleinanzeigen.de/z" class="userbadge-tag"> <i class="icon"></i> Besonders zuverlässig</a> </span>
</div>
<span class="userprofile-vip-details text-body-regular text-light"> <i class="icon"></i> <span class="userprofile-vip-details-text">Gewerblicher Nutzer</span> </span>
<span class="userprofile-vip-details text-body-regular text-light"> <i class="icon"></i> <span class="userprofile-vip-details-text">Aktiv seit 01.11.2023</span> </span>
</span> </li> </ul> </div> </div>
<ul class="flexlist"><li> 16 Anzeigen online </li></ul></div>"""


def test_privater_verkaeufer():
    s = parse_seller_html(PRIVAT)
    assert s == {
        "name": "Marvin",
        "typ": "privat",
        "aktiv_seit": "22.10.2018",
        "abzeichen": ["TOP Zufriedenheit", "Freundlich", "Besonders zuverlässig"],
        "anzeigen_online": 5,
        "nutzer_id": "59185894",
        "profil": "https://www.kleinanzeigen.de/s-bestandsliste.html?userId=59185894",
    }


def test_gewerblicher_verkaeufer_ohne_erfundene_nutzer_id():
    s = parse_seller_html(GEWERBLICH)
    assert s["name"] == "Handy-Laptop Shop" and s["typ"] == "gewerblich"
    assert s["aktiv_seit"] == "01.11.2023" and s["anzeigen_online"] == 16
    assert s["abzeichen"] == ["TOP Zufriedenheit", "Besonders zuverlässig"]
    assert "nutzer_id" not in s and "profil" not in s  # die Seite nennt sie hier nicht: nichts erfinden


def test_leerer_oder_fremder_block_liefert_nichts():
    assert parse_seller_html("") == {}
    assert parse_seller_html("   ") == {}
    assert parse_seller_html("<div><p>kein Verkäufer</p></div>") == {}


def test_tausenderpunkt_bei_anzeigenzahl_und_kaputtes_html():
    html = '<div><span class="userprofile-vip">Shop <b>XL</span> <a>1.250 Anzeigen online</a></div>'
    s = parse_seller_html(html)
    assert s["anzeigen_online"] == 1250 and s["name"].startswith("Shop")


def test_ausgabe_verbindet_listen():
    lines = format_seller({"name": "Marvin", "abzeichen": ["A", "B"]})
    assert lines == ["  name: Marvin", "  abzeichen: A, B"]
