#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Japan7ElevenSpider

擷取日本 7-ELEVEN「今週の新商品」各地區頁面，合併跨地區重複商品，
輸出統一 convenience_store_product_collection JSON Schema 1.0。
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
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

INDEX_URL = "https://www.sej.co.jp/products/a/thisweek/"
BASE_URL = "https://www.sej.co.jp"
TZ_TAIPEI = timezone(timedelta(hours=8))
AREA_URL_RE = re.compile(r"^https://www\.sej\.co\.jp/products/a/thisweek/area/(?P<area>[a-z0-9_-]+)/?$", re.I)
PRICE_RE = re.compile(r"(?P<net>[0-9][0-9,]*(?:\.[0-9]+)?)円\s*[（(]税込(?P<tax>[0-9][0-9,]*(?:\.[0-9]+)?)円[）)]")
DATE_RE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日")
REGION_RE = re.compile(r"販売地域[：:]\s*(.+)")

AREA_NAMES = {
    "hokkaido": "北海道", "tohoku": "東北", "kanto": "関東",
    "koshinetsu": "甲信越", "hokuriku": "北陸", "tokai": "東海",
    "kinki": "近畿", "chugoku": "中国", "shikoku": "四国",
    "kyushu": "九州", "okinawa": "沖縄",
}

CARD_SELECTORS = (
    ".itemBox", ".product-item", ".productItem", ".product_list > li",
    ".product-list > li", ".list_inner > li", "article",
)
NAME_SELECTORS = (".item_ttl", ".item-name", ".product-name", ".title", "h2", "h3", "h4")
NOISE_NAMES = {"今週の新商品", "来週の新商品はこちら", "商品情報", "セブン‐イレブン"}


@dataclass
class ProductObservation:
    name: str
    net_price: Decimal
    tax_price: Decimal
    price_raw: str
    release_date: Optional[str]
    release_raw: Optional[str]
    sale_regions: list[str]
    image_url: Optional[str]
    product_url: Optional[str]
    source_product_id: Optional[str]
    listing_url: str
    area_code: str
    area_name: str
    warnings: list[str] = field(default_factory=list)


def clean(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    text = " ".join(value.replace("\u3000", " ").replace("\ufeff", " ").split()).strip()
    return text or None


def canonicalize(url: str) -> str:
    p = urlsplit(urljoin(BASE_URL, url))
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), p.query, ""))


def decimal_value(raw: str) -> Optional[Decimal]:
    try:
        return Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None


def iso_date(y: str, m: str, d: str) -> Optional[str]:
    try:
        return date(int(y), int(m), int(d)).isoformat()
    except ValueError:
        return None


def split_regions(value: Optional[str]) -> list[str]:
    if not value:
        return []
    return [x for x in (clean(v) for v in re.split(r"[、,，]", value)) if x]


def source_id_from_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    path = urlsplit(url).path.rstrip("/")
    tail = path.rsplit("/", 1)[-1]
    match = re.search(r"([A-Za-z0-9_-]{5,})", tail)
    return match.group(1) if match else None


