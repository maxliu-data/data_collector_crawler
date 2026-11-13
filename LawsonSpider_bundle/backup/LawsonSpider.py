#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LawsonSpider

從 Lawson 新商品入口取得所有「発売開始日」分頁，逐頁擷取新品，並可選擇進入
商品詳細頁補齊描述、規格與營養資訊。輸出統一的
convenience_store_product_collection JSON Schema 1.0。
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
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

INDEX_URL = "https://www.lawson.co.jp/recommend/new/"
BASE_URL = "https://www.lawson.co.jp"
TZ_TAIPEI = timezone(timedelta(hours=8))
LIST_URL_RE = re.compile(r"^https://www\.lawson\.co\.jp/recommend/new/(?:index\.html|list/\d+_5162\.html)?/?$", re.I)
PRODUCT_URL_RE = re.compile(r"^https://www\.lawson\.co\.jp/recommend/(?:original/)?detail/(?P<id>\d+_\d+)\.html$", re.I)
DATE_RE = re.compile(r"発売日\s*(20\d{2})[./年](\d{1,2})[./月](\d{1,2})日?")
PRICE_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)円\s*[（(]税込[）)]")
KCAL_RE = re.compile(r"(?:(.+?)当たり\s*)?([0-9][0-9,]*(?:\.[0-9]+)?)\s*kcal", re.I)
DATE_TAB_RE = re.compile(r"(\d{1,2})/(\d{1,2})発売")

NOISE_SELECTORS = (
    "script", "style", "noscript", "svg", "iframe", "nav", "footer", "form",
    ".breadcrumb", ".sns", ".share", ".recommend", ".related", ".category",
)


@dataclass
class ListPage:
    url: str
    label: str
    release_date_hint: Optional[str]


@dataclass
class Product:
    product_url: str
    source_product_id: str
    name: str
    amount: Decimal
    price_raw: str
    release_date: Optional[str]
    release_raw: Optional[str]
    description: Optional[str]
    package_text: Optional[str]
    calories: Optional[float]
    calories_basis: Optional[str]
    nutrition_raw: Optional[str]
    availability_text: Optional[str]
    image_url: Optional[str]
    source_page_url: str
    source_page_label: str
    warnings: list[str]


def clean(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    text = " ".join(value.replace("\u3000", " ").replace("\ufeff", " ").split()).strip()
    return text or None


def canonicalize(url: str) -> str:
    p = urlsplit(urljoin(BASE_URL, url))
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), "", ""))


def iso_date(y: str, m: str, d: str) -> Optional[str]:
    try:
        return date(int(y), int(m), int(d)).isoformat()
    except ValueError:
        return None


def parse_decimal(value: str) -> Optional[Decimal]:
    try:
        return Decimal(value.replace(",", ""))
    except InvalidOperation:
        return None


