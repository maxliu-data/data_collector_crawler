#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HiLifeSpider：擷取萊爾富「鮮食新品」現有商品。

目標頁：https://www.hilife.com.tw/page/detail-product/58/c000162
核心欄位：產品名、價格、產品描述（若有）、發售日（若有）。
輸出遵循共用 convenience_store_product_collection schema 1.0。

網站為動態頁面，預設使用 Playwright；若環境未安裝 Playwright，會退回 requests。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import logging
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

LANDING_URL = "https://www.hilife.com.tw/page/product/58"
SOURCE_URL = LANDING_URL
FALLBACK_DETAIL_URL = "https://www.hilife.com.tw/page/detail-product/58/c000162"
BASE_URL = "https://www.hilife.com.tw"
TZ_TAIPEI = timezone(timedelta(hours=8))
PRICE_RE = re.compile(r"(?:售價|原價|特價|價格)?\s*[:：]?\s*(?:NT\$|NTD|\$)?\s*([0-9][0-9,]*(?:\.\d+)?)\s*(?:元)?", re.I)
DATE_PATTERNS = (
    re.compile(r"(?:上市|發售|販售|開賣)日期\s*[:：]?\s*(20\d{2})[./年-](\d{1,2})[./月-](\d{1,2})日?"),
    re.compile(r"(?:上市|發售|販售|開賣)\s*[:：]?\s*(20\d{2})[./年-](\d{1,2})[./月-](\d{1,2})日?"),
)
CARD_SELECTORS = (
    ".content-product > .product",
    ".product-item", ".product-card", ".product_list li", ".product-list li",
    ".products li", ".item", "article", ".card",
)
NAME_SELECTORS = (
    ".product-name", ".product_name", ".name", ".title", "h2", "h3", "h4",
)
DESC_SELECTORS = (
    ".product-description", ".product_desc", ".description", ".desc", ".content", "p",
)
PRICE_SELECTORS = (
    ".product-price", ".product_price", ".price", ".money",
)
IMAGE_SELECTORS = ("img[data-src]", "img[data-original]", "img[src]")
NOISE = {"新品", "NEW", "詳細介紹", "了解更多", "更多", "回上一頁", "商品介紹"}


class AccessDeniedError(RuntimeError):
    """目標站拒絕存取。此錯誤不應以 requests 重試，以免造成更多 403。"""


@dataclass
class ParsedProduct:
    name: str
    price_amount: Optional[Decimal]
    price_raw: Optional[str]
    description: Optional[str]
    release_date: Optional[str]
    release_date_text: Optional[str]
    image_url: Optional[str]
    local_image_path: Optional[str]
    product_url: Optional[str]
    source_product_id: Optional[str]
    category_name: Optional[str]
    is_new: bool
    new_evidence: Optional[str]
    extraction_warnings: list[str]


def clean_text(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    text = " ".join(value.replace("\u3000", " ").split()).strip()
    return text or None


def canonicalize(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    p = urlsplit(urljoin(BASE_URL, url))
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), p.query, ""))


def parse_price(text: str) -> tuple[Optional[Decimal], Optional[str]]:
    # 只接受有價格語境或以元結尾的片段，避免誤抓熱量、日期及商品編號。
    candidates = re.findall(r"(?:售價|原價|特價|價格)\s*[:：]?\s*(?:NT\$|NTD|\$)?\s*[0-9][0-9,]*(?:\.\d+)?\s*元?|(?:NT\$|NTD|\$)\s*[0-9][0-9,]*(?:\.\d+)?|[0-9][0-9,]*(?:\.\d+)?\s*元", text, re.I)
    if not candidates:
        return None, None
    raw = clean_text(candidates[0])
    match = PRICE_RE.search(raw or "")
    if not match:
        return None, raw
    try:
        return Decimal(match.group(1).replace(",", "")), raw
    except InvalidOperation:
        return None, raw


def parse_release_date(text: str) -> tuple[Optional[str], Optional[str]]:
    match = re.search(r"(?:上市|發售|販售|開賣)日期?\s*[:：]?\s*(\d{2,4})[./年-](\d{1,2})[./月-](\d{1,2})日?", text)
    if not match:
        return None, None
    try:
        year = int(match.group(1))
        if year < 1911:
            year += 1911
        return datetime(year, int(match.group(2)), int(match.group(3))).date().isoformat(), clean_text(match.group(0))
    except ValueError:
        return None, clean_text(match.group(0))

