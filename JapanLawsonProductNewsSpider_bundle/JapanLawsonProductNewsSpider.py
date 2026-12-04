#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Japan Lawson product news spider.

Default: scrape product-tagged Lawson news releases in the current year/month,
extract priced products only from product-related sections, download images, and
write JSON.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag
from playwright.async_api import BrowserContext, Page, async_playwright

BASE_URL = "https://www.lawson.co.jp"
INDEX_URL = f"{BASE_URL}/company/news/index.html"
YEAR_URL = f"{BASE_URL}/company/news/year/{{year}}/index.html"
TZ = ZoneInfo("Asia/Taipei")
DETAIL_RE = re.compile(r"/company/news/detail/\d+_\d+\.html(?:[?#].*)?$")
DATE_RE = re.compile(r"(?P<y>20\d{2})\s*年\s*(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*日")
PRICE_RE = re.compile(r"(?:税込(?:価格)?\s*[：:]?\s*|\(税込\)\s*|（税込）\s*)(?P<price>[\d,，]+)\s*円\s*[）)]?")
SECTION_WORDS = ("商品詳細", "商品情報", "商品紹介", "商品一覧", "商品一覽", "商品概要", "商品特長", "発売商品", "発売商品一例", "商品イメージ画像")
STOP_WORDS = ("お問い合わせ", "会社概要", "関連リンク", "前のページに戻る")
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u3000", " ")).strip()


def parse_jp_date(text: str) -> Optional[str]:
    m = DATE_RE.search(clean(text))
    if not m:
        return None
    try:
        return datetime(int(m["y"]), int(m["m"]), int(m["d"])).date().isoformat()
    except ValueError:
        return None


def node_text(node: Tag) -> str:
    return clean(node.get_text(" ", strip=True))


def is_product_tagged(scope: Tag) -> bool:
    text = node_text(scope)
    if re.search(r"(^|\s|[｜|])商品($|\s|[｜|])", text):
        return True
    for img in scope.select("img"):
        attrs = " ".join(str(img.get(k, "")) for k in ("alt", "title", "src", "class"))
        if "商品" in attrs or re.search(r"(?:^|[/_-])product(?:[/_.-]|$)", attrs, re.I):
            return True
    return False


def parse_release_links(html: str, year: int, month: int) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    found: dict[str, dict] = {}
    for a in soup.select('a[href*="/company/news/detail/"]'):
        href = urljoin(BASE_URL, a.get("href", ""))
        if not DETAIL_RE.search(href):
            continue
        scope = a.find_parent("tr") or a.find_parent("li") or a.find_parent("article")
        if scope is None:
            scope = a.parent if isinstance(a.parent, Tag) else a
        # Broaden only until a date is found; avoid swallowing neighbouring releases.
        probe = scope
        for _ in range(3):
            if parse_jp_date(node_text(probe)):
                break
            if not isinstance(probe.parent, Tag):
                break
            probe = probe.parent
        date = parse_jp_date(node_text(probe))
        if not date:
            continue
        dt = datetime.fromisoformat(date)
        if dt.year != year or dt.month != month:
            continue
        if not is_product_tagged(scope) and not is_product_tagged(probe):
            continue
        found[href] = {"url": href, "published_date": date, "list_title": clean(a.get_text(" ", strip=True))}
    return sorted(found.values(), key=lambda x: (x["published_date"], x["url"]), reverse=True)


def find_title(soup: BeautifulSoup) -> str:
    for sel in ("h1", ".ttl h1", ".title h1", "main h2", "#contents h2"):
        n = soup.select_one(sel)
        if n and node_text(n):
            return node_text(n)
    return clean(soup.title.get_text(" ", strip=True).split("｜")[0]) if soup.title else ""


