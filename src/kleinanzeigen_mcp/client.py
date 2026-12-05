"""Kleinanzeigen scraping client - centralized interface to the website."""
import asyncio
import logging
import time
from datetime import date
from typing import Optional, List, Dict, Any
import json
from urllib.parse import urlencode, unquote, urlsplit
from playwright.async_api import Page, Browser, async_playwright
import re
from dataclasses import dataclass

from .seller import parse_seller_html
from .types import ListingSummary, ListingDetails, SearchError, DetailFetchError
from .enrich import (
    DEFAULT_MAX_AGE_DAYS, Listing, parse_listing_date, parse_money, parse_price, ram_passes, today_berlin, vram_passes,
)

logger = logging.getLogger(__name__)


# FILTER_OVERLAY v2: Kategorie- und Zusatzfilter (eigene Erweiterung auf Basis von Pull Request 1)
USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/120.0.0.0 Safari/537.36'
)
SORT_FIELDS = {
    "relevanz": "RECOMMENDED",
    "neueste": "SORTING_DATE",
    "preis_aufsteigend": "PRICE_AMOUNT",
    "preis_absteigend": "PRICE_AMOUNT_DESC",
}
SELLER_TYPES = ("privat", "gewerblich")
AD_TYPES = ("angebote", "gesuche")
SHIPPING_VALUES = ("ja", "nein")

# Merkmale einer Anzeigenseite (Zustand, Art, Marke ...). Zwei Seitenvarianten: alt (li > Text + span.value)
# und neu (li > span Name + span Wert). Wird für Suchanreicherung und Detailansicht gemeinsam benutzt.
_ATTRS_FN = """doc => Array.from(doc.querySelectorAll('#viewad-details li')).map(li => {
    const txt = e => e ? (e.textContent || '').replace(/\\s+/g, ' ').trim() : '';
    const v = li.querySelector('.addetailslist--detail--value');
    if (v) {
        const label = Array.from(li.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent).join(' ').replace(/\\s+/g, ' ').trim();
        return [label, txt(v)];
    }
    const spans = Array.from(li.children).filter(e => e.tagName === 'SPAN');
    return spans.length >= 2 ? [txt(spans[0]), txt(spans[1])] : ['', ''];
}).filter(p => p[0] && p[1])"""
# Verkäuferblock als HTML (Auswertung in seller.py); Profilbox enthält zusätzlich die Zahl der Anzeigen
_SELLER_FN = """doc => { const b = doc.querySelector('#viewad-profile-box') || doc.querySelector('#viewad-contact'); return b ? b.outerHTML : ''; }"""
_ATTR_KEY_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_ATTR_VAL_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass
class SearchResult:
    """Ergebnis einer Suche: gefilterte Inserate plus Angaben zur Filterung."""
    items: List[Listing]
    hidden_old: int = 0
    max_age_days: int = DEFAULT_MAX_AGE_DAYS
    enriched: int = 0
    hidden_filtered: int = 0   # durch min_ram_gb/min_vram_gb ausgeblendet
    unchecked: int = 0         # ohne Volltext: Mindestwerte nicht prüfbar
    truncated: bool = False    # Suche wegen Zeitlimit vorzeitig beendet


# höchstens zwei Suchen gleichzeitig (jede startet einen eigenen Chromium; Container hat 1,5 GB)
_SEARCH_SLOTS = asyncio.Semaphore(2)
SEARCH_DEADLINE_SECONDS = 45.0   # nur das Blättern
SEARCH_TOTAL_SECONDS = 100.0     # Blättern plus Einzelabrufe


def _as_bool(value: Any) -> bool:
    """Interpret bool-like input (some MCP clients send strings)."""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "ja", "yes")
    return bool(value)


def _price(value: Any, name: str) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        raise SearchError(f"{name} muss eine Zahl sein")


def _category_in_url(url: str, category_id: int) -> bool:
    """True if the (final) URL still points at the requested category."""
    path = urlsplit(unquote(url)).path
    return re.search(rf"/(?:k0)?c{int(category_id)}(?:l\d+)?(?:\+|$)", path) is not None


