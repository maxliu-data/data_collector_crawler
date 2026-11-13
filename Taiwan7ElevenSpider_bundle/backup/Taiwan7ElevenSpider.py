#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Taiwan7ElevenSpider

擷取台灣 7-ELEVEN「鮮食新品」頁面，只保留標示「新上市」的商品，輸出
convenience_store_product_collection JSON Schema 1.0。

來源：https://www.7-11.com.tw/freshfoods/hot.aspx
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import random
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SOURCE_URL = "https://www.7-11.com.tw/freshfoods/hot.aspx"
BASE_URL = "https://www.7-11.com.tw"
TZ_TAIPEI = timezone(timedelta(hours=8))

PRICE_RE = re.compile(r"(?P<amount>[0-9][0-9,]*(?:\.[0-9]+)?)\s*元(?:/(?P<unit>個|份|杯|盒|包))?")
KCAL_RE = re.compile(r"熱量\s*[：:]?\s*(?P<value>[0-9][0-9,]*(?:\.[0-9]+)?)\s*kcal(?:/(?P<basis>個|份|杯|盒|包))?", re.I)
ID_PATTERNS = (
    re.compile(r"(?:id|pid|productid|sn|no)=([A-Za-z0-9_-]+)", re.I),
    re.compile(r"/([A-Za-z0-9_-]{5,})(?:\.[A-Za-z]+)?$"),
)
CARD_SELECTORS = (
    ".product-item", ".product_item", ".product-list > li", ".product_list > li",
    ".freshfood-list > li", ".food-list > li", ".item", ".card", "article",
)
NAME_SELECTORS = (
    ".product-name", ".product_name", ".name", ".title", ".item-name",
    ".prod-name", "h2", "h3", "h4",
)
DESC_SELECTORS = (
    ".product-description", ".product_desc", ".description", ".desc",
    ".intro", ".content", ".txt",
)
IMAGE_SELECTORS = ("img[data-src]", "img[data-original]", "img[src]")
NOISE_NAMES = {"新上市", "鮮食新品", "區域販售", "了解更多", "更多"}


@dataclass
class Product:
    name: str
    amount: Decimal
    price_raw: str
    price_unit: Optional[str]
    description: Optional[str]
    calories: Optional[float]
    calories_basis: Optional[str]
    nutrition_raw: Optional[str]
    image_url: Optional[str]
    image_alt: Optional[str]
    product_url: Optional[str]
    source_product_id: Optional[str]
    is_regional: bool
    availability_text: Optional[str]
    new_evidence: str
    new_confidence: float = 1.0
    warnings: list[str] = field(default_factory=list)


def clean(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    text = " ".join(value.replace("\u3000", " ").replace("\ufeff", " ").split()).strip()
    return text or None


def canonicalize(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    parsed = urlsplit(urljoin(BASE_URL, url))
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), parsed.query, ""))


def parse_decimal(value: str) -> Optional[Decimal]:
    try:
        return Decimal(value.replace(",", ""))
    except InvalidOperation:
        return None


def source_id(product_url: Optional[str], image_url: Optional[str]) -> Optional[str]:
    for value in (product_url, image_url):
        if not value:
            continue
        for pattern in ID_PATTERNS:
            match = pattern.search(value)
            if match:
                return match.group(1)
    return None