def heading_date_before(table: Tag) -> str:
    for prev in table.find_all_previous(limit=12):
        if not isinstance(prev, Tag):
            continue
        txt = node_text(prev)
        if len(txt) > 160:
            continue
        d = parse_jp_date(txt)
        if d or re.search(r"\d{1,2}\s*月\s*\d{1,2}\s*日.*発売", txt):
            return clean(txt.strip("■◆◇▶▷⩥＜＞<> "))
    return ""


def section_tables(soup: BeautifulSoup) -> list[Tag]:
    """Return product tables without depending on one specific heading markup.

    Lawson uses headings, bare text between BR tags, and tables whose first cell
    itself contains the section title.  A table is accepted when it follows a
    section marker or when its own text contains a price and product evidence.
    """
    tables: list[Tag] = []
    seen: set[int] = set()

    for table in soup.find_all("table"):
        text = node_text(table)
        has_price = bool(PRICE_RE.search(text))
        if not has_price:
            continue
        own_marker = any(word in text for word in SECTION_WORDS)
        multi_price = len(PRICE_RE.findall(text)) >= 2
        has_image = bool(table.select_one("img[src], img[data-src], img[data-original]"))
        preceding_text = ""
        for prev in table.find_all_previous(limit=15):
            if isinstance(prev, Tag):
                candidate = node_text(prev)
                if len(candidate) <= 120:
                    preceding_text += " " + candidate
        follows_marker = any(word in preceding_text for word in SECTION_WORDS)
        if own_marker or follows_marker or multi_price or has_image:
            seen.add(id(table)); tables.append(table)
    return tables


def section_text_blocks(soup: BeautifulSoup) -> list[Tag]:
    """Return non-table product blocks used by Lawson press releases."""
    blocks: list[Tag] = []
    seen: set[int] = set()
    marker_seen = False
    for el in soup.find_all(["h2", "h3", "h4", "h5", "p", "div", "li", "strong", "b", "span"]):
        text = node_text(el)
        if len(text) <= 120 and any(word in text for word in SECTION_WORDS):
            marker_seen = True
            continue
        if marker_seen and any(word in text for word in STOP_WORDS):
            marker_seen = False
        if not marker_seen or not PRICE_RE.search(text):
            continue
        if el.find_parent("table") is not None:
            continue
        # Keep the smallest priced element to avoid parsing the same nested text
        # once as a DIV and again as a P/SPAN.
        if any(PRICE_RE.search(node_text(child)) for child in el.find_all(["p", "div", "li", "span"], recursive=False)):
            continue
        if id(el) not in seen:
            seen.add(id(el)); blocks.append(el)
    return blocks


def image_url_from(container: Tag, base_url: str) -> str:
    img = container.select_one("img[src], img[data-src], img[data-original]")
    if not img:
        return ""
    src = img.get("data-src") or img.get("data-original") or img.get("src") or ""
    if not src or src.startswith("data:"):
        return ""
    return urljoin(base_url, src)


def split_name_description(text: str, price_match: re.Match) -> tuple[str, str, str]:
    before = clean(text[:price_match.start()].strip('「」"“”()（） '))
    after = clean(text[price_match.end():])
    # Preserve notices in description but remove obvious category-only parenthetical immediately after price.
    name = before
    if "」" in text[:price_match.start()] and "「" in text[:price_match.start()]:
        q = re.findall(r"「([^」]+)」", text[:price_match.start()])
        if q:
            name = clean(q[-1])
    price = f"税込{price_match.group('price').replace('，', ',')}円"
    return name, price, after


