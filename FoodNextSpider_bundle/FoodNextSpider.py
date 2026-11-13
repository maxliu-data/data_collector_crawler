#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FoodNextSpider: 擷取食力 FoodNEXT「美味食勢」最新文章。

預設擷取欄位：title、content、url；同時附帶 published_date、article_id、
scraped_at、content_hash、status，便於排程、去重與稽核。

使用範例：
    python FoodNextSpider.py
    python FoodNextSpider.py --limit 30 --output foodnext_articles.json
    python FoodNextSpider.py --jsonl foodnext_articles.jsonl --raw-dir raw_html
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import logging
import random
import re
import sys
from io import BytesIO
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import requests
from PIL import Image
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_URL = "https://www.foodnext.net"
INDEX_URL = "https://www.foodnext.net/life#recipes"
ARTICLE_RE = re.compile(
    r"^https://www\.foodnext\.net/life/recipes/[^/?#]+/paper/(?P<id>\d+)/?$",
    re.IGNORECASE,
)
TZ_TAIPEI = timezone(timedelta(hours=8))

# 依可靠度排列。網站改版時，會先嘗試精確容器，再使用語意式 fallback。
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
    ".paper-content",
    ".editor-content",
    ".post-content",
    "article",
)

NOISE_SELECTORS = (
    "script", "style", "noscript", "svg", "iframe", "form", "button",
    "nav", "footer", "aside", ".breadcrumb", ".share", ".social",
    ".recommend", ".related", ".advertisement", ".ad", ".tags",
    ".pagination", ".copyright", ".newsletter",
)

NOISE_LINES = (
    "加入收藏", "分享", "延伸閱讀", "推薦文章", "熱門文章", "看更多",
    "回上一頁", "上一篇", "下一篇", "訂閱電子報", "食力", "FoodNEXT",
)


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
    image_urls: list[str]
    image_paths: list[str]
    status: str
    error: Optional[str] = None


