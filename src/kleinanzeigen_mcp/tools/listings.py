"""Tool implementations for Kleinanzeigen MCP Server."""
import logging
import asyncio
import os
from contextlib import asynccontextmanager
from typing import Literal, Optional, List, Union
from mcp.server.fastmcp import FastMCP

from ..client import KleinanzeigenClient, _as_bool
from ..enrich import DEFAULT_MAX_AGE_DAYS, markdown_table
from ..webtable import render_html, store_table

logger = logging.getLogger(__name__)

# höchstens zwei Werkzeugaufrufe gleichzeitig mit eigenem Chromium (Container hat 1,5 GB)
_TOOL_SLOTS = asyncio.Semaphore(2)


@asynccontextmanager
async def _browser():
    async with _TOOL_SLOTS:
        async with KleinanzeigenClient() as client:
            yield client

# FILTER_OVERLAY v2: erweiterte Suchparameter (Kategorie, Anbieter, Versand, Zustand, Sortierung, Kategorie-Filter)
EXTRA_SEARCH_PROPERTIES = {
    "category_id": {
        "type": "integer",
        "description": "Kategorie-ID (z.B. 278 = Laptops & Notebooks, 217 = Fahrräder). IDs über list_categories. Nötig für 'attributes'."
    },
    "seller_type": {
        "type": "string", "enum": ["privat", "gewerblich"],
        "description": "Nur private oder nur gewerbliche Anbieter"
    },
    "ad_type": {
        "type": "string", "enum": ["angebote", "gesuche"],
        "description": "Nur Angebote oder nur Gesuche"
    },
    "shipping": {
        "type": "string", "enum": ["ja", "nein"],
        "description": "'ja' = Versand möglich, 'nein' = nur Abholung"
    },
    "buy_now": {
        "type": "boolean",
        "description": "Nur Anzeigen mit 'Direkt kaufen'"
    },
    "attributes": {
        "type": "object",
        "description": (
            "Kategorie-Filter als {Filtername: Wert oder Liste von Werten}, z.B. "
            "{\"notebooks.ram_s\": \"16gb\", \"notebooks.processor_s\": [\"apple_m1\", \"apple_m2\"], "
            "\"global.zustand\": [\"new\", \"like_new\"]}. Mehrere Werte eines Filters = ODER, verschiedene Filter = UND. "
            "Gültige Namen und Werte je Kategorie liefert get_category_filters. Erfordert category_id."
        )
    },
    "sort": {
        "type": "string", "enum": ["relevanz", "neueste", "preis_aufsteigend", "preis_absteigend"],
        "description": "Sortierung (Standard: neueste)"
    },
    "format": {
        "type": "string", "enum": ["md", "html"],
        "description": (
            "PFLICHT. Ausgabeform: 'md' = Markdown-Tabelle direkt in der Antwort, 'html' = Link zu einer sortier- und "
            "filterbaren HTML-Tabelle (Spalten per Klick sortieren, Preisfilter). Wenn der Nutzer nichts gesagt hat, "
            "frage ihn, welche Form er möchte."
        )
    },
    "max_age_days": {
        "type": "integer", "default": 183,
        "description": "Inserate ausblenden, die älter sind als so viele Tage (Standard 183 = 6 Monate, 0 = kein Limit)"
    },
    "enrich": {
        "type": "boolean", "default": True,
        "description": "Jede Anzeige einzeln abrufen für Volltext (GPU, RAM), genaues Datum und Versandkosten (Standard: ja, langsamer)"
    },
    "enrich_limit": {
        "type": "integer",
        "description": "Höchstens so viele Anzeigen einzeln abrufen (Standard 40, mit min_ram_gb/min_vram_gb 100)"
    },
    "min_ram_gb": {
        "type": "integer",
        "description": "Mindest-Arbeitsspeicher in GB (aus dem Anzeigentext gelesen)"
    },
    "min_vram_gb": {
        "type": "integer",
        "description": "Mindest-Grafikspeicher in GB (aus dem Anzeigentext gelesen; iMac Pro gilt als mindestens 8 GB)"
    },
    "strict": {
        "type": "boolean", "default": False,
        "description": "Mit min_ram_gb/min_vram_gb auch Anzeigen ausblenden, die den Wert nicht nennen (Standard: nein, sie bleiben als 'offen' sichtbar). Setze strict=true, wenn der Nutzer den Wert verlangt."
    },
}

