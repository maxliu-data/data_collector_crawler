#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Japan FamilyMart product-news spider.

Collects every "商品" news release in a selected month and extracts all
products below every "【商品詳細】" heading. Output is JSON; images are stored
under images/.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag
from playwright.async_api import Browser, Page, TimeoutError as PlaywrightTimeoutError, async_playwright

BASE_URL = "https://www.family.co.jp"
ARCHIVE_URL = BASE_URL + "/company/news_releases/{year}.html"
LABELS = ("商品名", "価格", "発売日", "販売日", "発売地域", "内容")
DATE_IN_URL_RE = re.compile(r"/(20\d{2})(\d{2})(\d{2})_\d+\.html(?:$|[?#])")
FIELD_RE = re.compile(
    r"【(?P<label>商品名|価格|発売日|販売日|発売地域|内容)】\s*"
    r"(?P<value>.*?)(?=【(?:商品名|価格|発売日|販売日|発売地域|内容|[^】]+)】|$)",
    re.S,
)


def clean_text(value: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*", "\n", value or "")).strip()


def safe_filename(value: str, limit: int = 80) -> str:
    value = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", clean_text(value)).strip(" ._")
    return (value[:limit] or "product")


def image_url_from_tag(img: Tag, page_url: str) -> Optional[str]:
    for attr in ("data-src", "data-original", "data-lazy-src", "src"):
        value = img.get(attr)
        if value and not str(value).startswith("data:"):
            return urljoin(page_url, str(value).strip())
    srcset = img.get("data-srcset") or img.get("srcset")
    if srcset:
        candidate = str(srcset).split(",")[-1].strip().split()[0]
        if candidate and not candidate.startswith("data:"):
            return urljoin(page_url, candidate)
    return None


@dataclass
class Product:
    name: str
    price: Optional[str]
    sale_date: Optional[str]
    region: Optional[str]
    description: Optional[str]
    image_urls: list[str] = field(default_factory=list)
    image_files: list[str] = field(default_factory=list)


@dataclass
class NewsRelease:
    title: str
    published_date: Optional[str]
    url: str
    products: list[Product]


class JapanFamilyMartProductNewsSpider:
    def __init__(self, year: int, month: int, output: Path, images_dir: Path,
                 headless: bool = True, timeout_ms: int = 45000) -> None:
        self.year = year
        self.month = month
        self.output = output
        self.images_dir = images_dir
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.log = logging.getLogger(self.__class__.__name__)

    async def _new_page(self, browser: Browser) -> Page:
        page = await browser.new_page(
            locale="ja-JP",
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/141.0.0.0 Safari/537.36"),
        )
        page.set_default_timeout(self.timeout_ms)
        return page

    async def _goto(self, page: Page, url: str) -> str:
        self.log.info("GET %s", url)
        response = await page.goto(url, wait_until="domcontentloaded")
        if response is None or response.status >= 400:
            status = response.status if response else "no response"
            raise RuntimeError(f"Failed to load {url}: HTTP {status}")
        try:
            await page.wait_for_load_state("networkidle", timeout=self.timeout_ms)
        except PlaywrightTimeoutError:
            # FamilyMart pages may keep analytics, tracking, or other background
            # requests active indefinitely. DOMContentLoaded has already
            # completed and the HTTP response is successful, so network-idle is
            # an optimization rather than a requirement for parsing the page.
            self.log.warning(
                "Network did not become idle within %d ms; continuing with "
                "the loaded DOM: %s",
                self.timeout_ms,
                url,
            )
        return await page.content()

    def parse_archive(self, html: str, archive_url: str) -> list[str]:
        soup = BeautifulSoup(html, "html.parser")
        wanted_prefix = f"{self.year}{self.month:02d}"
        results: list[str] = []
        for anchor in soup.find_all("a", href=True):
            url = urljoin(archive_url, anchor["href"])
            match = DATE_IN_URL_RE.search(url)
            if not match or "".join(match.groups()[:2]) != wanted_prefix:
                continue

            # News cards are usually li/div/article elements. Choose the closest
            # compact ancestor that visibly contains the category label 商品.
            card = None
            for parent in anchor.parents:
                if not isinstance(parent, Tag) or parent.name not in {"li", "article", "div", "section"}:
                    continue
                text = clean_text(parent.get_text("\n", strip=True))
                if len(text) > 1600:
                    continue
                dated_links = {
                    urljoin(archive_url, a.get("href"))
                    for a in parent.find_all("a", href=True)
                    if DATE_IN_URL_RE.search(urljoin(archive_url, a.get("href")))
                }
                # Reject broad month/list wrappers: category must belong to this
                # one release card, not to a neighbouring release.
                if len(dated_links) != 1:
                    continue
                if re.search(r"(?:^|\n)商品(?:\n|$)", text):
                    card = parent
                    break
            if card is not None and url not in results:
                results.append(url)
        return sorted(results, reverse=True)

    @staticmethod
    def _detail_ranges(soup: BeautifulSoup) -> list[set[int]]:
        headings = []
        for node in soup.find_all(re.compile(r"^h[1-6]$")):
            if "商品詳細" in clean_text(node.get_text(" ", strip=True)):
                headings.append(node)
        if not headings:
            return []

        ranges: list[set[int]] = []
        for heading in headings:
            level = int(heading.name[1])
            ids: set[int] = set()
            for nxt in heading.find_all_next():
                if nxt is not heading and re.fullmatch(r"h[1-6]", nxt.name or ""):
                    if int(nxt.name[1]) <= level:
                        break
                ids.add(id(nxt))
            ranges.append(ids)
        return ranges

    @staticmethod
    def _candidate_container(label_node: Tag) -> Tag:
        best = label_node
        for parent in label_node.parents:
            if not isinstance(parent, Tag) or parent.name in {"body", "html"}:
                break
            text = clean_text(parent.get_text("\n", strip=True))
            if len(text) > 5000 or text.count("【商品名】") > 1:
                break
            best = parent
            if parent.name in {"tr", "li", "article"}:
                return parent
            if parent.find("img") and all(f"【{x}】" in text for x in ("商品名", "価格")):
                # Continue upward briefly; a wrapping row often includes the image.
                continue
        return best

    def _product_image_tags(
        self,
        label_tag: Tag,
        container: Tag,
        product_name: str,
    ) -> list[Tag]:
        """Collect images belonging to exactly one product.

        Table/list records keep their images inside the selected product
        container. Other releases place an image grid immediately before a
        separate text container. For that second layout, scan preceding DOM
        nodes but stop only at an *actual* previous 商品名 text node or a 商品詳細
        heading. Do not use recursive element text for the boundary because a
        broad ancestor also contains the current 商品名 and stops the scan before
        any image is reached.
        """
        inline: list[Tag] = list(container.find_all("img"))
        if inline:
            self.log.debug(
                "IMAGE_DIAG product=%r source=inline-container container=%s "
                "inline=%d selected=%d",
                product_name, container.name, len(inline), len(inline),
            )
            return list(dict.fromkeys(inline))

        preceding: list[Tag] = []
        boundary = "document-start"
        visited = 0
        for node in label_tag.find_all_previous():
            if not isinstance(node, Tag):
                continue
            visited += 1

            # Boundary checks must use only this element's direct text. Using
            # node.get_text() recursively makes an ancestor containing the
            # current label look like a previous product and yields zero images.
            direct_text = clean_text(
                " ".join(node.find_all(string=True, recursive=False))
            )
            if "【商品名】" in direct_text:
                boundary = "previous-product-label"
                break
            if (
                re.fullmatch(r"h[1-6]", node.name or "")
                and "商品詳細" in clean_text(node.get_text(" ", strip=True))
            ):
                boundary = "detail-heading"
                break
            if node.name == "img":
                preceding.append(node)

        preceding.reverse()
        selected: list[Tag] = []
        for image in preceding:
            if image not in selected:
                selected.append(image)

        self.log.debug(
            "IMAGE_DIAG product=%r source=preceding-fallback container=%s "
            "boundary=%s visited=%d preceding=%d selected=%d",
            product_name, container.name, boundary, visited,
            len(preceding), len(selected),
        )
        for index, image in enumerate(selected, 1):
            self.log.debug(
                "IMAGE_DIAG product=%r candidate=%d attrs=%s",
                product_name,
                index,
                {
                    key: image.get(key)
                    for key in (
                        "src", "data-src", "data-original", "data-lazy-src",
                        "srcset", "data-srcset",
                    )
                    if image.get(key)
                },
            )
        if not selected:
            self.log.warning(
                "IMAGE_DIAG no candidates product=%r container=%s classes=%s "
                "boundary=%s visited=%d",
                product_name, container.name, container.get("class", []),
                boundary, visited,
            )
        return selected

    def parse_release(self, html: str, url: str) -> NewsRelease:
        soup = BeautifulSoup(html, "html.parser")
        title_node = soup.find("h1")
        title = clean_text(title_node.get_text(" ", strip=True) if title_node else soup.title.string if soup.title else "")
        date_match = DATE_IN_URL_RE.search(url)
        published = None
        if date_match:
            published = f"{date_match.group(1)}-{date_match.group(2)}-{date_match.group(3)}"

        ranges = self._detail_ranges(soup)
        products: list[Product] = []
        seen: set[tuple[str, str]] = set()
        for text_node in soup.find_all(string=lambda s: s and "【商品名】" in s):
            label_tag = text_node.parent
            if not isinstance(label_tag, Tag):
                continue
            if ranges and not any(id(label_tag) in ids or any(id(p) in ids for p in label_tag.parents if isinstance(p, Tag)) for ids in ranges):
                continue
            container = self._candidate_container(label_tag)
            block = clean_text(container.get_text("\n", strip=True))
            fields: dict[str, str] = {}
            for match in FIELD_RE.finditer(block):
                fields.setdefault(match.group("label"), clean_text(match.group("value")))
            name = fields.get("商品名")
            if not name:
                continue
            image_urls = []
            for img in self._product_image_tags(label_tag, container, name):
                image_url = image_url_from_tag(img, url)
                if image_url and image_url not in image_urls:
                    image_urls.append(image_url)
                elif not image_url:
                    self.log.debug(
                        "IMAGE_DIAG product=%r unresolved_attrs=%s",
                        name, dict(img.attrs),
                    )
            self.log.debug(
                "IMAGE_DIAG product=%r resolved_urls=%d urls=%s",
                name, len(image_urls), image_urls,
            )
            key = (name, fields.get("価格", ""))
            if key in seen:
                continue
            seen.add(key)
            products.append(Product(
                name=name,
                price=fields.get("価格"),
                sale_date=fields.get("発売日") or fields.get("販売日"),
                region=fields.get("発売地域"),
                description=fields.get("内容"),
                image_urls=image_urls,
            ))
        return NewsRelease(title=title, published_date=published, url=url, products=products)

    async def _download_images(self, page: Page, release: NewsRelease, release_no: int) -> None:
        self.images_dir.mkdir(parents=True, exist_ok=True)
        for product_no, product in enumerate(release.products, 1):
            for image_no, url in enumerate(product.image_urls, 1):
                try:
                    response = await page.request.get(url, headers={"Referer": release.url})
                    if not response.ok:
                        raise RuntimeError(f"HTTP {response.status}")
                    body = await response.body()
                    content_type = (response.headers.get("content-type") or "").lower()
                    suffix = Path(urlparse(url).path).suffix.lower()
                    if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
                        suffix = {"image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(content_type.split(";")[0], ".jpg")
                    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
                    filename = f"{release_no:02d}_{product_no:02d}_{safe_filename(product.name)}_{image_no}_{digest}{suffix}"
                    path = self.images_dir / filename
                    path.write_bytes(body)
                    product.image_files.append(str(path.as_posix()))
                except Exception as exc:
                    self.log.warning("Image download failed: %s (%s)", url, exc)

    async def run(self) -> list[NewsRelease]:
        archive_url = ARCHIVE_URL.format(year=self.year)
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=self.headless)
            try:
                index_page = await self._new_page(browser)
                archive_html = await self._goto(index_page, archive_url)
                urls = self.parse_archive(archive_html, archive_url)
                self.log.info("Found %d product releases for %04d-%02d", len(urls), self.year, self.month)
                releases: list[NewsRelease] = []
                for release_no, url in enumerate(urls, 1):
                    page = await self._new_page(browser)
                    try:
                        html = await self._goto(page, url)
                        release = self.parse_release(html, url)
                        await self._download_images(page, release, release_no)
                        releases.append(release)
                        self.log.info("Parsed %s: %d products", release.title, len(release.products))
                    finally:
                        await page.close()
            finally:
                await browser.close()

        payload = {
            "source": archive_url,
            "year": self.year,
            "month": self.month,
            "scraped_at": datetime.now(ZoneInfo("Asia/Tokyo")).isoformat(timespec="seconds"),
            "release_count": len(releases),
            "releases": [
                {
                    **asdict(release),
                    "products": [
                        {
                            **{key: value for key, value in asdict(product).items()
                               if key != "image_urls"},
                            "image_url": product.image_urls,
                        }
                        for product in release.products
                    ],
                }
                for release in releases
            ],
        }
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return releases


def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
    now = datetime.now(ZoneInfo("Asia/Tokyo"))
    parser = argparse.ArgumentParser(description="Scrape Japan FamilyMart product news releases")
    parser.add_argument("--year", type=int, default=now.year)
    parser.add_argument("--month", type=int, choices=range(1, 13), default=now.month)
    parser.add_argument("--output", type=Path, default=Path("familymart_product_news.json"))
    parser.add_argument("--images-dir", type=Path, default=Path("images"))
    parser.add_argument("--headed", action="store_true", help="Show Chromium window")
    parser.add_argument("--timeout", type=int, default=45000, help="Page timeout in milliseconds")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO")
    return parser.parse_args(argv)


async def async_main(argv: Optional[Iterable[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)s %(message)s")
    spider = JapanFamilyMartProductNewsSpider(
        year=args.year, month=args.month, output=args.output,
        images_dir=args.images_dir, headless=not args.headed,
        timeout_ms=args.timeout,
    )
    try:
        releases = await spider.run()
    except Exception:
        logging.exception("Spider failed")
        return 1
    logging.info("Done: %d releases -> %s", len(releases), args.output)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(async_main()))