class FoodNextSpider:
    """對 FoodNEXT 友善限速、可重試且具基本改版容錯的文章爬蟲。"""

    def __init__(
        self,
        limit: int = 30,
        timeout: float = 20.0,
        delay: float = 1.5,
        max_delay_jitter: float = 0.5,
        user_agent: str = "FoodNextSpider/1.0 (+internal research; contact: data-team)",
        raw_dir: Optional[Path] = None,
        images_dir: Path = Path("images"),
    ) -> None:
        if limit < 1:
            raise ValueError("limit 必須大於 0")
        if timeout <= 0 or delay < 0 or max_delay_jitter < 0:
            raise ValueError("timeout、delay、max_delay_jitter 必須為有效非負數")

        self.limit = limit
        self.timeout = timeout
        self.delay = delay
        self.max_delay_jitter = max_delay_jitter
        self.raw_dir = raw_dir
        self.images_dir = images_dir
        self.session = self._build_session(user_agent)

        if self.raw_dir:
            self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _build_session(user_agent: str) -> requests.Session:
        retry = Retry(
            total=3,
            connect=3,
            read=3,
            status=3,
            backoff_factor=1.0,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            respect_retry_after_header=True,
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
        session = requests.Session()
        session.headers.update(
            {
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.6",
                "Cache-Control": "no-cache",
            }
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def _get(self, url: str) -> requests.Response:
        response = self.session.get(url, timeout=self.timeout)
        if response.status_code == 429:
            raise RuntimeError("網站回傳 HTTP 429，已停止本次抓取，請降低頻率後再試")
        response.raise_for_status()
        if not response.encoding or response.encoding.lower() == "iso-8859-1":
            response.encoding = response.apparent_encoding or "utf-8"
        return response

    @staticmethod
    def _canonicalize(url: str) -> str:
        parts = urlsplit(url)
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "", ""))

    def discover_article_urls(self) -> list[str]:
        """逐一點擊美味食勢底部圓點，依每頁 UI 左至右、上至下收集文章。"""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "分頁探索需要 Playwright：pip install playwright && playwright install chromium"
            ) from exc

        extract_js = r"""() => {
            const rendered = (el) => {
                const style = getComputedStyle(el);
                const rect = el.getBoundingClientRect();
                return style.display !== 'none'
                    && style.visibility !== 'hidden'
                    && Number(style.opacity || 1) > 0
                    && rect.width > 2
                    && rect.height > 2;
            };

            const headings = [...document.querySelectorAll('h1,h2,h3,h4')].filter(rendered);
            const heading = headings.find(el => (el.innerText || '').includes('美味食勢'));
            if (!heading) return [];

            const articleSelector = 'a[href*="/life/recipes/"][href*="/paper/"]';
            const paginationSelector = [
                '.slick-dots', '.swiper-pagination', '.owl-dots',
                '[class*=pagination]', '[class*=pager]'
            ].join(',');

            let section = heading.parentElement;
            for (let depth = 0; depth < 10 && section; depth += 1, section = section.parentElement) {
                if (section.querySelector(articleSelector) && section.querySelector(paginationSelector)) break;
            }
            if (!section) return [];

            const headingRect = heading.getBoundingClientRect();
            const paginationCandidates = [...section.querySelectorAll(paginationSelector)]
                .filter(rendered)
                .map(el => ({el, rect: el.getBoundingClientRect()}))
                .filter(item => item.rect.top > headingRect.bottom)
                .sort((a, b) => a.rect.top - b.rect.top);
            const pagination = paginationCandidates.length ? paginationCandidates[0].el : null;
            const paginationTop = pagination ? pagination.getBoundingClientRect().top : window.innerHeight;
            const pattern = /\/life\/recipes\/[^/?#]+\/paper\/\d+\/?$/i;
            const byUrl = new Map();

            const findCard = (anchor) => {
                let node = anchor;
                let best = anchor;
                for (let depth = 0; depth < 8 && node && node !== section; depth += 1, node = node.parentElement) {
                    const rect = node.getBoundingClientRect();
                    const urls = new Set(
                        [...node.querySelectorAll(articleSelector)]
                            .map(a => new URL(a.href, location.href).pathname.replace(/\/$/, ''))
                            .filter(path => pattern.test(path))
                    );
                    if (urls.size === 1 && rect.width >= 120 && rect.height >= 100) {
                        best = node;
                    }
                    if (urls.size > 1 || rect.width > section.getBoundingClientRect().width * 0.55) break;
                }
                return best;
            };

            for (const anchor of section.querySelectorAll(articleSelector)) {
                if (!rendered(anchor)) continue;
                const url = new URL(anchor.href, location.href);
                if (!pattern.test(url.pathname)) continue;
                const card = findCard(anchor);
                const rect = card.getBoundingClientRect();

                // 依完整卡片幾何位置判斷，而不是依單一文字/圖片 anchor 的命中點。
                // 這可避免第二頁最後一張卡因 anchor 被文字層覆蓋而漏失。
                if (rect.top < headingRect.bottom - 8) continue;
                if (rect.top >= paginationTop - 4) continue;
                const visibleWidth = Math.max(0, Math.min(rect.right, window.innerWidth) - Math.max(rect.left, 0));
                const visibleHeight = Math.max(0, Math.min(rect.bottom, window.innerHeight) - Math.max(rect.top, 0));
                const visibleRatio = (visibleWidth * visibleHeight) / Math.max(1, rect.width * rect.height);
                if (visibleRatio < 0.55) continue;

                const key = url.origin + url.pathname.replace(/\/$/, '');
                const item = {url: key, top: rect.top + scrollY, left: rect.left + scrollX};
                const old = byUrl.get(key);
                if (!old || item.top < old.top || (item.top === old.top && item.left < old.left)) {
                    byUrl.set(key, item);
                }
            }
            return [...byUrl.values()];
        }"""

        dots_js = r"""() => {
            const visible = (el) => {
                const style = getComputedStyle(el);
                const rect = el.getBoundingClientRect();
                return style.display !== 'none'
                    && style.visibility !== 'hidden'
                    && Number(style.opacity || 1) > 0
                    && rect.width >= 4
                    && rect.height >= 4;
            };
            const heading = [...document.querySelectorAll('h1,h2,h3,h4')]
                .filter(visible)
                .find(el => (el.innerText || '').includes('美味食勢'));
            if (!heading) return {count: 0, active: -1};

            const articleSelector = 'a[href*="/life/recipes/"][href*="/paper/"]';
            const groupSelectors = [
                '.slick-dots', '.swiper-pagination', '.owl-dots',
                '[class*=pagination]', '[class*=pager]'
            ];
            let root = heading.parentElement;
            let group = null;
            for (let depth = 0; depth < 10 && root; depth += 1, root = root.parentElement) {
                if (!root.querySelector(articleSelector)) continue;
                for (const selector of groupSelectors) {
                    const groups = [...root.querySelectorAll(selector)].filter(visible);
                    if (groups.length) {
                        group = groups.sort((a, b) =>
                            a.getBoundingClientRect().top - b.getBoundingClientRect().top
                        )[0];
                        break;
                    }
                }
                if (group) break;
            }
            if (!group) return {count: 0, active: -1};

            let dots = [...group.querySelectorAll(
                'button, li, .swiper-pagination-bullet, .owl-dot, [role=tab], a'
            )].filter(visible);
            // 某些元件的圓點本身就是 group 的直接子元素 div/span。
            if (dots.length < 2) {
                dots = [...group.children].filter(visible);
            }
            const deduped = [];
            for (const dot of dots) {
                if (!deduped.some(old => old === dot || old.contains(dot) || dot.contains(old))) {
                    deduped.push(dot);
                }
            }
            deduped.forEach((dot, index) => {
                dot.setAttribute('data-foodnext-carousel-dot', String(index));
            });
            const active = deduped.findIndex(dot =>
                dot.classList.contains('active')
                || dot.classList.contains('slick-active')
                || dot.classList.contains('swiper-pagination-bullet-active')
                || dot.getAttribute('aria-selected') === 'true'
                || dot.getAttribute('aria-current') === 'true'
            );
            return {count: deduped.length, active};
        }"""

        def order_items(items: list[dict]) -> list[str]:
            items = sorted(items, key=lambda x: (float(x["top"]), float(x["left"])))
            rows: list[list[dict]] = []
            for item in items:
                if not rows or abs(float(item["top"]) - float(rows[-1][0]["top"])) > 12:
                    rows.append([item])
                else:
                    rows[-1].append(item)
            result: list[str] = []
            for row in rows:
                row.sort(key=lambda x: float(x["left"]))
                result.extend(self._canonicalize(x["url"]) for x in row)
            return result

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1600}, locale="zh-TW")
            try:
                page.goto(INDEX_URL, wait_until="domcontentloaded", timeout=int(self.timeout * 1000))
                page.wait_for_timeout(1200)
                # `#recipes` is a URL fragment and the page does not guarantee an id="recipes" node.
                # Scroll to the actual visible heading instead; fall back to the first recipe card.
                target_found = page.evaluate(r"""() => {
                    const visible = (el) => {
                        const style = getComputedStyle(el);
                        const rect = el.getBoundingClientRect();
                        return style.display !== 'none' && style.visibility !== 'hidden'
                            && Number(style.opacity || 1) > 0 && rect.width > 2 && rect.height > 2;
                    };
                    const heading = [...document.querySelectorAll('h1,h2,h3,h4')]
                        .filter(visible)
                        .find(el => (el.innerText || '').includes('美味食勢'));
                    const fallback = document.querySelector('a[href*="/life/recipes/"][href*="/paper/"]');
                    const target = heading || fallback;
                    if (!target) return false;
                    target.scrollIntoView({block: 'start', inline: 'nearest'});
                    window.scrollBy(0, -90);
                    return true;
                }""")
                if not target_found:
                    raise RuntimeError("頁面中找不到『美味食勢』標題或文章卡片")
                page.wait_for_timeout(800)
                dot_state = page.evaluate(dots_js)
                page_count = max(1, int(dot_state.get("count", 0)))
                logging.info("美味食勢輪播偵測到 %d 頁", page_count)
                ordered: list[str] = []
                seen: set[str] = set()
                signatures: set[tuple[str, ...]] = set()
                expected_page_size: Optional[int] = None

                def read_stable_page(page_index: int, allow_short: bool = False) -> list[str]:
                    """等待同一頁 UI 內容穩定，避免少抓一篇後就提前翻下一頁。"""
                    best: list[str] = []
                    previous: tuple[str, ...] = ()
                    stable_rounds = 0
                    for _ in range(16):
                        page.wait_for_timeout(150)
                        current = order_items(page.evaluate(extract_js))
                        if len(current) > len(best):
                            best = current
                        signature = tuple(current)
                        if signature and signature == previous:
                            stable_rounds += 1
                        else:
                            stable_rounds = 0
                        previous = signature
                        state = page.evaluate(dots_js)
                        active_index = int(state.get("active", -1))
                        enough = expected_page_size is None or len(current) >= expected_page_size
                        active_ok = active_index in (-1, page_index)
                        if stable_rounds >= 2 and active_ok and (enough or allow_short):
                            return current
                    return best

                for page_index in range(page_count):
                    if page_index > 0:
                        # 輪播可能重建圓點，點擊前重新標記。
                        page.evaluate(dots_js)
                        candidate = page.locator(
                            f'[data-foodnext-carousel-dot="{page_index}"]'
                        ).first
                        if candidate.count() == 0 or not candidate.is_visible():
                            logging.warning("第 %d 頁圓點不存在或不可見，停止分頁探索", page_index + 1)
                            break
                        previous_signature = tuple(order_items(page.evaluate(extract_js)))
                        candidate.scroll_into_view_if_needed()
                        candidate.click(force=True)
                        changed = False
                        for _ in range(16):
                            page.wait_for_timeout(150)
                            current_signature = tuple(order_items(page.evaluate(extract_js)))
                            state = page.evaluate(dots_js)
                            active_index = int(state.get("active", -1))
                            if current_signature and current_signature != previous_signature:
                                if active_index in (-1, page_index):
                                    changed = True
                                    break
                        if not changed:
                            logging.warning("第 %d 頁點擊後內容未切換，停止分頁探索", page_index + 1)
                            break

                    page_urls = read_stable_page(
                        page_index,
                        allow_short=(page_index == page_count - 1),
                    )
                    if expected_page_size is None and page_urls:
                        expected_page_size = len(page_urls)
                        logging.info("依第 1 頁 UI 推定每個完整頁面為 %d 篇", expected_page_size)
                    elif (expected_page_size is not None
                          and page_index < page_count - 1
                          and len(page_urls) < expected_page_size):
                        logging.warning(
                            "第 %d 頁僅取得 %d/%d 篇，未翻到下一頁；重新捲動後再讀取",
                            page_index + 1, len(page_urls), expected_page_size,
                        )
                        page.evaluate(r"""() => {
                            const heading = [...document.querySelectorAll('h1,h2,h3,h4')]
                                .find(el => (el.innerText || '').includes('美味食勢'));
                            if (heading) {
                                heading.scrollIntoView({block: 'start'});
                                window.scrollBy(0, -90);
                            }
                        }""")
                        page_urls = read_stable_page(page_index, allow_short=False)

                    if (expected_page_size is not None
                            and page_index < page_count - 1
                            and len(page_urls) < expected_page_size):
                        logging.error(
                            "第 %d 頁最終僅取得 %d/%d 篇，為維持 UI 順序停止，不以後頁文章補位",
                            page_index + 1, len(page_urls), expected_page_size,
                        )
                        break
                    signature = tuple(page_urls)
                    if signature in signatures:
                        logging.info("第 %d 頁內容已出現過，停止避免輪播循環", page_index + 1)
                        break
                    signatures.add(signature)
                    logging.info("美味食勢第 %d 頁於標題與頁碼邊界內取得 %d 篇 UI 文章", page_index + 1, len(page_urls))
                    for url in page_urls:
                        if ARTICLE_RE.match(url) and url not in seen:
                            seen.add(url)
                            ordered.append(url)
                            if len(ordered) >= self.limit:
                                return ordered
                if not ordered:
                    raise RuntimeError("未找到美味食勢輪播中的可見文章")
                return ordered
            finally:
                browser.close()
    @staticmethod
    def _extract_title(soup: BeautifulSoup) -> Optional[str]:
        for selector in ("article h1", "main h1", "h1"):
            node = soup.select_one(selector)
            if node:
                title = " ".join(node.get_text(" ", strip=True).split())
                if title:
                    return title
        meta = soup.select_one('meta[property="og:title"]')
        return meta.get("content", "").strip() if meta else None

    @staticmethod
    def _extract_date(soup: BeautifulSoup) -> Optional[str]:
        candidates: list[str] = []
        for selector, attr in (
            ('meta[property="article:published_time"]', "content"),
            ('meta[name="date"]', "content"),
            ("time[datetime]", "datetime"),
        ):
            node = soup.select_one(selector)
            if node and node.get(attr):
                candidates.append(node.get(attr, ""))

        # 日期通常位於標題附近；限制搜尋範圍，避免抓到推薦文章日期。
        h1 = soup.select_one("h1")
        date_scope = h1.parent if h1 and h1.parent else soup
        text = date_scope.get_text(" ", strip=True)
        candidates.append(text)

        patterns = (
            r"(?P<y>20\d{2})[-/.年](?P<m>\d{1,2})[-/.月](?P<d>\d{1,2})日?",
            r"(?P<y>20\d{2})(?P<m>\d{2})(?P<d>\d{2})",
        )
        for candidate in candidates:
            for pattern in patterns:
                match = re.search(pattern, candidate)
                if match:
                    try:
                        dt = datetime(int(match.group("y")), int(match.group("m")), int(match.group("d")))
                        return dt.date().isoformat()
                    except ValueError:
                        continue
        return None

    @staticmethod
    def _clean_clone(node: Tag) -> str:
        clone_soup = BeautifulSoup(str(node), "html.parser")
        clone = clone_soup.find()
        if not clone:
            return ""
        for selector in NOISE_SELECTORS:
            for unwanted in clone.select(selector):
                unwanted.decompose()

        # 優先保留段落與小標，避免導覽及卡片文字混入。
        blocks = clone.select("p, h2, h3, h4, li, blockquote")
        lines: list[str] = []
        source: Iterable[Tag] = blocks if blocks else [clone]
        for block in source:
            text = " ".join(block.get_text(" ", strip=True).split())
            if not text or text in lines:
                continue
            if len(text) <= 12 and any(noise in text for noise in NOISE_LINES):
                continue
            lines.append(text)
        return "\n\n".join(lines).strip()

    def _extract_content(self, soup: BeautifulSoup) -> Optional[str]:
        candidates: list[str] = []
        for selector in CONTENT_SELECTORS:
            for node in soup.select(selector):
                content = self._clean_clone(node)
                if len(content) >= 80:
                    candidates.append(content)
            if candidates:
                # 排序取最長者，可避開同 selector 下的摘要小區塊。
                return max(candidates, key=len)

        # 最後 fallback：在 main/body 中找文字量最大的容器。
        root = soup.select_one("main") or soup.body
        if root:
            for node in root.find_all(["section", "div"], recursive=True):
                content = self._clean_clone(node)
                if len(content) >= 200:
                    candidates.append(content)
        return max(candidates, key=len) if candidates else None

    @staticmethod
    def _image_content_roots(soup: BeautifulSoup) -> list[Tag]:
        """取得所有正文容器及包含標題的文章外殼，避免只取第一個容器而漏圖。"""
        roots: list[Tag] = []
        seen: set[int] = set()
        for selector in CONTENT_SELECTORS:
            if selector == "article":
                continue
            for node in soup.select(selector):
                if id(node) not in seen:
                    seen.add(id(node)); roots.append(node)
        h1 = soup.select_one("article h1, main h1, h1")
        shell = h1.find_parent("article") if h1 else None
        if shell is None and h1:
            shell = h1.find_parent("main")
        if shell is not None and id(shell) not in seen:
            roots.append(shell)
        return roots

    @staticmethod
    def _is_excluded_article_image(node: Tag, article_url: str) -> bool:
        """排除推薦、廣告、導覽、分享、頭像、Logo 與小圖示。"""
        current: Optional[Tag] = node
        tokens = ("recommend", "related", "advert", "banner", "share", "social",
                  "author", "avatar", "logo", "icon", "breadcrumb", "pagination",
                  "newsletter", "footer", "header", "nav", "aside")
        while isinstance(current, Tag):
            if current.name in {"nav", "footer", "aside", "header"}:
                return True
            identity = f"{current.get('id', '')} {' '.join(current.get('class', []))}".lower()
            if any(token in identity for token in tokens):
                return True
            current = current.parent if isinstance(current.parent, Tag) else None
        link = node.find_parent("a", href=True)
        if link:
            linked = urlsplit(urljoin(article_url, link.get("href", ""))).path.rstrip("/")
            current_path = urlsplit(article_url).path.rstrip("/")
            if "/life/recipes/" in linked and "/paper/" in linked and linked != current_path:
                return True
        width, height = str(node.get("width", "")), str(node.get("height", ""))
        return width.isdigit() and height.isdigit() and int(width) <= 32 and int(height) <= 32

    def _extract_image_urls(self, soup: BeautifulSoup, article_url: str) -> list[str]:
        """擷取主圖及全部文章內圖片，支援 lazy-load、picture、srcset、CSS 與 noscript。"""
        urls: list[str] = []
        seen: set[str] = set()

        def add(raw: Optional[str]) -> None:
            if not raw:
                return
            raw = raw.strip().strip("\"'")
            if not raw or raw.startswith(("data:", "blob:", "javascript:")):
                return
            parts = urlsplit(urljoin(article_url, raw.replace("&amp;", "&")))
            if parts.scheme not in {"http", "https"}:
                return
            value = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))
            if value not in seen:
                seen.add(value); urls.append(value)

        def add_srcset(raw: Optional[str]) -> None:
            if not raw:
                return
            candidates: list[tuple[float, str]] = []
            for part in raw.split(","):
                bits = part.strip().split()
                if not bits:
                    continue
                score = 1.0
                if len(bits) > 1:
                    try: score = float(bits[-1][:-1])
                    except ValueError: pass
                candidates.append((score, bits[0]))
            if candidates:
                add(max(candidates, key=lambda item: item[0])[1])

        for selector in ('meta[property="og:image"]', 'meta[property="og:image:secure_url"]',
                         'meta[property="og:image:url"]', 'meta[name="twitter:image"]',
                         'meta[name="twitter:image:src"]'):
            meta = soup.select_one(selector)
            if meta and meta.get("content"):
                add(meta.get("content")); break
        if not urls:
            for script in soup.select('script[type="application/ld+json"]'):
                try: payload = json.loads(script.string or script.get_text() or "null")
                except (json.JSONDecodeError, TypeError): continue
                objects = payload if isinstance(payload, list) else [payload]
                found = False
                for obj in objects:
                    if not isinstance(obj, dict): continue
                    values = obj.get("image"); values = values if isinstance(values, list) else [values]
                    for value in values:
                        if isinstance(value, str): add(value); found = True; break
                        if isinstance(value, dict) and value.get("url"): add(value["url"]); found = True; break
                    if found: break
                if found: break

        attrs = ("data-src", "data-original", "data-lazy-src", "data-url", "data-image",
                 "data-echo", "data-flickity-lazyload", "src")
        visited: set[int] = set()
        roots = self._image_content_roots(soup)
        for root in roots:
            for image in root.select("img"):
                if id(image) in visited or self._is_excluded_article_image(image, article_url): continue
                visited.add(id(image))
                for attr in attrs:
                    if image.get(attr): add(image.get(attr)); break
                add_srcset(image.get("data-srcset") or image.get("srcset"))
                link = image.find_parent("a", href=True)
                if link and re.search(r"\.(?:jpe?g|png|webp|gif|avif)(?:[?#].*)?$", link.get("href", ""), re.I):
                    add(link.get("href"))
            for source in root.select("picture source[srcset], picture source[data-srcset]"):
                if id(source) not in visited and not self._is_excluded_article_image(source, article_url):
                    visited.add(id(source)); add_srcset(source.get("data-srcset") or source.get("srcset"))
            for node in root.select('[style*="background"]'):
                if id(node) in visited or self._is_excluded_article_image(node, article_url): continue
                visited.add(id(node))
                for match in re.finditer(r"background(?:-image)?\s*:[^;]*url\(([^)]+)\)", node.get("style", ""), re.I):
                    add(match.group(1))
            for noscript in root.select("noscript"):
                fragment = BeautifulSoup(noscript.decode_contents() or noscript.get_text(), "html.parser")
                for image in fragment.select("img"):
                    for attr in attrs:
                        if image.get(attr): add(image.get(attr)); break
                    add_srcset(image.get("data-srcset") or image.get("srcset"))
        # 只在「目前文章」的內容外殼中補抓 Ckeditor 資產。不可掃描完整 HTML，
        # 否則頁尾推薦文章的縮圖也會被誤存到目前 article_id。
        h1 = soup.select_one("article h1, main h1, h1")
        article_scope: Optional[Tag] = None
        if h1:
            current_path = urlsplit(article_url).path.rstrip("/")
            for candidate in h1.parents:
                if not isinstance(candidate, Tag) or candidate.name in {"body", "html"}:
                    continue
                text_len = len(candidate.get_text(" ", strip=True))
                cke_count = len(candidate.select(
                    'img[src*="/dispUploadBox/PJ-FOODNEXT/Ckeditor/"], '
                    'img[data-src*="/dispUploadBox/PJ-FOODNEXT/Ckeditor/"], '
                    'source[srcset*="/dispUploadBox/PJ-FOODNEXT/Ckeditor/"]'
                ))
                foreign_articles = 0
                for link in candidate.select('a[href*="/life/recipes/"][href*="/paper/"]'):
                    linked_path = urlsplit(urljoin(article_url, link.get("href", ""))).path.rstrip("/")
                    if linked_path != current_path:
                        foreign_articles += 1
                if text_len >= 500 and cke_count >= 1 and foreign_articles == 0:
                    article_scope = candidate
                    break

        if article_scope is not None:
            scoped_html = str(article_scope).replace("\\/", "/").replace("&amp;", "&")
            asset_pattern = re.compile(
                r"(?:(?:https?:)?//www\.foodnext\.net)?"
                r"(?P<path>/dispUploadBox/PJ-FOODNEXT/Ckeditor/[^\s\"'<>\)]+)",
                re.IGNORECASE,
            )
            for match in asset_pattern.finditer(scoped_html):
                add(match.group("path"))
        elif not roots:
            logging.warning("文章 %s 找不到可確認的文章內容區，不執行全頁圖片掃描", article_url)
        return urls

    def _extract_captioned_article_image_urls(
        self, soup: BeautifulSoup, article_url: str,
    ) -> list[str]:
        """由圖片說明節點向前反查最近圖片，處理不規則 FoodNEXT 正文模板。"""
        h1 = soup.select_one("article h1, main h1, h1")
        if not h1:
            return []
        nodes = list(soup.find_all(True))
        positions = {id(node): i for i, node in enumerate(nodes)}
        h1_pos = positions.get(id(h1), -1)
        end_pos = len(nodes)
        for node in soup.find_all(["p", "div", "span", "li"]):
            own_text = " ".join(
                text.strip() for text in node.find_all(string=True, recursive=False) if text.strip()
            )
            if re.match(r"^審稿編輯\s*[:：]", own_text):
                end_pos = min(end_pos, positions.get(id(node), end_pos))

        caption_re = re.compile(
            r"圖片來源|照片來源|圖(?:片)?\s*[:：]?.{0,30}提供|"
            r"(?:^|[（(])[^（）()]{0,100}(?:攝影|攝|提供)[）)]?\s*$"
        )
        attrs = ("data-src", "data-original", "data-lazy-src", "data-url",
                 "data-image", "data-echo", "data-flickity-lazyload", "src")
        found: list[tuple[int, str]] = []
        seen: set[str] = set()
        for caption in soup.find_all(["p", "div", "span", "figcaption"]):
            text = " ".join(caption.get_text(" ", strip=True).split())
            caption_pos = positions.get(id(caption), -1)
            if (not text or len(text) > 300 or not caption_re.search(text)
                    or caption_pos <= h1_pos or caption_pos >= end_pos):
                continue
            candidates: list[Tag] = []
            figure = caption.find_parent("figure")
            if figure:
                candidates.extend(figure.select("img"))
            candidates.extend(caption.find_all_previous("img", limit=16))
            for image in candidates:
                image_pos = positions.get(id(image), -1)
                if image_pos <= h1_pos or image_pos >= caption_pos or caption_pos - image_pos > 100:
                    continue
                if self._is_excluded_article_image(image, article_url):
                    continue
                raw = next((image.get(attr) for attr in attrs if image.get(attr)), None)
                if not raw or raw.strip().lower().startswith(("blob:", "javascript:")):
                    continue
                if raw.strip().lower().startswith("data:image/"):
                    url = raw.strip()
                else:
                    parts = urlsplit(urljoin(article_url, raw))
                    url = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))
                if url not in seen:
                    seen.add(url)
                    found.append((image_pos, url))
                break
        return [url for _, url in sorted(found)]

    def _extract_rendered_article_image_urls(self, article_url: str) -> list[str]:
        """從瀏覽器實際 DOM 的文章敘事流程擷取主圖與正文圖片。

        判定基準不是 URL 路徑或圖片寬度，而是：圖片位於文章 h1 之後、
        「審稿編輯」之前，且位於該文章內容流程、figure/figcaption 或圖片說明附近。
        """
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            logging.warning("文章 %s 需要 Playwright 才能補抓動態圖片: %s", article_url, exc)
            return []

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(
                    viewport={"width": 1440, "height": 1200},
                    locale="zh-TW",
                    user_agent=self.session.headers.get("User-Agent"),
                )
                try:
                    page.goto(
                        article_url,
                        wait_until="domcontentloaded",
                        timeout=int(self.timeout * 1000),
                    )
                    page.wait_for_timeout(800)

                    previous_height = 0
                    stable_rounds = 0
                    for _ in range(40):
                        state = page.evaluate("""() => {
                            const height = Math.max(
                                document.body.scrollHeight,
                                document.documentElement.scrollHeight
                            );
                            window.scrollBy(0, Math.max(500, window.innerHeight * 0.75));
                            return {height, y: window.scrollY, viewport: window.innerHeight};
                        }""")
                        page.wait_for_timeout(180)
                        at_bottom = state["y"] + state["viewport"] >= state["height"] - 4
                        if state["height"] == previous_height and at_bottom:
                            stable_rounds += 1
                        else:
                            stable_rounds = 0
                        previous_height = state["height"]
                        if stable_rounds >= 3:
                            break
                    page.wait_for_timeout(500)

                    browser_urls = page.evaluate(r"""() => {
                        const results = [];
                        const add = value => {
                            if (!value || value.startsWith('blob:')) return;
                            if (value.startsWith('data:image/')) {
                                if (!results.includes(value)) results.push(value);
                                return;
                            }
                            const absolute = new URL(value, location.href).href;
                            if (!results.includes(absolute)) results.push(absolute);
                        };
                        const heading = document.querySelector('article h1, main h1, h1');
                        if (!heading) return results;

                        const isAfter = (node, reference) => Boolean(
                            reference.compareDocumentPosition(node)
                            & Node.DOCUMENT_POSITION_FOLLOWING
                        );
                        const isBefore = (node, reference) => Boolean(
                            node.compareDocumentPosition(reference)
                            & Node.DOCUMENT_POSITION_FOLLOWING
                        );
                        const directText = el => [...el.childNodes]
                            .filter(node => node.nodeType === Node.TEXT_NODE)
                            .map(node => node.textContent || '')
                            .join(' ').replace(/\s+/g, ' ').trim();
                        const noiseSelector = [
                            'nav', 'footer', 'aside', 'header',
                            '.breadcrumb', '.share', '.social', '.recommend', '.related',
                            '.advertisement', '.ad', '.tags', '.pagination', '.newsletter',
                            '[class*="recommend" i]', '[class*="related" i]',
                            '[class*="advert" i]', '[class*="banner" i]'
                        ].join(',');
                        const captionPattern = /(圖片來源|照片來源|圖(?:片)?\s*[:：]?\s*[^。]{0,20}提供|攝影|攝\)|提供\)|提供$)/;

                        // 找最小的「審稿編輯」元素，作為正文結束點。
                        const endCandidates = [...document.querySelectorAll('p,div,span,li')]
                            .filter(el => isAfter(el, heading))
                            .filter(el => /^審稿編輯\s*[:：]/.test(directText(el)));
                        endCandidates.sort((a, b) => a.childElementCount - b.childElementCount);
                        const endMarker = endCandidates[0] || null;

                        // Metadata 主圖固定第一張，但必須對應頁面中標題後的實際圖片。
                        const og = document.querySelector('meta[property="og:image"]')?.content || '';
                        const allImages = [...document.images];
                        let hero = allImages.find(image => {
                            if (!isAfter(image, heading)) return false;
                            const source = image.currentSrc || image.src || '';
                            return og && new URL(source, location.href).href === new URL(og, location.href).href;
                        });
                        if (!hero) {
                            hero = allImages.find(image => {
                                if (!isAfter(image, heading)) return false;
                                if (endMarker && !isBefore(image, endMarker)) return false;
                                return image.naturalWidth >= 480 && image.naturalHeight >= 240;
                            });
                        }
                        if (hero) add(hero.currentSrc || hero.src);

                        const nearestText = (image, direction) => {
                            let node = image.closest('figure, p, div, section') || image;
                            for (let step = 0; step < 4; step += 1) {
                                node = direction === 'next'
                                    ? node.nextElementSibling
                                    : node.previousElementSibling;
                                if (!node) break;
                                const text = (node.innerText || '').replace(/\s+/g, ' ').trim();
                                if (text) return text;
                            }
                            return '';
                        };

                        for (const image of allImages) {
                            if (image === hero) continue;
                            if (!isAfter(image, heading)) continue;
                            if (endMarker && !isBefore(image, endMarker)) continue;
                            if (image.closest(noiseSelector)) continue;

                            const foreignArticle = image.closest(
                                'a[href*="/life/recipes/"][href*="/paper/"]'
                            );
                            if (foreignArticle && new URL(foreignArticle.href, location.href).pathname
                                    .replace(/\/$/, '') !== location.pathname.replace(/\/$/, '')) {
                                continue;
                            }

                            const source = image.currentSrc || image.src
                                || image.getAttribute('data-src')
                                || image.getAttribute('data-original')
                                || image.getAttribute('data-lazy-src');
                            if (!source) continue;
                            const embedded = source.startsWith('data:image/');
                            const imageUrl = embedded ? null : new URL(source, location.href);
                            if (imageUrl && imageUrl.origin !== location.origin) continue;

                            const rect = image.getBoundingClientRect();
                            if (rect.width < 100 || rect.height < 80
                                    || image.naturalWidth < 240 || image.naturalHeight < 140) {
                                continue;
                            }

                            const figure = image.closest('figure');
                            const figureCaption = figure?.querySelector('figcaption')?.innerText || '';
                            const parentText = (image.parentElement?.innerText || '').replace(/\s+/g, ' ').trim();
                            const previousText = nearestText(image, 'previous');
                            const nextText = nearestText(image, 'next');
                            const hasCaptionEvidence = captionPattern.test(
                                [figureCaption, parentText, previousText, nextText].join(' ')
                            );
                            const inKnownContent = Boolean(image.closest(
                                '.article-content, .article_body, .article-body, .paper-content, '
                                + '.editor-content, .post-content, article'
                            ));
                            const betweenNarrativeText = previousText.length >= 20 && nextText.length >= 20;

                            // 正文圖需具備語意結構證據，不能只因尺寸大或同欄就納入。
                            if (!hasCaptionEvidence && !inKnownContent && !betweenNarrativeText) continue;
                            add(source);
                        }
                        return results;
                    }""")
                    return browser_urls
                finally:
                    browser.close()
        except Exception as exc:
            logging.warning("文章 %s 動態圖片補抓失敗: %s", article_url, exc)
            return []

    @staticmethod
    def _decode_data_image(value: str) -> Optional[tuple[bytes, str]]:
        """解碼並驗證 data:image Base64；排除極小 placeholder。"""
        match = re.fullmatch(
            r"data:(image/(?:jpeg|png|webp|gif|avif));base64,(.+)",
            value.strip(), flags=re.IGNORECASE | re.DOTALL,
        )
        if not match:
            return None
        mime_type = match.group(1).lower()
        try:
            raw = base64.b64decode(match.group(2), validate=True)
            with Image.open(BytesIO(raw)) as image:
                image.verify()
            with Image.open(BytesIO(raw)) as image:
                width, height = image.size
            if width < 240 or height < 140 or len(raw) < 8000:
                return None
            return raw, mime_type
        except (binascii.Error, ValueError, OSError):
            return None

    @staticmethod
    def _data_image_filename(index: int, mime_type: str, digest: str) -> str:
        ext = {"image/jpeg":".jpg","image/png":".png","image/webp":".webp",
               "image/gif":".gif","image/avif":".avif"}.get(mime_type, ".img")
        return f"{index:03d}_embedded_{digest[:10]}{ext}"

    @staticmethod
    def _is_downloadable_image_url(value: Optional[str]) -> bool:
        """只允許 http/https 圖片；排除 data/blob/javascript 佔位圖。"""
        if not value:
            return False
        value = value.strip()
        if value.lower().startswith(("data:", "blob:", "javascript:", "about:")):
            return False
        return urlsplit(value).scheme.lower() in {"http", "https"}

    @staticmethod
    def _safe_image_filename(image_url: str, index: int, content_type: Optional[str]) -> str:
        name = Path(unquote(urlsplit(image_url).path)).name
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
        ext = Path(safe).suffix.lower()
        allowed = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}
        if ext not in allowed:
            ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
                   "image/gif": ".gif", "image/avif": ".avif"}.get(
                       (content_type or "").split(";")[0].lower(), ".jpg")
        stem = Path(safe).stem or "image"
        digest = hashlib.sha256(image_url.encode("utf-8")).hexdigest()[:10]
        return f"{index:03d}_{stem[:80]}_{digest}{ext}"

    def _download_images(self, article_id: str, image_urls: list[str], article_url: str) -> list[str]:
        article_dir = self.images_dir / article_id
        article_dir.mkdir(parents=True, exist_ok=True)
        # 每次重抓先清除該文章舊圖片。否則先前錯抓的推薦圖會永久殘留，
        # 即使新版 image_urls 已修正，資料夾看起來仍然不正確。
        for stale_file in article_dir.iterdir():
            if stale_file.is_file():
                stale_file.unlink()
        results: list[str] = []
        downloaded_hashes: set[str] = set()
        for index, image_url in enumerate(image_urls, 1):
            if image_url.strip().lower().startswith("data:image/"):
                decoded = self._decode_data_image(image_url)
                if decoded is None:
                    logging.debug("文章 %s 略過無效或過小的 Base64 圖片", article_id)
                    continue
                content, content_type = decoded
                digest = hashlib.sha256(content).hexdigest()
                if digest in downloaded_hashes:
                    logging.debug("文章 %s 略過內容重複的 Base64 圖片", article_id)
                    continue
                downloaded_hashes.add(digest)
                target = article_dir / self._data_image_filename(index, content_type, digest)
                target.write_bytes(content)
                results.append(target.as_posix())
                logging.info("文章 %s 保存 Base64 內文圖：%s（%d bytes）",
                             article_id, target.name, len(content))
                continue
            if not self._is_downloadable_image_url(image_url):
                logging.debug("文章 %s 略過不可下載的圖片 URL: %s", article_id, image_url[:120])
                continue
            try:
                response = self.session.get(image_url, timeout=self.timeout, headers={"Referer": article_url})
                response.raise_for_status()
                content_type = response.headers.get("Content-Type", "")
                if not content_type.lower().startswith("image/"):
                    raise ValueError(f"內容類型不是圖片: {content_type or 'unknown'}")
                content_digest = hashlib.sha256(response.content).hexdigest()
                if content_digest in downloaded_hashes:
                    logging.debug("文章 %s 略過內容重複圖片: %s", article_id, image_url)
                    continue
                downloaded_hashes.add(content_digest)
                target = article_dir / self._safe_image_filename(image_url, index, content_type)
                target.write_bytes(response.content)
                results.append(target.as_posix())
            except Exception as exc:
                logging.warning("文章 %s 圖片下載失敗 %s: %s", article_id, image_url, exc)
        return results

    def parse_article(self, url: str) -> Article:
        article_id = ARTICLE_RE.match(url).group("id")  # type: ignore[union-attr]
        scraped_at = datetime.now(TZ_TAIPEI).isoformat(timespec="seconds")
        try:
            response = self._get(url)
            if self.raw_dir:
                (self.raw_dir / f"{article_id}.html").write_text(response.text, encoding="utf-8")

            soup = BeautifulSoup(response.text, "html.parser")
            title = self._extract_title(soup)
            content = self._extract_content(soup)
            published_date = self._extract_date(soup)
            image_urls = self._extract_image_urls(soup, url)
            metadata_hero = image_urls[:1]
            captioned_image_urls = self._extract_captioned_article_image_urls(soup, url)
            rendered_image_urls = self._extract_rendered_article_image_urls(url)
            # v2.0 的問題是以 Chromium 結果覆蓋靜態結果；若 DOM 判定為空，
            # 靜態 HTML 中已存在且有圖片說明佐證的正文圖也會被捨棄。
            image_urls = list(dict.fromkeys(
                metadata_hero + captioned_image_urls + rendered_image_urls
            ))
            logging.info(
                "文章 %s 圖片判定：主圖 %d、說明反查 %d、瀏覽器 DOM %d、合併後 %d",
                article_id, len(metadata_hero), len(captioned_image_urls),
                len(rendered_image_urls), len(image_urls),
            )
            image_paths = self._download_images(article_id, image_urls, url)
            # 對外 Schema 的 image_urls 只保留 HTTP(S) 來源。
            # Base64 內文圖已解碼到 image_paths，不將完整 data URI 寫入 JSON/JSONL。
            schema_image_urls = [
                image_url for image_url in image_urls
                if self._is_downloadable_image_url(image_url)
            ]

            if not title or not content:
                missing = [name for name, value in (("title", title), ("content", content)) if not value]
                raise ValueError(f"必要欄位解析失敗: {', '.join(missing)}")

            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            return Article(
                title=title,
                content=content,
                url=url,
                published_date=published_date,
                author=None,
                article_id=article_id,
                scraped_at=scraped_at,
                content_hash=f"sha256:{digest}",
                image_urls=schema_image_urls,
                image_paths=image_paths,
                status="success",
            )
        except Exception as exc:  # 保留單篇錯誤，避免一篇失敗中斷整批
            logging.exception("文章擷取失敗: %s", url)
            return Article(
                title=None,
                content=None,
                url=url,
                published_date=None,
                author=None,
                article_id=article_id,
                scraped_at=scraped_at,
                content_hash=None,
                image_urls=[],
                image_paths=[],
                status="failed",
                error=str(exc),
            )

    def crawl(self) -> list[Article]:
        urls = self.discover_article_urls()
        logging.info("發現 %d 篇文章，開始擷取", len(urls))
        articles: list[Article] = []
        for index, url in enumerate(urls, start=1):
            logging.info("[%d/%d] %s", index, len(urls), url)
            articles.append(self.parse_article(url))
            if index < len(urls) and self.delay:
                time.sleep(self.delay + random.uniform(0, self.max_delay_jitter))
        return articles