def extract_products(html: str, url: str) -> tuple[str, str, list[dict]]:
    soup = BeautifulSoup(html, "html.parser")
    title = find_title(soup)
    published = ""
    for el in soup.find_all(string=DATE_RE):
        published = parse_jp_date(str(el)) or ""
        if published:
            break
    products: list[dict] = []
    product_index: dict[tuple[str, str, str], dict] = {}

    def add_from_container(container: Tag, sale_date: str = "", shared_image: str = "") -> None:
        text = node_text(container)
        matches = list(PRICE_RE.finditer(text))
        previous_end = 0
        for index, price_match in enumerate(matches):
            prefix = text[previous_end:price_match.start()]
            marker_pos = max(*(prefix.rfind(ch) for ch in ("▽", "▼", "◆", "◇", "■", "●", "・")))
            if marker_pos >= 0:
                prefix = prefix[marker_pos + 1:]
            prefix = re.sub(r"^.*?(?:商品特長|商品詳細|商品情報|商品概要|発売商品(?:一例)?)[】\]：:]?", "", prefix).strip()
            quoted = re.findall(r"「([^」]+)」", prefix)
            name = clean(quoted[-1]) if quoted else clean(prefix.strip('「」"“”()（） ・'))
            name = re.sub(r"^\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*[（(][^）)]*[）)])?\s*発売\s*", "", name).strip()
            name = re.sub(r"^※?店頭受取のみ\s*", "", name).strip()
            name = re.sub(r"\s*[（(]店頭受取[：:]?\s*$", "", name).strip()
            if len(name) < 2 or name in ("商品詳細", "商品情報", "商品名", "商品名／税込価格"):
                previous_end = price_match.end(); continue
            next_start = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            description = clean(text[price_match.end():next_start])
            description = re.split(r"[▽▼◆◇■●]", description, maxsplit=1)[0].strip()
            dm = re.search(r"\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*[（(][^）)]*[）)])?\s*発売", text)
            price = f"税込{price_match.group('price').replace('，', ',')}円"
            image_url = image_url_from(container, url) or shared_image
            record = {"name": name, "price": price,
                      "sale_date": clean(dm.group(0)) if dm else (sale_date or None),
                      "description": description, "image_url": image_url, "image_path": ""}
            sig = (name, price, url)
            old = product_index.get(sig)
            if old is None:
                products.append(record); product_index[sig] = record
            else:
                # Detailed occurrences win, but never erase a valid image/date.
                if len(record["description"]) > len(old["description"]):
                    old["description"] = record["description"]
                if record["image_url"] and not old["image_url"]:
                    old["image_url"] = record["image_url"]
                if record["sale_date"] and not old["sale_date"]:
                    old["sale_date"] = record["sale_date"]
            previous_end = price_match.end()

    for table in section_tables(soup):
        sale_date = heading_date_before(table)

        # Parallel-list layout: one cell has N product-name lines, another
        # cell has N price lines, and the final cell has one representative
        # series image.  Lawson uses this for the I-Robo 13-item menu.
        parallel_handled = False
        for parallel_row in table.find_all("tr"):
            parallel_cells = parallel_row.find_all(["td", "th"], recursive=False)
            if len(parallel_cells) < 2:
                continue
            price_cell = next((cell for cell in parallel_cells
                               if len(PRICE_RE.findall(node_text(cell))) >= 2), None)
            if price_cell is None:
                continue
            price_index = parallel_cells.index(price_cell)
            name_cell = next((cell for cell in parallel_cells[:price_index]
                              if len([x for x in cell.stripped_strings if clean(x)]) >= 2), None)
            if name_cell is None:
                continue
            prices = list(PRICE_RE.finditer(node_text(price_cell)))
            raw_names = [clean(x) for x in name_cell.stripped_strings if clean(x)]
            product_names = []
            for raw in raw_names:
                if raw.startswith("■") or re.search(r"シリーズ[（(]\d+品[）)]", raw):
                    raw = re.sub(r"^■", "", raw)
                    raw = re.sub(r"^.*?シリーズ[（(]\d+品[）)]\s*", "", raw)
                if raw:
                    product_names.append(raw)
            # Some pages place all names in one text node separated only by BR;
            # stripped_strings still preserves those BR boundaries.
            if len(product_names) != len(prices):
                continue
            series_image = ""
            for candidate in parallel_cells[price_index + 1:]:
                series_image = image_url_from(candidate, url)
                if series_image:
                    break
            for product_name, price_match in zip(product_names, prices):
                price = f"税込{price_match.group('price').replace('，', ',')}円"
                sig = (product_name, price, url)
                if sig in product_index:
                    continue
                record = {"name": product_name, "price": price,
                          "sale_date": sale_date or None,
                          "description": "", "image_url": series_image,
                          "image_path": ""}
                products.append(record); product_index[sig] = record
            parallel_handled = True
        if parallel_handled:
            continue

        # Grid layout used by the single-item osechi table: alternating
        # image/detail cells.  Pair each detail cell only with its immediate
        # image cell on the left.  Processing the entire row would duplicate
        # products and assign one image to multiple items.
        grid_rows = table.find_all("tr")
        grid_handled = False
        for grid_row in grid_rows:
            grid_cells = grid_row.find_all(["td", "th"], recursive=False)
            if len(grid_cells) < 2:
                continue
            pairs = []
            index = 0
            while index + 1 < len(grid_cells):
                image_cell, detail_cell = grid_cells[index], grid_cells[index + 1]
                if image_url_from(image_cell, url) and PRICE_RE.search(node_text(detail_cell)):
                    pairs.append((image_cell, detail_cell))
                    index += 2
                else:
                    index += 1
            if pairs:
                grid_handled = True
                for image_cell, detail_cell in pairs:
                    add_from_container(detail_cell, sale_date, image_url_from(image_cell, url))
        if grid_handled:
            continue

        table_images = [image_url_from(img.parent if isinstance(img.parent, Tag) else table, url)
                        for img in table.select("img[src], img[data-src], img[data-original]")]
        table_images = [x for x in dict.fromkeys(table_images) if x]
        rows = table.find_all("tr")
        for row_index, row in enumerate(rows):
            cells = row.find_all(["td", "th"], recursive=False)
            priced_cells = [cell for cell in cells if PRICE_RE.search(node_text(cell))]
            for col_index, cell in enumerate(cells):
                if not PRICE_RE.search(node_text(cell)):
                    continue
                image = image_url_from(cell, url)
                if not image and row_index > 0:
                    previous_cells = rows[row_index - 1].find_all(["td", "th"], recursive=False)
                    if col_index < len(previous_cells):
                        image = image_url_from(previous_cells[col_index], url)
                if not image and len(priced_cells) == 1:
                    image = image_url_from(row, url)
                if not image and len(table_images) == 1:
                    image = table_images[0]
                add_from_container(cell, sale_date, image)

    for block in section_text_blocks(soup):
        image = image_url_from(block, url)
        if not image:
            prev_img = block.find_previous("img")
            if prev_img:
                src = prev_img.get("data-src") or prev_img.get("data-original") or prev_img.get("src") or ""
                if src and not src.startswith("data:"):
                    image = urljoin(url, src)
        add_from_container(block, "", image)
    return title, published, products


