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
import hashlib
import json
import logging
import random
import re
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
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
        self.session = self._build_session(user_agent)

        if self.raw_dir:
            self.raw_dir.mkdir(parents=True, exist_ok=True)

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
        """由食生活頁面的美味食勢區段收集最新文章連結。"""
        response = self._get(INDEX_URL)
        soup = BeautifulSoup(response.text, "html.parser")

        # 優先定位含「美味食勢」標題的區段，避免誤抓健康營養、飲食文化等文章。
        scopes: list[Tag] = []
        heading = soup.find(lambda t: isinstance(t, Tag) and t.name in {"h1", "h2", "h3", "h4"}
                            and "美味食勢" in t.get_text(" ", strip=True))
        if heading:
            parent = heading.find_parent(["section", "div", "main"])
            if parent:
                scopes.append(parent)

            # 部分頁面所有專欄共用同一外層容器，故另收集至下一個同級標題前的元素。
            sibling_wrapper = BeautifulSoup("<div></div>", "html.parser").div
            for node in heading.next_siblings:
                if isinstance(node, Tag) and node.name in {"h1", "h2", "h3", "h4"}:
                    break
                if isinstance(node, Tag):
                    sibling_wrapper.append(node)
            if sibling_wrapper and sibling_wrapper.find("a", href=True):
                scopes.insert(0, sibling_wrapper)

        if not scopes:
            scopes = [soup]

        urls: list[str] = []
        seen: set[str] = set()
        for scope in scopes:
            for anchor in scope.select("a[href]"):
                href = anchor.get("href", "").strip()
                absolute = self._canonicalize(urljoin(BASE_URL, href))
                if ARTICLE_RE.match(absolute) and absolute not in seen:
                    seen.add(absolute)
                    urls.append(absolute)
                    if len(urls) >= self.limit:
                        return urls

        # 若精確區段不足，使用全頁 recipe URL 補足，但仍嚴格限制 recipes/*/paper/<id>。
        if len(urls) < self.limit:
            for anchor in soup.select("a[href]"):
                absolute = self._canonicalize(urljoin(BASE_URL, anchor.get("href", "").strip()))
                if ARTICLE_RE.match(absolute) and absolute not in seen:
                    seen.add(absolute)
                    urls.append(absolute)
                    if len(urls) >= self.limit:
                        break

        if not urls:
            raise RuntimeError("未發現美味食勢文章連結，網站結構可能已改版")
        return urls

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
        "schema_version": "1.1",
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
