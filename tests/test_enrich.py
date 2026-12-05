"""Tests für die Textauswertung (enrich.py) an echten Anzeigentexten aus mehreren Kategorien. Ohne Netzwerk."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kleinanzeigen_mcp.enrich import (  # noqa: E402
    Listing, markdown_table, detect_cpu, detect_gpu, detect_product, detect_ram_gb, is_wanted_title, _leading_number,
)

UM870 = """Kleiner Mini-PC mit flotter Hardware. Funktioniert problemlos.
Modell: Minisforum EliteMini Series (MGF7BSI)
Prozessor: AMD Ryzen 7 8745H, 8 Kerne / 16 Threads
Grafik: Integrierte AMD Radeon 780M
Arbeitsspeicher: 32 GB RAM
Speicher: 1 TB Lexar NM710 NVMe-SSD"""

UM790 = """Durch den Ryzen 9 7940HS und die integrierte Radeon 780M eignet er sich hervorragend.
✅ 32 GB DDR5-5600 RAM
2 × 16 GB DDR5 SO-DIMM
✅ 2 TB Kingston Fury Renegade NVMe SSD"""

ATOMMAN = """• CPU: Intel Core i9-14900HX
• GPU: RTX 5070 (8 GB GDDR7)
• RAM: Single-Channel 32GB DDR5 (1x32GB, second slot free for easy upgrade to 64GB)
• Storage: 1TB M.2 SSD, second slot free."""

VICTUS = """CPU: Intel Core i7-14700HX (20 Kerner)
RAM: 32GB DDR5 5600 MT/s (2x16GB von Samsung)
SSD: Samsung 512GB NVME Pcie4
GPU: Nvidia RTX 4060 (8GB VRam)"""


def test_ddr_geschwindigkeit_ist_keine_grafikkarte():
    # "DDR5 5600 MT/s" darf nicht zu "Radeon Pro 5600" werden (Fehler aus der Praxis)
    g = detect_gpu("HP Victus 16 RTX4060 DEFEKT", VICTUS, None)
    assert g["gpu"] == "RTX 4060" and g["vram_gb"] == 8


def test_integrierte_grafik_ohne_vram_zahl():
    for text in (UM870, UM790):
        g = detect_gpu("Minisforum Mini PC", text, None)
        assert g["vram_gb"] is None
        assert g["gpu"] == "Radeon 780M"


def test_moderne_grafikkarte_mit_vram():
    g = detect_gpu("Minisforum Atomman G7 Pro (Intel i9/RTX 5070/32GB)", ATOMMAN, None)
    assert g["gpu"] == "RTX 5070" and g["vram_gb"] == 8


def test_apple_grafik_bleibt_erkannt():
    g = detect_gpu("iMac 27 5K 2020 Radeon Pro 5700 XT 16GB", "", "iMac")
    assert g["gpu"] == "Radeon Pro 5700 XT" and g["vram_gb"] == 16
    g = detect_gpu("iMac Pro 2017 Vega 64", "", "iMac Pro")
    assert g["gpu"] == "Radeon Pro Vega 64" and g["vram_gb"] == 16


def test_ram_aus_text():
    assert detect_ram_gb("Minisforum UM870 32GB DDR5 1TB SSD", UM870) == 32
    assert detect_ram_gb("UM790", UM790) == 32
    assert detect_ram_gb("Atomman", ATOMMAN) == 32          # nicht die 64 GB aus "upgrade to 64GB"
    assert detect_ram_gb("Victus", VICTUS) == 32


def test_ram_mehrdeutig_ergibt_nichts():
    assert detect_ram_gb("RAM-Kit DDR4", "Lieferbar mit 64 / 96 / 128 GB RAM") is None
    assert detect_ram_gb("Mini PC", "Arbeitsspeicher bis max. 64GB RAM erweiterbar") is None
    assert detect_ram_gb("Mini PC", "aufrüstbar bis 32 GB RAM") is None


def test_nackte_zahl_im_titel_nur_bei_apple():
    assert detect_ram_gb("Laptop 64GB", "") is None           # meist Speicher
    assert detect_ram_gb("iMac 27 64GB", "", "iMac") == 64
    assert detect_ram_gb("Chromebook 4GB 64GB eMMC", "") is None


def test_cpu_bleibt_erkannt():
    assert detect_cpu("iMac i9", "") == "i9"
    assert detect_cpu("Fahrrad i9", "") is None
    assert detect_cpu("Victus", VICTUS) == "Core i7-14700HX"


def test_gesuche_erkennen():
    assert is_wanted_title("SUCHE ANKAUF SODIMM DDR5")
    assert is_wanted_title("Suche iMac 27 Zoll")
    assert is_wanted_title("Elektroschrott Ankauf kostenlos")
    assert not is_wanted_title("Suchmaschine Mini PC 32GB")
    assert not is_wanted_title("MacBook Pro 2019, gekauft bei Apple")


def test_textwerte_werden_markiert():
    it = Listing(adid="1", url="u", title="Minisforum UM870 Ryzen 7 8745H 32GB DDR5", description=UM870)
    it.analyse()
    it2 = Listing(adid="2", url="u", title="Laptop", description="", attrs={"RAM (GB)": "16", "Prozessor": "Intel Core i5"})
    it2.analyse()
    text = markdown_table([it, it2])
    assert "32 GB*" in text          # aus Text gelesen
    assert "| 16 GB |" in text       # Merkmal des Verkäufers, keine Markierung
    assert "16 GB*" not in text


def test_einheiten_sortierung():
    assert _leading_number("1 TB") == 1024.0
    assert _leading_number("2.5 Zoll") == 2.5


def test_ram_mit_hoechstwert_bleibt_erhalten():
    # Der Wert vor dem Zusatz stimmt, nur die Zahl nach "max."/"erweiterbar" soll nicht zählen
    for text, erwartet in [
        ("16 GB RAM (max. 64 GB)", 16),
        ("8 GB RAM, erweiterbar auf 32 GB", 8),
        ("Arbeitsspeicher: 16 GB (aufrüstbar bis 64 GB)", 16),
        ("Intel i5 8500 / 16GB RAM / 512GB SSD", 16),
        ("Konfiguration: i7, 32 GB RAM, 1 TB SSD", 32),
        ("Versand bis Freitag, 16 GB RAM", 16),
        ("Akku hält bis zu 8 Stunden, 16 GB RAM", 16),
    ]:
        assert detect_ram_gb("Rechner", text) == erwartet, text


def test_ram_riegelpaar():
    assert detect_ram_gb("Kit", "2x 8GB DDR4 3200") == 16
    assert detect_ram_gb("Kit", "4 x 16GB DDR5") == 64


def test_integrierte_grafik_hat_keinen_eigenen_vram():
    assert detect_gpu("PC", "Grafik: Radeon 780M, 32GB, 1TB", None)["vram_gb"] is None
    assert detect_gpu("Laptop", "Intel Iris Xe Grafik, 16 GB LPDDR5", None)["vram_gb"] is None
    assert detect_gpu("Laptop", "RTX 3060 6GB Grafikspeicher", None)["vram_gb"] == 6


def test_gpu_namen_vollstaendig_und_ohne_autos():
    assert detect_gpu("PC", "AMD RX 7900 XTX Grafikkarte", None)["gpu"] == "RX 7900 XTX"
    assert detect_gpu("PC", "RTX 4070 Ti Super", None)["gpu"] == "RTX 4070 Ti Super"
    assert detect_gpu("Mini PC", "AMD Radeon 8060S Grafik", None)["gpu"] == "Radeon 8060S"
    assert detect_gpu("Ford Mustang GT 500 Cabrio", "", None)["gpu"] is None
    assert detect_gpu("Lexus RX 450 Hybrid", "", None)["gpu"] is None


def test_apple_chip_max_ist_kein_hoechstwert():
    assert detect_ram_gb("MacBook Pro 16 M1 Max 32GB RAM 1TB", "") == 32
    assert detect_ram_gb("Mac Studio M2 Max 64GB 1TB", "", "Mac Studio") == 64
    assert detect_ram_gb("MacBook Pro 14 M1 Max 64 GB RAM", "") == 64


def test_speicher_schraegstrich_ram_ist_keine_aufzaehlung():
    assert detect_ram_gb("ThinkPad T14 512GB/16GB RAM", "") == 16
    assert detect_ram_gb("Laptop", "i7, 256GB / 16GB RAM") == 16
    assert detect_ram_gb("MacBook Air M1 256GB/8GB RAM", "") == 8
    assert detect_ram_gb("RAM-Kit", "Lieferbar mit 64 / 96 / 128 GB RAM") is None


def test_rx_karten_ohne_kontextwort():
    assert detect_gpu("Sapphire RX 480 8GB", "", None)["gpu"] == "RX 480"
    assert detect_gpu("XFX RX 6800 16GB", "", None)["gpu"] == "RX 6800"
    assert detect_gpu("RX 7900 XTX 24GB", "", None)["gpu"] == "RX 7900 XTX"
    assert detect_gpu("BMW GT 300 Coupé", "", None)["gpu"] is None


def test_riegelpaar_ohne_ddr():
    assert detect_ram_gb("PC", "RAM 2x8GB") == 16
    assert detect_ram_gb("PC", "2x 16GB RAM") == 32


def test_listen_in_jeder_reihenfolge_sind_mehrdeutig():
    for text in ("Laptop 64 / 32 / 16 GB RAM", "Laptop 128 / 96 / 64 GB RAM", "Laptop 32GB / 16GB RAM",
                 "Laptop 32GB oder 16GB RAM", "Wahlweise 16GB RAM / 32GB RAM", "Varianten: 8 GB RAM oder 16 GB RAM"):
        assert detect_ram_gb("Laptop", text) is None, text
    # Speicher/RAM bleibt eindeutig
    assert detect_ram_gb("Laptop", "512GB/16GB RAM") == 16
    assert detect_ram_gb("Laptop", "256GB/8GB RAM") == 8


def test_apple_groessen_18_und_36():
    assert detect_ram_gb("MacBook Pro M3 Max 36GB 1TB", "", "MacBook Pro") == 36
    assert detect_ram_gb("MacBook Pro M3 Pro 18GB 512GB", "", "MacBook Pro") == 18
    assert detect_ram_gb("MacBook Pro M1-Max 64GB", "", "MacBook Pro") == 64


def test_modellnummern_und_vram_vor_schraegstrich_sind_keine_ram_liste():
    for text, erwartet in [
        ("EliteBook 840 G8 / 16GB RAM / 512GB", 16),
        ("ThinkPad T14 Gen 4 / 16GB RAM", 16),
        ("ThinkPad X1 Carbon Gen 12 / 32GB RAM", 32),
        ("Surface Pro 8 / 16GB RAM / 256GB", 16),
        ("RTX 4060 8GB / 32GB RAM", 32),
        ("GTX 1650 4GB / 16GB DDR4", 16),
        ("Ryzen 5 5600 / 16GB RAM / 512GB SSD", 16),
        ("i5-8250U / 8GB RAM", 8),
        ("i7 / 16GB RAM", 16),
        ("Windows 11 / 16GB RAM", 16),
    ]:
        assert detect_ram_gb("Laptop", text) == erwartet, text
    for text in ("Laptop 16 / 32 GB RAM", "Laptop 8 / 16 / 32 GB RAM"):
        assert detect_ram_gb("Laptop", text) is None, text


def test_kompakte_variantenlisten_sind_mehrdeutig():
    for text in ("16/32GB RAM", "wahlweise 16/32GB RAM", "8/16GB RAM", "32/64GB DDR5", "Mini PC 16 oder 32GB RAM"):
        assert detect_ram_gb("Mini PC", text) is None, text
    assert detect_ram_gb("Laptop", "Surface Pro 8 / 16GB RAM / 256GB") == 16
