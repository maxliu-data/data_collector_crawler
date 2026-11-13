#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TaiwanFamilyMartSpider

擷取台灣 FamilyMart 全家「最夯新品」頁中的「美味鮮食」新品分類（classList0）

頁面使用 JavaScript/modal 呈現商品內容，預設以 Playwright 渲染並只讀取「美味鮮食」分類。
輸出統一 convenience_store_product_collection JSON Schema 1.0。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

SOURCE_URL = "https://www.family.com.tw/Marketing/zh/FreshFood/Product#classList0"
PAGE_URL = "https://www.family.com.tw/Marketing/zh/FreshFood/Product"
BASE_URL = "https://www.family.com.tw"
TZ_TAIPEI = timezone(timedelta(hours=8))

PRICE_RE = re.compile(r"(?:原價|售價|特價)?\s*\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*元?")
DATE_RE = re.compile(r"(?:上市|販售|發售|開賣)日期?\s*[：:]?\s*(\d{2,4})[./-](\d{1,2})[./-](\d{1,2})")
CATEGORY_TABS = (
    ("classList0", "美味鮮食", "fresh_food"),
)
CARD_SELECTORS = (
    ".product-item", ".product_item", ".product-list > li", ".product_list > li",
    ".productBox", ".product-box", ".item", ".card", "article",
)
NAME_SELECTORS = (
    ".product-name", ".product_name", ".name", ".title", ".item-title",
    ".product-title", "h2", "h3", "h4",
)
DESC_SELECTORS = (
    ".product-description", ".product_desc", ".description", ".desc", ".intro",
    ".content", ".txt", "p",
)
NOISE_NAMES = {"more", "Share", "美味鮮食", "FamiCollection", "發燒新品", "最夯新品"}


@dataclass
class Product:
    category_anchor: str
    category_name: str
    category_code: str
    name: str
    amount: Decimal
    price_raw: str
    description: Optional[str]
    release_date: Optional[str]
    release_raw: Optional[str]
    image_url: Optional[str]
    image_alt: Optional[str]
    product_url: Optional[str]
    source_product_id: Optional[str]
    is_limited_store: bool
    description_method: Optional[str] = None
    limitations: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def clean(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    text = " ".join(value.replace("\u3000", " ").replace("\ufeff", " ").split()).strip()
    return text or None


def canonicalize(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    parsed = urlsplit(urljoin(BASE_URL, value))
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), parsed.query, ""))


def parse_decimal(value: str) -> Optional[Decimal]:
    try:
        return Decimal(value.replace(",", ""))
    except InvalidOperation:
        return None


def parse_date(text: str) -> tuple[Optional[str], Optional[str]]:
    match = DATE_RE.search(text)
    if not match:
        return None, None
    try:
        year = int(match.group(1))
        if year < 1911:
            year += 1911
        parsed = date(year, int(match.group(2)), int(match.group(3))).isoformat()
        return parsed, clean(match.group(0))
    except ValueError:
        return None, clean(match.group(0))


def source_id(product_url: Optional[str], image_url: Optional[str], name: str) -> Optional[str]:
    for value in (product_url, image_url):
        if not value:
            continue
        for pattern in (
            r"(?:id|pid|productid|productId|code|sn)=([A-Za-z0-9_-]+)",
            r"/([A-Za-z0-9_-]{6,})(?:\.[A-Za-z]+)?$",
        ):
            match = re.search(pattern, value)
            if match:
                return match.group(1)
    return None