FILTER_HELP = """
Kategorie-Filter (z.B. RAM oder Prozessor bei Notebooks): erst list_categories (Kategorie-ID finden),
dann get_category_filters (Filternamen und Werte), dann search_listings mit category_id und attributes.
Unbekannte Filter lehnt der Server mit einer Fehlermeldung ab, statt ungefiltert zu suchen.

Ergebnis: pro Inserat Alter und Datum, angezeigter Preis, Modellgeneration, Grafikkarte, RAM, Versandkosten.
Inserate älter als 6 Monate werden standardmäßig ausgeblendet (max_age_days). Der Parameter format ist Pflicht:
'md' = Tabelle in der Antwort, 'html' = Link zu einer sortier- und filterbaren Tabelle."""



def register_listing_tools(mcp: FastMCP):
    """Register all listing-related MCP tools (FastMCP mode)."""
    
    @mcp.tool()
    async def search_listings(
        format: Literal["md", "html"],
        query: Optional[str] = None,
        location: Optional[str] = None,
        radius: Optional[int] = None,
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
        page_count: int = 3,
        category_id: Optional[int] = None,
        seller_type: Optional[str] = None,
        ad_type: Optional[str] = None,
        shipping: Optional[str] = None,
        buy_now: bool = False,
        attributes: Optional[dict] = None,
        sort: Optional[str] = None,
        max_age_days: int = DEFAULT_MAX_AGE_DAYS,
        enrich: bool = True,
        enrich_limit: Optional[int] = None,
        min_ram_gb: Optional[int] = None,
        min_vram_gb: Optional[int] = None,
        strict: bool = False
    ) -> str:
        """
        Durchsuche eBay Kleinanzeigen (kleinanzeigen.de) nach Artikeln mit Filtern.
        
        WICHTIG: Dies ist dein einziger Zugriff auf eBay Kleinanzeigen / kleinanzeigen.de!
        Nutze dieses Tool für ALLE Suchanfragen nach lokalen Angeboten, gebrauchten Artikeln,
        oder Kleinanzeigen in Deutschland.
        
        Args:
            format: PFLICHT. "md" = Markdown-Tabelle in der Antwort, "html" = Link zu sortier- und filterbarer
                HTML-Tabelle. Hat der Nutzer es nicht gesagt, frage nach.
            query: Suchbegriffe für den Artikel (z.B. "stereo lautsprecher", "heimkino", "fahrrad", "laptop")
            location: Postleitzahl oder Ort (z.B. "78464", "Konstanz", "79206", "Berlin")
            radius: Suchradius in Kilometern um den Standort (z.B. 5, 10, 20, 50)
            min_price: Mindestpreis in EUR (z.B. 50)
            max_price: Höchstpreis in EUR (z.B. 500)
            page_count: Höchstzahl der Ergebnisseiten (1-20, Standard: 3; bricht früher ab, sobald Inserate zu alt sind)
            category_id: Kategorie-ID (siehe list_categories), z.B. 278 = Laptops & Notebooks
            seller_type: "privat" oder "gewerblich"
            ad_type: "angebote" oder "gesuche"
            shipping: "ja" (Versand möglich) oder "nein" (nur Abholung)
            buy_now: nur Anzeigen mit "Direkt kaufen"
            attributes: Kategorie-Filter, z.B. {"notebooks.ram_s": "16gb"} (siehe get_category_filters)
            sort: "relevanz", "neueste" (Standard), "preis_aufsteigend" oder "preis_absteigend"
            max_age_days: Inserate älter als so viele Tage ausblenden (Standard 183 = 6 Monate, 0 = kein Limit)
            enrich: Anzeigen einzeln abrufen für Volltext, Datum, Versandkosten (Standard: ja)
            enrich_limit: höchstens so viele Anzeigen einzeln abrufen (Standard 40, mit min_ram_gb/min_vram_gb 100)
            min_ram_gb / min_vram_gb: Mindest-RAM / Mindest-Grafikspeicher in GB (aus dem Text gelesen)
            strict: mit min_ram_gb/min_vram_gb auch Anzeigen ohne Angabe ausblenden (Standard: nein)
        
        Returns:
            Tabelle (md) oder Link zur HTML-Tabelle (html) mit Alter, Datum, Preis, Generation, GPU, RAM, Versand, Ort.
        
        Beispiele:
            - Stereo Lautsprecher in Konstanz: query="stereo lautsprecher", location="78464", radius=20
            - Günstige Laptops: query="laptop", max_price=300
            - Mehrere Seiten: query="gaming pc", page_count=3
            - Alternative Suche: query="heimkino boxen", location="79206"
        """
        return await _search_listings_impl(
            query, location, radius, min_price, max_price, page_count,
            category_id, seller_type, ad_type, shipping, buy_now, attributes, sort,
            format=format, max_age_days=max_age_days, enrich=enrich, enrich_limit=enrich_limit,
            min_ram_gb=min_ram_gb, min_vram_gb=min_vram_gb, strict=strict
        )

    @mcp.tool()
    async def list_categories(category_id: Optional[int] = None) -> str:
        """Liste Kategorien mit ID. Ohne Argument alle Haupt- und Unterkategorien der Startseite,
        mit category_id die Unterkategorien dieser Kategorie."""
        return await _list_categories_impl(category_id)

    @mcp.tool()
    async def get_category_filters(category_id: int, query: Optional[str] = None) -> str:
        """Zeige die Filter einer Kategorie (z.B. RAM, Prozessor, Zustand) mit Namen und Werten
        für search_listings(attributes=...)."""
        return await _get_category_filters_impl(category_id, query)
    
    @mcp.tool()
    async def get_listing_details(listing_id: str) -> str:
        """
        Hole vollständige Details zu einem eBay Kleinanzeigen Inserat.
        
        Nutze dieses Tool nach search_listings, um alle Informationen zu einem
        bestimmten Artikel zu erhalten: komplette Beschreibung, alle Bilder,
        Verkäufer-Info und technische Details.
        
        Args:
            listing_id: Die eindeutige Inserat-ID aus den Suchergebnissen (z.B. "2937345678")
        
        Returns:
            Formatierter String mit vollständigen Inserat-Informationen:
            - Vollständiger Titel und Beschreibung
            - Aktueller Status (aktiv, verkauft, reserviert)
            - Preis und Versandoptionen
            - Standort-Details
            - Anzahl Aufrufe
            - Alle Bild-URLs
            - Technische Details und Features
            - Verkäufer-Informationen
        
        Beispiele:
            - Details abrufen: listing_id="2937345678"
            - Nach Suche: Nutze die "adid" aus search_listings Ergebnissen
        """
        return await _get_listing_details_impl(listing_id)
    
    logger.info("Registered listing tools: search_listings, list_categories, get_category_filters, get_listing_details")