def _normalize_attributes(attributes: Any) -> Dict[str, List[str]]:
    """Validate attribute filters and return {key: [values]}."""
    if isinstance(attributes, str):
        try:
            attributes = json.loads(attributes)
        except ValueError:
            raise SearchError("attributes muss ein Objekt sein, z.B. {\"notebooks.ram_s\": \"16gb\"}")
    if attributes is not None and not isinstance(attributes, dict):
        raise SearchError("attributes muss ein Objekt sein, z.B. {\"notebooks.ram_s\": \"16gb\"}")
    result: Dict[str, List[str]] = {}
    for key, value in (attributes or {}).items():
        if not _ATTR_KEY_RE.match(str(key)):
            raise SearchError(
                f"Ungültiger Filtername '{key}'. Erwartet z.B. 'notebooks.ram_s'. "
                "Gültige Namen liefert get_category_filters."
            )
        values = value if isinstance(value, (list, tuple)) else [value]
        if any(isinstance(v, bool) for v in values):
            raise SearchError(f"Ungültiger Wert für Filter '{key}': {value!r}")
        cleaned = [str(v).strip() for v in values if str(v).strip()]
        if not cleaned or not all(_ATTR_VAL_RE.match(v) for v in cleaned):
            raise SearchError(f"Ungültiger Wert für Filter '{key}': {value!r}")
        result[key] = cleaned
    return result


def build_search_request(
    page: int,
    category_id: Optional[int] = None,
    seller_type: Optional[str] = None,
    ad_type: Optional[str] = None,
    shipping: Optional[str] = None,
    buy_now: bool = False,
    min_price: Optional[int] = None,
    max_price: Optional[int] = None,
    attributes: Optional[Dict[str, Any]] = None,
    query: Optional[str] = None,
    location: Optional[str] = None,
    radius: Optional[int] = None,
    sort: Optional[str] = None,
) -> tuple:
    """Build (path, params, expected_tokens, attributes) for one results page.

    expected_tokens are substrings the final URL must contain; if Kleinanzeigen
    drops a filter (unknown value) it redirects, and the token goes missing.
    """
    if seller_type is not None and seller_type not in SELLER_TYPES:
        raise SearchError(f"seller_type muss einer von {SELLER_TYPES} sein")
    if ad_type is not None and ad_type not in AD_TYPES:
        raise SearchError(f"ad_type muss einer von {AD_TYPES} sein")
    if shipping is not None and shipping not in SHIPPING_VALUES:
        raise SearchError(f"shipping muss einer von {SHIPPING_VALUES} sein")
    if sort is not None and sort not in SORT_FIELDS:
        raise SearchError(f"sort muss einer von {tuple(SORT_FIELDS)} sein")
    attrs = _normalize_attributes(attributes)
    if attrs and category_id is None:
        raise SearchError("attributes erfordern category_id (siehe list_categories).")
    if category_id is not None:
        try:
            category_id = int(category_id)
        except (TypeError, ValueError):
            raise SearchError("category_id muss eine Zahl sein (siehe list_categories).")

    segments: List[str] = []
    expected: List[str] = []
    if seller_type:
        segments.append(f"anbieter:{seller_type}")
        expected.append(f"anbieter:{seller_type}")
    if ad_type:
        segments.append(f"anzeige:{ad_type}")
        expected.append(f"anzeige:{ad_type}")
    if shipping:
        segments.append(f"versand:{shipping}")
        expected.append(f"versand:{shipping}")
    if buy_now:
        segments.append("direktkaufen:aktiv")
        expected.append("direktkaufen:aktiv")
    min_price = _price(min_price, "min_price")
    max_price = _price(max_price, "max_price")
    if min_price is not None or max_price is not None:
        # Kleinanzeigen expects "preis:MIN:MAX" (the former "/preis:..../s-seite:N" returns an empty page)
        price = f"preis:{'' if min_price is None else min_price}:{'' if max_price is None else max_price}"
        segments.append(price)
        expected.append(price)
    segments.append(f"seite:{page}")

    if category_id is not None:
        # any valid slug works; "anzeigen" is reserved and answers 400
        # "c<ID>" without "k0": with "k0c<ID>" and no keywords the last path segment (e.g. "seite:1") is taken as search term
        path = "/s-kategorie/" + "/".join(segments) + f"/c{category_id}"
        for key, values in attrs.items():
            path += f"+{key}:{','.join(values)}"
    else:
        path = "/s-" + "/".join(segments)

    params: Dict[str, Any] = {}
    if query:
        params["keywords"] = query
    if location:
        params["locationStr"] = location
    if radius:
        params["radius"] = radius
    if sort:
        params["sortingField"] = SORT_FIELDS[sort]
    return path, params, expected, attrs


def _missing_filters(final_url: str, expected: List[str], attrs: Dict[str, List[str]],
                     category_id: Optional[int] = None) -> List[str]:
    """Return the requested filters that are not present in the final (redirected) URL path."""
    url = urlsplit(unquote(final_url)).path
    missing = [token for token in expected if token not in url]
    if category_id is not None and not _category_in_url(final_url, category_id):
        missing.append(f"category_id:{int(category_id)}")
    for key, values in attrs.items():
        m = re.search(re.escape(key) + r":([^+?&#/]*)", url)
        present = m.group(1) if m else ""
        for value in values:
            if not re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(value) + r"(?![A-Za-z0-9_.-])", present):
                missing.append(f"{key}:{value}")
    return missing