class TaiwanFamilyMartSpider:
    def __init__(self, timeout: float = 35, wait_ms: int = 1200,
                 raw_dir: Optional[Path] = None, headed: bool = False,
                 cdp_url: Optional[str] = None,
                 image_dir: Optional[Path] = None) -> None:
        self.timeout = timeout
        self.wait_ms = wait_ms
        self.raw_dir = raw_dir
        self.headed = headed
        self.cdp_url = cdp_url
        self.image_dir = image_dir
        if raw_dir:
            raw_dir.mkdir(parents=True, exist_ok=True)
        if image_dir:
            image_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _candidate_cards(scope: Tag) -> list[Tag]:
        candidates: list[Tag] = []
        # Price-anchored search is more robust than generic .item selectors.
        for text_node in scope.find_all(string=lambda value: bool(value and PRICE_RE.search(value))):
            node = text_node.parent if isinstance(text_node.parent, Tag) else None
            chosen = None
            for _ in range(12):
                if node is None or node is scope.parent:
                    break
                text = clean(node.get_text(" ", strip=True)) or ""
                if node.select_one("img") and PRICE_RE.search(text) and len(text) < 5000:
                    has_name = any(
                        clean(title.get_text(" ", strip=True)) not in NOISE_NAMES
                        for selector in NAME_SELECTORS
                        for title in node.select(selector)
                        if clean(title.get_text(" ", strip=True))
                    )
                    has_alt = any(
                        clean(img.get("alt")) and clean(img.get("alt")) not in NOISE_NAMES
                        for img in node.select("img")
                    )
                    if has_name or has_alt or len(text) > 10:
                        chosen = node
                        break
                node = node.parent if isinstance(node.parent, Tag) else None
            if chosen is not None:
                candidates.append(chosen)

        for selector in CARD_SELECTORS:
            for node in scope.select(selector):
                text = clean(node.get_text(" ", strip=True)) or ""
                if node.select_one("img") and PRICE_RE.search(text) and len(text) < 5000:
                    candidates.append(node)

        unique: list[Tag] = []
        seen: set[int] = set()
        for card in candidates:
            if id(card) not in seen:
                unique.append(card)
                seen.add(id(card))
        return [card for card in unique if not any(
            other is not card and other in card.descendants for other in unique
        )]

    @staticmethod
    def _extract_name(card: Tag) -> Optional[str]:
        for selector in NAME_SELECTORS:
            for node in card.select(selector):
                value = clean(node.get_text(" ", strip=True))
                if value and value not in NOISE_NAMES and not PRICE_RE.fullmatch(value):
                    return value
        for image in card.select("img"):
            for attr in ("alt", "title"):
                value = clean(image.get(attr))
                if value and value not in NOISE_NAMES:
                    return value
        for raw in card.get_text("\n", strip=True).splitlines():
            value = clean(raw)
            if not value or value in NOISE_NAMES or PRICE_RE.search(value):
                continue
            if len(value) >= 2:
                return value
        return None

    @staticmethod
    def _extract_description(card: Tag, name: Optional[str], price_raw: str) -> Optional[str]:
        for selector in DESC_SELECTORS:
            for node in card.select(selector):
                value = clean(node.get_text(" ", strip=True))
                if not value or value in {name, price_raw} or value in NOISE_NAMES:
                    continue
                if PRICE_RE.fullmatch(value) or value.lower() == "more":
                    continue
                if len(value) >= 8:
                    return value
        for raw in card.get_text("\n", strip=True).splitlines():
            value = clean(raw)
            if not value or value in {name, price_raw} or value in NOISE_NAMES:
                continue
            if PRICE_RE.search(value) or value.lower() == "more":
                continue
            if len(value) >= 8:
                return value
        return None

    @classmethod
    def parse_category(cls, html: str, anchor: str, category_name: str,
                       category_code: str) -> list[Product]:
        soup = BeautifulSoup(html, "html.parser")
        scope = soup.select_one(f"#{anchor}")
        if scope is None:
            # Playwright may save only the active category without the anchor wrapper.
            scope = soup.select_one("main") or soup.body or soup
        products: list[Product] = []
        for card in cls._candidate_cards(scope):
            text = clean(card.get_text(" ", strip=True)) or ""
            price_match = PRICE_RE.search(text)
            if not price_match:
                continue
            amount = parse_decimal(price_match.group(1))
            if amount is None:
                continue
            price_raw = clean(price_match.group(0)) or price_match.group(0)
            name = cls._extract_name(card)
            if not name:
                logging.warning("略過無法辨識名稱的商品卡: %s", text[:150])
                continue
            image = card.select_one("img[data-src], img[data-original], img[src]")
            image_url = None
            image_alt = None
            if image:
                image_url = canonicalize(image.get("data-src") or image.get("data-original") or image.get("src"))
                image_alt = clean(image.get("alt"))
            link = card.select_one("a[href]")
            product_url = canonicalize(link.get("href")) if link else None
            description = cls._extract_description(card, name, price_raw)
            release_date, release_raw = parse_date(text)
            limitations = []
            for raw in card.get_text("\n", strip=True).splitlines():
                line = clean(raw)
                if line and any(token in line for token in ("限店販售", "限量", "限定", "部分店舖")):
                    if line not in limitations:
                        limitations.append(line)
            warnings = []
            if not description:
                warnings.append("商品卡未提供可辨識的產品描述")
            if not release_date:
                warnings.append("官網未提供可辨識的正式上市日期")
            products.append(Product(
                category_anchor=anchor,
                category_name=category_name,
                category_code=category_code,
                name=name,
                amount=amount,
                price_raw=price_raw,
                description=description,
                release_date=release_date,
                release_raw=release_raw,
                image_url=image_url,
                image_alt=image_alt,
                product_url=product_url,
                source_product_id=source_id(product_url, image_url, name),
                is_limited_store=bool(limitations),
                description_method="card_preview" if description else None,
                limitations=limitations,
                warnings=warnings,
            ))
        return products

    @staticmethod
    async def _visible_detail_root(page):
        """Find the visible detail modal/layer opened by the card's more button."""
        selectors = (
            "#detailModal:visible", ".modal:visible", "[role=dialog]:visible",
            ".fancybox-container:visible", ".mfp-wrap:visible", ".popup:visible",
            ".layer:visible", ".product-detail:visible", ".product_detail:visible",
        )
        for selector in selectors:
            root = page.locator(selector).last
            if await root.count() and await root.is_visible():
                return root
        return None

    @staticmethod
    def _clean_full_description(text: Optional[str], product: Product) -> Optional[str]:
        """Extract the complete description while removing modal UI and duplicated fields."""
        if not text:
            return None
        lines: list[str] = []
        for raw in text.splitlines():
            line = clean(raw)
            if not line or line in lines:
                continue
            if line == product.name or PRICE_RE.fullmatch(line):
                continue
            if line.lower() in {"more", "close", "share"} or line in {"關閉", "返回", "商品詳細"}:
                continue
            if re.fullmatch(r"(?:原價|售價|特價)?\s*\$?\s*[0-9,]+\s*元?", line):
                continue
            lines.append(line)
        value = clean(" ".join(lines))
        return value

    async def _click_more_for_product(self, page, card, product: Product, index: int) -> None:
        """Click one product's more control and replace the truncated preview with full text."""
        old_url = page.url
        context = page.context
        pages_before = len(context.pages)
        more = card.locator(
            'a:has-text("more"), button:has-text("more"), '
            'a[href="#detailModal"], [data-target="#detailModal"], '
            '[data-bs-target="#detailModal"], .more, [class*="more" i]'
        ).first
        if not await more.count():
            product.warnings.append("商品卡未找到 more 詳細內容按鈕")
            return
        try:
            await more.scroll_into_view_if_needed()
            await more.click(timeout=int(self.timeout * 1000))
            await page.wait_for_timeout(min(self.wait_ms, 500))
        except Exception as exc:
            product.warnings.append(f"more 點擊失敗: {exc}")
            return

        detail_page = page
        method = "clicked_more_same_page"
        if len(context.pages) > pages_before:
            detail_page = context.pages[-1]
            await detail_page.wait_for_load_state("domcontentloaded", timeout=int(self.timeout * 1000))
            method = "clicked_more_popup_page"

        root = None
        if detail_page is page and page.url == old_url:
            root = await self._visible_detail_root(page)
            if root is not None:
                method = "clicked_more_modal"
        if root is None:
            root = detail_page.locator("main, #contents, .contents, body").first

        try:
            detail_text = await root.inner_text()
            full_description = self._clean_full_description(detail_text, product)
            if full_description:
                product.description = full_description
                product.description_method = method
                product.warnings = [
                    warning for warning in product.warnings
                    if warning != "商品卡未提供可辨識的產品描述"
                ]
            else:
                product.warnings.append("more 詳細內容未解析到完整商品描述")
            if self.raw_dir:
                payload = {
                    "product_name": product.name,
                    "price": product.price_raw,
                    "description": product.description,
                    "description_method": product.description_method,
                }
                (self.raw_dir / f"familymart_detail_{index + 1:04d}.json").write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        finally:
            if detail_page is not page:
                await detail_page.close()
            elif page.url != old_url:
                await page.go_back(wait_until="domcontentloaded", timeout=int(self.timeout * 1000))
                await page.wait_for_timeout(self.wait_ms)
            else:
                modal = await self._visible_detail_root(page)
                if modal is not None:
                    close = modal.locator(
                        'button:has-text("關閉"), button:has-text("Close"), '
                        '.close, .btn-close, [data-dismiss="modal"], '
                        '[data-bs-dismiss="modal"], [aria-label*="close" i]'
                    ).first
                    if await close.count():
                        try:
                            await close.click(timeout=3000)
                        except Exception:
                            await page.keyboard.press("Escape")
                    else:
                        await page.keyboard.press("Escape")
                    await page.wait_for_timeout(120)

    async def _enrich_full_descriptions(self, page, products: list[Product], anchor: str) -> None:
        """Map live cards to parsed products and click every card's more control."""
        scope = page.locator(f"#{anchor}")
        if not await scope.count():
            scope = page.locator("main, body").first

        # Locate product cards by each product name rather than relying on a fragile site class.
        for index, product in enumerate(products):
            logging.info("[%d/%d] 點擊 more 取得完整描述: %s", index + 1, len(products), product.name)
            name_node = scope.get_by_text(product.name, exact=True).first
            if not await name_node.count():
                name_node = scope.get_by_text(product.name, exact=False).first
            if not await name_node.count():
                product.warnings.append("即時 DOM 找不到商品名稱，無法點擊 more")
                continue
            card = name_node.locator(
                "xpath=ancestor::*[.//a[normalize-space()='more'] or .//button[normalize-space()='more']][1]"
            )
            if not await card.count():
                card = name_node.locator("xpath=ancestor::*[.//*[contains(@class,'more')]][1]")
            if not await card.count():
                product.warnings.append("無法定位商品卡的 more 按鈕")
                continue
            await self._click_more_for_product(page, card, product, index)

    @staticmethod
    def _image_extension(image_url: str, content_type: Optional[str]) -> str:
        extension = Path(urlsplit(image_url).path).suffix.lower()
        allowed = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}
        if extension in allowed:
            return extension
        mime = (content_type or "").split(";", 1)[0].strip().lower()
        return {
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
            "image/gif": ".gif",
            "image/avif": ".avif",
        }.get(mime, ".jpg")

    async def _download_product_images(self, request_context, products: list[Product]) -> None:
        if not self.image_dir:
            return
        downloaded = 0
        failed = 0
        for index, product in enumerate(products, 1):
            if not product.image_url:
                product.warnings.append("商品未提供可下載的圖片網址")
                continue
            identity = product.source_product_id or hashlib.sha256(
                product.image_url.encode("utf-8")
            ).hexdigest()[:24]
            safe_identity = re.sub(r"[^A-Za-z0-9._-]+", "_", identity).strip("._") or f"item_{index:04d}"
            try:
                response = await request_context.get(
                    product.image_url,
                    headers={"Referer": PAGE_URL},
                    timeout=int(self.timeout * 1000),
                    fail_on_status_code=False,
                )
                if not response.ok:
                    raise RuntimeError(f"HTTP {response.status}")
                content_type = response.headers.get("content-type")
                if content_type and not content_type.lower().startswith("image/"):
                    raise RuntimeError(f"非圖片 Content-Type: {content_type}")
                target = self.image_dir / f"{safe_identity}{self._image_extension(product.image_url, content_type)}"
                body = await response.body()
                if not body:
                    raise RuntimeError("回應內容為空")
                if not target.exists() or target.read_bytes() != body:
                    target.write_bytes(body)
                downloaded += 1
            except Exception as exc:
                failed += 1
                warning = f"商品圖片下載失敗: {exc}"
                if warning not in product.warnings:
                    product.warnings.append(warning)
                logging.warning("圖片下載失敗 [%s] %s: %s", product.name, product.image_url, exc)
        logging.info("商品圖片下載完成：成功 %d、失敗 %d，目錄 %s", downloaded, failed, self.image_dir)

    async def crawl(self) -> tuple[list[Product], int, str]:
        from playwright.async_api import async_playwright
        async with async_playwright() as playwright:
            owned = False
            if self.cdp_url:
                browser = await playwright.chromium.connect_over_cdp(self.cdp_url)
                context = browser.contexts[0] if browser.contexts else await browser.new_context()
            else:
                browser = await playwright.chromium.launch(headless=not self.headed)
                owned = True
                context = await browser.new_context(
                    locale="zh-TW", timezone_id="Asia/Taipei",
                    viewport={"width": 1440, "height": 1100},
                )
            page = await context.new_page()
            all_products: list[Product] = []
            visited_categories = 0
            try:
                response = await page.goto(PAGE_URL, wait_until="domcontentloaded",
                                           timeout=int(self.timeout * 1000))
                if response and response.status >= 400:
                    raise RuntimeError(f"台灣全家新品頁回傳 HTTP {response.status}")
                await page.wait_for_timeout(self.wait_ms)

                for index, (anchor, category_name, category_code) in enumerate(CATEGORY_TABS, 1):
                    logging.info("[%d/%d] 擷取分類 %s", index, len(CATEGORY_TABS), category_name)
                    # Locate by anchor href or visible text. The page uses hash tabs.
                    tab = page.locator(f'a[href="#{anchor}"]').first
                    if not await tab.count():
                        tab = page.get_by_text(category_name, exact=True).first
                    if await tab.count():
                        try:
                            await tab.click()
                        except Exception:
                            await page.evaluate("anchor => { location.hash = anchor; }", anchor)
                    else:
                        await page.evaluate("anchor => { location.hash = anchor; }", anchor)
                    await page.wait_for_timeout(self.wait_ms)
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await page.wait_for_timeout(350)
                    html = await page.content()
                    if self.raw_dir:
                        (self.raw_dir / f"familymart_{anchor}.html").write_text(html, encoding="utf-8")
                        await page.screenshot(
                            path=str(self.raw_dir / f"familymart_{anchor}.png"),
                            full_page=True,
                        )
                    products = self.parse_category(html, anchor, category_name, category_code)
                    logging.info("分類 %s 解析 %d 筆，開始逐筆點擊 more 取得完整描述", category_name, len(products))
                    await self._enrich_full_descriptions(page, products, anchor)
                    all_products.extend(products)
                    visited_categories += 1

                # Deduplicate by official id/url; same item should retain first category.
                unique: dict[str, Product] = {}
                for product in all_products:
                    key = product.source_product_id or product.product_url or hashlib.sha256(
                        f"{product.name}|{product.amount}|{product.image_url}".encode("utf-8")
                    ).hexdigest()
                    unique.setdefault(key, product)
                products = list(unique.values())
                await self._download_product_images(context.request, products)
                return products, visited_categories, "playwright_cdp" if self.cdp_url else "playwright"
            finally:
                await page.close()
                if owned:
                    await context.close()
                    await browser.close()

    @staticmethod
    def document(products: list[Product], category_count: int, method: str,
                 started: datetime, completed: datetime) -> dict[str, Any]:
        timestamp = completed.isoformat(timespec="seconds")
        rows: list[dict[str, Any]] = []
        for product in products:
            identity = product.source_product_id or hashlib.sha256(
                f"{product.name}|{product.amount}|{product.image_url}".encode("utf-8")
            ).hexdigest()[:24]
            digest = hashlib.sha256(
                f"{product.category_code}|{product.name}|{product.amount}|{product.description}|"
                f"{product.release_date}|{product.image_url}".encode("utf-8")
            ).hexdigest()
            amount = float(product.amount)
            rows.append({
                "product_key": f"tw_familymart:{identity}",
                "source_product_id": product.source_product_id,
                "product_name": product.name,
                "product_name_zh_tw": product.name,
                "description": product.description,
                "description_zh_tw": product.description,
                "category": {
                    "code": product.category_code,
                    "name": product.category_name,
                    "name_zh_tw": product.category_name,
                },
                "price": {
                    "amount": amount,
                    "min_amount": amount,
                    "max_amount": amount,
                    "currency": "TWD",
                    "tax_included": None,
                    "tax_excluded_amount": None,
                    "tax_included_amount": None,
                    "unit_text": None,
                    "raw_text": product.price_raw,
                },
                "release": {
                    "release_date": product.release_date,
                    "release_date_text": product.release_raw,
                    "release_date_precision": "day" if product.release_date else None,
                    "release_date_status": "official" if product.release_date else "unknown",
                },
                "newness": {
                    "is_new": True,
                    "method": "new_product_page",
                    "evidence_text": "最夯新品頁",
                    "evidence_url": SOURCE_URL,
                    "confidence": 1.0,
                },
                "availability": {
                    "sale_regions": [],
                    "excluded_regions": [],
                    "store_limitations": product.limitations,
                    "availability_text": "；".join(product.limitations) if product.limitations else None,
                },
                "nutrition": {
                    "calories_kcal": None,
                    "calories_basis": None,
                    "raw_text": None,
                },
                "media": {
                    "image_url": product.image_url,
                    "image_alt": product.image_alt or product.name,
                    "new_badge_image_url": None,
                },
                "links": {
                    "product_url": product.product_url,
                    "listing_url": f"{PAGE_URL}#{product.category_anchor}",
                    "canonical_url": product.product_url or f"{PAGE_URL}#{product.category_anchor}",
                },
                "observation": {
                    "first_seen_at": timestamp,
                    "last_seen_at": timestamp,
                    "scraped_at": timestamp,
                    "content_hash": f"sha256:{digest}",
                    "source_type": "live",
                    "archive_capture_at": None,
                    "archive_url": None,
                },
                "extraction": {
                    "status": "success",
                    "method": method,
                    "name_method": "dom_text_or_image_alt",
                    "price_method": "dom_text",
                    "description_method": product.description_method,
                    "release_date_method": "dom_text" if product.release_date else None,
                    "warnings": product.warnings,
                    "error": None,
                },
            })
        return {
            "schema_version": "1.0",
            "record_type": "convenience_store_product_collection",
            "source": {
                "source_id": "tw_familymart",
                "retailer": "FamilyMart Taiwan",
                "country_code": "TW",
                "language": "zh-TW",
                "source_url": SOURCE_URL,
            },
            "crawl_scope": {
                "type": "new_product_tabs",
                "category": "fresh_food_new_products",
                "start_date": None,
                "end_date": None,
                "page_count": 1,
                "category_count": category_count,
                "categories": [
                    {"anchor": anchor, "name": name, "code": code}
                    for anchor, name, code in CATEGORY_TABS
                ],
            },
            "run": {
                "run_id": "tw_familymart_" + started.strftime("%Y%m%dT%H%M%S%z"),
                "started_at": started.isoformat(timespec="seconds"),
                "completed_at": completed.isoformat(timespec="seconds"),
                "status": "success" if rows else "failed",
            },
            "count": len(rows),
            "success_count": len(rows),
            "failed_count": 0 if rows else 1,
            "products": rows,
        }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="擷取台灣全家美味鮮食新品")
    parser.add_argument("--output", type=Path, default=Path("taiwan_familymart_new_products.json"))
    parser.add_argument("--raw-dir", type=Path, help="保存美味鮮食分類的渲染 HTML 與截圖")
    parser.add_argument("--timeout", type=float, default=35)
    parser.add_argument("--wait-ms", type=int, default=1200)
    parser.add_argument("--headed", action="store_true", help="顯示 Chromium 視窗")
    parser.add_argument("--cdp-url", help="連接既有 Chrome，例如 http://127.0.0.1:9222")
    parser.add_argument("--image-dir", type=Path, default=Path("images"),
                        help="下載商品圖片的本機目錄；預設為 ./images")
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args()


async def async_main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    started = datetime.now(TZ_TAIPEI)
    try:
        spider = TaiwanFamilyMartSpider(
            timeout=args.timeout, wait_ms=args.wait_ms, raw_dir=args.raw_dir,
            headed=args.headed, cdp_url=args.cdp_url, image_dir=args.image_dir,
        )
        products, category_count, method = await spider.crawl()
        if not products:
            raise RuntimeError("最夯新品頁未解析到商品；請使用 --headed --raw-dir 保存渲染頁面檢查")
        document = spider.document(products, category_count, method,
                                   started, datetime.now(TZ_TAIPEI))
        args.output.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        logging.info("完成：美味鮮食分類、%d 筆不重複新品，輸出 %s",
                     len(products), args.output)
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logging.exception("TaiwanFamilyMartSpider 執行失敗: %s", exc)
        return 1


def main() -> int:
    return asyncio.run(async_main())


if __name__ == "__main__":
    sys.exit(main())
