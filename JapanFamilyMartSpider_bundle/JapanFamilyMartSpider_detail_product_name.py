#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JapanFamilyMartSpider

擷取日本 FamilyMart「今週の新商品」全部商品，並輸出與 HiLife、Lawson、
日本 7-ELEVEN、韓國 CU 相同的 convenience_store_product_collection JSON Schema 1.0。

來源：https://www.family.co.jp/goods/newgoods.html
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

INDEX_URL = "https://www.family.co.jp/goods/newgoods.html"
BASE_URL = "https://www.family.co.jp"
TZ_TAIPEI = timezone(timedelta(hours=8))

PRODUCT_URL_RE = re.compile(
    r"^https://www\.family\.co\.jp/goods/(?P<category>[a-z0-9_-]+)/(?P<id>\d+)\.html$",
    re.I,
)
PRICE_RE = re.compile(
    r"(?P<net>[0-9][0-9,]*(?:\.[0-9]+)?)円\s*[（(]税込(?P<tax>[0-9][0-9,]*(?:\.[0-9]+)?)円[）)]"
)
REGION_RE = re.compile(r"発売地域[：:]\s*(.+?)(?=\s*※|$)")
DATE_RE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日")
WEEK_RE = re.compile(r"今週の新商品\s*[（(]?(\d{1,2})/(\d{1,2})\s*[～〜~-]\s*(\d{1,2})/(\d{1,2})[）)]?")

CATEGORY_MAP = {
    "omusubi": "おむすび", "obento": "お弁当", "sushi": "お寿司",
    "sandwich": "サンドイッチ・ロールパン・バーガー", "bread": "パン",
    "noodle": "そば・うどん・中華めん", "pasta": "パスタ", "salad": "サラダ",
    "sidedishes": "惣菜", "dessert": "デザート", "chilled": "チルド商品",
    "processed_foods": "加工食品", "drink": "飲料", "alcohol": "酒類",
    "ice": "アイス", "snack": "菓子", "daily": "日用品",
}

CARD_SELECTORS = (
    ".ly-mod-layout-clm", ".ly-mod-infoset4", ".ly-mod-infoset5",
    ".product-item", ".product_list > li", ".product-list > li", "article",
)
NAME_SELECTORS = (
    ".ly-mod-infoset4-ttl", ".ly-mod-infoset5-ttl", ".item-name",
    ".product-name", ".title", "h2", "h3", "h4",
)


@dataclass
class Product:
    source_product_id: str
    product_url: str
    category_code: str
    category_name: str
    name: str
    net_price: Decimal
    tax_price: Decimal
    price_raw: str
    sale_regions: list[str]
    availability_text: Optional[str]
    store_limitations: list[str]
    image_url: Optional[str]
    image_local_path: Optional[str]
    week_start: Optional[str]
    week_end: Optional[str]
    release_date: Optional[str] = None
    release_raw: Optional[str] = None
    description: Optional[str] = None
    package_text: Optional[str] = None
    calories_kcal: Optional[Decimal] = None
    protein_g: Optional[Decimal] = None
    fat_g: Optional[Decimal] = None
    carbohydrate_g: Optional[Decimal] = None
    salt_equivalent_g: Optional[Decimal] = None
    calories_basis: Optional[str] = None
    nutrition_raw_text: Optional[str] = None
    allergens: list[str] = field(default_factory=list)
    allergens_raw_text: Optional[str] = None
    name_method: str = "listing_dom_text_or_image_alt"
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


def iso_date(y: int, m: int, d: int) -> Optional[str]:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def split_regions(text: Optional[str]) -> list[str]:
    if not text:
        return []
    return [x for x in (clean(v) for v in re.split(r"[、,，]", text)) if x]


