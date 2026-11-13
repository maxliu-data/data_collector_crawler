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
import mimetypes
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
    local_image_path: Optional[str] = None
    description: Optional[str] = None
    allergens: list[str] = field(default_factory=list)
    allergens_raw: Optional[str] = None
    nutrition_raw: Optional[str] = None
    calories_kcal: Optional[float] = None
    protein_g: Optional[float] = None
    fat_g: Optional[float] = None
    carbohydrates_g: Optional[float] = None
    sugars_g: Optional[float] = None
    dietary_fiber_g: Optional[float] = None
    salt_equivalent_g: Optional[float] = None
    detail_enriched: bool = False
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
    item_match = re.search(r"/products/a/item/([^/]+)", path, re.I)
    if item_match:
        return item_match.group(1)
    tail = path.rsplit("/", 1)[-1]
    match = re.search(r"([A-Za-z0-9_-]{5,})", tail)
    return match.group(1) if match else None



class Japan7ElevenSpider:
    def __init__(self, timeout: float = 25, delay: float = 0.6, jitter: float = 0.3,
                 raw_dir: Optional[Path] = None, image_dir: Optional[Path] = None,
                 max_pages_per_area: int = 100) -> None:
        self.timeout = timeout
        self.delay = delay
        self.jitter = jitter
        self.raw_dir = raw_dir
        self.image_dir = image_dir
        self.max_pages_per_area = max(1, max_pages_per_area)
        if raw_dir:
            raw_dir.mkdir(parents=True, exist_ok=True)
        if image_dir:
            image_dir.mkdir(parents=True, exist_ok=True)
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
            if not src and image.get("srcset"):
                src = image.get("srcset").split(",")[-1].strip().split()[0]
            if src:
                image_url = canonicalize(src)
        link = card.select_one('a[href*="/products/a/item/"]') or card.select_one("a[href]")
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
    def _detail_field(soup: BeautifulSoup, labels: tuple[str, ...]) -> Optional[str]:
        """Read a value from th/td, dt/dd or adjacent label/value blocks."""
        for label_node in soup.find_all(["th", "dt"]):
            label = clean(label_node.get_text(" ", strip=True)) or ""
            if any(key in label for key in labels):
                value_node = label_node.find_next_sibling("td" if label_node.name == "th" else "dd")
                if value_node:
                    return clean(value_node.get_text(" ", strip=True))
        for row in soup.select("tr"):
            cells = row.find_all(["th", "td"], recursive=False)
            if len(cells) >= 2:
                label = clean(cells[0].get_text(" ", strip=True)) or ""
                if any(key in label for key in labels):
                    return clean(" ".join(cell.get_text(" ", strip=True) for cell in cells[1:]))
        return None

    @staticmethod
    def _detail_image_url(
        soup: BeautifulSoup, product_url: str, source_product_id: Optional[str] = None
    ) -> Optional[str]:
        """Return the actual product image, never a common navigation/banner image."""
        excluded_tokens = (
            "/images/common/", "img_link_", "logo", "icon", "arrow", "loading",
            "dummy", "placeholder", "noimage", "no_image", "spacer", "banner",
            "btn_", "button", "header", "footer", "breadcrumb", "sns",
        )
        preferred_tokens = ("item-image", "/item/", "/products/", "product", "detail")
        candidates: list[tuple[int, str, str]] = []

        for image in soup.select("img"):
            raw_values: list[tuple[str, str]] = []
            for attr in ("data-src", "data-original", "data-lazy-src", "src"):
                value = image.get(attr)
                if value:
                    raw_values.append((attr, str(value)))
            for attr in ("data-srcset", "srcset"):
                value = image.get(attr)
                if value:
                    parts = [part.strip().split()[0] for part in str(value).split(",") if part.strip()]
                    raw_values.extend((attr, part) for part in reversed(parts))
            parent = image.find_parent("picture")
            if parent:
                for source in parent.select("source"):
                    for attr in ("data-srcset", "srcset"):
                        value = source.get(attr)
                        if value:
                            parts = [part.strip().split()[0] for part in str(value).split(",") if part.strip()]
                            raw_values.extend((f"source:{attr}", part) for part in reversed(parts))

            for attr, raw in raw_values:
                value = raw.strip()
                if not value or value.startswith(("data:", "blob:")):
                    continue
                absolute = canonicalize(urljoin(product_url, value))
                lowered = absolute.lower()
                if any(token in lowered for token in excluded_tokens):
                    logging.debug("排除非商品圖片 attr=%s url=%s", attr, absolute)
                    continue
                score = 0
                if "img-afd.7api-01.dp1.sej.co.jp/item-image/" in lowered:
                    score += 100
                if source_product_id and source_product_id in absolute:
                    score += 80
                score += sum(15 for token in preferred_tokens if token in lowered)
                classes = " ".join(image.get("class", [])) + " " + (image.get("id") or "")
                context = " ".join(
                    str(node.get("class", "")) + " " + str(node.get("id", ""))
                    for node in image.parents if isinstance(node, Tag)
                )
                combined_context = (classes + " " + context).lower()
                if any(token in combined_context for token in ("item", "product", "detail")):
                    score += 20
                try:
                    width = int(re.sub(r"\D", "", str(image.get("width", ""))) or 0)
                    height = int(re.sub(r"\D", "", str(image.get("height", ""))) or 0)
                    if width >= 200 or height >= 200:
                        score += 10
                except ValueError:
                    pass
                candidates.append((score, absolute, attr))

        if not candidates:
            return None
        candidates.sort(key=lambda row: row[0], reverse=True)
        best_score, best_url, best_attr = candidates[0]
        logging.debug(
            "詳細頁圖片候選：候選數=%d best_score=%d attr=%s url=%s top3=%r",
            len(candidates), best_score, best_attr, best_url, candidates[:3],
        )
        # A generic image without product evidence must not overwrite the known-good listing image.
        return best_url if best_score >= 20 else None

    @staticmethod
    def _detail_description(soup: BeautifulSoup, name: str) -> Optional[str]:
        selectors = (
            ".itemDetail .itemTxt", ".itemDetail .description", ".productDetail .description",
            ".product-detail .description", ".detail .description", ".item-info p",
            ".product-info p", "main .description", "#main .description",
        )
        blocked = ("税込", "販売地域", "発売", "掲載商品", "栄養成分", "アレルギー")
        candidates: list[str] = []
        for selector in selectors:
            for node in soup.select(selector):
                value = clean(node.get_text(" ", strip=True))
                if value:
                    candidates.append(value)
        # Fallback: descriptive paragraphs near product heading.
        heading = next((h for h in soup.find_all(["h1", "h2"]) if name in (clean(h.get_text(" ", strip=True)) or "")), None)
        scope = heading.find_parent(["main", "section", "div"]) if heading else soup
        if scope:
            for node in scope.find_all("p"):
                value = clean(node.get_text(" ", strip=True))
                if value:
                    candidates.append(value)
        for value in candidates:
            if 15 <= len(value) <= 600 and not any(token in value for token in blocked) and not PRICE_RE.search(value):
                return value
        return None

    @staticmethod
    def _number(text: Optional[str], patterns: tuple[str, ...]) -> Optional[float]:
        if not text:
            return None
        for pattern in patterns:
            match = re.search(pattern, text, re.I)
            if match:
                try:
                    return float(match.group(1).replace(",", ""))
                except ValueError:
                    pass
        return None

    @staticmethod
    def _parse_allergens(raw: Optional[str]) -> list[str]:
        if not raw:
            return []
        value = re.sub(r"^[●・\s]+", "", raw)
        value = re.sub(r"特定原材料(?:に準ずるもの)?(?:28品目|8品目)?", "", value)
        return [x for x in (clean(v) for v in re.split(r"[、,，/／・\s]+", value)) if x and x not in {"本製品に含まれるアレルギー物質"}]

    def enrich_product_details(self, products: list[ProductObservation]) -> tuple[int, int]:
        """Visit each unique product detail page and enrich detail-only fields."""
        success = failed = 0
        for index, item in enumerate(products, 1):
            if not item.product_url or "/products/a/item/" not in urlsplit(item.product_url).path:
                item.warnings.append("商品詳細頁 URL 無效或不存在，未補抓詳細資料")
                failed += 1
                continue
            try:
                logging.info("詳細頁 %d/%d: %s", index, len(products), item.product_url)
                response = self._get(item.product_url)
                detail_id = item.source_product_id or hashlib.sha256(item.product_url.encode()).hexdigest()[:16]
                self._save_html(f"detail_{detail_id}_{item.area_code}.html", response.text)
                soup = BeautifulSoup(response.text, "html.parser")
                detail_image = self._detail_image_url(soup, item.product_url, item.source_product_id)
                description = self._detail_description(soup, item.name)
                allergens_raw = self._detail_field(soup, ("アレルギー", "アレルギー物質"))
                nutrition_raw = self._detail_field(soup, ("栄養成分",))
                listing_image = item.image_url
                if detail_image:
                    item.image_url = detail_image
                    logging.debug("採用詳細頁商品圖 id=%s url=%s", item.source_product_id, detail_image)
                elif listing_image:
                    item.image_url = listing_image
                    item.warnings.append("詳細頁未找到可信商品圖，保留列表頁商品圖")
                    logging.info("詳細頁未找到可信商品圖 id=%s；保留列表圖 %s", item.source_product_id, listing_image)
                else:
                    item.warnings.append("詳細頁與列表頁均未解析到商品圖")
                item.description = description
                if not description:
                    item.warnings.append("商品詳細頁未解析到商品描述")
                item.allergens_raw = allergens_raw
                item.allergens = self._parse_allergens(allergens_raw)
                if not allergens_raw:
                    item.warnings.append("商品詳細頁未解析到過敏原")
                item.nutrition_raw = nutrition_raw
                item.calories_kcal = self._number(nutrition_raw, (r"熱量[：:]?\s*([0-9,.]+)\s*kcal", r"エネルギー[：:]?\s*([0-9,.]+)\s*kcal"))
                item.protein_g = self._number(nutrition_raw, (r"たんぱく質[：:]?\s*([0-9,.]+)\s*g",))
                item.fat_g = self._number(nutrition_raw, (r"脂質[：:]?\s*([0-9,.]+)\s*g",))
                item.carbohydrates_g = self._number(nutrition_raw, (r"炭水化物[：:]?\s*([0-9,.]+)\s*g",))
                item.sugars_g = self._number(nutrition_raw, (r"糖質[：:]?\s*([0-9,.]+)\s*g",))
                item.dietary_fiber_g = self._number(nutrition_raw, (r"食物繊維[：:]?\s*([0-9,.]+)\s*g",))
                item.salt_equivalent_g = self._number(nutrition_raw, (r"食塩相当量[：:]?\s*([0-9,.]+)\s*g",))
                if not nutrition_raw:
                    item.warnings.append("商品詳細頁未解析到營養成分")
                item.detail_enriched = True
                success += 1
            except Exception as exc:
                failed += 1
                item.warnings.append(f"商品詳細頁補抓失敗: {exc}")
                logging.warning("商品詳細頁補抓失敗 %s: %s", item.product_url, exc)
            if index < len(products):
                time.sleep(self.delay + random.uniform(0, self.jitter))
        return success, failed

    @staticmethod
    def _safe_image_stem(item: ProductObservation) -> str:
        identity = item.source_product_id or hashlib.sha256(f"{item.name}|{item.image_url}".encode()).hexdigest()[:20]
        return re.sub(r"[^A-Za-z0-9._-]+", "_", identity).strip("._") or "product"

    @staticmethod
    def _detect_image_format(prefix: bytes) -> Optional[tuple[str, str]]:
        """Detect supported image formats from magic bytes, independent of HTTP Content-Type."""
        if prefix.startswith(b"\xff\xd8\xff"):
            return ".jpg", "image/jpeg"
        if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
            return ".png", "image/png"
        if prefix.startswith((b"GIF87a", b"GIF89a")):
            return ".gif", "image/gif"
        if len(prefix) >= 12 and prefix[:4] == b"RIFF" and prefix[8:12] == b"WEBP":
            return ".webp", "image/webp"
        if len(prefix) >= 12 and prefix[4:8] == b"ftyp" and prefix[8:12] in {b"avif", b"avis"}:
            return ".avif", "image/avif"
        return None

    @staticmethod
    def _image_extension(image_url: str, content_type: Optional[str]) -> str:
        media_type = (content_type or "").split(";", 1)[0].strip().lower()
        known = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif"}
        if media_type in known:
            return known[media_type]
        suffix = Path(urlsplit(image_url).path).suffix.lower()
        if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}:
            return ".jpg" if suffix == ".jpeg" else suffix
        return mimetypes.guess_extension(media_type) or ".jpg"

    def download_images(self, products: list[ProductObservation]) -> tuple[int, int]:
        if not self.image_dir:
            return 0, 0
        self.image_dir.mkdir(parents=True, exist_ok=True)
        success = failed = 0
        for index, item in enumerate(products, 1):
            if item.image_url and any(token in item.image_url.lower() for token in ("/images/common/", "img_link_01", "placeholder", "noimage", "dummy")):
                logging.warning("拒絕下載共用/替代圖片 %d/%d id=%r url=%s", index, len(products), item.source_product_id, item.image_url)
                item.warnings.append("拒絕下載共用或替代圖片 URL")
                item.image_url = None
            if not item.image_url:
                item.warnings.append("商品未提供圖片網址，未下載圖片")
                failed += 1
                continue
            temp = None
            try:
                response = self.session.get(
                    item.image_url, timeout=self.timeout, stream=True,
                    headers={
                        "Referer": item.product_url or item.listing_url,
                        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                    },
                )
                response.raise_for_status()
                content_type = response.headers.get("Content-Type", "")
                url_path = urlsplit(item.image_url).path.lower()
                is_item_image = "/item-image/" in url_path
                suffix = Path(url_path).suffix.lower()

                iterator = response.iter_content(chunk_size=65536)
                first_chunk = next(iterator, b"")
                detected = self._detect_image_format(first_chunk[:32])
                logging.debug(
                    "圖片驗證 %d/%d id=%s status=%s content_type=%r item_image=%s suffix=%r magic=%s bytes_first=%d",
                    index, len(products), item.source_product_id, response.status_code,
                    content_type, is_item_image, suffix,
                    detected[1] if detected else None, len(first_chunk),
                )
                if not first_chunk:
                    raise ValueError("下載內容為空")
                # SEJ item-image CDN returns application/octet-stream for real JPEG files.
                # Accept only when magic bytes identify a supported image. This avoids trusting
                # arbitrary binary responses while correctly handling the official CDN.
                if not detected:
                    raise ValueError(
                        f"回應內容不是支援的圖片格式: Content-Type={content_type!r}, "
                        f"item-image={is_item_image}, suffix={suffix!r}"
                    )
                extension, detected_type = detected
                if content_type and not content_type.lower().startswith("image/"):
                    if is_item_image:
                        logging.info(
                            "item-image CDN 回傳 %s，但 magic bytes 判定為 %s；接受下載 id=%s",
                            content_type, detected_type, item.source_product_id,
                        )
                    else:
                        logging.warning(
                            "非 image/* Content-Type，但 magic bytes 為 %s；接受下載 id=%s url=%s",
                            detected_type, item.source_product_id, item.image_url,
                        )
                target = self.image_dir / (self._safe_image_stem(item) + extension)
                temp = target.with_suffix(target.suffix + ".part")
                total_bytes = 0
                digest = hashlib.sha256()
                with temp.open("wb") as fh:
                    fh.write(first_chunk)
                    digest.update(first_chunk)
                    total_bytes += len(first_chunk)
                    for chunk in iterator:
                        if chunk:
                            fh.write(chunk)
                            digest.update(chunk)
                            total_bytes += len(chunk)
                if total_bytes == 0:
                    raise ValueError("下載內容為空")
                temp.replace(target)
                item.local_image_path = str(target)
                success += 1
                logging.info(
                    "圖片 %d/%d 已下載: %s bytes=%d format=%s sha256=%s",
                    index, len(products), target, total_bytes, detected_type, digest.hexdigest()[:16],
                )
            except Exception as exc:
                if temp and temp.exists():
                    temp.unlink()
                failed += 1
                item.warnings.append(f"圖片下載失敗: {exc}")
                logging.warning("圖片下載失敗 %s: %s", item.image_url, exc)
            if index < len(products):
                time.sleep(self.delay + random.uniform(0, self.jitter))
        return success, failed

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
                "description": item.description,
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
                "allergens": {"items": item.allergens, "raw_text": item.allergens_raw},
                "nutrition": {
                    "calories_kcal": item.calories_kcal,
                    "calories_basis": "per_item" if item.nutrition_raw else None,
                    "protein_g": item.protein_g,
                    "fat_g": item.fat_g,
                    "carbohydrates_g": item.carbohydrates_g,
                    "sugars_g": item.sugars_g,
                    "dietary_fiber_g": item.dietary_fiber_g,
                    "salt_equivalent_g": item.salt_equivalent_g,
                    "raw_text": item.nutrition_raw,
                },
                "media": {"image_url": item.image_url, "image_alt": item.name, "local_image_path": item.local_image_path, "new_badge_image_url": None},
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
                    "description_method": "product_detail_dom" if item.description else None,
                    "detail_page_method": "product_detail_dom" if item.detail_enriched else None,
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
    parser.add_argument("--image-dir", type=Path, default=Path("japan_7eleven_images"), help="商品圖片下載目錄")
    parser.add_argument("--no-download-images", action="store_true", help="停用商品圖片下載")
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
                                     image_dir=None if args.no_download_images else args.image_dir,
                                     max_pages_per_area=args.max_pages_per_area)
        observations, areas, visited_pages = spider.crawl()
        products = spider.merge_products(observations)
        detail_success, detail_failed = spider.enrich_product_details(products)
        logging.info("商品詳細頁補抓完成：成功 %d、失敗 %d", detail_success, detail_failed)
        image_success, image_failed = spider.download_images(products)
        document = spider.document(products, areas, visited_pages, started, datetime.now(TZ_TAIPEI))
        args.output.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        logging.info("完成：%d 個地區、%d 個分頁、%d 筆觀測、%d 個不重複新品，輸出 %s",
                     len(areas), len(visited_pages), len(observations), len(products), args.output)
        if not args.no_download_images:
            logging.info("圖片下載完成：成功 %d、失敗 %d，目錄 %s", image_success, image_failed, args.image_dir)
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logging.exception("Japan7ElevenSpider 執行失敗: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