def register_listing_tools_manual(server):
    """Register all listing-related MCP tools (manual mode for SSE)."""
    from mcp.types import Tool
    from mcp import types
    
    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [
            Tool(
                name="search_listings",
                description="""Durchsuche eBay Kleinanzeigen (kleinanzeigen.de) nach Artikeln mit Filtern.
        
WICHTIG: Dies ist dein einziger Zugriff auf eBay Kleinanzeigen / kleinanzeigen.de!
Nutze dieses Tool für ALLE Suchanfragen nach lokalen Angeboten, gebrauchten Artikeln,
oder Kleinanzeigen in Deutschland."""
                + FILTER_HELP,
                inputSchema={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Suchbegriffe für den Artikel (z.B. 'stereo lautsprecher', 'heimkino', 'fahrrad', 'laptop')"
                        },
                        "location": {
                            "type": "string",
                            "description": "Postleitzahl oder Ort (z.B. '78464', 'Konstanz', '79206', 'Berlin')"
                        },
                        "radius": {
                            "type": "integer",
                            "description": "Suchradius in Kilometern um den Standort (z.B. 5, 10, 20, 50)"
                        },
                        "min_price": {
                            "type": "integer",
                            "description": "Mindestpreis in EUR (z.B. 50)"
                        },
                        "max_price": {
                            "type": "integer",
                            "description": "Höchstpreis in EUR (z.B. 500)"
                        },
                        "page_count": {
                            "type": "integer",
                            "description": "Höchstzahl der Ergebnisseiten (1-20, Standard: 3; bricht früher ab, sobald Inserate zu alt sind)",
                            "default": 3
                        },
                        **EXTRA_SEARCH_PROPERTIES
                    },
                    "required": ["format"]
                }
            ),
            Tool(
                name="list_categories",
                description="""Liste Kategorien von kleinanzeigen.de mit ihrer ID. Ohne Argument alle Haupt- und
Unterkategorien der Startseite, mit category_id die Unterkategorien dieser Kategorie.""",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "category_id": {"type": "integer", "description": "Optional: Kategorie, deren Unterkategorien gelistet werden"}
                    }
                }
            ),
            Tool(
                name="get_category_filters",
                description="""Zeige die Filter, die kleinanzeigen.de für eine Kategorie anbietet (z.B. bei Notebooks RAM,
Prozessor, Speicher, Zustand), mit Filtername und gültigen Werten für search_listings(attributes=...).""",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "category_id": {"type": "integer", "description": "Kategorie-ID (siehe list_categories)"},
                        "query": {"type": "string", "description": "Optional: Suchbegriff, dann gelten die Filterzahlen für diese Suche"}
                    },
                    "required": ["category_id"]
                }
            ),
            Tool(
                name="get_listing_details",
                description="""Hole vollständige Details zu einem eBay Kleinanzeigen Inserat.
        
Nutze dieses Tool nach search_listings, um alle Informationen zu einem
bestimmten Artikel zu erhalten: komplette Beschreibung, alle Bilder,
Verkäufer-Info und technische Details.""",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "listing_id": {
                            "type": "string",
                            "description": "Die eindeutige Inserat-ID aus den Suchergebnissen (z.B. '2937345678')"
                        }
                    },
                    "required": ["listing_id"]
                }
            )
        ]
    
    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
        if name == "search_listings":
            result = await _search_listings_impl(
                query=arguments.get("query"),
                location=arguments.get("location"),
                radius=arguments.get("radius"),
                min_price=arguments.get("min_price"),
                max_price=arguments.get("max_price"),
                page_count=arguments.get("page_count", 3),
                category_id=arguments.get("category_id"),
                seller_type=arguments.get("seller_type"),
                ad_type=arguments.get("ad_type"),
                shipping=arguments.get("shipping"),
                buy_now=_as_bool(arguments.get("buy_now", False)),
                attributes=arguments.get("attributes"),
                sort=arguments.get("sort"),
                format=arguments.get("format"),
                max_age_days=arguments.get("max_age_days", DEFAULT_MAX_AGE_DAYS),
                enrich=_as_bool(arguments.get("enrich", True)),
                enrich_limit=arguments.get("enrich_limit"),
                min_ram_gb=arguments.get("min_ram_gb"),
                min_vram_gb=arguments.get("min_vram_gb"),
                strict=_as_bool(arguments.get("strict", False)),
            )
        elif name == "list_categories":
            result = await _list_categories_impl(arguments.get("category_id"))
        elif name == "get_category_filters":
            if arguments.get("category_id") is None:
                result = "Fehler: category_id fehlt (Kategorie-ID aus list_categories)."
            else:
                result = await _get_category_filters_impl(arguments["category_id"], arguments.get("query"))
        elif name == "get_listing_details":
            result = await _get_listing_details_impl(
                listing_id=arguments["listing_id"]
            )
        else:
            raise ValueError(f"Unknown tool: {name}")
        
        return [types.TextContent(type="text", text=result)]
    
    logger.info("Registered listing tools (manual): search_listings, list_categories, get_category_filters, get_listing_details")