class JapanFamilyMartSpider:
    def __init__(self, timeout: float = 25, delay: float = 0.6, jitter: float = 0.3,
                 raw_dir: Optional[Path] = None, fetch_details: bool = True,
                 image_dir: Optional[Path] = Path("images"),
                 max_image_bytes: int = 20 * 1024 * 1024) -> None:
        self.timeout = timeout
        self.delay = delay
        self.jitter = jitter
        self.raw_dir = raw_dir
        self.fetch_details = fetch_details
        self.image_dir = image_dir
        self.max_image_bytes = max_image_bytes
        if image_dir:
            image_dir.mkdir(parents=True, exist_ok=True)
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
            "User-Agent": "JapanFamilyMartSpider/1.0 (+internal research; contact: data-team)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ja-JP,ja;q=0.9,zh-TW;q=0.5,en;q=0.3",
        })
        adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=8)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def _get(self, url: str) -> requests.Response:
        response = self.session.get(url, timeout=self.timeout)
        if response.status_code == 429:
            raise RuntimeError("日本 FamilyMart 回傳 HTTP 429，請降低抓取頻率")
        response.raise_for_status()
        if not response.encoding or response.encoding.lower() == "iso-8859-1":
            response.encoding = response.apparent_encoding or "utf-8"
        return response

    def _save_html(self, filename: str, html: str) -> None:
        if self.raw_dir:
            (self.raw_dir / filename).write_text(html, encoding="utf-8")

    @staticmethod
    def _week_range(soup: BeautifulSoup) -> tuple[Optional[str], Optional[str]]:
        heading = soup.find(lambda t: isinstance(t, Tag) and "今週の新商品" in t.get_text(" ", strip=True))
        text = clean(heading.get_text(" ", strip=True)) if heading else None
        match = WEEK_RE.search(text or "")
        if not match:
            return None, None
        now = datetime.now(TZ_TAIPEI).date()
        sm, sd, em, ed = map(int, match.groups())
        start_year = now.year
        end_year = now.year + (1 if em < sm else 0)
        return iso_date(start_year, sm, sd), iso_date(end_year, em, ed)

    @staticmethod
    def _availability(card: Tag) -> tuple[list[str], Optional[str], list[str]]:
        # Prefer a dedicated element whose text starts with 発売地域.
        region_text = None
        for node in card.find_all(["p", "div", "span", "li"]):
            value = clean(node.get_text(" ", strip=True))
            if value and value.startswith("発売地域"):
                match = REGION_RE.search(value)
                if match:
                    region_text = clean(match.group(1))
                    break
        if not region_text:
            match = REGION_RE.search(clean(card.get_text(" ", strip=True)) or "")
            region_text = clean(match.group(1)) if match else None
        limitations = []
        for raw in card.get_text("\n", strip=True).splitlines():
            line = clean(raw)
            if line and line.startswith("※") and line not in limitations:
                limitations.append(line)
        return split_regions(region_text), ("発売地域：" + region_text if region_text else None), limitations

    @staticmethod
    def _extract_name(card: Tag, anchor: Tag) -> Optional[str]:
        for selector in NAME_SELECTORS:
            node = card.select_one(selector)
            value = clean(node.get_text(" ", strip=True)) if node else None
            if value and not PRICE_RE.search(value) and not value.startswith("発売地域"):
                return value
        image = anchor.select_one("img")
        if image:
            alt = clean(image.get("alt"))
            if alt:
                return alt
        lines = [clean(x) for x in anchor.get_text("\n", strip=True).splitlines()]
        for line in filter(None, lines):
            if PRICE_RE.search(line) or line.startswith(("発売地域", "※")):
                continue
            if len(line) <= 120:
                return line
        return None

    def parse_index(self, html: str) -> tuple[list[Product], tuple[Optional[str], Optional[str]]]:
        soup = BeautifulSoup(html, "html.parser")
        week = self._week_range(soup)
        products: list[Product] = []
        seen: set[str] = set()

        for anchor in soup.select('a[href*="/goods/"]'):
            product_url = canonicalize(anchor.get("href", ""))
            match_url = PRODUCT_URL_RE.match(product_url)
            if not match_url or product_url in seen:
                continue
            card = anchor
            for _ in range(6):
                parent = card.parent
                if not isinstance(parent, Tag):
                    break
                # 不跨入多商品的共同容器，避免套用其他商品的價格。
                product_urls = {
                    url for link in parent.select("a[href]")
                    if PRODUCT_URL_RE.match(url := canonicalize(link.get("href", "")))
                }
                if product_urls != {product_url}:
                    break
                parent_text = clean(parent.get_text(" ", strip=True)) or ""
                if PRICE_RE.search(parent_text) and "発売地域" in parent_text:
                    card = parent
                else:
                    break
            text = clean(card.get_text(" ", strip=True)) or ""
            price_match = PRICE_RE.search(text)
            if not price_match:
                logging.warning("商品卡未解析到價格，略過商品: %s", product_url)
                continue
            net_price = decimal_value(price_match.group("net"))
            tax_price = decimal_value(price_match.group("tax"))
            if net_price is None or tax_price is None:
                continue
            name = self._extract_name(card, anchor)
            if not name:
                continue
            image = anchor.select_one("img") or card.select_one("img")
            image_url = None
            if image:
                source = image.get("data-src") or image.get("data-original") or image.get("src")
                if source:
                    image_url = canonicalize(source)
            regions, availability_text, limitations = self._availability(card)
            category_code = match_url.group("category").lower()
            warnings = []
            if not regions:
                warnings.append("商品卡未解析到発売地域")
            products.append(Product(
                source_product_id=match_url.group("id"),
                product_url=product_url,
                category_code=category_code,
                category_name=CATEGORY_MAP.get(category_code, category_code),
                name=name,
                net_price=net_price,
                tax_price=tax_price,
                price_raw=clean(price_match.group(0)) or price_match.group(0),
                sale_regions=regions,
                availability_text=availability_text,
                store_limitations=limitations,
                image_url=image_url,
                image_local_path=None,
                week_start=week[0], week_end=week[1], warnings=warnings,
            ))
            seen.add(product_url)
        return products, week

    @staticmethod
    def _extract_detail_name(soup: BeautifulSoup) -> Optional[str]:
        """Extract the current product name from the heading at the top of a detail page."""
        detail_root = soup.select_one("main") or soup.body or soup
        candidates: list[Tag] = []
        for selector in (
            "h1",
            ".ly-mod-heading01",
            ".ly-mod-heading02",
            ".product-name",
            ".item-name",
        ):
            candidates.extend(detail_root.select(selector))

        seen_nodes: set[int] = set()
        for node in candidates:
            if id(node) in seen_nodes:
                continue
            seen_nodes.add(id(node))
            value = clean(node.get_text(" ", strip=True))
            if not value or len(value) > 160:
                continue
            if value in {"商品情報", "おむすび", "今週の新商品"}:
                continue
            if PRICE_RE.search(value) or value.startswith(("発売地域", "発売日", "ファミリーマート通常価格")):
                continue
            return value
        return None

    @staticmethod
    def _number_from_text(value: Optional[str]) -> Optional[Decimal]:
        if not value:
            return None
        match = re.search(r"[-+]?(?:\d+(?:,\d{3})*\.\d+|\d*\.\d+|\d+(?:,\d{3})*)", value)
        return decimal_value(match.group(0)) if match else None

    @staticmethod
    def _nutrition_basis(text: str) -> Optional[str]:
        normalized = clean(text) or ""
        if re.search(r"(?:1\s*(?:包装|食|個|本)|一\s*(?:包装|食|個|本))\s*(?:当たり|あたり)", normalized):
            return "per_package"
        if re.search(r"100\s*g\s*(?:当たり|あたり)", normalized, re.I):
            return "per_100g"
        if re.search(r"100\s*ml\s*(?:当たり|あたり)", normalized, re.I):
            return "per_100ml"
        return None

    @classmethod
    def _extract_nutrition(cls, soup: BeautifulSoup, product: Product) -> None:
        labels = {
            "熱量": "calories_kcal",
            "エネルギー": "calories_kcal",
            "たんぱく質": "protein_g",
            "タンパク質": "protein_g",
            "蛋白質": "protein_g",
            "脂質": "fat_g",
            "炭水化物": "carbohydrate_g",
            "食塩相当量": "salt_equivalent_g",
        }
        found: dict[str, Decimal] = {}
        evidence: list[str] = []
        basis_texts: list[str] = []

        # FamilyMart currently renders nutrition as a table, but match by labels
        # rather than CSS class names so minor template changes remain compatible.
        for table in soup.find_all("table"):
            table_text = clean(table.get_text(" ", strip=True)) or ""
            if not any(label in table_text for label in labels):
                continue
            basis_texts.append(table_text)
            rows = table.find_all("tr")
            for row in rows:
                cells = row.find_all(["th", "td"])
                texts = [clean(cell.get_text(" ", strip=True)) or "" for cell in cells]
                if not texts:
                    continue
                # Horizontal layout: one header row followed by one value row.
                if any(any(label in value for label in labels) for value in texts):
                    next_row = row.find_next_sibling("tr")
                    next_cells = next_row.find_all(["th", "td"]) if isinstance(next_row, Tag) else []
                    next_texts = [clean(c.get_text(" ", strip=True)) or "" for c in next_cells]
                    if len(next_texts) == len(texts):
                        for label_text, value_text in zip(texts, next_texts):
                            for label, attr in labels.items():
                                if label in label_text and attr not in found:
                                    number = cls._number_from_text(value_text)
                                    if number is not None:
                                        found[attr] = number
                                        evidence.append(f"{label_text} {value_text}")
                    # Vertical layout: label and value occur in the same row.
                    for index, label_text in enumerate(texts):
                        for label, attr in labels.items():
                            if label in label_text and attr not in found:
                                candidates = texts[index + 1:] or [label_text]
                                for value_text in candidates:
                                    number = cls._number_from_text(value_text.replace(label, ""))
                                    if number is not None:
                                        found[attr] = number
                                        evidence.append(f"{label_text} {value_text}")
                                        break

        # Fallback for definition lists or div-based templates.
        if len(found) < 5:
            detail_root = soup.select_one("main") or soup.body or soup
            detail_text = clean(detail_root.get_text(" ", strip=True)) or ""
            basis_texts.append(detail_text)
            patterns = {
                "calories_kcal": r"(?:熱量|エネルギー)\s*[：:]?\s*([0-9.,]+)\s*kcal",
                "protein_g": r"(?:たんぱく質|タンパク質|蛋白質)\s*[：:]?\s*([0-9.,]+)\s*g",
                "fat_g": r"脂質\s*[：:]?\s*([0-9.,]+)\s*g",
                "carbohydrate_g": r"炭水化物\s*[：:]?\s*([0-9.,]+)\s*g",
                "salt_equivalent_g": r"食塩相当量\s*[：:]?\s*([0-9.,]+)\s*g",
            }
            for attr, pattern in patterns.items():
                if attr in found:
                    continue
                match = re.search(pattern, detail_text, re.I)
                if match:
                    number = decimal_value(match.group(1))
                    if number is not None:
                        found[attr] = number
                        evidence.append(clean(match.group(0)) or match.group(0))

        for attr, value in found.items():
            setattr(product, attr, value)
        if found:
            product.nutrition_raw_text = "、".join(dict.fromkeys(evidence))
            product.calories_basis = next(
                (basis for text in basis_texts if (basis := cls._nutrition_basis(text))),
                None,
            )

        allergen_heading = soup.find(
            lambda tag: isinstance(tag, Tag)
            and tag.name in {"th", "td", "p", "div", "span", "h2", "h3", "h4"}
            and (clean(tag.get_text(" ", strip=True)) or "") in {"アレルゲン", "アレルギー"}
        )
        if allergen_heading:
            container = allergen_heading.find_parent("table") or allergen_heading.parent
            if isinstance(container, Tag):
                items: list[str] = []
                for image in container.find_all("img"):
                    value = clean(image.get("alt") or image.get("title"))
                    if value and value not in {"アレルゲン", "アレルギー"} and value not in items:
                        items.append(value)
                if not items:
                    text = clean(container.get_text(" ", strip=True)) or ""
                    text = re.sub(r"^.*?(?:アレルゲン|アレルギー)\s*[：:]?", "", text)
                    for value in re.split(r"[、,，/\s]+", text):
                        value = clean(value)
                        if value and len(value) <= 20 and value not in items:
                            items.append(value)
                product.allergens = items
                product.allergens_raw_text = "、".join(items) if items else None

    def enrich_detail(self, product: Product) -> None:
        response = self._get(product.product_url)
        self._save_html(f"product_{product.source_product_id}.html", response.text)
        soup = BeautifulSoup(response.text, "html.parser")

        # The detail-page heading is the authoritative product name. This also
        # avoids accidentally using breadcrumb, region, or recommendation text.
        detail_name = self._extract_detail_name(soup)
        if detail_name:
            product.name = detail_name
            product.name_method = "detail_heading"
        else:
            product.warnings.append("商品詳細頁開頭未解析到商品名稱，保留新品列表頁名稱")

        # Official release date, when present.
        text = clean((soup.select_one("main") or soup.body or soup).get_text(" ", strip=True)) or ""
        date_match = DATE_RE.search(text)
        if date_match:
            product.release_date = iso_date(*map(int, date_match.groups()))
            product.release_raw = clean(date_match.group(0))

        # Description from meta is reliable across FamilyMart detail templates.
        meta = soup.select_one('meta[name="description"]')
        if meta and meta.get("content"):
            description = clean(meta.get("content"))
            if description and product.name not in description:
                product.description = description

        # Prefer detail page OG image.
        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            product.image_url = canonicalize(og.get("content"))

        # Capture volume/specification if labeled.
        spec_match = re.search(r"(?:規格|内容量)[：:]\s*(.+?)(?=\s*(?:発売日|価格|栄養成分|$))", text)
        if spec_match:
            product.package_text = clean(spec_match.group(1))

        # Invoke the existing detail-page nutrition/allergen parser.
        self._extract_nutrition(soup, product)
        if product.calories_kcal is None:
            product.warnings.append("商品詳細頁未解析到營養成分")
        if not product.allergens:
            product.warnings.append("商品詳細頁未解析到過敏原資訊")

        if not product.release_date:
            product.warnings.append("商品詳細頁未提供可辨識的発売日")
        if not product.description:
            product.warnings.append("商品詳細頁未提供可辨識的商品描述")

    @staticmethod
    def _image_extension(url: str, content_type: Optional[str]) -> str:
        media_type = (content_type or "").split(";", 1)[0].strip().lower()
        extension = mimetypes.guess_extension(media_type) if media_type.startswith("image/") else None
        if extension == ".jpe":
            extension = ".jpg"
        if extension:
            return extension
        suffix = Path(urlsplit(url).path).suffix.lower()
        return suffix if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"} else ".jpg"

    def download_image(self, product: Product) -> None:
        if not self.image_dir or not product.image_url:
            return
        response = self.session.get(
            product.image_url,
            timeout=self.timeout,
            stream=True,
            headers={"Referer": product.product_url},
        )
        response.raise_for_status()
        content_type = response.headers.get("Content-Type")
        if content_type and not content_type.lower().startswith("image/"):
            response.close()
            raise RuntimeError(f"圖片回應 Content-Type 非 image/*: {content_type}")
        declared_size = response.headers.get("Content-Length")
        if declared_size and int(declared_size) > self.max_image_bytes:
            response.close()
            raise RuntimeError(f"圖片超過大小限制 {self.max_image_bytes} bytes")
        extension = self._image_extension(product.image_url, content_type)
        target = self.image_dir / f"{product.category_code}_{product.source_product_id}{extension}"
        temporary = target.with_name(target.name + ".part")
        downloaded = 0
        try:
            with temporary.open("wb") as output:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    downloaded += len(chunk)
                    if downloaded > self.max_image_bytes:
                        raise RuntimeError(f"圖片超過大小限制 {self.max_image_bytes} bytes")
                    output.write(chunk)
            if downloaded == 0:
                raise RuntimeError("圖片回應內容為空")
            temporary.replace(target)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        finally:
            response.close()
        product.image_local_path = target.as_posix()

    def crawl(self) -> tuple[list[Product], tuple[Optional[str], Optional[str]]]:
        response = self._get(INDEX_URL)
        self._save_html("familymart_newgoods_index.html", response.text)
        products, week = self.parse_index(response.text)
        if not products:
            raise RuntimeError("未從日本 FamilyMart 今週新品頁解析到商品")
        logging.info("新品頁共解析 %d 筆商品", len(products))

        if self.fetch_details:
            for index, product in enumerate(products, 1):
                logging.info("[%d/%d] 商品詳細: %s", index, len(products), product.product_url)
                try:
                    self.enrich_detail(product)
                except Exception as exc:
                    logging.exception("商品詳細頁擷取失敗: %s", product.product_url)
                    product.warnings.append(f"商品詳細頁擷取失敗: {exc}")
                if index < len(products):
                    time.sleep(self.delay + random.uniform(0, self.jitter))
        if self.image_dir:
            for index, product in enumerate(products, 1):
                if not product.image_url:
                    product.warnings.append("商品未提供可下載的圖片 URL")
                    continue
                logging.info("[%d/%d] 下載商品圖片: %s", index, len(products), product.image_url)
                try:
                    self.download_image(product)
                except Exception as exc:
                    logging.exception("商品圖片下載失敗: %s", product.image_url)
                    product.warnings.append(f"商品圖片下載失敗: {exc}")
                if index < len(products):
                    time.sleep(self.delay + random.uniform(0, self.jitter))
        return products, week

    @staticmethod
    def document(products: list[Product], week: tuple[Optional[str], Optional[str]],
                 started: datetime, completed: datetime) -> dict[str, Any]:
        ts = completed.isoformat(timespec="seconds")
        rows = []
        for item in products:
            net = float(item.net_price)
            tax = float(item.tax_price)
            digest = hashlib.sha256(
                f"{item.source_product_id}|{item.name}|{item.net_price}|{item.tax_price}|"
                f"{item.release_date}|{item.sale_regions}|{item.description}|{item.image_url}|"
                f"{item.calories_kcal}|{item.protein_g}|{item.fat_g}|{item.carbohydrate_g}|"
                f"{item.salt_equivalent_g}|{item.allergens}".encode("utf-8")
            ).hexdigest()
            rows.append({
                "product_key": f"jp_familymart:{item.source_product_id}",
                "source_product_id": item.source_product_id,
                "product_name": item.name,
                "product_name_zh_tw": None,
                "description": item.description,
                "description_zh_tw": None,
                "category": {
                    "code": item.category_code,
                    "name": item.category_name,
                    "name_zh_tw": None,
                },
                "price": {
                    "amount": tax,
                    "min_amount": tax,
                    "max_amount": tax,
                    "currency": "JPY",
                    "tax_included": True,
                    "tax_excluded_amount": net,
                    "tax_included_amount": tax,
                    "unit_text": item.package_text,
                    "raw_text": item.price_raw,
                },
                "release": {
                    "release_date": item.release_date,
                    "release_date_text": item.release_raw,
                    "release_date_precision": "day" if item.release_date else None,
                    "release_date_status": "official" if item.release_date else "unknown",
                },
                "newness": {
                    "is_new": True,
                    "method": "new_product_page",
                    "evidence_text": "今週の新商品",
                    "evidence_url": INDEX_URL,
                    "confidence": 1.0,
                },
                "availability": {
                    "sale_regions": item.sale_regions,
                    "excluded_regions": [],
                    "store_limitations": item.store_limitations,
                    "availability_text": item.availability_text,
                },
                "nutrition": {
                    "calories_kcal": float(item.calories_kcal) if item.calories_kcal is not None else None,
                    "protein_g": float(item.protein_g) if item.protein_g is not None else None,
                    "fat_g": float(item.fat_g) if item.fat_g is not None else None,
                    "carbohydrate_g": float(item.carbohydrate_g) if item.carbohydrate_g is not None else None,
                    "salt_equivalent_g": float(item.salt_equivalent_g) if item.salt_equivalent_g is not None else None,
                    "calories_basis": item.calories_basis,
                    "raw_text": item.nutrition_raw_text,
                },
                "allergens": {
                    "items": item.allergens,
                    "raw_text": item.allergens_raw_text,
                },
                "media": {
                    "image_url": item.image_url,
                    "image_local_path": item.image_local_path,
                    "image_alt": item.name,
                    "new_badge_image_url": None,
                },
                "links": {
                    "product_url": item.product_url,
                    "listing_url": INDEX_URL,
                    "canonical_url": item.product_url,
                },
                "observation": {
                    "first_seen_at": ts,
                    "last_seen_at": ts,
                    "scraped_at": ts,
                    "content_hash": f"sha256:{digest}",
                    "source_type": "live",
                    "archive_capture_at": None,
                    "archive_url": None,
                },
                "extraction": {
                    "status": "success",
                    "method": "html",
                    "name_method": item.name_method,
                    "price_method": "dom_text",
                    "description_method": "detail_meta" if item.description else None,
                    "release_date_method": "detail_dom_text" if item.release_date else None,
                    "warnings": list(dict.fromkeys(item.warnings)),
                    "error": None,
                },
            })
        release_dates = sorted({p.release_date for p in products if p.release_date})
        return {
            "schema_version": "1.0",
            "record_type": "convenience_store_product_collection",
            "source": {
                "source_id": "jp_familymart",
                "retailer": "FamilyMart Japan",
                "country_code": "JP",
                "language": "ja-JP",
                "source_url": INDEX_URL,
            },
            "crawl_scope": {
                "type": "weekly_new_products",
                "category": "new_products",
                "start_date": release_dates[0] if release_dates else week[0],
                "end_date": release_dates[-1] if release_dates else week[1],
                "page_count": 1,
            },
            "run": {
                "run_id": "jp_familymart_" + started.strftime("%Y%m%dT%H%M%S%z"),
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
    parser = argparse.ArgumentParser(description="擷取日本 FamilyMart 今週新品")
    parser.add_argument("--output", type=Path, default=Path("japan_familymart_new_products.json"))
    parser.add_argument("--raw-dir", type=Path, help="保存入口與商品詳細頁原始 HTML")
    parser.add_argument("--image-dir", type=Path, default=Path("images"), help="商品圖片保存目錄（預設: images）")
    parser.add_argument("--no-download-images", action="store_true", help="不下載商品圖片")
    parser.add_argument("--max-image-mb", type=float, default=20.0, help="單張圖片大小上限，MB（預設: 20）")
    parser.add_argument("--timeout", type=float, default=25)
    parser.add_argument("--delay", type=float, default=0.6)
    parser.add_argument("--list-only", action="store_true", help="只抓新品列表，不進入商品詳細頁")
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    started = datetime.now(TZ_TAIPEI)
    try:
        if args.max_image_mb <= 0:
            raise ValueError("--max-image-mb 必須大於 0")
        spider = JapanFamilyMartSpider(
            timeout=args.timeout,
            delay=args.delay,
            raw_dir=args.raw_dir,
            fetch_details=not args.list_only,
            image_dir=None if args.no_download_images else args.image_dir,
            max_image_bytes=int(args.max_image_mb * 1024 * 1024),
        )
        products, week = spider.crawl()
        document = spider.document(products, week, started, datetime.now(TZ_TAIPEI))
        args.output.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        logging.info("完成：%d 筆今週新品，輸出 %s", len(products), args.output)
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logging.exception("JapanFamilyMartSpider 執行失敗: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