class Japan7ElevenSpider:
    def __init__(self, timeout: float = 25, delay: float = 0.6, jitter: float = 0.3,
                 raw_dir: Optional[Path] = None, max_pages_per_area: int = 100) -> None:
        self.timeout = timeout
        self.delay = delay
        self.jitter = jitter
        self.raw_dir = raw_dir
        self.max_pages_per_area = max(1, max_pages_per_area)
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
        session = requests.Session()
        session.headers.update({
            "User-Agent": "Japan7ElevenSpider/1.0 (+internal research; contact: data-team)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ja-JP,ja;q=0.9,zh-TW;q=0.5,en;q=0.3",
        })
        adapter = HTTPAdapter(max_retries=retry, pool_connections=6, pool_maxsize=6)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def _get(self, url: str) -> requests.Response:
        response = self.session.get(url, timeout=self.timeout)
        if response.status_code == 429:
            raise RuntimeError("日本 7-ELEVEN 回傳 HTTP 429，請降低抓取頻率")
        response.raise_for_status()
        if not response.encoding or response.encoding.lower() == "iso-8859-1":
            response.encoding = response.apparent_encoding or "utf-8"
        return response

    def _save_html(self, filename: str, html: str) -> None:
        if self.raw_dir:
            (self.raw_dir / filename).write_text(html, encoding="utf-8")

    def discover_area_pages(self) -> list[tuple[str, str, str]]:
        response = self._get(INDEX_URL)
        self._save_html("sej_thisweek_index.html", response.text)
        soup = BeautifulSoup(response.text, "html.parser")
        pages: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        for anchor in soup.select('a[href*="/products/a/thisweek/area/"]'):
            url = canonicalize(anchor.get("href", ""))
            match = AREA_URL_RE.match(url)
            if not match or url in seen:
                continue
            code = match.group("area").lower()
            name = clean(anchor.get_text(" ", strip=True)) or AREA_NAMES.get(code, code)
            name = name.replace("「", "").replace("」のラインナップを見る", "").lstrip("›» ")
            pages.append((code, AREA_NAMES.get(code, name), url))
            seen.add(url)
        if not pages:
            raise RuntimeError("未找到日本 7-ELEVEN 地區新品頁，網站結構可能已改版")
        # 固定官方地區順序。
        order = {code: i for i, code in enumerate(AREA_NAMES)}
        pages.sort(key=lambda x: order.get(x[0], 999))
        return pages

    @staticmethod
    def _candidate_cards(soup: BeautifulSoup) -> list[Tag]:
        candidates: list[Tag] = []
        for selector in CARD_SELECTORS:
            candidates.extend(soup.select(selector))
        if not candidates:
            for node in soup.find_all(["li", "div"]):
                text = clean(node.get_text(" ", strip=True)) or ""
                if node.select_one("img") and PRICE_RE.search(text) and DATE_RE.search(text) and len(text) < 1800:
                    candidates.append(node)
        unique: list[Tag] = []
        seen: set[int] = set()
        for node in candidates:
            if id(node) not in seen:
                unique.append(node)
                seen.add(id(node))
        return [c for c in unique if not any(o is not c and o in c.descendants for o in unique)]

    @staticmethod
    def _extract_name(card: Tag) -> Optional[str]:
        for selector in NAME_SELECTORS:
            for node in card.select(selector):
                value = clean(node.get_text(" ", strip=True))
                if value and value not in NOISE_NAMES and not PRICE_RE.search(value):
                    return value
        img = card.select_one("img")
        if img:
            alt = clean(img.get("alt"))
            if alt and alt not in NOISE_NAMES:
                return alt
        lines = [clean(x) for x in card.get_text("\n", strip=True).splitlines()]
        for line in filter(None, lines):
            if PRICE_RE.search(line) or DATE_RE.search(line) or REGION_RE.search(line):
                continue
            if line not in NOISE_NAMES and len(line) <= 100:
                return line
        return None

    @staticmethod
    def _parse_card(card: Tag, area_code: str, area_name: str, listing_url: str) -> Optional[ProductObservation]:
        text = clean(card.get_text(" ", strip=True)) or ""
        price_match = PRICE_RE.search(text)
        if not price_match:
            return None
        net_price = decimal_value(price_match.group("net"))
        tax_price = decimal_value(price_match.group("tax"))
        if net_price is None or tax_price is None:
            return None
        name = Japan7ElevenSpider._extract_name(card)
        if not name:
            return None
        date_match = DATE_RE.search(text)
        release_date = iso_date(*date_match.groups()) if date_match else None
        release_raw = clean(date_match.group(0)) if date_match else None
        region_match = REGION_RE.search(text)
        regions = split_regions(region_match.group(1) if region_match else None)
        if not regions:
            regions = [area_name]
        image = card.select_one("img")
        image_url = None
        if image:
            src = image.get("data-src") or image.get("data-original") or image.get("src")
            if src:
                image_url = canonicalize(src)
        link = card.select_one("a[href]")
        product_url = canonicalize(link.get("href")) if link else None
        warnings = []
        if not release_date:
            warnings.append("商品卡未提供可辨識的發售日")
        return ProductObservation(
            name=name, net_price=net_price, tax_price=tax_price,
            price_raw=clean(price_match.group(0)) or price_match.group(0),
            release_date=release_date, release_raw=release_raw,
            sale_regions=regions, image_url=image_url, product_url=product_url,
            source_product_id=source_id_from_url(product_url),
            listing_url=listing_url, area_code=area_code, area_name=area_name,
            warnings=warnings,
        )

    @staticmethod
    def _pagination_urls(soup: BeautifulSoup, current_url: str, area_code: str) -> list[str]:
        """取得同一地區的頁碼與「次へ」連結，保留 query string。"""
        urls: list[str] = []
        seen: set[str] = set()
        for a in soup.select("a[href]"):
            label = clean(a.get_text(" ", strip=True)) or ""
            rel = " ".join(a.get("rel", []))
            aria = clean(a.get("aria-label")) or ""
            href = a.get("href", "")
            if not href:
                continue
            # 圖中頁碼 1..10 與 [次へ]；也兼容 rel=next、aria-label。
            is_pager = bool(re.fullmatch(r"\d+", label)) or label in {"次へ", "次", "NEXT", "Next", ">", "»"}
            is_pager = is_pager or "next" in rel.lower() or "次" in aria
            if not is_pager:
                continue
            url = canonicalize(urljoin(current_url, href))
            path = urlsplit(url).path
            if f"/products/a/thisweek/area/{area_code}" not in path:
                continue
            if url != current_url and url not in seen:
                urls.append(url)
                seen.add(url)
        return urls

    def crawl_area_all_pages(self, area_code: str, area_name: str,
                             first_url: str, area_index: int) -> tuple[list[ProductObservation], list[str]]:
        """以 BFS 探索該地區所有頁碼，直到沒有未造訪頁面。"""
        queue = [canonicalize(first_url)]
        visited: set[str] = set()
        observations: list[ProductObservation] = []
        ordered_urls: list[str] = []

        while queue and len(visited) < self.max_pages_per_area:
            url = queue.pop(0)
            if url in visited:
                continue
            page_no = len(visited) + 1
            logging.info("地區 %s 第 %d 頁: %s", area_name, page_no, url)
            response = self._get(url)
            visited.add(url)
            ordered_urls.append(url)
            self._save_html(f"area_{area_index:02d}_{area_code}_page_{page_no:03d}.html", response.text)
            soup = BeautifulSoup(response.text, "html.parser")

            before = len(observations)
            for card in self._candidate_cards(soup):
                item = self._parse_card(card, area_code, area_name, url)
                if item:
                    observations.append(item)
            logging.info("地區 %s 第 %d 頁解析 %d 筆", area_name, page_no, len(observations) - before)

            for next_url in self._pagination_urls(soup, url, area_code):
                if next_url not in visited and next_url not in queue:
                    queue.append(next_url)
            if queue:
                time.sleep(self.delay + random.uniform(0, self.jitter))

        if queue:
            raise RuntimeError(
                f"地區 {area_name} 超過 --max-pages-per-area={self.max_pages_per_area}，"
                "為避免無限分頁已停止；請提高上限或檢查分頁網址。"
            )
        return observations, ordered_urls

    def crawl(self) -> tuple[list[ProductObservation], list[tuple[str, str, str]], list[str]]:
        areas = self.discover_area_pages()
        logging.info("發現 %d 個地區；開始探索各地區全部分頁", len(areas))
        observations: list[ProductObservation] = []
        visited_pages: list[str] = []
        for index, (code, name, url) in enumerate(areas, 1):
            area_items, area_pages = self.crawl_area_all_pages(code, name, url, index)
            observations.extend(area_items)
            visited_pages.extend(area_pages)
            logging.info("地區 %s 完成：%d 頁、%d 筆觀測", name, len(area_pages), len(area_items))
            if index < len(areas):
                time.sleep(self.delay + random.uniform(0, self.jitter))
        if not observations:
            raise RuntimeError("所有地區與分頁皆未解析到新品")
        return observations, areas, visited_pages

    @staticmethod
    def _merge_key(item: ProductObservation) -> str:
        if item.source_product_id:
            return "id:" + item.source_product_id
        image_tail = urlsplit(item.image_url).path if item.image_url else ""
        raw = f"{item.name}|{item.net_price}|{item.tax_price}|{item.release_date}|{image_tail}"
        return "hash:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @classmethod
    def merge_products(cls, observations: list[ProductObservation]) -> list[ProductObservation]:
        merged: dict[str, ProductObservation] = {}
        for item in observations:
            key = cls._merge_key(item)
            if key not in merged:
                merged[key] = item
                continue
            current = merged[key]
            for region in item.sale_regions:
                if region not in current.sale_regions:
                    current.sale_regions.append(region)
            if not current.product_url and item.product_url:
                current.product_url = item.product_url
            if not current.image_url and item.image_url:
                current.image_url = item.image_url
            current.warnings = list(dict.fromkeys(current.warnings + item.warnings))
        return list(merged.values())

    @staticmethod
    def document(products: list[ProductObservation], areas: list[tuple[str, str, str]],
                 visited_pages: list[str], started: datetime, completed: datetime) -> dict[str, Any]:
        ts = completed.isoformat(timespec="seconds")
        rows = []
        for item in products:
            identity = item.source_product_id or hashlib.sha256(
                f"{item.name}|{item.tax_price}|{item.release_date}|{item.image_url}".encode("utf-8")
            ).hexdigest()[:24]
            digest = hashlib.sha256(
                f"{item.name}|{item.net_price}|{item.tax_price}|{item.release_date}|{item.sale_regions}|{item.image_url}".encode("utf-8")
            ).hexdigest()
            net = float(item.net_price)
            tax = float(item.tax_price)
            rows.append({
                "product_key": f"jp_7eleven:{identity}",
                "source_product_id": item.source_product_id,
                "product_name": item.name,
                "product_name_zh_tw": None,
                "description": None,
                "description_zh_tw": None,
                "category": {"code": None, "name": None, "name_zh_tw": None},
                "price": {
                    "amount": tax, "min_amount": tax, "max_amount": tax,
                    "currency": "JPY", "tax_included": True,
                    "tax_excluded_amount": net, "tax_included_amount": tax,
                    "unit_text": None, "raw_text": item.price_raw,
                },
                "release": {
                    "release_date": item.release_date,
                    "release_date_text": item.release_raw,
                    "release_date_precision": "day" if item.release_date else None,
                    "release_date_status": "official" if item.release_date else "unknown",
                },
                "newness": {
                    "is_new": True, "method": "new_product_page",
                    "evidence_text": "今週の新商品",
                    "evidence_url": item.listing_url, "confidence": 1.0,
                },
                "availability": {
                    "sale_regions": item.sale_regions,
                    "excluded_regions": [], "store_limitations": [],
                    "availability_text": "販売地域：" + "、".join(item.sale_regions),
                },
                "nutrition": {"calories_kcal": None, "calories_basis": None, "raw_text": None},
                "media": {"image_url": item.image_url, "image_alt": item.name, "new_badge_image_url": None},
                "links": {
                    "product_url": item.product_url,
                    "listing_url": item.listing_url,
                    "canonical_url": item.product_url or item.listing_url,
                },
                "observation": {
                    "first_seen_at": ts, "last_seen_at": ts, "scraped_at": ts,
                    "content_hash": f"sha256:{digest}", "source_type": "live",
                    "archive_capture_at": None, "archive_url": None,
                },
                "extraction": {
                    "status": "success", "method": "html",
                    "name_method": "dom_text_or_image_alt", "price_method": "dom_text",
                    "description_method": None,
                    "release_date_method": "dom_text" if item.release_date else None,
                    "warnings": item.warnings, "error": None,
                },
            })
        dates = sorted({p.release_date for p in products if p.release_date})
        return {
            "schema_version": "1.0",
            "record_type": "convenience_store_product_collection",
            "source": {
                "source_id": "jp_7eleven", "retailer": "7-ELEVEN Japan",
                "country_code": "JP", "language": "ja-JP", "source_url": INDEX_URL,
            },
            "crawl_scope": {
                "type": "weekly_new_products_by_region", "category": "new_products",
                "start_date": dates[0] if dates else None,
                "end_date": dates[-1] if dates else None,
                "page_count": len(visited_pages),
                "area_count": len(areas),
                "visited_pages": visited_pages,
            },
            "run": {
                "run_id": "jp_7eleven_" + started.strftime("%Y%m%dT%H%M%S%z"),
                "started_at": started.isoformat(timespec="seconds"),
                "completed_at": completed.isoformat(timespec="seconds"),
                "status": "success" if rows else "failed",
            },
            "count": len(rows), "success_count": len(rows),
            "failed_count": 0 if rows else 1, "products": rows,
        }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="擷取日本 7-ELEVEN 今週各地區新品")
    parser.add_argument("--output", type=Path, default=Path("japan_7eleven_new_products.json"))
    parser.add_argument("--raw-dir", type=Path, help="保存入口及所有地區頁原始 HTML")
    parser.add_argument("--timeout", type=float, default=25)
    parser.add_argument("--delay", type=float, default=0.6)
    parser.add_argument("--max-pages-per-area", type=int, default=100,
                        help="每地區分頁安全上限，預設 100")
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    started = datetime.now(TZ_TAIPEI)
    try:
        spider = Japan7ElevenSpider(args.timeout, args.delay, raw_dir=args.raw_dir,
                                     max_pages_per_area=args.max_pages_per_area)
        observations, areas, visited_pages = spider.crawl()
        products = spider.merge_products(observations)
        document = spider.document(products, areas, visited_pages, started, datetime.now(TZ_TAIPEI))
        args.output.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        logging.info("完成：%d 個地區、%d 個分頁、%d 筆觀測、%d 個不重複新品，輸出 %s",
                     len(areas), len(visited_pages), len(observations), len(products), args.output)
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logging.exception("Japan7ElevenSpider 執行失敗: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