class KleinanzeigenClient:
    """
    Centralized client for interacting with Kleinanzeigen.de.
    Manages browser lifecycle and provides clean API for operations.
    """
    
    def __init__(self):
        self.base_url = "https://www.kleinanzeigen.de"
        self.playwright = None
        self.browser: Optional[Browser] = None
        
    async def __aenter__(self):
        """Async context manager entry - initializes browser."""
        await self.start()
        return self
        
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit - cleans up browser."""
        await self.close()
        
    async def start(self):
        """Initialize Playwright and browser."""
        try:
            self.playwright = await async_playwright().start()
            self.browser = await self.playwright.chromium.launch(
                headless=True,
                args=['--no-sandbox', '--disable-dev-shm-usage']
            )
            logger.info("Browser initialized successfully")
        except Exception as e:
            logger.error(f"Failed to start browser: {e}")
            raise SearchError(f"Browser initialization failed: {e}")
    
    async def close(self):
        """Clean up browser and Playwright resources."""
        try:
            if self.browser:
                await self.browser.close()
            if self.playwright:
                await self.playwright.stop()
            logger.info("Browser closed successfully")
        except Exception as e:
            logger.error(f"Error closing browser: {e}")
    
    async def search_listings(
        self,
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
        attributes: Optional[Dict[str, Any]] = None,
        sort: Optional[str] = None,
        max_age_days: Optional[int] = DEFAULT_MAX_AGE_DAYS,
        enrich: bool = True,
        enrich_limit: Optional[int] = None,
        min_ram_gb: Optional[int] = None,
        min_vram_gb: Optional[int] = None,
        strict: bool = False,
    ) -> SearchResult:
        """
        Search for listings with optional filters.

        Args:
            query: Search keywords (e.g., "fahrrad")
            location: Location or postal code (e.g., "10178")
            radius: Search radius in km
            min_price / max_price: Price range in EUR
            page_count: Maximum number of result pages to fetch (1-20, default 3)
            category_id: Kleinanzeigen category id (see list_categories)
            seller_type: "privat" or "gewerblich"
            ad_type: "angebote" or "gesuche"
            shipping: "ja" (Versand möglich) or "nein" (nur Abholung)
            buy_now: only listings with "Direkt kaufen"
            attributes: category filters, e.g. {"notebooks.ram_s": "16gb",
                "global.zustand": ["new", "like_new"]} (see get_category_filters)
            sort: "relevanz", "neueste" (default), "preis_aufsteigend", "preis_absteigend"
            max_age_days: hide listings older than this many days (default 183 = 6 months, 0 = no limit)
            enrich: fetch each listing page for full text (GPU, RAM), exact date and shipping cost
            enrich_limit: at most this many listings are fetched in detail (default 40; 100 when min_ram_gb/min_vram_gb is set)
            min_ram_gb / min_vram_gb: minimum RAM / graphics memory read from the listing text
            strict: with min_ram_gb/min_vram_gb also hide listings that do not state the value

        Raises:
            SearchError: If search operation fails or a filter was not accepted
        """
        if not self.browser:
            raise SearchError("Browser not initialized. Call start() first.")

        # Validate page_count
        if page_count < 1 or page_count > 20:
            page_count = max(1, min(20, page_count))
            logger.warning(f"page_count clamped to valid range: {page_count}")
        max_age_days = DEFAULT_MAX_AGE_DAYS if max_age_days is None else int(max_age_days)
        if max_age_days < 0:
            raise SearchError("max_age_days muss 0 (kein Limit) oder eine positive Zahl sein")
        if enrich_limit is None:  # Mindestwerte stehen nur im Volltext: dann möglichst alle prüfen
            enrich_limit = 100 if (min_ram_gb or min_vram_gb) else 40
        enrich_limit = max(0, min(100, int(enrich_limit)))
        # Datum steht nur in der Sortierung "neueste" chronologisch: nur dann kann früh abgebrochen werden
        effective_sort = sort or "neueste"

        filter_kwargs = dict(
            category_id=category_id, seller_type=seller_type, ad_type=ad_type, shipping=shipping,
            buy_now=buy_now, min_price=min_price, max_price=max_price, attributes=attributes,
            query=query, location=location, radius=radius, sort=effective_sort,
        )
        # Validate once up front (raises SearchError on bad input)
        build_search_request(1, **filter_kwargs)

        async with _SEARCH_SLOTS:
            return await self._search_locked(
                filter_kwargs, page_count, category_id, max_age_days, effective_sort, enrich, enrich_limit,
                min_ram_gb, min_vram_gb, strict,
            )

    async def _search_locked(self, filter_kwargs, page_count, category_id, max_age_days, effective_sort, enrich,
                             enrich_limit, min_ram_gb, min_vram_gb, strict) -> SearchResult:
        started = time.monotonic()
        truncated = False
        today = today_berlin()
        found: List[Listing] = []
        seen_ids = set()
        hidden_old = 0
        context = await self.browser.new_context(user_agent=USER_AGENT)
        page = None

        try:
            page = await context.new_page()
            for page_num in range(1, page_count + 1):
                path, params, expected, attrs = build_search_request(page_num, **filter_kwargs)
                current_url = self.base_url + path + ("?" + urlencode(params) if params else "")
                logger.info(f"Fetching page {page_num}: {current_url}")

                await page.goto(current_url, timeout=30000, wait_until="domcontentloaded")
                missing = _missing_filters(page.url, expected, attrs, category_id)
                if missing:
                    raise SearchError(
                        "Kleinanzeigen hat diese Filter nicht übernommen (ungültiger Name oder Wert): "
                        + ", ".join(missing)
                        + ". Gültige Filter liefert get_category_filters für die Kategorie."
                    )
                # Wait for either the listing container or "no results" message
                try:
                    await page.wait_for_selector(
                        "article[data-adid], .ad-listitem, .l-splitpage--no-results", timeout=10000
                    )
                except Exception as e:
                    logger.warning(f"Selector wait failed: {e}, continuing anyway")

                tiles = await self._extract_listings_from_page(page, today)
                new_count = 0
                # chronologisch sortiert: erst wenn die letzte datierte Kachel der Seite zu alt ist, ist der Rest älter
                dated = [t for t in tiles if t.age_days is not None]
                page_is_old = bool(max_age_days and dated and dated[-1].age_days > max_age_days)
                for item in tiles:
                    if item.adid in seen_ids:
                        continue
                    seen_ids.add(item.adid)
                    new_count += 1
                    if max_age_days and item.age_days is not None and item.age_days > max_age_days:
                        hidden_old += 1
                        continue
                    found.append(item)

                if not tiles and page_num == 1:
                    logger.warning("No results found on first page")
                    break
                # chronologisch sortiert und die erste zu alte Anzeige gesehen: der Rest ist älter
                if page_is_old and effective_sort == "neueste":
                    logger.info(f"Alterslimit erreicht auf Seite {page_num}")
                    break
                if not new_count:
                    break
                if time.monotonic() - started > SEARCH_DEADLINE_SECONDS and page_num < page_count:
                    truncated = True
                    logger.warning("Zeitlimit der Suche erreicht, weitere Seiten entfallen")
                    break

            if enrich and found and enrich_limit:
                to_fetch = found
                if min_ram_gb or min_vram_gb:
                    # was schon aus der Kachel sicher durchfällt, braucht keinen Abruf: Budget für den Rest sparen
                    to_fetch = [
                        i for i in found
                        if (not min_ram_gb or ram_passes(i, int(min_ram_gb), False))
                        and (not min_vram_gb or vram_passes(i, int(min_vram_gb), False))
                    ]
                remaining = max(15.0, SEARCH_TOTAL_SECONDS - (time.monotonic() - started))
                await self._enrich_listings(context, to_fetch[:enrich_limit], today, budget_seconds=remaining)
            # Anzeigen ohne Kacheldatum (angeheftete) und nach dem Abruf zu alt: jetzt entfernen
            kept: List[Listing] = []
            hidden_filtered = 0
            unchecked = 0
            for item in found:
                if max_age_days and item.age_days is not None and item.age_days > max_age_days:
                    hidden_old += 1
                    continue
                if (min_ram_gb and not ram_passes(item, int(min_ram_gb), False)) or \
                        (min_vram_gb and not vram_passes(item, int(min_vram_gb), False)):
                    hidden_filtered += 1  # Wert bekannt und zu klein
                    continue
                unknown = bool(min_ram_gb and item.ram_gb is None) or \
                    bool(min_vram_gb and item.vram_gb is None and item.vram_min is None)
                if unknown and strict:
                    hidden_filtered += 1  # Wert nicht genannt
                    continue
                if unknown and not item.enriched:
                    unchecked += 1        # Wert unbekannt, Anzeige nicht einzeln geprüft
                kept.append(item)

            logger.info(f"Search completed: {len(kept)} listings kept, {hidden_old} too old")
            return SearchResult(items=kept, hidden_old=hidden_old, max_age_days=max_age_days,
                                enriched=sum(1 for i in kept if i.enriched), hidden_filtered=hidden_filtered,
                                unchecked=unchecked, truncated=truncated)

        except SearchError:
            raise
        except Exception as e:
            logger.error(f"Search failed: {e}")
            raise SearchError(f"Failed to search listings: {e}")
        finally:
            if page:
                await page.close()
            await context.close()

    async def list_categories(self, category_id: Optional[int] = None) -> List[Dict[str, str]]:
        """List categories: all main/sub categories from the start page, or the
        sub categories of one category."""
        if not self.browser:
            raise SearchError("Browser not initialized. Call start() first.")
        url = self.base_url + "/" if category_id is None else f"{self.base_url}/s-kategorie/c{int(category_id)}"
        context = await self.browser.new_context(user_agent=USER_AGENT)
        page = None
        try:
            page = await context.new_page()
            await page.goto(url, timeout=30000, wait_until="domcontentloaded")
            if category_id is not None and not _category_in_url(page.url, category_id):
                raise SearchError(f"Kategorie {int(category_id)} ist unbekannt (siehe list_categories ohne Argument).")
            try:
                await page.wait_for_selector("a[href]", timeout=10000)
            except Exception:
                pass
            scope = "aside a[href]" if category_id is not None else "a[href]"
            links = await page.eval_on_selector_all(
                scope,
                "els => els.map(a => [a.textContent.trim(), a.getAttribute('href')])",
            )
            crumbs = []
            if category_id is not None:
                crumbs = await page.eval_on_selector_all(
                    "nav[aria-label='Pfadnavigation'] a[href]",
                    "els => els.map(a => a.getAttribute('href'))",
                )
        except SearchError:
            raise
        except Exception as e:
            raise SearchError(f"Kategorien konnten nicht gelesen werden: {e}")
        finally:
            if page:
                await page.close()
            await context.close()

        # the category itself and its parents (breadcrumb) are no sub categories
        skip = {str(int(category_id))} if category_id is not None else set()
        for href in crumbs:
            m = re.search(r"c(\d+)(?:l\d+)?$", (href or "").split("?")[0])
            if m:
                skip.add(m.group(1))
        found: Dict[str, Dict[str, str]] = {}
        for text, href in links:
            href = (href or "").split("?")[0]
            if ":" in href:
                continue
            m = re.search(r"/s-[^/]+(?:/[^/]+)*?/(?:k0)?c(\d+)$", href)
            if not m:
                continue
            cid = m.group(1)
            name = re.sub(r"[\d.]+$", "", re.sub(r"\s+", " ", text)).strip() if category_id is not None else re.sub(r"\s+", " ", text)
            if name and cid not in found and cid not in skip:
                found[cid] = {"id": cid, "name": name}
        return list(found.values())

    async def get_category_filters(self, category_id: int, query: Optional[str] = None) -> Dict[str, Any]:
        """Read the filters Kleinanzeigen offers for one category.

        Returns {"category": str, "filters": [{"label", "key", "values": [{"value","label","count"}]}]}
        where "key" is the attribute name for search_listings(attributes=...)."""
        if not self.browser:
            raise SearchError("Browser not initialized. Call start() first.")
        url = f"{self.base_url}/s-kategorie/c{int(category_id)}"
        if query:
            url += "?" + urlencode({"keywords": query})
        context = await self.browser.new_context(user_agent=USER_AGENT)
        page = None
        try:
            page = await context.new_page()
            await page.goto(url, timeout=30000, wait_until="domcontentloaded")
            if not _category_in_url(page.url, category_id):
                raise SearchError(f"Kategorie {int(category_id)} ist unbekannt (siehe list_categories ohne Argument).")
            try:
                await page.wait_for_selector("aside h3", timeout=10000)
            except Exception:
                pass
            raw = await page.evaluate(
                """() => {
                    const out = []; let label = '';
                    const aside = document.querySelector('aside, [role=complementary]');
                    if (!aside) return {title: '', items: out};
                    aside.querySelectorAll('h3, a[href]').forEach(el => {
                        if (el.tagName === 'H3') { label = el.textContent.trim(); return; }
                        out.push([label, el.getAttribute('href') || '', el.getAttribute('aria-label') || '', el.textContent.trim()]);
                    });
                    const h1 = document.querySelector('h1');
                    const t = h1 ? ((h1.firstElementChild || h1).textContent || '').trim() : '';
                    return {title: t, items: out};
                }"""
            )
        except SearchError:
            raise
        except Exception as e:
            raise SearchError(f"Filter konnten nicht gelesen werden: {e}")
        finally:
            if page:
                await page.close()
            await context.close()

        groups: Dict[str, Dict[str, Any]] = {}
        for label, href, aria, text in raw["items"]:
            href = unquote(href)
            m = re.search(r"\+([a-z0-9_]+\.[a-z0-9_]+):([^+?&#/]+)$", href)
            if not m:
                continue
            key, value = m.group(1), m.group(2)
            vlabel = aria or text
            count = text[len(aria):].strip() if aria and text.startswith(aria) else ""
            g = groups.setdefault(key, {"label": label, "key": key, "values": []})
            g["values"].append({"value": value, "label": vlabel, "count": count})
        return {"category": raw["title"], "filters": list(groups.values())}

    async def _extract_listings_from_page(self, page: Page, today: Optional[date] = None) -> List[Listing]:
        """Extract listing data from a search results page (tile markup).

        Supports the current result markup (``article[data-adid]``, since 2026) as well as the legacy
        ``.ad-listitem`` markup. Reads title, price (+ struck-through old price), location, date
        ("Heute, 18:56" / "Gestern" / "05.12.2026") and shipping badge in one browser round trip.
        """
        try:
            raw = await page.evaluate(
                """() => Array.from(document.querySelectorAll('article[data-adid]'))
                    .filter(a => !a.closest('.is-topad, .badge-hint-pro-small-srp'))
                    .map(a => {
                        const txt = e => e ? (e.textContent || '').replace(/\\s+/g, ' ').trim() : '';
                        const leaf = Array.from(a.querySelectorAll('span, div, p'))
                            .filter(e => !e.children.length && txt(e)).map(txt);
                        const dateRe = /^(Heute|Gestern)\\b|^\\d{2}\\.\\d{2}\\.\\d{4}/;
                        const locRe = /^\\d{5}\\b/;
                        return {
                            adid: a.getAttribute('data-adid'),
                            href: a.getAttribute('data-href'),
                            title: txt(a.querySelector('h3 a, h2.text-module-begin a.ellipsis, h2 a, h3, h2')),
                            price: txt(a.querySelector('p.text-title3:not(.text-onSurfaceNonessential), p.aditem-main--middle--price-shipping--price')),
                            oldPrice: txt(a.querySelector('p.text-title3.text-onSurfaceNonessential')),
                            description: txt(a.querySelector('p.aditem-main--middle--description, h3 + p')),
                            location: leaf.find(t => locRe.test(t)) || txt(a.querySelector('.aditem-main--top--left')),
                            date: leaf.find(t => dateRe.test(t)) || txt(a.querySelector('.aditem-main--top--right')),
                            shipping: leaf.some(t => /Versand möglich/.test(t)) ? true : (leaf.some(t => /Nur Abholung/i.test(t)) ? false : null),
                            buyNow: leaf.some(t => /^Direkt kaufen$/.test(t)),
                        };
                    })"""
            )
        except Exception as e:
            logger.error(f"Failed to extract listings from page: {e}")
            return []

        results: List[Listing] = []
        seen_ids = set()
        for r in raw:
            adid, href = r.get("adid"), r.get("href")
            if not adid or not href or adid in seen_ids:
                continue
            seen_ids.add(adid)
            p = parse_price(r.get("price"))
            old = parse_price(r.get("oldPrice")) if r.get("oldPrice") and r["oldPrice"] != r.get("price") else {"price": None}
            item = Listing(
                adid=adid,
                url=f"{self.base_url}{href}",
                title=r.get("title") or "",
                description=r.get("description") or "",
                price=p["price"],
                negotiable=p["negotiable"],
                old_price=old["price"],
                location=r.get("location") or "",
                listing_date=parse_listing_date(r.get("date"), today),
                shipping=r.get("shipping"),
                buy_now=bool(r.get("buyNow")),
            )
            item.analyse(today)
            results.append(item)
        return results

    async def _enrich_listings(self, search_context, items: List[Listing], today: date,
                               concurrency: int = 4, budget_seconds: float = 100.0) -> None:
        """Fetch each listing page (without images/fonts/styles) for full text, exact date and shipping cost."""
        context = await self.browser.new_context(user_agent=USER_AGENT)
        sem = asyncio.Semaphore(concurrency)

        async def _block(route):
            req = route.request
            # nur das Server-HTML wird gebraucht: keine Skripte, Bilder, Fremdserver, Tracking
            if req.resource_type in ("image", "media", "font", "stylesheet", "script", "xhr", "fetch", "websocket", "eventsource") \
                    or not req.url.startswith("https://www.kleinanzeigen.de/"):
                await route.abort()
            else:
                await route.continue_()

        await context.route("**/*", _block)

        async def work(item: Listing) -> None:
            async with sem:
                page = None
                try:
                    page = await context.new_page()
                    resp = await page.goto(item.url, timeout=20000, wait_until="domcontentloaded")
                    if resp is not None and not resp.ok:
                        logger.warning(f"Detail page {item.adid}: HTTP {resp.status}")
                        return
                    # Das vom Server gelieferte HTML auswerten (nicht das DOM nach dem Nachladen per Skript):
                    # dort fehlen Merkmale und Beschreibung sonst gelegentlich.
                    raw_html = await resp.text() if resp else await page.content()
                    d = await page.evaluate(
                        """html => {
                            const doc = new DOMParser().parseFromString(html, 'text/html');
                            const txt = e => e ? (e.textContent || '').replace(/\\s+/g, ' ').trim() : '';
                            const main = doc.querySelector('main') || doc.body;
                            const dateEl = Array.from(main.querySelectorAll('span, div, p'))
                                .find(e => !e.children.length && /^\\s*\\d{2}\\.\\d{2}\\.\\d{4}\\s*$/.test(e.textContent));
                            const d = doc.querySelector('#viewad-description-text');
                            return {
                                desc: d ? (d.querySelectorAll('br').forEach(b => b.replaceWith('\\n')), d.textContent).replace(/[ \\t]+/g, ' ').trim() : '',
                                date: dateEl ? txt(dateEl) : '',
                                ship: txt(doc.querySelector('#viewad-main-info')) || txt(main).slice(0, 1500),
                                attrs: (__ATTRS_FN__)(doc),
                            };
                        }""".replace("__ATTRS_FN__", _ATTRS_FN),
                        raw_html,
                    )
                    if d.get("desc"):
                        item.description = d["desc"]
                    item.attrs = {k[:60]: v[:120] for k, v in (d.get("attrs") or [])}
                    ld = parse_listing_date(d.get("date"), today)
                    if ld and item.listing_date is None:  # Kacheldatum hat Vorrang (Detailseite enthält auch fremde Daten)
                        item.listing_date = ld
                    m = re.search(r"\+\s*Versand\s+ab\s+([\d.,]+)\s*€", d.get("ship") or "")
                    if m:
                        item.shipping_cost = parse_money(m.group(1))
                        item.shipping = True
                    elif item.shipping is None and re.search(r"Versand möglich", d.get("ship") or ""):
                        item.shipping = True
                    item.enriched = bool(d.get("desc") or d.get("attrs"))  # gelöschte/umgeleitete Anzeigen zählen nicht
                    item.analyse(today)
                except Exception as e:
                    logger.warning(f"Detail fetch failed for {item.adid}: {e}")
                finally:
                    if page:
                        await page.close()

        tasks = [asyncio.ensure_future(work(i)) for i in items]
        try:
            done, pending = await asyncio.wait(tasks, timeout=budget_seconds)
            if pending:
                logger.warning(f"Detail fetch budget exceeded, {len(pending)} listings stay without details")
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await context.close()

    async def get_listing_details(self, listing_id: str) -> ListingDetails:
        """
        Fetch complete details for a specific listing.
        
        Args:
            listing_id: The unique ad ID (e.g., "2937345678")
            
        Returns:
            ListingDetails object with complete information
            
        Raises:
            DetailFetchError: If detail fetch fails
        """
        if not self.browser:
            raise DetailFetchError("Browser not initialized. Call start() first.")
        
        url = f"{self.base_url}/s-anzeige/{listing_id}"
        context = await self.browser.new_context(
            user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        )
        # Bilder, Medien und Schriften werden nicht gebraucht (spart Zeit und Arbeitsspeicher)
        async def _skip_media(route):
            if route.request.resource_type in ("image", "media", "font"):
                await route.abort()
            else:
                await route.continue_()
        await context.route("**/*", _skip_media)
        page = await context.new_page()
        
        try:
            logger.info(f"Fetching details for listing {listing_id}")
            resp = await page.goto(url, timeout=30000, wait_until="domcontentloaded")
            try:
                raw_html = await resp.text() if resp else ""
            except Exception:
                raw_html = ""
            
            # Wait for view counter (optional, may not appear)
            try:
                await page.wait_for_selector("#viewad-cntr-num", state="visible", timeout=2500)
            except:
                logger.debug("View counter did not appear")
            
            # Extract all details
            details = await self._extract_listing_details(page, raw_html)
            logger.info(f"Successfully fetched details for {listing_id}")
            return details
            
        except Exception as e:
            logger.error(f"Failed to fetch listing details: {e}")
            raise DetailFetchError(f"Failed to fetch listing {listing_id}: {e}")
        finally:
            await page.close()
            await context.close()
    
    async def _extract_listing_details(self, page: Page, raw_html: str = "") -> ListingDetails:
        """Extract complete listing information from detail page."""
        # Helper functions for extraction
        async def get_text(selector: str, default: str = "") -> str:
            element = await page.query_selector(selector)
            if element:
                text = await element.inner_text()
                return text.strip()
            return default
        
        async def get_texts(selector: str) -> List[str]:
            elements = await page.query_selector_all(selector)
            texts = []
            for elem in elements:
                text = await elem.inner_text()
                if text.strip():
                    texts.append(text.strip())
            return texts
        
        # Extract basic info
        ad_id = await get_text("#viewad-ad-id-box > ul > li:nth-child(2)", "[ERROR] ID not found")
        categories = await get_texts(".breadcrump-link")
        title = await get_text("#viewad-title", "[ERROR] Title not found")
        
        # Determine status
        status = "active"
        title_element = await page.query_selector("#viewad-title")
        if title_element:
            title_text = await title_element.inner_text()
            if "Verkauft" in title_text:
                status = "sold"
            elif "Reserviert •" in title_text:
                status = "reserved"
            elif "Gelöscht •" in title_text:
                status = "deleted"
        
        if await page.query_selector(".badge-sold"):
            status = "sold"
        
        # Clean title
        if " • " in title:
            title = title.split(" • ")[-1].strip()
        
        # Extract price
        price_text = await get_text("#viewad-price")
        price = self._parse_price(price_text)
        
        # Extract views
        views = await get_text("#viewad-cntr-num", "0")
        
        # Extract description
        description = await get_text("#viewad-description-text")
        if description:
            description = re.sub(r'[ \t]+', ' ', description).strip()
            description = re.sub(r'\n+', '\n', description)
        
        # Extract images
        images = []
        image_elements = await page.query_selector_all("#viewad-image img")
        for img in image_elements:
            src = await img.get_attribute("src")
            if src:
                images.append(src)
        
        # Extract shipping info
        shipping = None
        shipping_text = await get_text(".boxedarticle--details--shipping")
        if shipping_text:
            if "Nur Abholung" in shipping_text:
                shipping = "pickup"
            elif "Versand" in shipping_text:
                shipping = "shipping"
        
        # Extract location
        location_text = await get_text("#viewad-locality")
        location = {"raw": location_text} if location_text else {}
        
        # Extract seller details
        # Zuerst das vom Server gelieferte HTML, dann das DOM nach dem Nachladen (siehe _enrich_listings).
        seller = {}
        try:
            if raw_html:
                html = await page.evaluate(
                    "html => (" + _SELLER_FN + ")(new DOMParser().parseFromString(html, 'text/html'))", raw_html)
                seller = parse_seller_html(html)
            if not seller.get("name"):
                seller = parse_seller_html(await page.evaluate("() => (" + _SELLER_FN + ")(document)"))
        except Exception as e:
            logger.warning(f"Seller block not readable: {e}")
        
        # Extract details section
        details = {}
        try:
            pairs = []
            if raw_html:
                pairs = await page.evaluate(
                    "html => (" + _ATTRS_FN + ")(new DOMParser().parseFromString(html, 'text/html'))", raw_html)
            if not pairs:
                pairs = await page.evaluate("() => (" + _ATTRS_FN + ")(document)")
            details = {k[:60]: v[:120] for k, v in pairs}
        except Exception as e:
            logger.warning(f"Details block not readable: {e}")
        
        # Extract features
        features = {}
        if await page.query_selector("#viewad-configuration"):
            feature_items = await page.query_selector_all("#viewad-configuration .addetailslist--detail")
            for item in feature_items:
                label_elem = await item.query_selector(".addetailslist--detail--label")
                value_elem = await item.query_selector(".addetailslist--detail--value")
                if label_elem and value_elem:
                    label = (await label_elem.inner_text()).strip()
                    value = (await value_elem.inner_text()).strip()
                    features[label] = value
        
        return ListingDetails(
            id=ad_id,
            categories=categories,
            title=title,
            status=status,
            price=price,
            delivery=shipping,
            location=location,
            views=views,
            description=description,
            images=images,
            details=details,
            features=features,
            seller=seller,
            extra_info={}
        )
    
    def _parse_price(self, price_text: str) -> Optional[str]:
        """Parse price from text, handling various formats."""
        if not price_text:
            return None
        
        # Remove common non-numeric characters
        cleaned = price_text.replace("€", "").replace("VB", "").replace(".", "").strip()
        
        # Return cleaned price or None if it's empty
        return cleaned if cleaned else None