def stable_id_from_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    path = urlsplit(url).path
    match = re.search(r"/(?:product|detail-product)/(?:[^/]+/)*([^/]+)$", path, re.I)
    return match.group(1) if match else None


class HiLifeSpider:
    def __init__(self, timeout: float = 30, wait_ms: int = 2500, raw_dir: Optional[Path] = None,
                 headed: bool = False, allow_requests_fallback: bool = True,
                 cdp_url: Optional[str] = None, image_dir: Optional[Path] = Path("images")) -> None:
        self.timeout = timeout
        self.wait_ms = wait_ms
        self.raw_dir = raw_dir
        self.headed = headed
        self.allow_requests_fallback = allow_requests_fallback
        self.detail_url: Optional[str] = None
        self.cdp_url = cdp_url
        self.image_dir = image_dir
        self.downloaded_image_paths: dict[str, str] = {}
        if image_dir:
            image_dir.mkdir(parents=True, exist_ok=True)
        if raw_dir:
            raw_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _session() -> requests.Session:
        retry = Retry(total=3, connect=3, read=3, status=3, backoff_factor=1,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=frozenset({"GET"}), respect_retry_after_header=True,
                      raise_on_status=False)
        session = requests.Session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36",
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.5",
        })
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    async def _fetch_playwright(self) -> tuple[str, str]:
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            owned_browser = False
            if self.cdp_url:
                browser = await p.chromium.connect_over_cdp(self.cdp_url)
                context = browser.contexts[0] if browser.contexts else await browser.new_context()
            else:
                browser = await p.chromium.launch(headless=not self.headed)
                owned_browser = True
                context = await browser.new_context(
                    locale="zh-TW", timezone_id="Asia/Taipei",
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36",
                    viewport={"width": 1440, "height": 1200},
                )
            page = await context.new_page()
            try:
                response = await page.goto(LANDING_URL, wait_until="domcontentloaded", timeout=int(self.timeout * 1000))
                if response and response.status == 403:
                    raise AccessDeniedError("萊爾富鮮食商品情報頁回傳 HTTP 403；請使用一般 Chrome 搭配 --cdp-url")
                if response and response.status >= 400:
                    raise RuntimeError(f"鮮食商品情報頁回傳 HTTP {response.status}")
                await page.wait_for_timeout(self.wait_ms)
                if self.raw_dir:
                    (self.raw_dir / "hilife_landing.html").write_text(await page.content(), encoding="utf-8")
                    await page.screenshot(path=str(self.raw_dir / "hilife_landing.png"), full_page=True)
                detail_url = None
                # 實際入口不是 a[href]，而是 div.product-item，網址資訊放在
                # data-id="58" 與 data-code="c000162"。以圖片 alt/卡片文字辨識，
                # 再由資料屬性組出期間新品頁面網址。
                cards = page.locator(".product-item[data-id][data-code]")
                for i in range(await cards.count()):
                    card = cards.nth(i)
                    data_id = await card.get_attribute("data-id")
                    data_code = await card.get_attribute("data-code")
                    text = " ".join((await card.inner_text()).split())
                    alts = await card.locator("img").evaluate_all("els => els.map(e => e.alt || '')")
                    label = " ".join([text, *alts]).strip()
                    if data_id and data_code and ("期間新品" in label or "本檔期間新品" in label):
                        detail_url = urljoin(LANDING_URL, f"/page/detail-product/{data_id}/{data_code}")
                        break
                if not detail_url:
                    raise RuntimeError(
                        "鮮食商品情報頁找不到『期間新品』商品卡（需有 data-id、data-code，"
                        "且圖片 alt 或卡片文字包含期間新品）；請檢查 hilife_landing.html/png"
                    )
                self.detail_url = detail_url
                logging.info("由鮮食商品情報頁進入期間新品: %s", detail_url)
                response = await page.goto(detail_url, wait_until="domcontentloaded", timeout=int(self.timeout * 1000))
                if response and response.status >= 400:
                    raise RuntimeError(f"期間新品頁回傳 HTTP {response.status}: {detail_url}")
                try:
                    await page.wait_for_selector(".content-product > .product", timeout=int(self.timeout * 1000))
                except Exception:
                    logging.warning("等待期間新品商品卡逾時，將保存 DOM 供診斷")
                await page.wait_for_timeout(self.wait_ms)
                last_height = 0
                for _ in range(12):
                    height = await page.evaluate("document.body.scrollHeight")
                    if height == last_height:
                        break
                    last_height = height
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await page.wait_for_timeout(600)
                html = await page.content()
                final_url = page.url
                if self.raw_dir:
                    (self.raw_dir / "hilife_rendered.html").write_text(html, encoding="utf-8")
                    await page.screenshot(path=str(self.raw_dir / "hilife_page.png"), full_page=True)
                # /webapi 圖片拒絕獨立 requests，關閉頁面前沿用 Chrome 工作階段下載。
                await self._download_images_in_browser(page, html)
                return html, final_url
            finally:
                await page.close()
                if owned_browser:
                    await context.close()
                    await browser.close()

    async def _download_images_in_browser(self, page, html: str) -> None:
        """透過目前 CDP Chrome 頁面下載受保護的 /webapi 圖片。"""
        if not self.image_dir:
            return
        for product in self.parse(html):
            if not product.image_url or product.image_url in self.downloaded_image_paths:
                continue
            image_hash = hashlib.sha256(product.image_url.encode("utf-8")).hexdigest()[:12]
            stem = re.sub(r"[^A-Za-z0-9._-]+", "_", product.source_product_id or image_hash).strip("._") or image_hash
            temporary: Optional[Path] = None
            try:
                result = await page.evaluate(
                    """async (url) => {
                        const response = await fetch(url, {credentials: 'include', cache: 'no-cache'});
                        if (!response.ok) throw new Error(`HTTP ${response.status} ${response.statusText}`);
                        const contentType = response.headers.get('content-type') || '';
                        const bytes = new Uint8Array(await response.arrayBuffer());
                        let binary = '';
                        const chunkSize = 0x8000;
                        for (let i = 0; i < bytes.length; i += chunkSize) {
                            binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
                        }
                        return {contentType, base64: btoa(binary), size: bytes.length};
                    }""", product.image_url)
                content_type = result.get("contentType", "")
                if content_type and not content_type.lower().startswith("image/"):
                    raise RuntimeError(f"回應不是圖片 ({content_type})")
                payload = base64.b64decode(result["base64"], validate=True)
                if not payload:
                    raise RuntimeError("圖片內容為空")
                target = self.image_dir / f"{stem}{self._image_extension(product.image_url, content_type)}"
                temporary = target.with_suffix(target.suffix + ".part")
                temporary.write_bytes(payload)
                temporary.replace(target)
                self.downloaded_image_paths[product.image_url] = target.as_posix()
                logging.info("透過 Chrome 下載商品圖片: %s -> %s (%d bytes)", product.image_url, target, len(payload))
            except Exception as exc:
                if temporary:
                    temporary.unlink(missing_ok=True)
                logging.warning("透過 Chrome 下載商品圖片失敗 %s: %s", product.image_url, exc)

    def _fetch_requests(self) -> tuple[str, str]:
        response = self._session().get(SOURCE_URL, timeout=self.timeout)
        if response.status_code == 429:
            raise RuntimeError("萊爾富回傳 HTTP 429，請降低抓取頻率")
        response.raise_for_status()
        response.encoding = response.apparent_encoding or "utf-8"
        if self.raw_dir:
            (self.raw_dir / "hilife_response.html").write_text(response.text, encoding="utf-8")
        return response.text, response.url

    async def fetch(self) -> tuple[str, str, str]:
        try:
            html, url = await self._fetch_playwright()
            return html, url, "playwright"
        except AccessDeniedError:
            raise
        except ImportError:
            if not self.allow_requests_fallback:
                raise RuntimeError("尚未安裝 Playwright。請執行 pip install playwright && playwright install chromium")
            logging.warning("Playwright 未安裝，改用 requests；動態商品可能無法完整取得")
        except Exception as exc:
            if not self.allow_requests_fallback:
                raise
            logging.warning("Playwright 非 403 錯誤，嘗試 requests fallback: %s", exc)
        html, url = self._fetch_requests()
        return html, url, "requests"

    @staticmethod
    def _candidate_cards(soup: BeautifulSoup) -> list[Tag]:
        candidates: list[Tag] = []
        seen: set[int] = set()
        for selector in CARD_SELECTORS:
            for node in soup.select(selector):
                text = clean_text(node.get_text(" ", strip=True)) or ""
                if len(text) < 4 or len(text) > 3000:
                    continue
                has_image = node.select_one("img") is not None
                has_price = parse_price(text)[0] is not None
                if has_image and has_price and id(node) not in seen:
                    candidates.append(node)
                    seen.add(id(node))
        # 移除包含其他候選卡片的過大外層容器。
        return [c for c in candidates if not any(o is not c and o in c.descendants for o in candidates)]

    @staticmethod
    def _first_text(card: Tag, selectors: tuple[str, ...]) -> Optional[str]:
        for selector in selectors:
            for node in card.select(selector):
                value = clean_text(node.get_text(" ", strip=True))
                if value and value.upper() not in NOISE:
                    return value
        return None

    def _parse_card(self, card: Tag) -> Optional[ParsedProduct]:
        full_text = clean_text(card.get_text(" ", strip=True)) or ""
        price_amount, price_raw = parse_price(full_text)

        name = self._first_text(card, NAME_SELECTORS)
        image = None
        for selector in IMAGE_SELECTORS:
            image = card.select_one(selector)
            if image:
                break
        image_url = canonicalize(image.get("data-src") or image.get("data-original") or image.get("src")) if image else None
        image_alt = clean_text(image.get("alt")) if image else None
        if not name and image_alt and image_alt.upper() not in NOISE:
            name = image_alt

        link = card.select_one("a[href]")
        product_url = canonicalize(link.get("href")) if link else None
        if not name and link:
            name = clean_text(link.get("title"))

        if not name or price_amount is None:
            return None

        desc = self._first_text(card, DESC_SELECTORS)
        if desc in {name, price_raw} or (desc and parse_price(desc)[0] is not None and len(desc) < 30):
            desc = None
        release_date, release_text = parse_release_date(full_text)

        badge_text = " ".join(
            filter(None, [clean_text(x.get_text(" ", strip=True)) for x in card.select(".new, .badge, [class*='new'], [class*='New']")])
        )
        badge_image = next((img for img in card.select("img") if "new" in " ".join([
            img.get("alt", ""), img.get("title", ""), img.get("class", []) if isinstance(img.get("class"), str) else " ".join(img.get("class", [])), img.get("src", "")
        ]).lower()), None)
        is_new = "新品" in full_text or "新上市" in full_text or bool(re.search(r"\bnew\b", badge_text, re.I)) or badge_image is not None
        evidence = "新品" if "新品" in full_text else ("新上市" if "新上市" in full_text else (clean_text(badge_text) or ("New 圖示" if badge_image else None)))

        warnings: list[str] = []
        if not desc:
            warnings.append("官網商品卡未提供可辨識的產品描述")
        if not release_date:
            warnings.append("官網商品卡未提供可辨識的發售日")
        if not product_url:
            warnings.append("商品沒有可辨識的獨立詳細頁連結")
        if not is_new:
            warnings.append("頁面未發現個別新品標誌；保留商品但 is_new=false")

        return ParsedProduct(
            name=name, price_amount=price_amount, price_raw=price_raw,
            description=desc, release_date=release_date, release_date_text=release_text,
            image_url=image_url, local_image_path=self.downloaded_image_paths.get(image_url) if image_url else None, product_url=product_url,
            source_product_id=stable_id_from_url(product_url), category_name=None,
            is_new=is_new, new_evidence=evidence, extraction_warnings=warnings,
        )

    def parse(self, html: str) -> list[ParsedProduct]:
        soup = BeautifulSoup(html, "html.parser")
        cards = soup.select(".content-product > .product")
        if not cards:
            cards = self._candidate_cards(soup)
        products: list[ParsedProduct] = []
        for card in cards:
            product = self._parse_card(card)
            if product:
                products.append(product)

        # 去重，優先 URL/官方 ID，其次名稱＋價格＋圖片。
        unique: dict[str, ParsedProduct] = {}
        for p in products:
            identity = p.source_product_id or p.product_url or f"{p.name}|{p.price_amount}|{p.image_url or ''}"
            unique.setdefault(identity, p)
        return list(unique.values())

    @staticmethod
    def _image_extension(image_url: str, content_type: Optional[str]) -> str:
        content_type = (content_type or "").split(";", 1)[0].strip().lower()
        by_type = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif", "image/svg+xml": ".svg"}
        if content_type in by_type:
            return by_type[content_type]
        suffix = Path(unquote(urlsplit(image_url).path)).suffix.lower()
        return suffix if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".svg"} else ".jpg"

    def download_images(self, products: list[ParsedProduct]) -> None:
        if not self.image_dir:
            return
        session = self._session()
        session.headers.update({"Referer": self.detail_url or FALLBACK_DETAIL_URL})
        for product in products:
            if product.local_image_path:
                continue
            if not product.image_url:
                product.extraction_warnings.append("商品沒有可下載的圖片 URL")
                continue
            image_hash = hashlib.sha256(product.image_url.encode("utf-8")).hexdigest()[:12]
            stem = re.sub(r"[^A-Za-z0-9._-]+", "_", product.source_product_id or image_hash).strip("._") or image_hash
            temporary: Optional[Path] = None
            try:
                response = session.get(product.image_url, timeout=self.timeout, stream=True)
                response.raise_for_status()
                content_type = response.headers.get("Content-Type", "")
                if content_type and not content_type.lower().startswith("image/"):
                    raise RuntimeError(f"回應不是圖片 ({content_type})")
                target = self.image_dir / f"{stem}{self._image_extension(product.image_url, content_type)}"
                temporary = target.with_suffix(target.suffix + ".part")
                written = 0
                with temporary.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=64 * 1024):
                        if chunk:
                            handle.write(chunk)
                            written += len(chunk)
                if written == 0:
                    raise RuntimeError("圖片內容為空")
                temporary.replace(target)
                product.local_image_path = target.as_posix()
                logging.info("下載商品圖片: %s -> %s (%d bytes)", product.image_url, target, written)
            except Exception as exc:
                if temporary:
                    temporary.unlink(missing_ok=True)
                product.extraction_warnings.append(f"商品圖片下載失敗: {exc}")
                logging.warning("商品圖片下載失敗 %s: %s", product.image_url, exc)

    @staticmethod
    def _product_key(product: ParsedProduct) -> str:
        if product.source_product_id:
            return f"tw_hilife:{product.source_product_id}"
        raw = f"{product.name}|{product.price_amount}|{product.image_url or ''}"
        return "tw_hilife:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def to_document(self, products: list[ParsedProduct], fetch_method: str,
                    started_at: datetime, completed_at: datetime) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        scraped_at = completed_at.isoformat(timespec="seconds")
        for p in products:
            content_basis = "|".join([p.name, str(p.price_amount), p.description or "", p.release_date or "", p.image_url or ""])
            digest = hashlib.sha256(content_basis.encode("utf-8")).hexdigest()
            amount = float(p.price_amount) if p.price_amount is not None else None
            rows.append({
                "product_key": self._product_key(p),
                "source_product_id": p.source_product_id,
                "product_name": p.name,
                "product_name_zh_tw": p.name,
                "description": p.description,
                "description_zh_tw": p.description,
                "category": {"code": None, "name": p.category_name, "name_zh_tw": p.category_name},
                "price": {
                    "amount": amount, "min_amount": amount, "max_amount": amount,
                    "currency": "TWD", "tax_included": None,
                    "tax_excluded_amount": None, "tax_included_amount": None,
                    "unit_text": None, "raw_text": p.price_raw,
                },
                "release": {
                    "release_date": p.release_date,
                    "release_date_text": p.release_date_text,
                    "release_date_precision": "day" if p.release_date else None,
                    "release_date_status": "official" if p.release_date else "unknown",
                },
                "newness": {
                    "is_new": p.is_new,
                    "method": "new_badge_dom" if p.is_new else "unknown",
                    "evidence_text": p.new_evidence,
                    "evidence_url": self.detail_url or FALLBACK_DETAIL_URL,
                    "confidence": 1.0 if p.is_new else 0.0,
                },
                "availability": {"sale_regions": [], "excluded_regions": [], "store_limitations": [], "availability_text": None},
                "nutrition": {"calories_kcal": None, "calories_basis": None, "raw_text": None},
                "media": {"image_url": p.image_url, "image_alt": p.name, "local_image_path": p.local_image_path, "new_badge_image_url": None},
                "links": {"product_url": p.product_url, "listing_url": self.detail_url or FALLBACK_DETAIL_URL, "canonical_url": p.product_url or self.detail_url or FALLBACK_DETAIL_URL},
                "observation": {
                    "first_seen_at": scraped_at, "last_seen_at": scraped_at, "scraped_at": scraped_at,
                    "content_hash": f"sha256:{digest}", "source_type": "live",
                    "archive_capture_at": None, "archive_url": None,
                },
                "extraction": {
                    "status": "success", "method": fetch_method,
                    "name_method": "dom_text_or_image_alt", "price_method": "dom_text",
                    "description_method": "dom_text" if p.description else None,
                    "release_date_method": "dom_text" if p.release_date else None,
                    "warnings": p.extraction_warnings, "error": None,
                },
            })
        run_status = "success" if rows else "failed"
        return {
            "schema_version": "1.0",
            "record_type": "convenience_store_product_collection",
            "source": {
                "source_id": "tw_hilife", "retailer": "Hi-Life", "country_code": "TW",
                "language": "zh-TW", "source_url": SOURCE_URL,
            },
            "crawl_scope": {
                "type": "current_page", "category": "new_products",
                "start_date": None, "end_date": None, "page_count": 1,
            },
            "run": {
                "run_id": "tw_hilife_" + started_at.strftime("%Y%m%dT%H%M%S%z"),
                "started_at": started_at.isoformat(timespec="seconds"),
                "completed_at": completed_at.isoformat(timespec="seconds"),
                "status": run_status,
            },
            "count": len(rows), "success_count": len(rows), "failed_count": 0 if rows else 1,
            "products": rows,
        }

    async def crawl(self) -> dict[str, Any]:
        started = datetime.now(TZ_TAIPEI)
        html, _, method = await self.fetch()
        products = self.parse(html)
        if not products:
            raise RuntimeError("未解析到商品。請以 --raw-dir 保存 HTML，檢查網站是否改版、需驗證或封鎖自動化瀏覽器")
        self.download_images(products)
        return self.to_document(products, method, started, datetime.now(TZ_TAIPEI))


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="擷取萊爾富鮮食新品")
    p.add_argument("--output", type=Path, default=Path("hilife_new_products.json"))
    p.add_argument("--raw-dir", type=Path, help="保存渲染後 HTML 與全頁截圖")
    p.add_argument("--timeout", type=float, default=30)
    p.add_argument("--wait-ms", type=int, default=2500)
    p.add_argument("--headed", action="store_true", help="顯示 Chromium 視窗，供本機除錯")
    p.add_argument("--cdp-url", help="連接已開啟的 Chrome，例如 http://127.0.0.1:9222")
    p.add_argument("--no-fallback", action="store_true", help="Playwright 失敗時不退回 requests")
    p.add_argument("--input-html", type=Path, help="離線解析已保存 HTML，不連線")
    p.add_argument("--image-dir", type=Path, default=Path("images"), help="商品圖片下載目錄，預設 images")
    p.add_argument("--no-download-images", action="store_true", help="不下載商品圖片")
    p.add_argument("--verbose", action="store_true")
    return p.parse_args()


async def async_main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    spider = HiLifeSpider(args.timeout, args.wait_ms, args.raw_dir, args.headed,
                          not args.no_fallback, args.cdp_url,
                          None if args.no_download_images else args.image_dir)
    try:
        if args.input_html:
            started = datetime.now(TZ_TAIPEI)
            html = args.input_html.read_text(encoding="utf-8")
            spider.detail_url = FALLBACK_DETAIL_URL
            products = spider.parse(html)
            if not products:
                raise RuntimeError("指定 HTML 未解析到商品")
            spider.download_images(products)
            doc = spider.to_document(products, "offline_html", started, datetime.now(TZ_TAIPEI))
        else:
            doc = await spider.crawl()
        args.output.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        logging.info("完成：%d 筆，輸出 %s", doc["count"], args.output)
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logging.exception("HiLifeSpider 執行失敗: %s", exc)
        return 1


def main() -> int:
    return asyncio.run(async_main())


if __name__ == "__main__":
    sys.exit(main())