def safe_stem(text: str, limit: int = 72) -> str:
    text = re.sub(r"[^0-9A-Za-zぁ-んァ-ヶ一-龠々ー_-]+", "_", text).strip("_")
    return (text[:limit] or "product")


@dataclass
class Release:
    title: str
    published_date: str
    url: str
    products: list[dict]


class JapanLawsonProductNewsSpider:
    def __init__(self, year: int, month: int, output: Path, images_dir: Path, headless: bool = True,
                 timeout_ms: int = 45000, limit: int = 0):
        self.year, self.month = year, month
        self.output, self.images_dir = output, images_dir
        self.headless, self.timeout_ms, self.limit = headless, timeout_ms, limit
        self.log = logging.getLogger(self.__class__.__name__)

    async def open_page(self, page: Page, url: str) -> str:
        self.log.info("GET %s", url)
        response = await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        if not response:
            raise RuntimeError(f"No response: {url}")
        if response.status >= 400:
            raise RuntimeError(f"HTTP {response.status}: {url}")
        await page.wait_for_timeout(650)
        return await page.content()

    async def download_image(self, context: BrowserContext, image_url: str, release_no: int,
                             product_no: int, product_name: str) -> str:
        if not image_url:
            return ""
        path_ext = Path(urlparse(image_url).path).suffix.lower()
        ext = path_ext if path_ext in IMAGE_EXTS else ".jpg"
        digest = hashlib.sha1(image_url.encode("utf-8")).hexdigest()[:10]
        filename = f"{release_no:03d}_{product_no:03d}_{safe_stem(product_name)}_{digest}{ext}"
        path = self.images_dir / filename
        try:
            res = await context.request.get(image_url, timeout=self.timeout_ms, headers={"Referer": INDEX_URL})
            if not res.ok:
                self.log.warning("Image HTTP %s: %s", res.status, image_url)
                return ""
            body = await res.body()
            if not body:
                return ""
            path.write_bytes(body)
            return path.as_posix()
        except Exception as exc:
            self.log.warning("Image failed %s: %s", image_url, exc)
            return ""

    async def run(self) -> dict:
        self.images_dir.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=self.headless)
            context = await browser.new_context(
                locale="ja-JP", timezone_id="Asia/Tokyo",
                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
                viewport={"width": 1440, "height": 1200},
            )
            page = await context.new_page()
            page.set_default_timeout(self.timeout_ms)
            year_url = YEAR_URL.format(year=self.year)
            try:
                index_html = await self.open_page(page, year_url)
                links = parse_release_links(index_html, self.year, self.month)
                if not links and self.year == datetime.now(TZ).year:
                    self.log.info("Year page yielded no matching links; trying current index")
                    index_html = await self.open_page(page, INDEX_URL)
                    links = parse_release_links(index_html, self.year, self.month)
                if self.limit > 0:
                    links = links[:self.limit]
                self.log.info("Matched %d product-tagged releases", len(links))
                releases: list[Release] = []
                for ri, item in enumerate(links, 1):
                    try:
                        html = await self.open_page(page, item["url"])
                        title, published, products = extract_products(html, item["url"])
                        for pi, product in enumerate(products, 1):
                            product["image_path"] = await self.download_image(
                                context, product["image_url"], ri, pi, product["name"])
                        if products:
                            releases.append(Release(title or item["list_title"],
                                                    published or item["published_date"],
                                                    item["url"], products))
                        else:
                            self.log.warning("No priced products in requested sections: %s", item["url"])
                    except Exception:
                        self.log.exception("Release failed: %s", item["url"])
            finally:
                await browser.close()
        payload = {
            "source": INDEX_URL,
            "year": self.year,
            "month": self.month,
            "scraped_at": datetime.now(TZ).isoformat(timespec="seconds"),
            "release_count": len(releases),
            "releases": [asdict(r) for r in releases],
        }
        self.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        self.log.info("Wrote %s", self.output)
        return payload


def arguments() -> argparse.Namespace:
    now = datetime.now(TZ)
    p = argparse.ArgumentParser(description="Scrape Lawson product news releases into JSON")
    p.add_argument("--year", type=int, default=now.year)
    p.add_argument("--month", type=int, default=now.month, choices=range(1, 13))
    p.add_argument("--output", type=Path, default=Path("lawson_product_news.json"))
    p.add_argument("--images-dir", type=Path, default=Path("images"))
    p.add_argument("--timeout-ms", type=int, default=45000)
    p.add_argument("--limit", type=int, default=0, help="Diagnostic limit; 0 means all")
    p.add_argument("--headed", action="store_true", help="Show Chromium window")
    p.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    return p.parse_args()


def main() -> int:
    args = arguments()
    logging.basicConfig(level=getattr(logging, args.log_level),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(JapanLawsonProductNewsSpider(
            args.year, args.month, args.output, args.images_dir,
            not args.headed, args.timeout_ms, args.limit).run())
        return 0
    except KeyboardInterrupt:
        logging.warning("Interrupted")
        return 130
    except Exception:
        logging.exception("Spider failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