# Shared implementation functions
async def _search_listings_impl(
    query: Optional[str] = None,
    location: Optional[str] = None,
    radius: Optional[int] = None,
    min_price: Optional[int] = None,
    max_price: Optional[int] = None,
    page_count: int = 3,
    category_id: Optional[int] = None,
    seller_type: Optional[str] = None,
    ad_type: Optional[str] = None,
    shipping: Optional[str] = None,
    buy_now: bool = False,
    attributes: Optional[dict] = None,
    sort: Optional[str] = None,
    format: Optional[str] = None,
    max_age_days: Optional[int] = DEFAULT_MAX_AGE_DAYS,
    enrich: bool = True,
    enrich_limit: Optional[int] = None,
    min_ram_gb: Optional[int] = None,
    min_vram_gb: Optional[int] = None,
    strict: bool = False,
) -> str:
    """Shared implementation for search_listings."""
    fmt = (format or "").strip().lower() if isinstance(format, str) else ""
    if fmt not in ("md", "html"):
        return ("Fehler: Der Parameter format fehlt. Frage den Nutzer, ob er die Ergebnisse als Markdown-Tabelle "
                "(format=\"md\") oder als sortier- und filterbare HTML-Tabelle (format=\"html\") möchte, "
                "und rufe search_listings dann erneut auf.")
    if fmt == "html" and os.environ.get("TRANSPORT_MODE", "stdio").lower() != "sse":
        return ("Fehler: format=\"html\" gibt es nur im Servermodus (SSE), weil die Tabelle über den Server abgerufen wird. "
                "Nutze format=\"md\".")
    async with _browser() as client:
        try:
            result = await client.search_listings(
                query=query,
                location=location,
                radius=radius,
                min_price=min_price,
                max_price=max_price,
                page_count=page_count,
                category_id=category_id,
                seller_type=seller_type,
                ad_type=ad_type,
                shipping=shipping,
                buy_now=buy_now,
                attributes=attributes,
                sort=sort,
                max_age_days=max_age_days,
                enrich=enrich,
                enrich_limit=enrich_limit,
                min_ram_gb=min_ram_gb,
                min_vram_gb=min_vram_gb,
                strict=strict,
            )
            items = result.items
            age_text = f"jünger als {result.max_age_days} Tage" if result.max_age_days else "ohne Alterslimit"

            if not items:
                filters = []
                if query:
                    filters.append(f"query: {query}")
                if location:
                    filters.append(f"location: {location}")
                if min_price or max_price:
                    price_range = f"{min_price or 0}€ - {max_price or '∞'}€"
                    filters.append(f"price: {price_range}")
                for label, value in (("category_id", category_id), ("seller_type", seller_type), ("ad_type", ad_type),
                                     ("shipping", shipping), ("attributes", attributes),
                                     ("min_ram_gb", min_ram_gb), ("min_vram_gb", min_vram_gb)):
                    if value:
                        filters.append(f"{label}: {value}")
                if buy_now:
                    filters.append("buy_now")
                filter_text = ", ".join(filters) if filters else "no filters"
                older = f" {result.hidden_old} ältere Inserate wurden ausgeblendet." if result.hidden_old else ""
                return f"No listings found for search ({filter_text}), {age_text}.{older} Try broader criteria."

            head = f"{len(items)} Inserate ({age_text}"
            if result.hidden_old:
                head += f", {result.hidden_old} ältere ausgeblendet"
            head += f"; {result.enriched} mit Volltext geprüft)."
            if result.hidden_filtered:
                head += f" {result.hidden_filtered} wegen RAM-/VRAM-Mindestwert ausgeblendet."
            if result.unchecked and (min_ram_gb or min_vram_gb):
                head += f" {result.unchecked} Inserate ohne Volltext: Mindestwert dort nicht geprüft (enrich_limit erhöhen)."
            if result.truncated:
                head += " Suche wegen Zeitlimit vorzeitig beendet, weitere Seiten fehlen."

            if fmt == "md":
                notes = [
                    "Generation, GPU und RAM sind aus dem Anzeigentext gelesen; '–' heißt: nicht genannt, beim Verkäufer erfragen.",
                    "VB = Verhandlungsbasis. Preis und Versandkosten wie angezeigt.",
                ]
                return "\n".join([head, "", markdown_table(items), "", *notes])

            title = "Kleinanzeigen: " + (query or "Suchergebnisse")
            sub = f"{len(items)} Inserate, {age_text}" + (f", {result.hidden_old} ältere ausgeblendet" if result.hidden_old else "")
            if result.hidden_filtered:
                sub += f", {result.hidden_filtered} wegen RAM-/VRAM-Mindestwert ausgeblendet"
            if result.unchecked and (min_ram_gb or min_vram_gb):
                sub += f", {result.unchecked} ohne Volltext (Mindestwert dort ungeprüft)"
            if result.truncated:
                sub += ", Suche vorzeitig beendet (Zeitlimit)"
            token = store_table(render_html(items, title, sub, result.hidden_old))
            base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
            link = f"{base}/t/{token}" if base else f"/t/{token}"
            lines = [head, "", f"Sortierbare Tabelle (Preisfilter, 7 Tage abrufbar, im Heimnetz öffnen): {link}"]
            if not base:
                lines.append("(PUBLIC_BASE_URL ist nicht gesetzt: Adresse des Servers vor den Pfad setzen.)")
            return "\n".join(lines)

        except Exception as e:
            logger.error(f"Search failed: {e}", exc_info=True)
            return f"Search error: {str(e)}. Please check your parameters and try again."


