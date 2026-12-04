#!/usr/bin/env python3
"""Scrape current-month product news from Seven-Eleven Japan's 2026 news page."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString, Tag
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from playwright.sync_api import Browser, BrowserContext, Page, Playwright, TimeoutError as PlaywrightTimeoutError, sync_playwright


LOGGER = logging.getLogger("Japan7ElevenProductNewsSpider")


@dataclass(frozen=True)
class DocumentEvent:
    kind: str  # "text" or "image"
    value: str
    element: Tag


class Japan7ElevenProductNewsSpider:
    INDEX_URL = "https://www.sej.co.jp/company/news_release/news/2026.html"
    PRODUCT_MARKER_RE = re.compile(r"^\s*[■□]\s*(?P<name>.+?)\s*$")
    PRICE_RE = re.compile(r"(?:価格|販売価格)\s*[：:]\s*(?P<value>.+)")
    SALE_DATE_RE = re.compile(r"(?:発売日|販売日|発売期間|販売期間)\s*[：:]\s*(?P<value>.+)")
    REGION_RE = re.compile(r"(?:販売エリア|販売地域)\s*[：:]\s*(?P<value>.+)")
    DATE_IN_URL_RE = re.compile(r"/2026/(?P<stamp>\d{8,12})\.html(?:$|[?#])")
    VISIBLE_DATE_RE = re.compile(
        r"(?P<year>20\d{2})(?:[./-]|年)"
        r"(?P<month>1[0-2]|0?[1-9])(?:[./-]|月)"
        r"(?P<day>3[01]|[12]\d|0?[1-9])(?:日)?(?!\d)"
    )
    SKIP_IMAGE_RE = re.compile(
        r"(?:logo|icon|ico_|bnr|banner|breadcrumb|header|footer|sns|facebook|twitter|instagram|youtube|tiktok|mailmaga|btn_pagetop|/library/common/)",
        re.I,
    )
    STRUCTURAL_TAGS = {"script", "style", "noscript", "template", "svg"}

    JSON_SCHEMA = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Japan7ElevenProductNews",
        "type": "object",
        "required": ["source", "year", "month", "scraped_at", "release_count", "releases"],
        "properties": {
            "source": {"type": "string", "format": "uri"},
            "year": {"type": "integer"},
            "month": {"type": "integer", "minimum": 1, "maximum": 12},
            "scraped_at": {"type": "string", "format": "date-time"},
            "release_count": {"type": "integer", "minimum": 0},
            "releases": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["title", "published_date", "url", "products"],
                    "properties": {
                        "title": {"type": "string"},
                        "published_date": {"type": ["string", "null"], "format": "date"},
                        "url": {"type": "string", "format": "uri"},
                        "products": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": [
                                    "name", "price", "sale_date", "region",
                                    "description", "image_files", "image_url"
                                ],
                                "properties": {
                                    "name": {"type": "string"},
                                    "price": {"type": "string"},
                                    "sale_date": {"type": ["string", "null"]},
                                    "region": {"type": ["string", "null"]},
                                    "description": {"type": "string"},
                                    "image_files": {
                                        "type": "array",
                                        "items": {"type": "string"}
                                    },
                                    "image_url": {
                                        "type": "array",
                                        "items": {"type": "string", "format": "uri"}
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    def __init__(
        self,
        output_dir: str = "output",
        target_year: int = 2026,
        target_month: Optional[int] = None,
        timeout: int = 30,
        delay: float = 0.5,
        headless: bool = True,
        browser_channel: Optional[str] = None,
    ) -> None:
        self.output_dir = Path(output_dir)
        self.images_dir = self.output_dir / "images"
        self.target_year = target_year
        self.target_month = target_month or datetime.now().month
        self.timeout = timeout
        self.delay = delay
        self.headless = headless
        self.browser_channel = browser_channel
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)

        retry = Retry(
            total=3,
            connect=3,
            read=3,
            status=3,
            backoff_factor=1.0,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
        )
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None

        self.session = requests.Session()
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": "ja,en-US;q=0.8,en;q=0.6",
                "Referer": self.INDEX_URL,
            }
        )

    @staticmethod
    def _normalize_text(value: str) -> str:
        return re.sub(r"[\t\r\f\v ]+", " ", value.replace("\u3000", " ")).strip()

    def _start_browser(self) -> None:
        if self._browser is not None:
            return
        LOGGER.info("Starting Playwright Chromium")
        self._playwright = sync_playwright().start()
        launch_options = {"headless": self.headless}
        if self.browser_channel:
            launch_options["channel"] = self.browser_channel
        LOGGER.info(
            "Launching Chromium (headless=%s, channel=%s)",
            self.headless, self.browser_channel or "playwright",
        )
        self._browser = self._playwright.chromium.launch(**launch_options)
        self._context = self._browser.new_context(
            locale="ja-JP",
            timezone_id="Asia/Tokyo",
            viewport={"width": 1440, "height": 1200},
        )
        self._page = self._context.new_page()
        self._page.set_default_timeout(self.timeout * 1000)
        self._page.set_default_navigation_timeout(self.timeout * 1000)

    def _close_browser(self) -> None:
        if self._context is not None:
            self._context.close()
        if self._browser is not None:
            self._browser.close()
        if self._playwright is not None:
            self._playwright.stop()
        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None

    def _page_has_usable_content(self, page: Page) -> bool:
        try:
            html = page.content()
        except Exception:
            return False
        text = self._normalize_text(BeautifulSoup(html, "html.parser").get_text(" ", strip=True))
        blocked = any(token in text for token in ("Additional security check", "Imperva", "hCaptcha"))
        has_expected_content = "■" in text or bool(re.search(r"/2026/\d{8,12}\.html", html))
        return len(html) >= 5000 and has_expected_content and not blocked

    def fetch_soup(self, url: str) -> BeautifulSoup:
        """Load a rendered page and retain it for same-origin image downloads."""
        self._start_browser()
        assert self._context is not None
        last_error: Optional[BaseException] = None

        for attempt in range(1, 3):
            if self._page is not None:
                self._page.close()
            self._page = self._context.new_page()
            self._page.set_default_timeout(self.timeout * 1000)
            self._page.set_default_navigation_timeout(self.timeout * 1000)
            try:
                LOGGER.debug("Playwright goto (attempt %d/2): %s", attempt, url)
                response = self._page.goto(url, wait_until="commit", timeout=self.timeout * 1000)
                if response is not None and response.status >= 400:
                    raise RuntimeError(f"HTTP {response.status} returned for {url}")
                self._page.wait_for_selector("body", state="attached", timeout=self.timeout * 1000)
                try:
                    self._page.wait_for_load_state("domcontentloaded", timeout=min(self.timeout * 1000, 15000))
                except PlaywrightTimeoutError:
                    if not self._page_has_usable_content(self._page):
                        raise
                    LOGGER.warning("DOMContentLoaded timed out, but usable DOM was recovered: %s", url)
                html = self._page.content()
                if not self._page_has_usable_content(self._page):
                    raise RuntimeError(f"Rendered page is not usable: {url} (html_length={len(html)})")
                LOGGER.debug("Rendered %s characters from %s", len(html), url)
                return BeautifulSoup(html, "html.parser")
            except (PlaywrightTimeoutError, RuntimeError) as exc:
                last_error = exc
                if self._page_has_usable_content(self._page):
                    html = self._page.content()
                    LOGGER.warning("Navigation failed, but usable DOM was salvaged: %s (%s)", url, exc)
                    return BeautifulSoup(html, "html.parser")
                LOGGER.warning("Navigation attempt %d/2 failed: %s (%s)", attempt, url, exc)
                if attempt < 2:
                    time.sleep(2.0)

        raise RuntimeError(f"Unable to load {url} after 2 attempts") from last_error

    def _find_article_root(self, soup: BeautifulSoup) -> Tag:
        candidates = [
            "main article",
            "article",
            "main .news-detail",
            "main .newsDetail",
            "main .content",
            "main",
        ]
        for selector in candidates:
            for node in soup.select(selector):
                text = node.get_text(" ", strip=True)
                if "■" in text and ("価格：" in text or "価格:" in text):
                    LOGGER.debug("Article root selected with CSS selector: %s", selector)
                    return node
        if soup.body:
            LOGGER.warning("Article root not identified; falling back to <body>")
            return soup.body
        raise ValueError("HTML has no body element")

    def _iter_events(self, root: Tag, article_url: str) -> Iterator[DocumentEvent]:
        """Yield visible text and images once, in DOM order."""
        for descendant in root.descendants:
            if isinstance(descendant, NavigableString):
                parent = descendant.parent
                if not isinstance(parent, Tag) or parent.name in self.STRUCTURAL_TAGS:
                    continue
                text = self._normalize_text(str(descendant))
                if text:
                    yield DocumentEvent("text", text, parent)
            elif isinstance(descendant, Tag) and descendant.name == "img":
                src = descendant.get("data-src") or descendant.get("data-original") or descendant.get("src")
                if not src or src.startswith("data:"):
                    continue
                image_url = urljoin(article_url, src)
                marker = " ".join(
                    [image_url, descendant.get("class", [""])[0] if descendant.get("class") else "", descendant.get("alt", "")]
                )
                if self.SKIP_IMAGE_RE.search(marker):
                    continue
                yield DocumentEvent("image", image_url, descendant)

    @staticmethod
    def _is_hidden_or_navigation(element: Tag) -> bool:
        return element.find_parent(["nav", "header", "footer", "aside"]) is not None

    @staticmethod
    def _split_trailing_images(events: list[DocumentEvent]) -> tuple[list[DocumentEvent], list[DocumentEvent]]:
        """Move a trailing image run forward only after the current product already has an image.

        A product's normal layout often ends with its only image immediately before
        the next ■/□ marker. Moving every trailing image forward therefore strips
        valid images such as ちいかわ 三ツ星のオムライス. The exceptional CMS layout
        places the next product's image after the current product has already had
        its own image. Require that earlier image before reassigning the trailing run.
        """
        split_at = len(events)
        while split_at > 0 and events[split_at - 1].kind == "image":
            split_at -= 1
        if split_at == len(events):
            return events, []
        has_earlier_image = any(event.kind == "image" for event in events[:split_at])
        if not has_earlier_image:
            return events, []
        return events[:split_at], events[split_at:]

    def _segment_products(self, events: list[DocumentEvent]) -> list[tuple[str, list[DocumentEvent]]]:
        """Segment products and assign images placed immediately before a marker forward.

        Seven-Eleven pages normally place images inside a product segment, but some
        CMS rows place the next product image immediately before its ■/□ heading.
        An uninterrupted image run directly before a marker therefore belongs to
        the product introduced by that marker, not to the previous product.
        """
        segments: list[tuple[str, list[DocumentEvent]]] = []
        current_name: Optional[str] = None
        current_events: list[DocumentEvent] = []
        pending_images: list[DocumentEvent] = []

        for event in events:
            marker = self.PRODUCT_MARKER_RE.match(event.value) if event.kind == "text" else None
            if marker and not self._is_hidden_or_navigation(event.element):
                if current_name is not None:
                    completed_events, pending_images = self._split_trailing_images(current_events)
                    segments.append((current_name, completed_events))
                    if pending_images:
                        LOGGER.debug(
                            "Reassigned %d pre-marker image(s) to product: %s",
                            len(pending_images),
                            self._normalize_text(marker.group("name")),
                        )
                current_name = self._normalize_text(marker.group("name"))
                current_events = list(pending_images)
                pending_images = []
                LOGGER.debug("Product marker found: %s", current_name)
            elif current_name is not None:
                current_events.append(event)
            elif event.kind == "image":
                # Preserve images occurring immediately before the first product marker.
                pending_images.append(event)
            elif pending_images:
                # A non-image before the first marker means those images are not adjacent.
                pending_images = []

        if current_name is not None:
            segments.append((current_name, current_events))
        return segments

    def _rebalance_missing_segment_images(
        self,
        segments: list[tuple[str, list[DocumentEvent]]],
    ) -> list[tuple[str, list[DocumentEvent]]]:
        """Repair the CMS pattern where the next product image precedes its marker.

        Only move one image when the current priced product has no image and the
        previous priced product has at least two images. This preserves normal
        single-image products while recovering the extra image that belongs to the
        following product.
        """
        adjusted = [(name, list(events)) for name, events in segments]
        for index in range(1, len(adjusted)):
            current_name, current_events = adjusted[index]
            previous_name, previous_events = adjusted[index - 1]
            current_has_price = any(
                event.kind == "text" and self.PRICE_RE.search(event.value)
                for event in current_events
            )
            previous_has_price = any(
                event.kind == "text" and self.PRICE_RE.search(event.value)
                for event in previous_events
            )
            current_images = [event for event in current_events if event.kind == "image"]
            previous_image_indices = [
                event_index
                for event_index, event in enumerate(previous_events)
                if event.kind == "image"
            ]
            if (
                current_has_price
                and previous_has_price
                and not current_images
                and len(previous_image_indices) >= 2
            ):
                move_index = previous_image_indices[-1]
                moved_image = previous_events.pop(move_index)
                current_events.insert(0, moved_image)
                LOGGER.debug(
                    "Rebalanced one image from %s to image-less product: %s",
                    previous_name,
                    current_name,
                )
        return adjusted

    @staticmethod
    def _is_supported_retail_product(product: dict) -> bool:
        """Exclude price-like service entries without region and merchandise image."""
        return bool(product.get("region") or product.get("image_url"))

    def _looks_like_subproduct_name(self, text: str, group_name: str) -> bool:
        text = self._normalize_text(text)
        if not 2 <= len(text) <= 120 or text == group_name or text.startswith("※"):
            return False
        if self.PRICE_RE.search(text) or self.SALE_DATE_RE.search(text) or self.REGION_RE.search(text):
            return False
        if text in {"以上", "注意事項", "ニュースリリース", "PDFファイル"}:
            return False
        if re.search(r"(?:です|ます|ございます)[。！!]?$", text):
            return False
        return True

    def _split_multi_product_segment(
        self,
        group_name: str,
        events: list[DocumentEvent],
    ) -> list[tuple[str, list[DocumentEvent]]]:
        """Split a marker group containing multiple child name + price blocks."""
        price_indices = [
            index
            for index, event in enumerate(events)
            if event.kind == "text" and self.PRICE_RE.search(event.value)
        ]
        if len(price_indices) <= 1:
            return []

        child_starts: list[tuple[int, str]] = []
        lower_bound = 0
        for price_index in price_indices:
            candidate_index: Optional[int] = None
            candidate_name: Optional[str] = None
            for index in range(price_index - 1, lower_bound - 1, -1):
                event = events[index]
                if event.kind == "image":
                    break
                if event.kind != "text":
                    continue
                if self._looks_like_subproduct_name(event.value, group_name):
                    candidate_index = index
                    candidate_name = self._normalize_text(event.value)
                    break
            if candidate_index is None or candidate_name is None:
                LOGGER.debug(
                    "Multi-product split rejected for %s: no child name before price event %d",
                    group_name, price_index,
                )
                return []
            if child_starts and candidate_index <= child_starts[-1][0]:
                return []
            child_starts.append((candidate_index, candidate_name))
            lower_bound = price_index + 1

        result: list[tuple[str, list[DocumentEvent]]] = []
        for position, (start_index, child_name) in enumerate(child_starts):
            end_index = child_starts[position + 1][0] if position + 1 < len(child_starts) else len(events)
            child_events = events[start_index + 1:end_index]
            result.append((child_name, child_events))

        LOGGER.info(
            "Expanded multi-product group: %s -> %d products",
            group_name, len(result),
        )
        return result

    @staticmethod
    def _is_post_product_section_heading(event: DocumentEvent) -> bool:
        """Detect a new article section after a product without requiring another ■ marker."""
        if event.kind != "text":
            return False
        text = event.value.strip()
        if not text or len(text) > 120:
            return False
        if text.startswith(("価格", "販売価格", "発売日", "販売日", "販売エリア", "※")):
            return False
        element = event.element
        if element.name in {"h2", "h3", "h4", "h5", "h6"}:
            return True
        if element.find_parent(["h2", "h3", "h4", "h5", "h6"]) is not None:
            return True
        # SEJ article sub-sections are also commonly rendered as underlined/bold text.
        if element.name in {"strong", "b", "u"} or element.find_parent(["strong", "b", "u"]) is not None:
            return text.endswith(("販売", "実施", "展開", "コメント", "お知らせ"))
        return False

    @staticmethod
    def _collapse_pre_price_image_cluster(events: list[DocumentEvent]) -> list[DocumentEvent]:
        """Treat 3+ adjacent pre-price images as one visual block and keep its first image."""
        price_index = next(
            (
                index
                for index, event in enumerate(events)
                if event.kind == "text" and Japan7ElevenProductNewsSpider.PRICE_RE.search(event.value)
            ),
            None,
        )
        if price_index is None:
            return events
        first_image = next(
            (index for index, event in enumerate(events[:price_index]) if event.kind == "image"),
            None,
        )
        if first_image is None:
            return events
        image_indices = [
            index for index in range(first_image, price_index) if events[index].kind == "image"
        ]
        intervening_text = any(
            events[index].kind == "text" for index in range(first_image, price_index)
        )
        if len(image_indices) < 3 or intervening_text:
            return events
        keep = image_indices[0]
        remove = set(image_indices[1:])
        return [event for index, event in enumerate(events) if index not in remove]

    def _parse_segment(self, name: str, events: list[DocumentEvent], article_url: str, product_index: int) -> Optional[dict]:
        price: Optional[str] = None
        sale_date: Optional[str] = None
        region: Optional[str] = None
        description_lines: list[str] = []
        images: list[dict] = []
        seen_images: set[str] = set()
        price_event_index: Optional[int] = None

        for index, event in enumerate(events):
            if event.kind == "image":
                if event.value not in seen_images:
                    seen_images.add(event.value)
                    images.append(
                        {
                            "source_url": event.value,
                            "local_path": None,
                            "alt": self._normalize_text(event.element.get("alt", "")),
                        }
                    )
                continue

            text = event.value
            if (
                price_event_index is not None
                and region is not None
                and self._is_post_product_section_heading(event)
            ):
                LOGGER.debug("Product section ended before article subsection: %s", text)
                break
            price_match = self.PRICE_RE.search(text)
            if price is None and price_match:
                price = self._normalize_text(price_match.group("value"))
                price_event_index = index
                continue

            date_match = self.SALE_DATE_RE.search(text)
            if sale_date is None and date_match:
                sale_date = self._normalize_text(date_match.group("value"))
                continue

            region_match = self.REGION_RE.search(text)
            if region is None and region_match:
                region = self._normalize_text(region_match.group("value"))
                continue

            if price_event_index is not None and index > price_event_index:
                if self._is_description_text(text):
                    description_lines.append(text)

        if not price:
            LOGGER.debug("Skipped marker without price: %s", name)
            return None

        # All images within this marker-to-next-marker segment belong to this product.
        for image_index, image in enumerate(images, start=1):
            image["local_path"] = self._download_image(
                image["source_url"], article_url, product_index, image_index
            )

        product = {
            "name": name,
            "price": price,
            "sale_date": sale_date,
            "region": region,
            "description": "\n".join(dict.fromkeys(description_lines)).strip(),
            "image_files": [image["local_path"] for image in images if image["local_path"]],
            "image_url": [image["source_url"] for image in images],
        }
        LOGGER.info("Parsed product: %s (images=%d)", name, len(images))
        return product

    @staticmethod
    def _is_description_text(text: str) -> bool:
        metadata_prefixes = (
            "価格", "販売価格", "発売日", "販売日", "発売期間", "販売期間",
            "販売エリア", "実施期間", "応募締切", "対象者", "賞品", "内容：", "対象商品：",
        )
        if text.startswith(metadata_prefixes) or text.startswith("※"):
            return False
        if text in {"以上", "ニュースリリース", "PDFファイル"}:
            return False
        return len(text) >= 2

    def _download_image(self, image_url: str, article_url: str, product_index: int, image_index: int) -> Optional[str]:
        """Download through the live article page, preserving browser security state."""
        article_stamp_match = self.DATE_IN_URL_RE.search(article_url)
        article_id = article_stamp_match.group("stamp") if article_stamp_match else "article"
        parsed = urlparse(image_url)
        suffix = Path(parsed.path).suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif"}:
            suffix = ".jpg"
        digest = hashlib.sha1(image_url.encode("utf-8")).hexdigest()[:10]
        filename = f"{article_id}_p{product_index:02d}_i{image_index:02d}_{digest}{suffix}"
        destination = self.images_dir / filename

        if destination.exists() and destination.stat().st_size > 0:
            LOGGER.debug("Image already exists, reused: %s", destination)
            return destination.relative_to(self.output_dir).as_posix()

        if self._page is None or self._page.is_closed():
            LOGGER.warning("Image download skipped because article page is unavailable: %s", image_url)
            return None

        script = """
        async ({url}) => {
            const response = await fetch(url, {
                method: 'GET',
                credentials: 'include',
                cache: 'force-cache',
                headers: {Accept: 'image/avif,image/webp,image/apng,image/*,*/*;q=0.8'}
            });
            if (!response.ok) {
                return {ok: false, status: response.status, contentType: response.headers.get('content-type') || ''};
            }
            const contentType = response.headers.get('content-type') || '';
            if (!contentType.toLowerCase().startsWith('image/')) {
                return {ok: false, status: response.status, contentType};
            }
            const bytes = new Uint8Array(await response.arrayBuffer());
            const chunkSize = 0x8000;
            let binary = '';
            for (let offset = 0; offset < bytes.length; offset += chunkSize) {
                binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize));
            }
            return {ok: true, status: response.status, contentType, data: btoa(binary), size: bytes.length};
        }
        """

        last_error: Optional[BaseException] = None
        for attempt in range(1, 3):
            try:
                result = self._page.evaluate(script, {"url": image_url})
                if not result.get("ok"):
                    raise RuntimeError(
                        f"HTTP {result.get('status')} content-type={result.get('contentType')!r}"
                    )
                content = base64.b64decode(result["data"], validate=True)
                if not content:
                    raise ValueError("empty image response")
                destination.write_bytes(content)
                LOGGER.debug(
                    "Downloaded image through browser page: %s -> %s (%d bytes)",
                    image_url, destination, len(content),
                )
                return destination.relative_to(self.output_dir).as_posix()
            except Exception as exc:
                last_error = exc
                LOGGER.warning("Image download attempt %d/2 failed: %s (%s)", attempt, image_url, exc)
                if attempt < 2:
                    time.sleep(1.0)

        LOGGER.warning("Image download failed after 2 attempts: %s (%s)", image_url, last_error)
        return None

    def parse_news(self, url: str, soup: Optional[BeautifulSoup] = None, listed_published_date: Optional[str] = None) -> dict:
        soup = soup or self.fetch_soup(url)
        root = self._find_article_root(soup)
        events = list(self._iter_events(root, url))
        segments = self._segment_products(events)
        segments = self._rebalance_missing_segment_images(segments)
        LOGGER.debug("Segment count for %s: %d", url, len(segments))

        products = []
        next_product_index = 1
        for name, segment_events in segments:
            price_count = sum(
                1
                for event in segment_events
                if event.kind == "text" and self.PRICE_RE.search(event.value)
            )
            child_segments = (
                self._split_multi_product_segment(name, segment_events)
                if price_count > 1
                else []
            )
            targets = child_segments or [(name, segment_events)]
            for target_name, target_events in targets:
                target_events = self._collapse_pre_price_image_cluster(target_events)
                product = self._parse_segment(
                    target_name,
                    target_events,
                    url,
                    next_product_index,
                )
                if product:
                    if not self._is_supported_retail_product(product):
                        LOGGER.debug(
                            "Skipped price-like entry without region or product image: %s",
                            product["name"],
                        )
                        continue
                    products.append(product)
                    next_product_index += 1

        heading = root.select_one("h1") or soup.select_one("h1")
        title = self._normalize_text(heading.get_text(" ", strip=True)) if heading else ""
        if not title and soup.title:
            title = self._normalize_text(soup.title.get_text(" ", strip=True).split("｜")[0])

        published_date = listed_published_date
        if published_date is None:
            stamp_match = self.DATE_IN_URL_RE.search(url)
            if stamp_match:
                try:
                    published_date = datetime.strptime(stamp_match.group("stamp")[:8], "%Y%m%d").date().isoformat()
                except ValueError:
                    LOGGER.warning("Could not infer published date from URL: %s", url)

        return {"title": title, "published_date": published_date, "url": url, "products": products}

    def _extract_news_item_date(self, container: Tag, url: str) -> Optional[datetime]:
        """Use the displayed list date; fall back to the URL only when absent."""
        text = self._normalize_text(container.get_text(" ", strip=True))
        match = self.VISIBLE_DATE_RE.search(text)
        if match:
            try:
                return datetime(int(match.group("year")), int(match.group("month")), int(match.group("day")))
            except ValueError:
                LOGGER.warning("Invalid visible date in news item: %s", text[:120])
        match = self.DATE_IN_URL_RE.search(url)
        if match:
            try:
                return datetime.strptime(match.group("stamp")[:8], "%Y%m%d")
            except ValueError:
                LOGGER.warning("Invalid date in news URL, skipped: %s", url)
        return None

    def get_current_month_product_news(self) -> list[dict]:
        soup = self.fetch_soup(self.INDEX_URL)
        result: dict[str, dict] = {}

        all_links = soup.select("a[href]")
        LOGGER.debug("Index anchors found: %d", len(all_links))
        for link in all_links:
            href = link.get("href", "")
            url = urljoin(self.INDEX_URL, href)
            if not self.DATE_IN_URL_RE.search(url):
                continue
            container = link.find_parent("li")
            if container is None:
                LOGGER.debug("Skipped link outside a news-list item: %s", url)
                continue
            date = self._extract_news_item_date(container, url)
            if date is None or date.year != self.target_year or date.month != self.target_month:
                continue

            # Require an explicit 商品 category badge in the same news-list item.
            # The title text itself may contain 商品 without being category-tagged.
            labels = {
                self._normalize_text(node.get_text(" ", strip=True))
                for node in container.find_all(["span", "em", "strong"], recursive=True)
            }
            if "商品" not in labels:
                LOGGER.debug("Skipped non-product news: %s (labels=%s)", url, sorted(labels))
                continue

            result[url] = {
                "title": self._normalize_text(link.get_text(" ", strip=True)),
                "url": url,
                "published_date": date.date().isoformat(),
            }
            LOGGER.debug("Product news selected: %s", url)

        return list(result.values())

    def run(self, urls: Optional[list[str]] = None) -> Path:
        try:
            news_items = [{"url": url} for url in urls] if urls else self.get_current_month_product_news()
            if not news_items:
                raise RuntimeError(
                    f"No product news found for {self.target_year}-{self.target_month:02d}; "
                    "the output file was not overwritten. Run with --debug to inspect filtering."
                )
            LOGGER.info("Selected %d product-news releases", len(news_items))
            news_results = []
            failed_urls: list[str] = []
            for index, item in enumerate(news_items, start=1):
                try:
                    LOGGER.info("Parsing news %d/%d: %s", index, len(news_items), item["url"])
                    parsed = self.parse_news(item["url"], listed_published_date=item.get("published_date"))
                    if not parsed["products"]:
                        LOGGER.warning(
                            "Release excluded because no priced products were parsed: %s",
                            item["url"],
                        )
                        continue
                    news_results.append(parsed)
                except Exception:
                    failed_urls.append(item["url"])
                    LOGGER.exception("News parsing failed: %s", item["url"])
                if self.delay > 0 and index < len(news_items):
                    time.sleep(self.delay)
            if not news_results and failed_urls and len(failed_urls) == len(news_items):
                raise RuntimeError(
                    "All selected news pages failed; the output file was not overwritten. "
                    f"Failed URLs: {failed_urls}"
                )
        finally:
            self._close_browser()

        payload = {
            "source": self.INDEX_URL,
            "year": self.target_year,
            "month": self.target_month,
            "scraped_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "release_count": len(news_results),
            "releases": news_results,
        }
        output_path = self.output_dir / "japan_7eleven_products.json"
        schema_path = self.output_dir / "japan_7eleven_products.schema.json"
        output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        schema_path.write_text(json.dumps(self.JSON_SCHEMA, ensure_ascii=False, indent=2), encoding="utf-8")
        LOGGER.info("JSON written: %s", output_path)
        LOGGER.info("JSON Schema written: %s", schema_path)
        return output_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Scrape Seven-Eleven Japan product news")
    parser.add_argument("--output-dir", default="output")
    parser.add_argument("--year", type=int, default=2026)
    parser.add_argument("--month", type=int, choices=range(1, 13), default=None)
    parser.add_argument("--url", action="append", dest="urls", help="Parse a specific news URL; repeatable")
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--delay", type=float, default=0.5)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--headed", action="store_true", help="Show the browser window")
    parser.add_argument(
        "--browser-channel", choices=("chrome", "msedge"), default=None,
        help="Use installed Google Chrome or Microsoft Edge",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        spider = Japan7ElevenProductNewsSpider(
            output_dir=args.output_dir,
            target_year=args.year,
            target_month=args.month,
            timeout=args.timeout,
            delay=args.delay,
            headless=not args.headed,
            browser_channel=args.browser_channel,
        )
        output = spider.run(args.urls)
        print(output)
        return 0
    except Exception:
        LOGGER.exception("Spider terminated")
        return 1


if __name__ == "__main__":
    sys.exit(main())
