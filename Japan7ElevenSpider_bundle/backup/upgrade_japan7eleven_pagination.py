#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""將 Japan7ElevenSpider.py 升級為各地區全分頁探索版。"""
from pathlib import Path
import sys

src = Path(sys.argv[1] if len(sys.argv) > 1 else "Japan7ElevenSpider.py")
out = Path(sys.argv[2] if len(sys.argv) > 2 else "Japan7ElevenSpider_v1_1.py")
s = src.read_text(encoding="utf-8")

# 1. URL canonicalization must preserve query strings because pagination commonly uses ?page=N.
s = s.replace(
    'return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), "", ""))',
    'return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), p.query, ""))'
)

# 2. Add max-pages protection.
s = s.replace(
    'raw_dir: Optional[Path] = None) -> None:',
    'raw_dir: Optional[Path] = None, max_pages_per_area: int = 100) -> None:'
)
s = s.replace(
    'self.raw_dir = raw_dir\n',
    'self.raw_dir = raw_dir\n        self.max_pages_per_area = max(1, max_pages_per_area)\n',
    1,
)

# 3. Insert pagination discovery before crawl().
marker = '    def crawl(self) -> tuple[list[ProductObservation], list[tuple[str, str, str]]]:\n'
if marker not in s:
    raise SystemExit("找不到 crawl()，請確認使用原始 Japan7ElevenSpider.py")
helpers = r'''    @staticmethod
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

'''
s = s.replace(marker, helpers + marker)

# 4. Replace original single-page crawl body.
start = s.index(marker)
end = s.index('\n    @staticmethod\n    def _merge_key', start)
new_crawl = '''    def crawl(self) -> tuple[list[ProductObservation], list[tuple[str, str, str]], list[str]]:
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
'''
s = s[:start] + new_crawl + s[end:]

# 5. document receives all actual pages and reports both area_count and page_count.
s = s.replace(
    'def document(products: list[ProductObservation], pages: list[tuple[str, str, str]],\n                 started: datetime, completed: datetime)',
    'def document(products: list[ProductObservation], areas: list[tuple[str, str, str]],\n                 visited_pages: list[str], started: datetime, completed: datetime)'
)
s = s.replace(
    '"page_count": len(pages),',
    '"page_count": len(visited_pages),\n                "area_count": len(areas),\n                "visited_pages": visited_pages,'
)

# 6. CLI and main.
s = s.replace(
    'parser.add_argument("--delay", type=float, default=0.6)',
    'parser.add_argument("--delay", type=float, default=0.6)\n    parser.add_argument("--max-pages-per-area", type=int, default=100,\n                        help="每地區分頁安全上限，預設 100")'
)
s = s.replace(
    'spider = Japan7ElevenSpider(args.timeout, args.delay, raw_dir=args.raw_dir)\n        observations, pages = spider.crawl()',
    'spider = Japan7ElevenSpider(args.timeout, args.delay, raw_dir=args.raw_dir,\n                                     max_pages_per_area=args.max_pages_per_area)\n        observations, areas, visited_pages = spider.crawl()'
)
s = s.replace(
    'document = spider.document(products, pages, started, datetime.now(TZ_TAIPEI))',
    'document = spider.document(products, areas, visited_pages, started, datetime.now(TZ_TAIPEI))'
)
s = s.replace(
    'logging.info("完成：%d 個地區頁、%d 筆觀測、%d 個不重複新品，輸出 %s",\n                     len(pages), len(observations), len(products), args.output)',
    'logging.info("完成：%d 個地區、%d 個分頁、%d 筆觀測、%d 個不重複新品，輸出 %s",\n                     len(areas), len(visited_pages), len(observations), len(products), args.output)'
)

out.write_text(s, encoding="utf-8")
print(f"已產生: {out}")