class LawsonSpider:
    def __init__(self, timeout: float = 25, delay: float = 0.8, jitter: float = 0.3,
                 raw_dir: Optional[Path] = None, fetch_details: bool = True,
                 max_release_pages: int = 30) -> None:
        self.timeout = timeout
        self.delay = delay
        self.jitter = jitter
        self.raw_dir = raw_dir
        self.fetch_details = fetch_details
        self.max_release_pages = max_release_pages
        if raw_dir:
            raw_dir.mkdir(parents=True, exist_ok=True)
        self.session = self._session()

    @staticmethod
    def _session() -> requests.Session:
        retry = Retry(
            total=3, connect=3, read=3, status=3, backoff_factor=1,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}), respect_retry_after_header=True,
            raise_on_status=False,
        )
        s = requests.Session()
        s.headers.update({
            "User-Agent": "LawsonSpider/1.0 (+internal research; contact: data-team)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ja-JP,ja;q=0.9,zh-TW;q=0.6,en;q=0.4",
        })
        adapter = HTTPAdapter(max_retries=retry, pool_connections=6, pool_maxsize=6)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
        return s

    def _get(self, url: str) -> requests.Response:
        """GET，並處理 Lawson 入口使用的短 HTML/JavaScript 轉址。

        Lawson 的 /recommend/new/ 有時回傳 HTTP 200、約百餘 bytes 的
        JavaScript 轉址頁，而非 HTTP 3xx。requests 不會執行 JavaScript，
        因此必須解析 location.href / location.replace / meta refresh 後再取實頁。
        """
        current_url = url
        visited: set[str] = set()
        for _ in range(6):
            if current_url in visited:
                raise RuntimeError(f"偵測到循環轉址: {current_url}")
            visited.add(current_url)
            r = self.session.get(
                current_url,
                timeout=self.timeout,
                headers={"Referer": INDEX_URL if current_url != INDEX_URL else BASE_URL + "/"},
            )
            if r.status_code == 429:
                raise RuntimeError("Lawson 回傳 HTTP 429，請降低抓取頻率")
            r.raise_for_status()
            if not r.encoding or r.encoding.lower() == "iso-8859-1":
                r.encoding = r.apparent_encoding or "utf-8"

            html = r.text
            next_url = self._extract_client_redirect(html, r.url)
            if not next_url:
                return r
            logging.info("Lawson 用戶端轉址: %s -> %s", r.url, next_url)
            current_url = next_url
        raise RuntimeError(f"用戶端轉址次數超過上限: {url}")

    @staticmethod
    def _extract_client_redirect(html: str, base_url: str) -> Optional[str]:
        """解析 HTTP 200 頁中的 JavaScript 或 meta refresh 轉址。"""
        # 避免在正常的大型頁面中誤判一般 JavaScript 字串。
        if len(html.encode("utf-8", errors="ignore")) > 4096:
            return None
        soup = BeautifulSoup(html, "html.parser")
        meta = soup.select_one('meta[http-equiv="refresh" i]')
        if meta and meta.get("content"):
            match = re.search(r"url\s*=\s*['\"]?([^'\";]+)", meta.get("content", ""), re.I)
            if match:
                return canonicalize(urljoin(base_url, match.group(1).strip()))

        patterns = (
            r"(?:window\.)?location(?:\.href)?\s*=\s*['\"]([^'\"]+)['\"]",
            r"(?:window\.)?location\.replace\(\s*['\"]([^'\"]+)['\"]\s*\)",
            r"(?:window\.)?location\.assign\(\s*['\"]([^'\"]+)['\"]\s*\)",
        )
        for pattern in patterns:
            match = re.search(pattern, html, re.I)
            if match:
                return canonicalize(urljoin(base_url, match.group(1).strip()))
        return None

    def _save_html(self, name: str, html: str) -> None:
        if self.raw_dir:
            (self.raw_dir / name).write_text(html, encoding="utf-8")

    def discover_release_pages(self) -> list[ListPage]:
        """從新品入口發現所有目前顯示的発売開始日分頁。"""
        response = self._get(INDEX_URL)
        self._save_html("lawson_new_index.html", response.text)
        soup = BeautifulSoup(response.text, "html.parser")
        pages: list[ListPage] = []
        seen: set[str] = set()

        # 入口通常導向當前日期頁，當前日期 tab 可能不是連結，先保存最終 URL。
        final_url = canonicalize(response.url)
        page_title = clean(soup.select_one("h1").get_text(" ", strip=True) if soup.select_one("h1") else None) or "current"
        release_hint = self._page_release_date(soup)
        if LIST_URL_RE.match(final_url):
            pages.append(ListPage(final_url, page_title, release_hint))
            seen.add(final_url)

        # 只收「発売開始日」區域內的 list 頁，避免混入商品或導覽連結。
        scopes: list[Tag] = []
        heading = soup.find(lambda t: isinstance(t, Tag) and "発売開始日" in t.get_text(" ", strip=True))
        if heading:
            parent = heading.find_parent(["div", "section", "nav", "ul"])
            if parent:
                scopes.append(parent)
        if not scopes:
            scopes = [soup]

        # 先掃描標題附近，再掃描全頁補足同一列其餘日期連結。
        for scope in [*scopes, soup]:
            for a in scope.select("a[href]"):
                label = clean(a.get_text(" ", strip=True)) or ""
                if not DATE_TAB_RE.search(label):
                    continue
                url = canonicalize(a.get("href", ""))
                if not LIST_URL_RE.match(url) or url in seen:
                    continue
                pages.append(ListPage(url, label, None))
                seen.add(url)
                if len(pages) >= self.max_release_pages:
                    break
            if len(pages) >= self.max_release_pages:
                break

        if not pages:
            raise RuntimeError("未找到 Lawson 的發售日分頁，網站結構可能已改版")
        return pages

    @staticmethod
    def _page_release_date(soup: BeautifulSoup) -> Optional[str]:
        text = soup.get_text(" ", strip=True)
        match = DATE_RE.search(text)
        return iso_date(*match.groups()) if match else None

    @staticmethod
    def _product_links(soup: BeautifulSoup) -> list[Tag]:
        links: list[Tag] = []
        seen: set[str] = set()
        for a in soup.select('a[href*="/recommend/"][href*="/detail/"]'):
            url = canonicalize(a.get("href", ""))
            if PRODUCT_URL_RE.match(url) and url not in seen:
                seen.add(url)
                links.append(a)
        return links

    @staticmethod
    def _extract_listing_product(a: Tag, page: ListPage) -> Optional[Product]:
        url = canonicalize(a.get("href", ""))
        match_id = PRODUCT_URL_RE.match(url)
        if not match_id:
            return None
        source_id = match_id.group("id")
        text = clean(a.get_text(" ", strip=True)) or ""
        price_match = PRICE_RE.search(text)
        if not price_match:
            return None
        amount = parse_decimal(price_match.group(1))
        if amount is None:
            return None
        release_match = DATE_RE.search(text)
        release_date = iso_date(*release_match.groups()) if release_match else page.release_date_hint
        release_raw = clean(release_match.group(0)) if release_match else None

        # 商品名稱優先取卡片內標題，否則取價格或營養文字之前的第一個非空行。
        name = None
        for selector in ("h2", "h3", "h4", ".ttl", ".title", ".name"):
            node = a.select_one(selector)
            if node:
                name = clean(node.get_text(" ", strip=True))
                if name:
                    break
        if not name:
            raw_lines = [clean(x) for x in a.get_text("\n", strip=True).splitlines()]
            lines = [x for x in raw_lines if x]
            for line in lines:
                if PRICE_RE.search(line) or DATE_RE.search(line) or "kcal" in line.lower() or line.startswith("※"):
                    continue
                name = line
                break
        if not name:
            return None

        calorie_match = KCAL_RE.search(text)
        calories = float(calorie_match.group(2).replace(",", "")) if calorie_match else None
        calories_basis = clean(calorie_match.group(1)) if calorie_match else None
        nutrition_raw = clean(calorie_match.group(0)) if calorie_match else None
        notes = [clean(x) for x in a.get_text("\n", strip=True).splitlines() if clean(x) and clean(x).startswith("※")]
        availability = " ".join(notes) if notes else None
        img = a.select_one("img")
        image_url = canonicalize(img.get("data-src") or img.get("src")) if img and (img.get("data-src") or img.get("src")) else None
        warnings = []
        if not release_date:
            warnings.append("列表卡片未提供可辨識的發售日")
        return Product(
            product_url=url, source_product_id=source_id, name=name, amount=amount,
            price_raw=clean(price_match.group(0)) or price_match.group(0),
            release_date=release_date, release_raw=release_raw,
            description=None, package_text=None, calories=calories,
            calories_basis=calories_basis, nutrition_raw=nutrition_raw,
            availability_text=availability, image_url=image_url,
            source_page_url=page.url, source_page_label=page.label, warnings=warnings,
        )

    def _enrich_detail(self, product: Product) -> Product:
        response = self._get(product.product_url)
        self._save_html(f"product_{product.source_product_id}.html", response.text)
        soup = BeautifulSoup(response.text, "html.parser")
        for selector in NOISE_SELECTORS:
            for node in soup.select(selector):
                node.decompose()

        # 結構化標籤優先，文字 fallback 兼容 Lawson 不同商品模板。
        main = soup.select_one("main") or soup.select_one("#contents") or soup.body
        text = clean(main.get_text(" ", strip=True) if main else soup.get_text(" ", strip=True)) or ""

        name = product.name
        for selector in ("main h1", "main h2", "#contents h1", "#contents h2"):
            node = soup.select_one(selector)
            candidate = clean(node.get_text(" ", strip=True)) if node else None
            if candidate and candidate not in {"商品情報", "オリジナル商品"}:
                name = candidate
                break

        description = product.description
        price_pos = text.find("ローソン標準価格")
        spec_pos = text.find("規格（内容量）")
        if price_pos >= 0 and spec_pos > price_pos:
            segment = text[price_pos:spec_pos]
            segment = re.sub(r"ローソン標準価格\s*[0-9][0-9,]*(?:\.[0-9]+)?円\s*[（(]税込[）)]", "", segment)
            description = clean(segment)

        package_text = product.package_text
        if spec_pos >= 0:
            after = text[spec_pos + len("規格（内容量）"):]
            cutoff = len(after)
            for marker in ("栄養成分", "アレルギー情報", "原材料"):
                pos = after.find(marker)
                if pos >= 0:
                    cutoff = min(cutoff, pos)
            package_text = clean(after[:cutoff])

        img = soup.select_one('meta[property="og:image"]')
        image_url = product.image_url
        if img and img.get("content"):
            image_url = canonicalize(img.get("content"))

        if not description:
            product.warnings.append("商品詳細頁未解析到產品描述")
        product.name = name
        product.description = description
        product.package_text = package_text
        product.image_url = image_url
        return product

    def crawl(self) -> tuple[list[Product], list[ListPage]]:
        pages = self.discover_release_pages()
        logging.info("發現 %d 個發售日分頁", len(pages))
        products_by_id: dict[str, Product] = {}

        for page_index, page in enumerate(pages, 1):
            logging.info("[%d/%d] 發售日頁: %s", page_index, len(pages), page.url)
            response = self._get(page.url)
            self._save_html(f"release_{page_index:02d}.html", response.text)
            soup = BeautifulSoup(response.text, "html.parser")
            page.release_date_hint = page.release_date_hint or self._page_release_date(soup)
            links = self._product_links(soup)
            for a in links:
                product = self._extract_listing_product(a, page)
                if product:
                    products_by_id.setdefault(product.source_product_id, product)
            if page_index < len(pages):
                time.sleep(self.delay + random.uniform(0, self.jitter))

        products = list(products_by_id.values())
        logging.info("列表共取得 %d 個不重複商品", len(products))
        if self.fetch_details:
            for index, product in enumerate(products, 1):
                logging.info("[%d/%d] 商品詳細: %s", index, len(products), product.product_url)
                try:
                    self._enrich_detail(product)
                except Exception as exc:
                    logging.exception("商品詳細頁擷取失敗: %s", product.product_url)
                    product.warnings.append(f"商品詳細頁擷取失敗: {exc}")
                if index < len(products):
                    time.sleep(self.delay + random.uniform(0, self.jitter))
        return products, pages

    @staticmethod
    def document(products: list[Product], pages: list[ListPage], started: datetime,
                 completed: datetime) -> dict[str, Any]:
        ts = completed.isoformat(timespec="seconds")
        rows = []
        for p in products:
            amount = float(p.amount)
            basis = "|".join([
                p.name, str(p.amount), p.release_date or "", p.description or "",
                p.image_url or "", p.availability_text or "",
            ])
            digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()
            excluded = []
            if p.availability_text:
                for region in ("北海道", "東北", "関東", "中部", "近畿", "中国", "四国", "九州", "沖縄"):
                    if region in p.availability_text and "取り扱いしておりません" in p.availability_text:
                        excluded.append(region)
            rows.append({
                "product_key": f"jp_lawson:{p.source_product_id}",
                "source_product_id": p.source_product_id,
                "product_name": p.name,
                "product_name_zh_tw": None,
                "description": p.description,
                "description_zh_tw": None,
                "category": {"code": None, "name": None, "name_zh_tw": None},
                "price": {
                    "amount": amount, "min_amount": amount, "max_amount": amount,
                    "currency": "JPY", "tax_included": True,
                    "tax_excluded_amount": None, "tax_included_amount": amount,
                    "unit_text": p.package_text, "raw_text": p.price_raw,
                },
                "release": {
                    "release_date": p.release_date,
                    "release_date_text": p.release_raw,
                    "release_date_precision": "day" if p.release_date else None,
                    "release_date_status": "official" if p.release_date else "unknown",
                },
                "newness": {
                    "is_new": True, "method": "release_date_page",
                    "evidence_text": p.source_page_label,
                    "evidence_url": p.source_page_url, "confidence": 1.0,
                },
                "availability": {
                    "sale_regions": [], "excluded_regions": excluded,
                    "store_limitations": [p.availability_text] if p.availability_text else [],
                    "availability_text": p.availability_text,
                },
                "nutrition": {
                    "calories_kcal": p.calories,
                    "calories_basis": p.calories_basis,
                    "raw_text": p.nutrition_raw,
                },
                "media": {"image_url": p.image_url, "image_alt": p.name, "new_badge_image_url": None},
                "links": {
                    "product_url": p.product_url,
                    "listing_url": p.source_page_url,
                    "canonical_url": p.product_url,
                },
                "observation": {
                    "first_seen_at": ts, "last_seen_at": ts, "scraped_at": ts,
                    "content_hash": f"sha256:{digest}", "source_type": "live",
                    "archive_capture_at": None, "archive_url": None,
                },
                "extraction": {
                    "status": "success", "method": "html",
                    "name_method": "dom_text", "price_method": "dom_text",
                    "description_method": "detail_dom_text" if p.description else None,
                    "release_date_method": "dom_text" if p.release_date else None,
                    "warnings": p.warnings, "error": None,
                },
            })

        dates = sorted({p.release_date for p in products if p.release_date})
        return {
            "schema_version": "1.0",
            "record_type": "convenience_store_product_collection",
            "source": {
                "source_id": "jp_lawson", "retailer": "Lawson",
                "country_code": "JP", "language": "ja-JP", "source_url": INDEX_URL,
            },
            "crawl_scope": {
                "type": "release_date_tabs", "category": "new_products",
                "start_date": dates[0] if dates else None,
                "end_date": dates[-1] if dates else None,
                "page_count": len(pages),
            },
            "run": {
                "run_id": "jp_lawson_" + started.strftime("%Y%m%dT%H%M%S%z"),
                "started_at": started.isoformat(timespec="seconds"),
                "completed_at": completed.isoformat(timespec="seconds"),
                "status": "success" if rows else "failed",
            },
            "count": len(rows), "success_count": len(rows),
            "failed_count": 0 if rows else 1, "products": rows,
        }


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="擷取 Lawson 各發售日分頁的新品")
    p.add_argument("--output", type=Path, default=Path("lawson_new_products.json"))
    p.add_argument("--raw-dir", type=Path, help="保存列表與商品詳細頁原始 HTML")
    p.add_argument("--timeout", type=float, default=25)
    p.add_argument("--delay", type=float, default=0.8)
    p.add_argument("--max-release-pages", type=int, default=30)
    p.add_argument("--list-only", action="store_true", help="不進入商品詳細頁，速度較快但無描述")
    p.add_argument("--verbose", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    started = datetime.now(TZ_TAIPEI)
    try:
        spider = LawsonSpider(
            timeout=args.timeout, delay=args.delay, raw_dir=args.raw_dir,
            fetch_details=not args.list_only, max_release_pages=args.max_release_pages,
        )
        products, pages = spider.crawl()
        if not products:
            raise RuntimeError("未解析到 Lawson 新品")
        doc = spider.document(products, pages, started, datetime.now(TZ_TAIPEI))
        args.output.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        logging.info("完成：%d 個發售日分頁、%d 筆新品，輸出 %s", len(pages), len(products), args.output)
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logging.exception("LawsonSpider 執行失敗: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
