#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DailyViewSpider

擷取「網路溫度計 DailyView－每日調查－美食」過去一年的文章。
必要輸出欄位：title、content、url。

範例：
  python DailyViewSpider.py
  python DailyViewSpider.py --months 12 --output dailyview_food_articles.json
  python DailyViewSpider.py --start-date 2025-10-29 --end-date 2026-10-29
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
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_URL = "https://dailyview.tw"
INDEX_URL = "https://dailyview.tw/history/food"
ARTICLE_RE = re.compile(r"^https://dailyview\.tw/daily/(?P<id>\d+)/?$", re.I)
DATE_RE = re.compile(r"(?P<y>20\d{2})[./-](?P<m>\d{1,2})[./-](?P<d>\d{1,2})")
TZ_TAIPEI = timezone(timedelta(hours=8))

CONTENT_SELECTORS = (
    "article .article-content",
    "article .article_body",
    "article .article-body",
    "article .content",
    "main .article-content",
    "main .article_body",
    "main .article-body",
    ".article-content",
    ".article_body",
    ".article-body",
    ".post-content",
    ".editor-content",
    "article",
)
NOISE_SELECTORS = (
    "script", "style", "noscript", "svg", "iframe", "form", "button", "nav",
    "footer", "aside", ".breadcrumb", ".share", ".social", ".recommend",
    ".related", ".advertisement", ".ad", ".tags", ".pagination", ".newsletter",
)
NOISE_TEXT = (
    "熱門文章", "推薦文章", "延伸閱讀", "上一篇", "下一篇", "分享",
    "訂閱電子報", "回首頁", "看更多",
)


@dataclass
class ArticleImage:
    image_url: str
    local_path: Optional[str]
    alt: Optional[str]
    caption: Optional[str]
    order: int
    status: str
    error: Optional[str] = None


@dataclass
class Article:
    title: Optional[str]
    content: Optional[str]
    url: str
    published_date: Optional[str]
    author: Optional[str]
    article_id: str
    scraped_at: str
    content_hash: Optional[str]
    images: list[ArticleImage]
    status: str
    error: Optional[str] = None


@dataclass
class ListingItem:
    url: str
    published_date: date