async def _list_categories_impl(category_id: Optional[int] = None) -> str:
    """Shared implementation for list_categories."""
    async with _browser() as client:
        try:
            cats = await client.list_categories(category_id)
            if not cats:
                return "Keine Kategorien gefunden."
            title = "Unterkategorien von " + str(category_id) if category_id else "Kategorien (Haupt- und Unterkategorien)"
            lines = [f"{title}:", ""] + [f"{c['id']}\t{c['name']}" for c in cats]
            return "\n".join(lines)
        except Exception as e:
            logger.error(f"list_categories failed: {e}", exc_info=True)
            return f"Fehler: {str(e)}"


async def _get_category_filters_impl(category_id: int, query: Optional[str] = None) -> str:
    """Shared implementation for get_category_filters."""
    async with _browser() as client:
        try:
            data = await client.get_category_filters(category_id, query)
            if not data["filters"]:
                return f"Keine Kategorie-Filter gefunden für {category_id}. Prüfe die ID mit list_categories."
            lines = [f"Filter für Kategorie {category_id} ({data['category']}):",
                     "Nutze: search_listings(category_id=..., attributes={Filtername: Wert}).",
                     "Mehrere Werte eines Filters als Liste (ODER).", ""]
            for g in data["filters"]:
                lines.append(f"{g['label']}  [Filtername: {g['key']}]")
                vals = ", ".join(
                    f"{v['value']} ({v['label']}{', ' + v['count'] if v['count'] else ''})" for v in g["values"]
                )
                lines.append(f"  Werte: {vals}")
            lines += ["", "Außerdem als eigene Parameter von search_listings: seller_type, ad_type, shipping, buy_now, sort, min_price, max_price."]
            return "\n".join(lines)
        except Exception as e:
            logger.error(f"get_category_filters failed: {e}", exc_info=True)
            return f"Fehler: {str(e)}"