def write_json(path: Path, articles: list[Article]) -> None:
    payload = {
        "schema_version": "2.2.1",
        "record_type": "article_collection",
        "source": "FoodNEXT",
        "source_section": "美味食勢",
        "source_url": INDEX_URL,
        "crawl_scope": {
            "type": "latest_count",
            "limit": len(articles),
            "start_date": None,
            "end_date": None,
        },
        "count": len(articles),
        "success_count": sum(a.status == "success" for a in articles),
        "failed_count": sum(a.status == "failed" for a in articles),
        "articles": [asdict(article) for article in articles],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_jsonl(path: Path, articles: list[Article]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for article in articles:
            handle.write(json.dumps(asdict(article), ensure_ascii=False) + "\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="擷取食力 FoodNEXT 美味食勢最新文章")
    parser.add_argument("--limit", type=int, default=30, help="擷取篇數，預設 30")
    parser.add_argument("--output", type=Path, default=Path("foodnext_articles.json"), help="JSON 輸出路徑")
    parser.add_argument("--jsonl", type=Path, help="可選：另輸出 JSON Lines")
    parser.add_argument("--raw-dir", type=Path, help="可選：保存每篇原始 HTML 的目錄")
    parser.add_argument("--images-dir", type=Path, default=Path("images"),
                        help="文章圖片根目錄，預設 images；保存至 images/<article_id>")
    parser.add_argument("--timeout", type=float, default=20.0, help="單次 HTTP timeout 秒數")
    parser.add_argument("--delay", type=float, default=1.5, help="文章請求間隔秒數")
    parser.add_argument("--verbose", action="store_true", help="顯示詳細日誌")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        spider = FoodNextSpider(
            limit=args.limit,
            timeout=args.timeout,
            delay=args.delay,
            raw_dir=args.raw_dir,
            images_dir=args.images_dir,
        )
        articles = spider.crawl()
        write_json(args.output, articles)
        if args.jsonl:
            write_jsonl(args.jsonl, articles)

        success = sum(a.status == "success" for a in articles)
        failed = len(articles) - success
        logging.info("完成：成功 %d，失敗 %d，輸出 %s", success, failed, args.output)
        return 0 if failed == 0 else 2
    except KeyboardInterrupt:
        logging.warning("使用者中止")
        return 130
    except Exception as exc:
        logging.exception("爬蟲執行失敗: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