class DailyViewSpider:
    def __init__(
        self,
        start_date: date,
        end_date: date,
        timeout: float = 20,
        delay: float = 1.5,
        jitter: float = 0.5,
        max_pages: int = 200,
        raw_dir: Optional[Path] = None,
        images_dir: Optional[Path] = Path("images"),
        user_agent: str = "DailyViewSpider/1.0 (+internal research; contact: data-team)",
    ) -> None:
        if start_date > end_date:
            raise ValueError("start_date 不可晚於 end_date")
        if timeout <= 0 or delay < 0 or jitter < 0 or max_pages < 1:
            raise ValueError("timeout、delay、jitter、max_pages 參數無效")
        self.start_date = start_date
        self.end_date = end_date
        self.timeout = timeout
        self.delay = delay
        self.jitter = jitter
        self.max_pages = max_pages
        self.raw_dir = raw_dir
        self.images_dir = images_dir
        self.session = self._build_session(user_agent)
        if raw_dir:
            raw_dir.mkdir(parents=True, exist_ok=True)
        if images_dir:
            images_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _build_session(user_agent: str) -> requests.Session:
        retry = Retry(
            total=3, connect=3, read=3, status=3, backoff_factor=1,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}), respect_retry_after_header=True,
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
        session = requests.Session()
        session.headers.update({
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.5",
            "Cache-Control": "no-cache",
        })
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def _get(self, url: str) -> requests.Response:
        response = self.session.get(url, timeout=self.timeout)
        if response.status_code == 429:
            raise RuntimeError("網站回傳 HTTP 429，請降低抓取頻率後重試")
        response.raise_for_status()
        if not response.encoding or response.encoding.lower() == "iso-8859-1":
            response.encoding = response.apparent_encoding or "utf-8"
        return response

    @staticmethod
    def _canonicalize(url: str) -> str:
        p = urlsplit(url)
        return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), "", ""))

    @staticmethod
    def _page_url(page: int) -> str:
        """兼容常見 ?page=N 分頁；若頁面提供 next URL，實際以 next URL 優先。"""
        if page <= 1:
            return INDEX_URL
        return f"{INDEX_URL}?page={page}"

    @staticmethod
    def _date_from_text(text: str) -> Optional[date]:
        match = DATE_RE.search(text)
        if not match:
            return None
        try:
            return date(int(match.group("y")), int(match.group("m")), int(match.group("d")))
        except ValueError:
            return None

    def _parse_listing_items(self, soup: BeautifulSoup) -> list[ListingItem]:
        items: list[ListingItem] = []
        seen: set[str] = set()
        for anchor in soup.select("a[href]"):
            url = self._canonicalize(urljoin(BASE_URL, anchor.get("href", "")))
            if not ARTICLE_RE.match(url) or url in seen:
                continue

            # 日期通常與卡片連結同父層；逐層向上搜尋，避免取到其他文章日期。
            pub_date: Optional[date] = None
            node: Optional[Tag] = anchor
            for _ in range(6):
                if node is None:
                    break
                pub_date = self._date_from_text(node.get_text(" ", strip=True))
                if pub_date:
                    break
                node = node.parent if isinstance(node.parent, Tag) else None
            if not pub_date:
                logging.warning("列表文章缺少可辨識日期，略過: %s", url)
                continue
            seen.add(url)
            items.append(ListingItem(url=url, published_date=pub_date))
        return items

    @staticmethod
    def _find_next_url(soup: BeautifulSoup, current_url: str) -> Optional[str]:
        for selector in ('a[rel="next"]', 'a[aria-label*="下一"]', 'a[title*="下一"]'):
            node = soup.select_one(selector)
            if node and node.get("href"):
                return urljoin(current_url, node["href"])
        for anchor in soup.select("a[href]"):
            text = anchor.get_text(" ", strip=True)
            if text in {"下一頁", "下頁", ">", "»", "Next"}:
                return urljoin(current_url, anchor["href"])
        return None

    def discover_article_urls(self) -> list[str]:
        results: list[ListingItem] = []
        seen_urls: set[str] = set()
        current_url = INDEX_URL

        for page in range(1, self.max_pages + 1):
            logging.info("掃描列表第 %d 頁: %s", page, current_url)
            response = self._get(current_url)
            soup = BeautifulSoup(response.text, "html.parser")
            page_items = self._parse_listing_items(soup)
            if not page_items:
                if page == 1:
                    raise RuntimeError("首頁未發現文章，網站結構可能已改版")
                break

            for item in page_items:
                if self.start_date <= item.published_date <= self.end_date and item.url not in seen_urls:
                    results.append(item)
                    seen_urls.add(item.url)

            oldest = min(item.published_date for item in page_items)
            if oldest < self.start_date:
                break

            next_url = self._find_next_url(soup, current_url)
            if not next_url:
                next_url = self._page_url(page + 1)
            if next_url == current_url:
                break
            current_url = next_url
            time.sleep(self.delay + random.uniform(0, self.jitter))

        # 日期新到舊，文章 ID 作為穩定次排序。
        results.sort(key=lambda x: (x.published_date, x.url), reverse=True)
        if not results:
            raise RuntimeError("指定日期範圍內沒有找到文章")
        return [item.url for item in results]

    @staticmethod
    def _extract_title(soup: BeautifulSoup) -> Optional[str]:
        for selector in ("article h1", "main h1", "h1"):
            node = soup.select_one(selector)
            if node:
                text = " ".join(node.get_text(" ", strip=True).split())
                if text:
                    return text
        meta = soup.select_one('meta[property="og:title"]')
        return meta.get("content", "").strip() if meta else None

    @staticmethod
    def _extract_published_date(soup: BeautifulSoup) -> Optional[str]:
        candidates: list[str] = []
        for selector, attr in (
            ('meta[property="article:published_time"]', "content"),
            ('meta[name="date"]', "content"),
            ("time[datetime]", "datetime"),
        ):
            node = soup.select_one(selector)
            if node and node.get(attr):
                candidates.append(node.get(attr, ""))
        h1 = soup.select_one("h1")
        if h1:
            node: Optional[Tag] = h1
            for _ in range(4):
                if node is None:
                    break
                candidates.append(node.get_text(" ", strip=True))
                node = node.parent if isinstance(node.parent, Tag) else None
        for text in candidates:
            parsed = DailyViewSpider._date_from_text(text)
            if parsed:
                return parsed.isoformat()
        return None

    @staticmethod
    def _extract_author(soup: BeautifulSoup) -> Optional[str]:
        meta = soup.select_one('meta[name="author"]')
        if meta and meta.get("content"):
            return meta["content"].strip()
        h1 = soup.select_one("h1")
        scope = h1.parent if h1 and h1.parent else soup
        match = re.search(r"(?:by|作者[：:]?)\s*([^\s|｜]{2,20})", scope.get_text(" ", strip=True), re.I)
        return match.group(1).strip() if match else None

    @staticmethod
    def _clean_node(node: Tag) -> str:
        clone_soup = BeautifulSoup(str(node), "html.parser")
        clone = clone_soup.find()
        if not clone:
            return ""
        for selector in NOISE_SELECTORS:
            for unwanted in clone.select(selector):
                unwanted.decompose()
        blocks = clone.select("p, h2, h3, h4, li, blockquote")
        source: Iterable[Tag] = blocks if blocks else [clone]
        lines: list[str] = []
        for block in source:
            text = " ".join(block.get_text(" ", strip=True).split())
            if not text or text in lines:
                continue
            if len(text) <= 14 and any(noise in text for noise in NOISE_TEXT):
                continue
            lines.append(text)
        return "\n\n".join(lines).strip()

    def _extract_content(self, soup: BeautifulSoup) -> Optional[str]:
        candidates: list[str] = []
        for selector in CONTENT_SELECTORS:
            for node in soup.select(selector):
                text = self._clean_node(node)
                if len(text) >= 150:
                    candidates.append(text)
            if candidates:
                return max(candidates, key=len)
        root = soup.select_one("main") or soup.body
        if root:
            for node in root.find_all(["section", "div"], recursive=True):
                text = self._clean_node(node)
                if len(text) >= 300:
                    candidates.append(text)
        return max(candidates, key=len) if candidates else None

    @staticmethod
    def _content_nodes(soup: BeautifulSoup) -> list[Tag]:
        """收集所有正文候選節點，不在第一個 selector 命中時提前停止。"""
        candidates: list[Tag] = []
        seen: set[int] = set()
        for selector in CONTENT_SELECTORS:
            for node in soup.select(selector):
                marker = id(node)
                if marker not in seen:
                    seen.add(marker)
                    candidates.append(node)
        if not candidates:
            fallback = soup.select_one("main") or soup.body
            if fallback:
                candidates.append(fallback)
        return candidates

    @classmethod
    def _image_root(cls, soup: BeautifulSoup) -> Optional[Tag]:
        """以圖片數優先、文字量次之，選出圖片探索範圍。"""
        candidates = cls._content_nodes(soup)
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda node: (
                len(node.select("img, picture source, [data-background], [data-bg], [data-background-image], [style*='background-image']")),
                len(node.get_text(" ", strip=True)),
            ),
        )

    @staticmethod
    def _srcset_urls(value: str) -> list[str]:
        """依候選在 srcset 中的宣告順序反轉，優先使用通常位於最後的高解析版本。"""
        return list(reversed([
            part.strip().split()[0]
            for part in value.split(",")
            if part.strip() and part.strip().split()
        ]))

    @classmethod
    def _image_url(cls, img: Tag, article_url: str) -> Optional[str]:
        candidates: list[str] = []
        for attr in ("data-src", "data-original", "data-lazy-src", "data-url", "src"):
            value = (img.get(attr) or "").strip()
            if value:
                candidates.append(value)
        for attr in ("data-srcset", "srcset"):
            value = (img.get(attr) or "").strip()
            if value:
                candidates.extend(cls._srcset_urls(value))

        picture = img.find_parent("picture")
        if picture:
            for source in picture.select("source"):
                for attr in ("data-srcset", "srcset", "data-src", "src"):
                    value = (source.get(attr) or "").strip()
                    if not value:
                        continue
                    candidates.extend(cls._srcset_urls(value) if "srcset" in attr else [value])

        for value in candidates:
            if value.startswith(("data:", "blob:")):
                continue
            parsed = urlsplit(urljoin(article_url, value))
            if parsed.scheme in {"http", "https"}:
                return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
        return None

    @staticmethod
    def _background_url(node: Tag, article_url: str) -> Optional[str]:
        candidates = [
            (node.get("data-background") or "").strip(),
            (node.get("data-bg") or "").strip(),
            (node.get("data-background-image") or "").strip(),
        ]
        style = (node.get("style") or "").strip()
        match = re.search(r"background(?:-image)?\s*:\s*url\(\s*['\"]?([^'\")]+)", style, re.I)
        if match:
            candidates.append(match.group(1).strip())
        for value in candidates:
            if not value or value.startswith(("data:", "blob:")):
                continue
            parsed = urlsplit(urljoin(article_url, value))
            if parsed.scheme in {"http", "https"}:
                return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
        return None

    def _extract_images(self, soup: BeautifulSoup, article_url: str) -> list[tuple[str, Optional[str], Optional[str]]]:
        root = self._image_root(soup)
        if not root:
            logging.warning("圖片診斷：找不到正文候選節點 article=%s", article_url)
            return []
        logging.debug(
            "圖片診斷 article=%s root=%s class=%s img=%d picture=%d source=%d background=%d",
            article_url, root.name, root.get("class"), len(root.select("img")),
            len(root.select("picture")), len(root.select("picture source")),
            len(root.select("[data-background], [data-bg], [data-background-image], [style*='background-image']")),
        )
        found: list[tuple[str, Optional[str], Optional[str]]] = []
        seen: set[str] = set()
        for index, img in enumerate(root.select("img"), 1):
            image_url = self._image_url(img, article_url)
            logging.debug("圖片診斷 IMG[%d] attrs=%s resolved=%s", index, dict(img.attrs), image_url)
            if not image_url or image_url in seen:
                continue
            width, height = str(img.get("width") or ""), str(img.get("height") or "")
            # Next.js responsive Image 會輸出 width="0" height="0"，0 並非追蹤像素。
            # 僅排除實際宣告為 1x1 或 2x2 的像素圖；0x0 交由 srcset／sizes 決定顯示尺寸。
            if (width.isdigit() and height.isdigit()
                    and 0 < int(width) <= 2 and 0 < int(height) <= 2):
                logging.debug("圖片診斷 IMG[%d] skipped=tiny-pixel size=%sx%s", index, width, height)
                continue
            alt = " ".join((img.get("alt") or "").split()) or None
            # 排除正文段落裝飾 icon。DailyView 目前以 paragraph.*.svg 重複插入文章段落間。
            parsed_image = urlsplit(image_url)
            if (not alt and parsed_image.path.lower().endswith(".svg")
                    and "/_next/static/media/paragraph." in parsed_image.path.lower()):
                logging.debug("圖片診斷 IMG[%d] skipped=paragraph-icon url=%s", index, image_url)
                continue
            figure = img.find_parent("figure")
            cap = figure.select_one("figcaption") if figure else None
            caption = " ".join(cap.get_text(" ", strip=True).split()) if cap else None
            seen.add(image_url)
            found.append((image_url, alt, caption))
        for node in root.select("[data-background], [data-bg], [data-background-image], [style*='background-image']"):
            image_url = self._background_url(node, article_url)
            if image_url and image_url not in seen:
                seen.add(image_url)
                found.append((image_url, None, None))
        logging.info("圖片診斷：article=%s 共辨識 %d 張內文圖片", article_url, len(found))
        return found

    @staticmethod
    def _image_extension(image_url: str, content_type: str) -> str:
        mapping = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif"}
        media_type = content_type.split(";", 1)[0].strip().lower()
        if media_type in mapping:
            return mapping[media_type]
        suffix = Path(urlsplit(image_url).path).suffix.lower()
        return suffix if suffix in set(mapping.values()) else ".jpg"

    def _download_images(self, article_id: str, found: list[tuple[str, Optional[str], Optional[str]]]) -> list[ArticleImage]:
        images: list[ArticleImage] = []
        for order, (image_url, alt, caption) in enumerate(found, 1):
            try:
                response = self._get(image_url)
                content_type = response.headers.get("Content-Type", "")
                if not content_type.lower().startswith("image/"):
                    raise ValueError(f"非圖片 Content-Type: {content_type or 'unknown'}")
                article_dir = self.images_dir / article_id
                article_dir.mkdir(parents=True, exist_ok=True)
                path = article_dir / f"{order:03d}{self._image_extension(image_url, content_type)}"
                path.write_bytes(response.content)
                images.append(ArticleImage(image_url, path.as_posix(), alt, caption, order, "success"))
            except Exception as exc:
                logging.warning("圖片下載失敗: %s (%s)", image_url, exc)
                images.append(ArticleImage(image_url, None, alt, caption, order, "failed", str(exc)))
        return images

    def parse_article(self, url: str) -> Article:
        match = ARTICLE_RE.match(url)
        article_id = match.group("id") if match else "unknown"
        scraped_at = datetime.now(TZ_TAIPEI).isoformat(timespec="seconds")
        try:
            response = self._get(url)
            if self.raw_dir:
                (self.raw_dir / f"{article_id}.html").write_text(response.text, encoding="utf-8")
            soup = BeautifulSoup(response.text, "html.parser")
            title = self._extract_title(soup)
            content = self._extract_content(soup)
            published_date = self._extract_published_date(soup)
            author = self._extract_author(soup)
            images = self._download_images(article_id, self._extract_images(soup, url))
            if not title or not content:
                missing = [k for k, v in (("title", title), ("content", content)) if not v]
                raise ValueError("必要欄位解析失敗: " + ", ".join(missing))
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            return Article(title, content, url, published_date, author, article_id,
                           scraped_at, f"sha256:{digest}", images, "success")
        except Exception as exc:
            logging.exception("文章擷取失敗: %s", url)
            return Article(None, None, url, None, None, article_id, scraped_at,
                           None, [], "failed", str(exc))

    def crawl(self) -> list[Article]:
        urls = self.discover_article_urls()
        logging.info("日期範圍內共發現 %d 篇文章", len(urls))
        articles: list[Article] = []
        for index, url in enumerate(urls, 1):
            logging.info("[%d/%d] %s", index, len(urls), url)
            articles.append(self.parse_article(url))
            if index < len(urls):
                time.sleep(self.delay + random.uniform(0, self.jitter))
        return articles


