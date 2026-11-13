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
import mimetypes
import os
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
    ingredients_text: Optional[str]
    detail_release_text: Optional[str]
    detail_notes: list[str]
    calories: Optional[float]
    calories_basis: Optional[str]
    nutrition_raw: Optional[str]
    nutrition_details: dict[str, Optional[float]]
    allergens: list[str]
    allergy_raw: Optional[str]
    availability_text: Optional[str]
    image_url: Optional[str]
    local_image_path: Optional[str]
    source_page_url: str
    source_page_label: str
    warnings: list[str]


def clean(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    text = " ".join(value.replace("\u3000", " ").replace("\ufeff", " ").split()).strip()
    return text or None


def canonicalize(url: str) -> str:
    """正規化 Lawson 絕對、相對、protocol-relative 及重複 origin URL。"""
    value = (url or "").strip()
    if not value:
        return ""
    duplicate = re.compile(
        r"^https?://www\.lawson\.co\.jp(?=https?://|//www\.lawson\.co\.jp/)", re.I
    )
    while duplicate.search(value):
        value = duplicate.sub("", value, count=1)
    if value.startswith("//"):
        value = "https:" + value
    elif not re.match(r"^https?://", value, re.I):
        value = urljoin(BASE_URL + "/", value)
    p = urlsplit(value)
    return urlunsplit(((p.scheme or "https").lower(), p.netloc.lower(), p.path.rstrip("/"), "", ""))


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
                 raw_dir: Optional[Path] = None,
                 image_dir: Optional[Path] = Path("images"),
                 fetch_details: bool = True,
                 max_release_pages: int = 30) -> None:
        self.timeout = timeout
        self.delay = delay
        self.jitter = jitter
        self.raw_dir = raw_dir
        self.image_dir = image_dir
        self.fetch_details = fetch_details
        self.max_release_pages = max_release_pages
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

    @staticmethod
    def _empty_nutrition() -> dict[str, Optional[float]]:
        return {
            "calories_kcal": None, "protein_g": None, "fat_g": None,
            "carbohydrate_g": None, "sugars_g": None,
            "dietary_fiber_g": None, "salt_equivalent_g": None,
        }

    @staticmethod
    def _heading_section_text(soup: BeautifulSoup, label: str) -> Optional[str]:
        heading = soup.find(
            lambda node: isinstance(node, Tag)
            and node.name in {"h2", "h3", "h4", "dt"}
            and label in (clean(node.get_text(" ", strip=True)) or "")
        )
        if not heading:
            return None
        level = int(heading.name[1]) if heading.name.startswith("h") else 4
        values: list[str] = []
        for node in heading.find_all_next():
            if node.name in {"h1", "h2", "h3", "h4"} and int(node.name[1]) <= level:
                break
            if isinstance(node, Tag) and node.name not in {"script", "style", "noscript"} and not node.find(True):
                value = clean(node.get_text(" ", strip=True))
                if value and value not in values:
                    values.append(value)
        return clean(" ".join(values))

    @classmethod
    def _parse_nutrition(cls, soup: BeautifulSoup) -> tuple[dict[str, Optional[float]], Optional[str], Optional[str]]:
        details = cls._empty_nutrition()
        raw = cls._heading_section_text(soup, "栄養成分")
        if not raw:
            return details, None, None
        patterns = {
            "calories_kcal": r"(?:熱量|エネルギー)\s*([0-9][0-9,.]*)\s*kcal",
            "protein_g": r"たんぱく質\s*([0-9][0-9,.]*)\s*g",
            "fat_g": r"脂質\s*([0-9][0-9,.]*)\s*g",
            "carbohydrate_g": r"炭水化物\s*([0-9][0-9,.]*)\s*g",
            "sugars_g": r"糖質\s*([0-9][0-9,.]*)\s*g",
            "dietary_fiber_g": r"食物繊維\s*([0-9][0-9,.]*)\s*g",
            "salt_equivalent_g": r"食塩相当量\s*([0-9][0-9,.]*)\s*g",
        }
        for key, pattern in patterns.items():
            match = re.search(pattern, raw, re.I)
            if match:
                details[key] = float(match.group(1).replace(",", ""))
        heading = soup.find(lambda node: isinstance(node, Tag) and node.name in {"h2", "h3", "h4"} and "栄養成分" in node.get_text(" ", strip=True))
        basis = None
        if heading:
            match = re.search(r"[【\[]([^】\]]+)[】\]]", heading.get_text(" ", strip=True))
            basis = clean(match.group(1)) if match else None
        return details, basis, raw

    @classmethod
    def _parse_allergens(cls, soup: BeautifulSoup) -> tuple[list[str], Optional[str]]:
        raw = cls._heading_section_text(soup, "アレルギー情報")
        if not raw:
            return [], None
        known = (
            "えび", "かに", "くるみ", "小麦", "そば", "卵", "乳成分", "落花生",
            "アーモンド", "あわび", "いか", "いくら", "オレンジ", "カシューナッツ",
            "キウイフルーツ", "牛肉", "ごま", "さけ", "さば", "大豆", "鶏肉",
            "バナナ", "豚肉", "マカダミアナッツ", "もも", "やまいも", "りんご", "ゼラチン",
        )
        heading = soup.find(lambda node: isinstance(node, Tag) and node.name in {"h2", "h3", "h4"} and "アレルギー情報" in node.get_text(" ", strip=True))
        table = heading.find_next("table") if heading else None
        found: list[str] = []
        if table:
            for cell in table.select("th, td"):
                label = clean(cell.get_text(" ", strip=True)) or ""
                allergen = next((item for item in known if label == item or label.startswith(item + " ")), None)
                if not allergen:
                    continue
                marker = " ".join(cell.get("class", [])) + " " + str(cell)
                # Lawson 以黑色方塊或 active/on 類別標示含有項目；不靠文字出現即推定。
                active = bool(re.search(r"(?:■|bgblack|black|active|checked|allergy[_-]?on|class=[\"'][^\"']*\bon\b)", marker, re.I))
                if active and allergen not in found:
                    found.append(allergen)
        return found, raw

    def _download_image(self, product: Product) -> Optional[str]:
        if not self.image_dir or not product.image_url:
            return None
        image_url = canonicalize(product.image_url)
        parsed = urlsplit(image_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise RuntimeError(f"無效的商品圖片 URL: {product.image_url}")
        response = self.session.get(
            image_url, timeout=self.timeout, stream=True,
            headers={"Referer": product.product_url},
        )
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
        if not content_type.startswith("image/"):
            raise RuntimeError(f"圖片回應 Content-Type 異常: {content_type or 'unknown'}")
        suffix = Path(parsed.path).suffix.lower()
        if not re.fullmatch(r"\.(?:jpe?g|png|webp|gif)", suffix):
            suffix = mimetypes.guess_extension(content_type) or ".jpg"
        target = self.image_dir / f"{product.source_product_id}{suffix}"
        temporary = target.with_suffix(target.suffix + ".part")
        try:
            with temporary.open("wb") as fp:
                for chunk in response.iter_content(64 * 1024):
                    if chunk:
                        fp.write(chunk)
            if temporary.stat().st_size <= 0:
                raise RuntimeError("下載圖片為空檔")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        product.image_url = image_url
        return target.as_posix()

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
    def _resolve_product_url(href: str, page_url: str) -> Optional[str]:
        url = canonicalize(urljoin(page_url, href or ""))
        return url if PRODUCT_URL_RE.fullmatch(url) else None

    @classmethod
    def _product_links(cls, soup: BeautifulSoup, page_url: str) -> list[Tag]:
        links: list[Tag] = []
        seen: set[str] = set()
        for a in soup.select("a[href]"):
            url = cls._resolve_product_url(a.get("href", ""), page_url)
            if url and url not in seen:
                seen.add(url)
                a["data-lawson-product-url"] = url
                links.append(a)
        return links

    @classmethod
    def _listing_card(cls, a: Tag, page_url: str) -> Tag:
        current: Optional[Tag] = a
        for _ in range(8):
            if not isinstance(current, Tag):
                break
            text = clean(current.get_text(" ", strip=True)) or ""
            product_urls = {url for link in current.select("a[href]") if (url := cls._resolve_product_url(link.get("href", ""), page_url))}
            if PRICE_RE.search(text) and len(product_urls) == 1:
                return current
            current = current.parent if current.name not in {"body", "main", "html"} else None
        return a

    @staticmethod
    def _listing_name(card: Tag, a: Tag) -> Optional[str]:
        for scope in (card, a):
            for selector in ("h2", "h3", "h4", ".ttl", ".title", ".name", ".item-name", ".item_name"):
                node = scope.select_one(selector)
                value = clean(node.get_text(" ", strip=True)) if node else None
                if value:
                    return value
        anchor_text = clean(a.get_text(" ", strip=True))
        if anchor_text and not PRICE_RE.search(anchor_text) and "kcal" not in anchor_text.lower():
            return anchor_text
        img = card.select_one("img")
        image_alt = clean(img.get("alt")) if img else None
        if image_alt:
            return image_alt
        for raw in card.get_text("\n", strip=True).splitlines():
            line = clean(raw)
            if line and not PRICE_RE.search(line) and not DATE_RE.search(line) and "kcal" not in line.lower() and not line.startswith("※"):
                return line
        return None

    @classmethod
    def _extract_listing_product(cls, a: Tag, page: ListPage) -> Optional[Product]:
        url = a.get("data-lawson-product-url") or cls._resolve_product_url(a.get("href", ""), page.url)
        match_id = PRODUCT_URL_RE.fullmatch(url or "")
        if not match_id:
            return None
        card = cls._listing_card(a, page.url)
        text = clean(card.get_text(" ", strip=True)) or ""
        price_match = PRICE_RE.search(text)
        source_id = match_id.group("id")
        name = cls._listing_name(card, a)
        warnings: list[str] = []

        # 商品詳細頁 URL 已是可靠的商品存在證據。列表卡片 DOM 可能把
        # 名稱、價格、日期拆在連結外層，不能因列表欄位不完整就丟棄商品。
        if not name:
            name = source_id
            warnings.append("列表頁未解析到商品名稱，將由商品詳細頁補齊")
        amount = parse_decimal(price_match.group(1)) if price_match else None
        if amount is None:
            amount = Decimal("0")
            warnings.append("列表頁未解析到商品價格，將由商品詳細頁補齊")
        release_match = DATE_RE.search(text)
        release_date = iso_date(*release_match.groups()) if release_match else page.release_date_hint
        release_raw = clean(release_match.group(0)) if release_match else None
        calorie_match = KCAL_RE.search(text)
        calories = float(calorie_match.group(2).replace(",", "")) if calorie_match else None
        calories_basis = clean(calorie_match.group(1)) if calorie_match else None
        nutrition_raw = clean(calorie_match.group(0)) if calorie_match else None
        notes = [line for raw in card.get_text("\n", strip=True).splitlines() if (line := clean(raw)) and line.startswith("※")]
        availability = " ".join(dict.fromkeys(notes)) if notes else None
        img = card.select_one("img")
        image_source = (img.get("data-src") or img.get("data-original") or img.get("data-lazy") or img.get("src")) if img else None
        image_url = canonicalize(urljoin(page.url, image_source)) if image_source else None
        if not release_date:
            warnings.append("列表卡片未提供可辨識的發售日")
        return Product(
            product_url=url, source_product_id=source_id, name=name, amount=amount,
            price_raw=(clean(price_match.group(0)) or price_match.group(0)) if price_match else "",
            release_date=release_date,
            release_raw=release_raw, description=None, package_text=None,
            ingredients_text=None, detail_release_text=None, detail_notes=[], calories=calories,
            calories_basis=calories_basis, nutrition_raw=nutrition_raw,
            nutrition_details=cls._empty_nutrition(), allergens=[], allergy_raw=None,
            availability_text=availability, image_url=image_url, local_image_path=None,
            source_page_url=page.url, source_page_label=page.label, warnings=warnings,
        )

    @staticmethod
    def _detail_root(soup: BeautifulSoup) -> Tag:
        return (
            soup.select_one("#recommendDetail")
            or soup.select_one("article.recommend")
            or soup.select_one("main article")
            or soup.select_one("main")
            or soup.select_one("#contents")
            or soup.body
            or soup
        )

    @staticmethod
    def _detail_field_by_label(root: Tag, label_pattern: str) -> Optional[str]:
        pattern = re.compile(label_pattern)
        for label in root.find_all(["dt", "th", "p", "div", "span", "h3", "h4"]):
            label_text = clean(label.get_text(" ", strip=True)) or ""
            if not pattern.search(label_text):
                continue
            if label.name in {"dt", "th"}:
                sibling = label.find_next_sibling(["dd", "td"])
                value = clean(sibling.get_text(" ", strip=True)) if sibling else None
                if value:
                    return value
            parent = label.parent if isinstance(label.parent, Tag) else None
            if parent:
                parent_text = clean(parent.get_text(" ", strip=True)) or ""
                value = clean(pattern.sub("", parent_text, count=1))
                if value and value != parent_text:
                    return value
            sibling = label.find_next_sibling()
            value = clean(sibling.get_text(" ", strip=True)) if isinstance(sibling, Tag) else None
            if value:
                return value
        return None

    @staticmethod
    def _detail_description(root: Tag, name: str) -> Optional[str]:
        candidates = (
            ".description", ".desc", ".lead", ".txt", ".detail-txt",
            ".product-description", ".item-description",
        )
        for selector in candidates:
            for node in root.select(selector):
                text = clean(node.get_text(" ", strip=True))
                if text and text != name and not PRICE_RE.search(text) and not text.startswith("※"):
                    return text
        price_label = root.find(string=re.compile(r"ローソン標準価格"))
        if price_label:
            price_node = price_label.parent if isinstance(price_label.parent, Tag) else None
            for node in price_node.find_all_next(["p", "div"], limit=12) if price_node else []:
                text = clean(node.get_text(" ", strip=True))
                if not text or text.startswith("※") or PRICE_RE.search(text):
                    continue
                if "規格（内容量）" in text or "栄養成分" in text or "アレルギー情報" in text:
                    break
                if text != name and len(text) >= 8:
                    return text
        return None

    @staticmethod
    def _parse_detail_release(root: Tag) -> tuple[Optional[str], Optional[str]]:
        text = clean(root.get_text(" ", strip=True)) or ""
        exact = DATE_RE.search(text)
        if exact:
            return iso_date(*exact.groups()), clean(exact.group(0))
        japanese = re.search(r"(?:(20\d{2})年)?\s*(\d{1,2})月\s*(\d{1,2})日発売", text)
        if not japanese:
            return None, None
        year = int(japanese.group(1)) if japanese.group(1) else datetime.now(TZ_TAIPEI).year
        result = iso_date(str(year), japanese.group(2), japanese.group(3))
        return result, clean(japanese.group(0))

    @staticmethod
    def _parse_detail_notes(root: Tag) -> list[str]:
        notes: list[str] = []
        for node in root.select("li, p"):
            text = clean(node.get_text(" ", strip=True))
            if text and text.startswith("※") and text not in notes:
                notes.append(text)
        return notes

    def _enrich_detail(self, product: Product) -> Product:
        response = self._get(product.product_url)
        self._save_html(f"product_{product.source_product_id}.html", response.text)
        soup = BeautifulSoup(response.text, "html.parser")
        root = self._detail_root(soup)

        name = product.name
        for selector in (
            "#recommendDetail h1", "#recommendDetail h2", "main h1", "main h2",
            "article h1", "article h2", "#contents h1", "#contents h2",
        ):
            node = soup.select_one(selector)
            candidate = clean(node.get_text(" ", strip=True)) if node else None
            if candidate and candidate not in {"商品情報", "オリジナル商品", "新商品"}:
                name = candidate
                break

        root_text = clean(root.get_text(" ", strip=True)) or ""
        detail_price = PRICE_RE.search(root_text)
        if detail_price:
            detail_amount = parse_decimal(detail_price.group(1))
            if detail_amount is not None:
                product.amount = detail_amount
                product.price_raw = clean(detail_price.group(0)) or detail_price.group(0)

        release_date, release_text = self._parse_detail_release(root)
        if release_date:
            product.release_date = release_date
            product.release_raw = release_text

        description = self._detail_description(root, name) or product.description
        package_text = self._detail_field_by_label(root, r"規格\s*[（(]内容量[）)]") or product.package_text
        ingredients_text = self._detail_field_by_label(root, r"原材料(?:名)?") or product.ingredients_text
        nutrition_details, nutrition_basis, nutrition_raw = self._parse_nutrition(root)
        allergens, allergy_raw = self._parse_allergens(root)
        notes = self._parse_detail_notes(root)

        image_url = product.image_url
        image_meta = soup.select_one('meta[property="og:image"]')
        if image_meta and image_meta.get("content"):
            image_url = canonicalize(urljoin(response.url, image_meta.get("content")))
        else:
            image_node = root.select_one(".img img, .image img, .photo img, img")
            if image_node:
                image_source = (
                    image_node.get("data-src") or image_node.get("data-original")
                    or image_node.get("data-lazy") or image_node.get("src")
                )
                if image_source:
                    image_url = canonicalize(urljoin(response.url, image_source))

        if not description:
            product.warnings.append("商品詳細頁未解析到產品描述")
        if allergy_raw and not allergens:
            product.warnings.append("商品詳細頁有過敏原區塊，但 DOM 無法可靠判定黑色方塊項目；已保留原始文字")

        product.name = name
        product.description = description
        product.package_text = package_text
        product.ingredients_text = ingredients_text
        product.detail_release_text = release_text
        product.detail_notes = notes
        product.nutrition_details = nutrition_details
        product.calories = nutrition_details.get("calories_kcal") or product.calories
        product.calories_basis = nutrition_basis or product.calories_basis
        product.nutrition_raw = nutrition_raw or product.nutrition_raw
        product.allergens = allergens
        product.allergy_raw = allergy_raw
        product.availability_text = " ".join(notes) if notes else product.availability_text
        product.image_url = image_url

        logging.debug(
            "商品詳細頁解析結果: id=%s name=%r price=%s release=%s package=%r "
            "description=%s ingredients=%s nutrition_fields=%d allergens=%d notes=%d image=%s",
            product.source_product_id, product.name, product.amount, product.release_date,
            product.package_text, bool(product.description), bool(product.ingredients_text),
            sum(value is not None for value in product.nutrition_details.values()),
            len(product.allergens), len(product.detail_notes), bool(product.image_url),
        )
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
            links = self._product_links(soup, page.url)
            parsed_count = 0
            failed_links: list[str] = []
            for a in links:
                product = self._extract_listing_product(a, page)
                if product:
                    products_by_id.setdefault(product.source_product_id, product)
                    parsed_count += 1
                else:
                    failed_links.append(a.get("data-lawson-product-url") or a.get("href", ""))
            incomplete_count = sum(
                1 for product in products_by_id.values()
                if product.source_page_url == page.url and product.warnings
            )
            logging.info(
                "發售日頁解析結果: 候選商品=%d、建立商品=%d、待詳細頁補齊=%d、失敗=%d",
                len(links), parsed_count, incomplete_count, len(failed_links),
            )
            for failed_url in failed_links:
                logging.warning("列表商品解析失敗: page=%s product=%s", page.url, failed_url)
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
                try:
                    product.local_image_path = self._download_image(product)
                except Exception as exc:
                    logging.exception("商品圖片下載失敗: %s", product.image_url)
                    product.warnings.append(f"商品圖片下載失敗: {exc}")
                if index < len(products):
                    time.sleep(self.delay + random.uniform(0, self.jitter))
        if not self.fetch_details and self.image_dir:
            for product in products:
                try:
                    product.local_image_path = self._download_image(product)
                except Exception as exc:
                    logging.exception("商品圖片下載失敗: %s", product.image_url)
                    product.warnings.append(f"商品圖片下載失敗: {exc}")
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
                "ingredients_text": p.ingredients_text,
                "detail_notes": p.detail_notes,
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
                    "detail_release_text": p.detail_release_text,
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
                    **p.nutrition_details,
                    "calories_kcal": p.calories,
                    "calories_basis": p.calories_basis,
                    "raw_text": p.nutrition_raw,
                },
                "allergens": {"items": p.allergens, "raw_text": p.allergy_raw},
                "media": {
                    "image_url": p.image_url, "image_alt": p.name,
                    "local_image_path": p.local_image_path,
                    "new_badge_image_url": None,
                },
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
    p.add_argument("--image-dir", type=Path, default=Path("images"), help="商品圖片儲存目錄")
    p.add_argument("--no-download-images", action="store_true", help="不下載商品圖片")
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
            image_dir=None if args.no_download_images else args.image_dir,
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