async def _get_listing_details_impl(listing_id: str) -> str:
    """Shared implementation for get_listing_details."""
    async with _browser() as client:
        try:
            details = await client.get_listing_details(listing_id)
            
            # Format comprehensive output for Claude
            output_lines = [
                f"=== LISTING DETAILS ===",
                "",
                f"Title: {details.title}",
                f"ID: {details.id}",
                f"Status: {details.status}",
                f"Price: {details.price}€" if details.price else "Price: On request",
                f"Views: {details.views}",
                ""
            ]
            
            # Categories
            if details.categories:
                output_lines.append(f"Categories: {' > '.join(details.categories)}")
                output_lines.append("")
            
            # Description
            if details.description:
                output_lines.append("Description:")
                output_lines.append(details.description)
                output_lines.append("")
            
            # Location and delivery
            if details.location:
                output_lines.append(f"Location: {details.location.get('raw', 'Not specified')}")
            if details.delivery:
                delivery_text = "Pickup only" if details.delivery == "pickup" else "Shipping available"
                output_lines.append(f"Delivery: {delivery_text}")
            if details.location or details.delivery:
                output_lines.append("")
            
            # Images
            if details.images:
                output_lines.append(f"Images ({len(details.images)}):")
                for idx, img_url in enumerate(details.images[:5], 1):  # Limit to first 5
                    output_lines.append(f"  {idx}. {img_url}")
                if len(details.images) > 5:
                    output_lines.append(f"  ... and {len(details.images) - 5} more")
                output_lines.append("")
            
            # Details section
            if details.details:
                output_lines.append("Details:")
                for key, value in details.details.items():
                    output_lines.append(f"  {key}: {value}")
                output_lines.append("")
            
            # Features
            if details.features:
                output_lines.append("Features:")
                for key, value in details.features.items():
                    output_lines.append(f"  {key}: {value}")
                output_lines.append("")
            
            # Seller information
            if details.seller:
                output_lines.append("Seller:")
                for key, value in details.seller.items():
                    output_lines.append(f"  {key}: {value}")
                output_lines.append("")
            
            output_lines.append(f"View online: https://www.kleinanzeigen.de/s-anzeige/{details.id}")
            
            return "\n".join(output_lines)
            
        except Exception as e:
            logger.error(f"Failed to fetch listing details: {e}", exc_info=True)
            return f"Error fetching listing {listing_id}: {str(e)}. Please verify the ID is correct."