def subtract_months(day: date, months: int) -> date:
    if months < 1:
        raise ValueError("months 必須大於 0")
    month_index = day.year * 12 + day.month - 1 - months
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    month_days = (date(year + (month == 12), 1 if month == 12 else month + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day.day, month_days))


def write_json(path: Path, articles: list[Article], start_date: date, end_date: date) -> None:
    payload = {
        "schema_version": "2.2.3",
        "record_type": "article_collection",
        "source": "DailyView",
        "source_section": "每日調查－美食",
        "source_url": INDEX_URL,
        "crawl_scope": {
            "type": "date_range",
            "limit": None,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
        },
        "count": len(articles),
        "success_count": sum(x.status == "success" for x in articles),
        "failed_count": sum(x.status == "failed" for x in articles),
        "articles": [asdict(x) for x in articles],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_jsonl(path: Path, articles: list[Article]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for article in articles:
            handle.write(json.dumps(asdict(article), ensure_ascii=False) + "\n")


def parse_iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("日期格式須為 YYYY-MM-DD") from exc


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="擷取網路溫度計 DailyView 每日調查－美食文章")
    parser.add_argument("--months", type=int, default=12, help="未指定開始日期時，回溯月數，預設 12")
    parser.add_argument("--start-date", type=parse_iso_date, help="開始日期 YYYY-MM-DD")
    parser.add_argument("--end-date", type=parse_iso_date, help="結束日期 YYYY-MM-DD，預設台北當日")
    parser.add_argument("--output", type=Path, default=Path("dailyview_food_articles.json"))
    parser.add_argument("--jsonl", type=Path, help="可選：另輸出 JSON Lines")
    parser.add_argument("--raw-dir", type=Path, help="可選：保存每篇原始 HTML")
    parser.add_argument("--images-dir", type=Path, default=Path("images"), help="文章內文圖片目錄")
    parser.add_argument("--max-pages", type=int, default=200, help="分頁安全上限")
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--delay", type=float, default=1.5)
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    today_tw = datetime.now(TZ_TAIPEI).date()
    end_date = args.end_date or today_tw
    start_date = args.start_date or subtract_months(end_date, args.months)
    try:
        spider = DailyViewSpider(start_date, end_date, args.timeout, args.delay,
                                 max_pages=args.max_pages, raw_dir=args.raw_dir, images_dir=args.images_dir)
        articles = spider.crawl()
        write_json(args.output, articles, start_date, end_date)
        if args.jsonl:
            write_jsonl(args.jsonl, articles)
        failed = sum(x.status == "failed" for x in articles)
        logging.info("完成：成功 %d，失敗 %d，輸出 %s", len(articles) - failed, failed, args.output)
        return 0 if failed == 0 else 2
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logging.exception("爬蟲執行失敗: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