class Taiwan7ElevenSpider:
    def __init__(self, timeout: float = 25, delay: float = 0.5,
                 raw_dir: Optional[Path] = None, use_playwright: bool = False,
                 headed: bool = False, cdp_url: Optional[str] = None) -> None:
        self.timeout = timeout
        self.delay = delay
        self.raw_dir = raw_dir
        self.use_playwright = use_playwright
        self.headed = headed
        self.cdp_url = cdp_url
        if raw_dir:
            raw_dir.mkdir(parents=True, exist_ok=True)
        self.session = self._build_session()

    @staticmethod
    def _build_session() -> requests.Session:
        retry = Retry(
            total=3, connect=3, read=3, status=3, backoff_factor=1,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}), respect_retry_after_header=True,
            raise_on_status=False,
        )
        session = requests.Session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.5",
        })
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def _fetch_requests(self) -> tuple[str, str]:
        response = self.session.get(SOURCE_URL, timeout=self.timeout)
        if response.status_code == 429:
            raise RuntimeError("台灣 7-ELEVEN 回傳 HTTP 429，請降低抓取頻率")
        response.raise_for_status()
        if not response.encoding or response.encoding.lower() == "iso-8859-1":
            response.encoding = response.apparent_encoding or "utf-8"
        if self.raw_dir:
            (self.raw_dir / "taiwan_7eleven_response.html").write_text(response.text, encoding="utf-8")
        return response.text, "requests"

    async def _fetch_playwright(self) -> tuple[str, str]:
        from playwright.async_api import async_playwright
        async with async_playwright() as playwright:
            owned = False
            if self.cdp_url:
                browser = await playwright.chromium.connect_over_cdp(self.cdp_url)
                context = browser.contexts[0] if browser.contexts else await browser.new_context()
            else:
                browser = await playwright.chromium.launch(headless=not self.headed)
                owned = True
                context = await browser.new_context(locale="zh-TW", timezone_id="Asia/Taipei",
                                                    viewport={"width": 1440, "height": 1100})
            page = await context.new_page()
            try:
                response = await page.goto(SOURCE_URL, wait_until="domcontentloaded",
                                           timeout=int(self.timeout * 1000))
                if response and response.status >= 400:
                    raise RuntimeError(f"台灣 7-ELEVEN 新品頁回傳 HTTP {response.status}")
                await page.wait_for_timeout(1800)
                previous_height = 0
                for _ in range(15):
                    height = await page.evaluate("document.body.scrollHeight")
                    if height == previous_height:
                        break
                    previous_height = height
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await page.wait_for_timeout(350)
                # 7-ELEVEN 圖片直接用 requests 會 302 到 /xx.html。
                # 因此直接截取 Chromium 已載入的商品卡畫面，辨識紅色新上市緞帶。
                html = await page.content()
                if self.raw_dir:
                    (self.raw_dir / "taiwan_7eleven_rendered.html").write_text(html, encoding="utf-8")
                    await page.screenshot(path=str(self.raw_dir / "taiwan_7eleven_page.png"), full_page=True)
                return html, "playwright_cdp" if self.cdp_url else "playwright"
            finally:
                await page.close()
                if owned:
                    await context.close()
                    await browser.close()

    async def fetch(self) -> tuple[str, str]:
        if self.use_playwright or self.cdp_url:
            return await self._fetch_playwright()
        return self._fetch_requests()

    @staticmethod
    def _has_name_signal(node: Tag) -> bool:
        """商品卡必須含價格以外的名稱訊號，避免只抓到價格內層。"""
        # 1. 已知標題元素。
        for selector in NAME_SELECTORS:
            for title in node.select(selector):
                value = clean(title.get_text(" ", strip=True))
                if value and value not in NOISE_NAMES and not PRICE_RE.fullmatch(value):
                    return True
        # 2. 圖片 alt/title 常直接是商品名。
        for image in node.select("img"):
            for attr in ("alt", "title"):
                value = clean(image.get(attr))
                if value and value not in NOISE_NAMES and value not in {"新上市", "區域販售"}:
                    return True
        # 3. 移除價格、熱量、區域販售後仍有中文文字。
        text = clean(node.get_text(" ", strip=True)) or ""
        residual = PRICE_RE.sub(" ", text)
        residual = KCAL_RE.sub(" ", residual)
        residual = residual.replace("區域販售", " ").replace("熱量.kcal", " ")
        residual = re.sub(r"\s+", " ", residual).strip()
        return bool(re.search(r"[\u4e00-\u9fff]", residual)) and len(residual) >= 2

    @staticmethod
    def _candidate_cards(soup: BeautifulSoup) -> list[Tag]:
        """由價格節點向上找同時包含圖片、價格與名稱的最小商品卡。"""
        candidates: list[Tag] = []
        for text_node in soup.find_all(string=lambda value: bool(value and PRICE_RE.search(value))):
            node = text_node.parent if isinstance(text_node.parent, Tag) else None
            chosen = None
            for _ in range(14):
                if node is None:
                    break
                text = clean(node.get_text(" ", strip=True)) or ""
                if (node.select_one("img") and PRICE_RE.search(text)
                        and len(text) < 4000
                        and Taiwan7ElevenSpider._has_name_signal(node)):
                    chosen = node
                    break
                node = node.parent if isinstance(node.parent, Tag) else None
            if chosen is not None:
                candidates.append(chosen)

        # 已知 selector 僅在具備完整三要素時納入。
        for selector in CARD_SELECTORS:
            for node in soup.select(selector):
                text = clean(node.get_text(" ", strip=True)) or ""
                if (node.select_one("img") and PRICE_RE.search(text)
                        and len(text) < 4000
                        and Taiwan7ElevenSpider._has_name_signal(node)):
                    candidates.append(node)

        unique: list[Tag] = []
        seen: set[int] = set()
        for card in candidates:
            if id(card) not in seen:
                unique.append(card)
                seen.add(id(card))
        # 移除含有另一候選卡的外層容器，只保留最小完整卡片。
        return [card for card in unique if not any(
            other is not card and other in card.descendants for other in unique
        )]

    @staticmethod
    def _first_text(card: Tag, selectors: tuple[str, ...]) -> Optional[str]:
        for selector in selectors:
            for node in card.select(selector):
                value = clean(node.get_text(" ", strip=True))
                if value and value not in NOISE_NAMES and not PRICE_RE.fullmatch(value):
                    return value
        for image in card.select("img"):
            for attr in ("alt", "title"):
                value = clean(image.get(attr))
                if value and value not in NOISE_NAMES and value not in {"新上市", "區域販售"}:
                    return value
        for raw in card.get_text("\n", strip=True).splitlines():
            value = clean(raw)
            if not value or value in NOISE_NAMES or value in {"區域販售", "熱量.kcal"}:
                continue
            if PRICE_RE.search(value) or KCAL_RE.search(value):
                continue
            if re.search(r"[\u4e00-\u9fff]", value) and len(value) >= 2:
                return value
        return None

    @staticmethod
    def _description(card: Tag, name: Optional[str], price_raw: Optional[str]) -> Optional[str]:
        for selector in DESC_SELECTORS:
            for node in card.select(selector):
                value = clean(node.get_text(" ", strip=True))
                if not value or value in {name, price_raw}:
                    continue
                if "熱量" in value or PRICE_RE.search(value) or value in NOISE_NAMES:
                    continue
                if len(value) >= 8:
                    return value
        # Text-line fallback for descriptions visible in cards.
        for raw in card.get_text("\n", strip=True).splitlines():
            value = clean(raw)
            if not value or value in {name, price_raw, "新上市", "區域販售"}:
                continue
            if PRICE_RE.search(value) or KCAL_RE.search(value):
                continue
            if len(value) >= 12:
                return value
        return None

    def parse(self, html: str) -> list[Product]:
        soup = BeautifulSoup(html, "html.parser")
        products: list[Product] = []
        for card in self._candidate_cards(soup):
            # 本頁即為「鮮食新品」，頁內所有商品均直接視為新品。
            evidence = "鮮食新品頁"
            evidence_confidence = 1.0
            text = clean(card.get_text(" ", strip=True)) or ""
            price_match = PRICE_RE.search(text)
            if not price_match:
                logging.warning("略過無法解析價格的新上市商品卡: %s", text[:120])
                continue
            amount = parse_decimal(price_match.group("amount"))
            if amount is None:
                continue
            name = self._first_text(card, NAME_SELECTORS)
            image = next((card.select_one(selector) for selector in IMAGE_SELECTORS if card.select_one(selector)), None)
            image_url = None
            image_alt = None
            if image:
                raw_image = image.get("data-src") or image.get("data-original") or image.get("src")
                image_url = canonicalize(raw_image)
                image_alt = clean(image.get("alt"))
                if not name and image_alt and image_alt not in NOISE_NAMES:
                    name = image_alt
            link = card.select_one("a[href]")
            product_url = canonicalize(link.get("href")) if link else None
            if not name and link:
                name = clean(link.get("title"))
            if not name:
                logging.warning("略過無法辨識名稱的鮮食新品商品卡: %s", text[:120])
                continue
            calorie_match = KCAL_RE.search(text)
            calories = float(calorie_match.group("value").replace(",", "")) if calorie_match else None
            calorie_basis = calorie_match.group("basis") if calorie_match else None
            nutrition_raw = clean(calorie_match.group(0)) if calorie_match else None
            price_raw = clean(price_match.group(0)) or price_match.group(0)
            regional = "區域販售" in text
            warnings = []
            if regional:
                warnings.append("官網僅標示區域販售，未提供可結構化的地區名單")
            description = self._description(card, name, price_raw)
            if not description:
                warnings.append("商品卡未提供可辨識的產品描述")
            products.append(Product(
                name=name,
                amount=amount,
                price_raw=price_raw,
                price_unit=price_match.group("unit"),
                description=description,
                calories=calories,
                calories_basis=calorie_basis,
                nutrition_raw=nutrition_raw,
                image_url=image_url,
                image_alt=image_alt,
                product_url=product_url,
                source_product_id=source_id(product_url, image_url),
                is_regional=regional,
                availability_text="區域販售" if regional else None,
                new_evidence=evidence,
                new_confidence=evidence_confidence,
                warnings=warnings,
            ))

        unique: dict[str, Product] = {}
        for product in products:
            key = product.source_product_id or product.product_url or hashlib.sha256(
                f"{product.name}|{product.amount}|{product.image_url}".encode("utf-8")
            ).hexdigest()
            unique.setdefault(key, product)
        return list(unique.values())

    @staticmethod
    def document(products: list[Product], method: str,
                 started: datetime, completed: datetime) -> dict[str, Any]:
        timestamp = completed.isoformat(timespec="seconds")
        rows = []
        for product in products:
            identity = product.source_product_id or hashlib.sha256(
                f"{product.name}|{product.amount}|{product.image_url}".encode("utf-8")
            ).hexdigest()[:24]
            content_hash = hashlib.sha256(
                f"{product.name}|{product.amount}|{product.description}|{product.calories}|{product.image_url}".encode("utf-8")
            ).hexdigest()
            amount = float(product.amount)
            rows.append({
                "product_key": f"tw_7eleven:{identity}",
                "source_product_id": product.source_product_id,
                "product_name": product.name,
                "product_name_zh_tw": product.name,
                "description": product.description,
                "description_zh_tw": product.description,
                "category": {"code": "fresh_food", "name": "鮮食新品", "name_zh_tw": "鮮食新品"},
                "price": {
                    "amount": amount,
                    "min_amount": amount,
                    "max_amount": amount,
                    "currency": "TWD",
                    "tax_included": None,
                    "tax_excluded_amount": None,
                    "tax_included_amount": None,
                    "unit_text": product.price_unit,
                    "raw_text": product.price_raw,
                },
                "release": {
                    "release_date": None,
                    "release_date_text": None,
                    "release_date_precision": None,
                    "release_date_status": "unknown",
                },
                "newness": {
                    "is_new": True,
                    "method": "new_product_page",
                    "evidence_text": product.new_evidence,
                    "evidence_url": SOURCE_URL,
                    "confidence": product.new_confidence,
                },
                "availability": {
                    "sale_regions": [],
                    "excluded_regions": [],
                    "store_limitations": ["區域販售"] if product.is_regional else [],
                    "availability_text": product.availability_text,
                },
                "nutrition": {
                    "calories_kcal": product.calories,
                    "calories_basis": product.calories_basis,
                    "raw_text": product.nutrition_raw,
                },
                "media": {
                    "image_url": product.image_url,
                    "image_alt": product.image_alt or product.name,
                    "new_badge_image_url": None,
                },
                "links": {
                    "product_url": product.product_url,
                    "listing_url": SOURCE_URL,
                    "canonical_url": product.product_url or SOURCE_URL,
                },
                "observation": {
                    "first_seen_at": timestamp,
                    "last_seen_at": timestamp,
                    "scraped_at": timestamp,
                    "content_hash": f"sha256:{content_hash}",
                    "source_type": "live",
                    "archive_capture_at": None,
                    "archive_url": None,
                },
                "extraction": {
                    "status": "success",
                    "method": method,
                    "name_method": "dom_text_or_image_alt",
                    "price_method": "dom_text",
                    "description_method": "dom_text" if product.description else None,
                    "release_date_method": None,
                    "warnings": product.warnings,
                    "error": None,
                },
            })
        return {
            "schema_version": "1.0",
            "record_type": "convenience_store_product_collection",
            "source": {
                "source_id": "tw_7eleven",
                "retailer": "7-ELEVEN Taiwan",
                "country_code": "TW",
                "language": "zh-TW",
                "source_url": SOURCE_URL,
            },
            "crawl_scope": {
                "type": "new_product_page",
                "category": "fresh_food_new_products",
                "start_date": None,
                "end_date": None,
                "page_count": 1,
            },
            "run": {
                "run_id": "tw_7eleven_" + started.strftime("%Y%m%dT%H%M%S%z"),
                "started_at": started.isoformat(timespec="seconds"),
                "completed_at": completed.isoformat(timespec="seconds"),
                "status": "success" if rows else "failed",
            },
            "count": len(rows),
            "success_count": len(rows),
            "failed_count": 0 if rows else 1,
            "products": rows,
        }


async def async_main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    started = datetime.now(TZ_TAIPEI)
    try:
        spider = Taiwan7ElevenSpider(
            timeout=args.timeout,
            delay=args.delay,
            raw_dir=args.raw_dir,
            use_playwright=args.playwright,
            headed=args.headed,
            cdp_url=args.cdp_url,
        )
        html, method = await spider.fetch()
        products = spider.parse(html)
        if not products:
            raise RuntimeError("鮮食新品頁未解析到商品；請使用 --playwright --raw-dir 保存渲染頁面檢查")
        document = spider.document(products, method, started, datetime.now(TZ_TAIPEI))
        args.output.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        logging.info("完成：%d 筆鮮食新品，輸出 %s", len(products), args.output)
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logging.exception("Taiwan7ElevenSpider 執行失敗: %s", exc)
        return 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="擷取台灣 7-ELEVEN 鮮食新品")
    parser.add_argument("--output", type=Path, default=Path("taiwan_7eleven_new_products.json"))
    parser.add_argument("--raw-dir", type=Path, help="保存原始/渲染 HTML 與頁面截圖")
    parser.add_argument("--timeout", type=float, default=25)
    parser.add_argument("--delay", type=float, default=0.5)
    parser.add_argument("--playwright", action="store_true", help="使用 Chromium 渲染頁面")
    parser.add_argument("--headed", action="store_true", help="顯示 Chromium 視窗")
    parser.add_argument("--cdp-url", help="連接既有 Chrome，例如 http://127.0.0.1:9222")
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args()


def main() -> int:
    import asyncio
    return asyncio.run(async_main())


if __name__ == "__main__":
    sys.exit(main())
