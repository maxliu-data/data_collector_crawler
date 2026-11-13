#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KoreaCUSpider

使用 Playwright 操作韓國 CU 商品搜尋頁：
1. 點選「최신등록순」最新上架優先。
2. 持續點擊「더보기」直到所有商品載入。
3. 僅保留商品圖片區帶 New 標誌的商品。
4. 點入商品詳細介面後，直接從詳細頁 DOM 取得韓文名稱、韓元價格、描述與圖片。
5. Azure OpenAI 僅保留為可選 fallback，只有詳細頁與列表都缺少名稱或價格時才送出商品卡。
5. 輸出統一 convenience_store_product_collection JSON Schema 1.0。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

SOURCE_URL = "https://cu.bgfretail.com/product/pb.do?category=product"
TZ_TAIPEI = timezone(timedelta(hours=8))
PRICE_RE = re.compile(r"([0-9][0-9,]*)\s*원")
NEW_RE = re.compile(r"\bnew\b|신상품|신제품", re.I)
PRODUCT_CARD_SELECTORS = (
    "ul.prod_list > li", "ul.product_list > li", ".prodList > li", ".product_list > li",
    ".product-list > li", ".prod_list > li", ".product-item", ".prod_item", "li.prod_item",
)
NAME_SELECTORS = (".name", ".prod_name", ".product_name", ".tit", ".title", "strong", "h3", "h4")
PRICE_SELECTORS = (".price", ".prod_price", ".product_price", ".won")
IMAGE_SELECTORS = ("img[data-src]", "img[data-original]", "img[src]")


@dataclass
class DOMProduct:
    ordinal: int
    name_ko: Optional[str]
    price_krw: Optional[int]
    price_raw: Optional[str]
    image_url: Optional[str]
    product_url: Optional[str]
    source_product_id: Optional[str]
    has_new_badge: bool
    new_evidence: Optional[str]
    card_html: str
    screenshot_path: Optional[Path] = None
    description_ko: Optional[str] = None
    detail_text: Optional[str] = None
    detail_image_urls: Optional[list[str]] = None
    detail_extraction_method: Optional[str] = None
    tags_ko: Optional[list[str]] = None
    local_image_path: Optional[str] = None


@dataclass
class AOAIResult:
    is_new: bool
    product_name_ko: Optional[str]
    product_name_zh_tw: Optional[str]
    price_krw: Optional[int]
    confidence: float
    notes: Optional[str]


def clean(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    text = " ".join(value.replace("\u3000", " ").replace("\ufeff", " ").split()).strip()
    return text or None


def parse_price(text: Optional[str]) -> tuple[Optional[int], Optional[str]]:
    if not text:
        return None, None
    match = PRICE_RE.search(text)
    if not match:
        return None, None
    try:
        return int(match.group(1).replace(",", "")), clean(match.group(0))
    except ValueError:
        return None, clean(match.group(0))


def stable_source_id(product_url: Optional[str], image_url: Optional[str], ordinal: int) -> Optional[str]:
    for value in (product_url, image_url):
        if not value:
            continue
        for pattern in (r"(?:pId|productId|code|idx)=([A-Za-z0-9_-]+)", r"/([A-Za-z0-9_-]{6,})(?:\.[A-Za-z]+)?$"):
            match = re.search(pattern, value)
            if match:
                return match.group(1)
    return None


class AzureOpenAIVision:
    """Azure OpenAI Responses API client for image understanding.

    Required environment variables:
      AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com
      AZURE_OPENAI_API_KEY=<key>
      AZURE_OPENAI_DEPLOYMENT=gpt-5.4
    Optional:
      AZURE_OPENAI_API_VERSION=2025-04-01-preview
    """

    def __init__(self, endpoint: str, api_key: str, deployment: str,
                 api_version: str = "2025-04-01-preview", timeout: float = 90) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.api_key = api_key
        self.deployment = deployment
        self.api_version = api_version
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> "AzureOpenAIVision":
        required = {
            "AZURE_OPENAI_ENDPOINT": os.getenv("AZURE_OPENAI_ENDPOINT"),
            "AZURE_OPENAI_API_KEY": os.getenv("AZURE_OPENAI_API_KEY"),
            "AZURE_OPENAI_DEPLOYMENT": os.getenv("AZURE_OPENAI_DEPLOYMENT"),
        }
        missing = [k for k, v in required.items() if not v]
        if missing:
            raise RuntimeError("啟用 --aoai 時缺少環境變數: " + ", ".join(missing))
        return cls(
            required["AZURE_OPENAI_ENDPOINT"] or "",
            required["AZURE_OPENAI_API_KEY"] or "",
            required["AZURE_OPENAI_DEPLOYMENT"] or "",
            os.getenv("AZURE_OPENAI_API_VERSION", "2025-04-01-preview"),
        )

    @staticmethod
    def _data_url(image_path: Path) -> str:
        mime = mimetypes.guess_type(image_path.name)[0] or "image/png"
        encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{encoded}"

    @staticmethod
    def _extract_output_text(payload: dict[str, Any]) -> str:
        if isinstance(payload.get("output_text"), str):
            return payload["output_text"]
        texts: list[str] = []
        for item in payload.get("output", []):
            for content in item.get("content", []):
                if isinstance(content.get("text"), str):
                    texts.append(content["text"])
        return "\n".join(texts)

    @staticmethod
    def _parse_json(text: str) -> dict[str, Any]:
        stripped = text.strip()
        stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", stripped, flags=re.I | re.S)
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", stripped, re.S)
            if not match:
                raise RuntimeError("Azure OpenAI 回應不是 JSON")
            return json.loads(match.group(0))

    def analyze(self, image_path: Path) -> AOAIResult:
        url = (
            f"{self.endpoint}/openai/deployments/{self.deployment}/responses"
            f"?api-version={self.api_version}"
        )
        prompt = (
            "分析此韓國 CU 商品卡圖片。只根據圖片可見內容回答。判斷圖片是否有綠色 New 新品標誌；"
            "讀取韓文商品名稱；將名稱翻譯成台灣繁體中文；讀取韓元價格。"
            "只輸出單一 JSON 物件，鍵固定為 is_new, product_name_ko, product_name_zh_tw, "
            "price_krw, confidence, notes。price_krw 必須是整數或 null；confidence 為 0 到 1。"
        )
        body = {
            "input": [{
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt},
                    {"type": "input_image", "image_url": self._data_url(image_path)},
                ],
            }],
            "max_output_tokens": 500,
        }
        request = Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "api-key": self.api_key},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Azure OpenAI HTTP {exc.code}: {detail[:1000]}") from exc
        except URLError as exc:
            raise RuntimeError(f"Azure OpenAI 連線失敗: {exc}") from exc
        result = self._parse_json(self._extract_output_text(payload))
        price = result.get("price_krw")
        try:
            price_int = int(str(price).replace(",", "")) if price is not None else None
        except ValueError:
            price_int = None
        try:
            confidence = min(1.0, max(0.0, float(result.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0.0
        return AOAIResult(
            is_new=bool(result.get("is_new")),
            product_name_ko=clean(result.get("product_name_ko")),
            product_name_zh_tw=clean(result.get("product_name_zh_tw")),
            price_krw=price_int,
            confidence=confidence,
            notes=clean(result.get("notes")),
        )


class KoreaCUSpider:
    def __init__(self, output_dir: Path, timeout: float = 35, wait_ms: int = 1600,
                 max_more_clicks: int = 100, headed: bool = False,
                 cdp_url: Optional[str] = None, use_aoai: bool = False,
                 aoai_min_confidence: float = 0.65, detail_wait_ms: int = 250,
                 save_detail_screenshots: bool = False) -> None:
        self.output_dir = output_dir
        self.timeout = timeout
        self.wait_ms = wait_ms
        self.max_more_clicks = max_more_clicks
        self.headed = headed
        self.cdp_url = cdp_url
        self.use_aoai = use_aoai
        self.aoai_min_confidence = aoai_min_confidence
        self.detail_wait_ms = max(50, detail_wait_ms)
        self.save_detail_screenshots = save_detail_screenshots
        self.raw_dir = output_dir / "raw_cu"
        self.card_dir = output_dir / "cu_product_cards"
        self.image_dir = output_dir / "images"
        self.diagnostic_dir = output_dir / "diagnostics"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.card_dir.mkdir(parents=True, exist_ok=True)
        self.image_dir.mkdir(parents=True, exist_ok=True)
        self.diagnostic_dir.mkdir(parents=True, exist_ok=True)
        self.aoai = AzureOpenAIVision.from_env() if use_aoai else None

    @staticmethod
    async def _click_latest(page) -> None:
        # Korean text is the most stable anchor; fallback to common sort attributes/classes.
        target = page.get_by_text("최신등록순", exact=True).first
        if await target.count():
            await target.click()
            return
        for selector in ('a:has-text("최신등록순")', 'button:has-text("최신등록순")',
                         '[data-sort*="new"]', '[onclick*="reg"]'):
            node = page.locator(selector).first
            if await node.count():
                await node.click()
                return
        raise RuntimeError("找不到『최신등록순（最新上架優先）』按鈕")

    async def _load_all(self, page) -> int:
        clicks = 0
        stagnant = 0
        previous_count = -1
        while clicks < self.max_more_clicks:
            current_count = await page.locator("img").count()
            more = page.get_by_text("더보기", exact=True).first
            if not await more.count() or not await more.is_visible():
                break
            try:
                await more.scroll_into_view_if_needed()
                await more.click()
                clicks += 1
                await page.wait_for_timeout(self.wait_ms)
            except Exception as exc:
                logging.warning("點擊『더보기』失敗，停止展開: %s", exc)
                break
            new_count = await page.locator("img").count()
            if new_count <= current_count or new_count == previous_count:
                stagnant += 1
            else:
                stagnant = 0
            if stagnant >= 2:
                break
            previous_count = new_count
        return clicks

    @staticmethod
    def _candidate_cards(soup: BeautifulSoup) -> list[Tag]:
        candidates: list[Tag] = []
        for selector in PRODUCT_CARD_SELECTORS:
            found = soup.select(selector)
            if found:
                candidates.extend(found)
        if not candidates:
            # Site-change fallback: product cards usually contain image + KRW price.
            for tag in soup.find_all(["li", "div"]):
                text = clean(tag.get_text(" ", strip=True)) or ""
                if tag.select_one("img") and PRICE_RE.search(text) and len(text) < 800:
                    candidates.append(tag)
        # Remove duplicate and outer wrappers.
        unique: list[Tag] = []
        seen: set[int] = set()
        for card in candidates:
            if id(card) not in seen:
                unique.append(card); seen.add(id(card))
        return [c for c in unique if not any(o is not c and o in c.descendants for o in unique)]

    @staticmethod
    def _badge_evidence(card: Tag) -> tuple[bool, Optional[str]]:
        texts: list[str] = []
        for node in card.select('[class*="new" i], [id*="new" i], .badge, .icon'):
            texts.append(clean(node.get_text(" ", strip=True)) or "")
            texts.extend([str(node.get(attr, "")) for attr in ("class", "id", "title")])
        for img in card.select("img"):
            texts.extend([img.get("alt", ""), img.get("title", ""), img.get("src", ""),
                          img.get("data-src", ""), " ".join(img.get("class", []))])
        joined = " ".join(texts)
        return bool(NEW_RE.search(joined)), clean(joined) if NEW_RE.search(joined) else None

    @staticmethod
    def _first_text(card: Tag, selectors: tuple[str, ...]) -> Optional[str]:
        for selector in selectors:
            for node in card.select(selector):
                value = clean(node.get_text(" ", strip=True))
                if value and not PRICE_RE.fullmatch(value):
                    return value
        return None

    def parse_dom(self, html: str) -> list[DOMProduct]:
        soup = BeautifulSoup(html, "html.parser")
        products: list[DOMProduct] = []
        for ordinal, card in enumerate(self._candidate_cards(soup), 1):
            text = clean(card.get_text(" ", strip=True)) or ""
            has_new, evidence = self._badge_evidence(card)
            if not has_new:
                continue
            name = self._first_text(card, NAME_SELECTORS)
            price_text = self._first_text(card, PRICE_SELECTORS) or text
            price, price_raw = parse_price(price_text)
            img = next((card.select_one(s) for s in IMAGE_SELECTORS if card.select_one(s)), None)
            image_url = None
            if img:
                image_url = urljoin(SOURCE_URL, img.get("data-src") or img.get("data-original") or img.get("src") or "")
                if not name:
                    alt = clean(img.get("alt"))
                    if alt and not NEW_RE.fullmatch(alt):
                        name = alt
            link = card.select_one("a[href]")
            product_url = urljoin(SOURCE_URL, link.get("href")) if link else None
            products.append(DOMProduct(
                ordinal=ordinal, name_ko=name, price_krw=price, price_raw=price_raw,
                image_url=image_url, product_url=product_url,
                source_product_id=stable_source_id(product_url, image_url, ordinal),
                has_new_badge=True, new_evidence=evidence, card_html=str(card),
            ))
        return products

    @staticmethod
    async def _live_new_cards(page):
        """只回傳商品卡內「目前可見且語意明確」的 New badge。

        不可只因任意圖片 URL、隱藏 icon、父層 class 含 new 就判定新品。
        """
        selector = ", ".join(PRODUCT_CARD_SELECTORS)
        cards = page.locator(selector)
        result = []
        for i in range(await cards.count()):
            card = cards.nth(i)
            try:
                is_new = await card.evaluate("""el => {
                    const visible = node => {
                      const s = window.getComputedStyle(node);
                      const r = node.getBoundingClientRect();
                      return s.display !== 'none' && s.visibility !== 'hidden' &&
                             Number(s.opacity || 1) > 0 && r.width > 0 && r.height > 0;
                    };
                    const exactNew = value => /^(new|new product|신상품|신제품)$/i.test((value || '').trim());
                    const basenameNew = value => {
                      try {
                        const name = new URL(value, document.baseURI).pathname.split('/').pop() || '';
                        return /^(?:ico[_-]?)?new(?:[_-](?:badge|icon))?\\.(?:gif|png|jpe?g|webp|svg)$/i.test(name);
                      } catch (_) { return false; }
                    };
                    const nodes = [...el.querySelectorAll(
                      'img, [class~="new" i], [class*="badge" i], [class*="label" i], [class*="flag" i]'
                    )];
                    return nodes.some(node => {
                      if (!visible(node)) return false;
                      const text = (node.textContent || '').trim();
                      const alt = node.getAttribute('alt') || '';
                      const title = node.getAttribute('title') || '';
                      const aria = node.getAttribute('aria-label') || '';
                      const src = node.currentSrc || node.getAttribute('src') || node.dataset.src || '';
                      return exactNew(text) || exactNew(alt) || exactNew(title) || exactNew(aria) || basenameNew(src);
                    });
                }""")
                if is_new:
                    result.append(card)
            except Exception as exc:
                logging.debug("New badge 可見性檢查失敗 card=%d: %s", i, exc)
        return result

    def _product_from_live_card_html(self, html: str, ordinal: int) -> Optional[DOMProduct]:
        """由已通過可見 New badge 驗證的單一卡片建立商品資料。"""
        soup = BeautifulSoup(html, "html.parser")
        card = soup.find(["li", "div", "article"])
        if card is None:
            return None
        text = clean(card.get_text(" ", strip=True)) or ""
        name = self._first_text(card, NAME_SELECTORS)
        price_text = self._first_text(card, PRICE_SELECTORS) or text
        price, price_raw = parse_price(price_text)
        product_img = None
        for img in card.select("img"):
            marker = " ".join([
                img.get("alt", ""), img.get("title", ""), img.get("src", ""),
                img.get("data-src", ""), " ".join(img.get("class", [])),
            ])
            if NEW_RE.search(marker):
                continue
            product_img = img
            break
        image_url = None
        if product_img:
            image_url = urljoin(SOURCE_URL, product_img.get("data-src") or product_img.get("data-original") or product_img.get("src") or "")
            if not name:
                name = clean(product_img.get("alt"))
        product_url = None
        direct_link = card.select_one('a[href*="view.do"], a[href*="gdIdx"]')
        if direct_link and direct_link.get("href"):
            product_url = urljoin(SOURCE_URL, direct_link.get("href"))
        if not product_url:
            card_markup = str(card)
            gdidx_match = re.search(r"gdIdx(?:=|%3D|['\"\s,:()]+)(\d{1,10})", card_markup, re.I)
            if not gdidx_match:
                onclick_values = " ".join(node.get("onclick", "") for node in card.select("[onclick]"))
                gdidx_match = re.search(r"(?:view|detail|goods|prod)[^0-9]{0,40}(\d{1,10})", onclick_values, re.I)
            if gdidx_match:
                product_url = urljoin(SOURCE_URL, f"/product/view.do?category=event&gdIdx={gdidx_match.group(1)}")
        return DOMProduct(
            ordinal=ordinal, name_ko=name, price_krw=price, price_raw=price_raw,
            image_url=image_url, product_url=product_url,
            source_product_id=stable_source_id(product_url, image_url, ordinal),
            has_new_badge=True, new_evidence="visible_exact_new_badge", card_html=html,
        )

    @staticmethod
    async def _text_of_first(root, selectors: tuple[str, ...]) -> Optional[str]:
        for selector in selectors:
            node = root.locator(selector).first
            if await node.count():
                value = clean(await node.inner_text())
                if value:
                    return value
        return None

    @staticmethod
    async def _value_by_korean_label(root, labels: tuple[str, ...]) -> Optional[str]:
        """Read the value next to a Korean field label such as 가격, 상품설명, 태그."""
        for label in labels:
            label_node = root.get_by_text(label, exact=True).first
            if not await label_node.count():
                continue
            # Common CU layouts: dt/dd, th/td, or label/value sibling divs.
            value = await label_node.evaluate("""el => {
                const tag = el.tagName.toLowerCase();
                if ((tag === 'dt' || tag === 'th') && el.nextElementSibling) {
                    return el.nextElementSibling.innerText || el.nextElementSibling.textContent || '';
                }
                const row = el.closest('tr, dl, li, .row, .info, .detail, .product-info, .prod_info');
                if (row) {
                    const candidates = [...row.querySelectorAll('dd, td, .value, .txt, .text, p, span')]
                      .filter(n => n !== el && (n.innerText || '').trim() && (n.innerText || '').trim() !== el.innerText.trim());
                    if (candidates.length) return candidates.map(n => n.innerText.trim()).join(' ');
                }
                let sib = el.nextElementSibling;
                if (sib) return sib.innerText || sib.textContent || '';
                if (el.parentElement) {
                    return (el.parentElement.innerText || '').replace(el.innerText || '', '').trim();
                }
                return '';
            }""")
            value = clean(value)
            if value:
                return value
        return None

    @staticmethod
    def _parse_tags(value: Optional[str]) -> list[str]:
        if not value:
            return []
        parts = re.split(r"[,，|/\s]+", value)
        tags = []
        for part in parts:
            tag = clean(part)
            if tag and tag not in tags and tag not in {"태그", "TAG"}:
                tags.append(tag)
        return tags

    async def _save_detail_diagnostics(self, page, product: DOMProduct, index: int) -> None:
        prefix = f"cu_detail_{index + 1:04d}"
        try:
            (self.diagnostic_dir / f"{prefix}.html").write_text(await page.content(), encoding="utf-8")
            await page.screenshot(path=str(self.diagnostic_dir / f"{prefix}.png"), full_page=True)
            images = await page.locator("img").evaluate_all(r"""els => els.map((e, i) => {
              const r=e.getBoundingClientRect(), s=getComputedStyle(e);
              const parents=[]; let p=e.parentElement;
              for(let n=0;p&&n<5;n++,p=p.parentElement) parents.push({tag:p.tagName,id:p.id||'',className:String(p.className||'')});
              return {order:i,src:e.currentSrc||e.src||e.dataset.src||e.dataset.original||'',alt:e.alt||'',id:e.id||'',className:String(e.className||''),visible:s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0,rect:{x:r.x,y:r.y,width:r.width,height:r.height},natural:{width:e.naturalWidth||0,height:e.naturalHeight||0},parents};
            })""")
            (self.diagnostic_dir / f"{prefix}_images.json").write_text(json.dumps({"page_url":page.url,"expected_product_url":product.product_url,"source_product_id":product.source_product_id,"product_name":product.name_ko,"images":images},ensure_ascii=False,indent=2),encoding="utf-8")
            logging.info("[DIAG] 已保存 HTML/PNG/圖片清單: %s", self.diagnostic_dir / prefix)
        except Exception as exc:
            logging.warning("[DIAG] 保存失敗 #%d: %s", index + 1, exc)

    async def _extract_clicked_detail(self, page, context, product: DOMProduct, index: int,
                                      cached_cards=None) -> None:
        """Click the product image and capture modal, popup, or navigated detail content."""
        cards = cached_cards if cached_cards is not None else await self._live_new_cards(page)
        if index >= len(cards):
            product.detail_extraction_method = "card_not_found"
            return
        card = cards[index]
        old_url = page.url
        before_pages = len(context.pages)

        # CU 商品卡通常已含 view.do?gdIdx=... 詳細頁網址。優先直接開啟詳細頁，
        # 避免 generic card selector 命中隱藏商品卡後，scroll/click 等待 30 秒逾時。
        detail_url = product.product_url
        if detail_url and "view.do" in detail_url and "gdIdx=" in detail_url:
            try:
                logging.info("[DIAG] 導覽前 #%d url=%s name=%s id=%s", index + 1, detail_url, product.name_ko, product.source_product_id)
                response = await page.goto(detail_url, wait_until="domcontentloaded", timeout=int(self.timeout * 1000))
                await page.wait_for_timeout(self.detail_wait_ms)
                logging.info("新品 #%d 詳細頁 requested=%s actual=%s status=%s title=%s", index + 1, detail_url, page.url, response.status if response else None, await page.title())
                await self._save_detail_diagnostics(page, product, index)
            except Exception as exc:
                product.detail_extraction_method = "direct_navigation_failed"
                logging.warning("新品 #%d 詳細頁直接開啟失敗: %s", index + 1, exc)
                return
        else:
            product.detail_extraction_method = "detail_url_not_resolved"
            logging.warning("新品 #%d 未解析出 gdIdx 詳細頁 URL，略過", index + 1)
            return

        detail_page = page
        method = "direct_detail_url" if page.url != old_url else "clicked_same_page"
        if len(context.pages) > before_pages:
            detail_page = context.pages[-1]
            await detail_page.wait_for_load_state("domcontentloaded", timeout=int(self.timeout * 1000))
            method = "clicked_popup_page"

        root = None
        if detail_page is page and page.url == old_url:
            for selector in ("[role=dialog]:visible", ".modal:visible", ".popup:visible",
                             ".layer:visible", ".product-detail:visible", ".prod_detail:visible"):
                candidate = page.locator(selector).last
                if await candidate.count() and await candidate.is_visible():
                    root = candidate
                    method = "clicked_modal"
                    break
        if root is None:
            root = detail_page.locator("main, #contents, .contents, body").first
            root_selector = "main/#contents/.contents/body fallback"
        else:
            root_selector = "modal/dialog/detail candidate"
        logging.info("[DIAG] #%d root=%s url=%s", index + 1, root_selector, detail_page.url)

        try:
            # 只擷取紅框中的四個欄位：商品名稱、價格、商品描述、標籤。
            detail_name = await self._text_of_first(root, (
                ".product-name", ".prod_name", ".name", ".title",
                ".product_info h1", ".product_info h2", ".product_info h3",
                ".prod_info h1", ".prod_info h2", ".prod_info h3",
                "h1", "h2", "h3"
            ))
            price_text = await self._value_by_korean_label(root, ("가격", "판매가"))
            description = await self._value_by_korean_label(root, ("상품설명", "상품 설명"))
            tags_text = await self._value_by_korean_label(root, ("태그", "TAG"))

            # Selector fallback for CU detail templates that expose field-specific classes.
            if not description:
                description = await self._text_of_first(root, (
                    ".product-description", ".product_desc", ".prod_desc",
                    ".description", ".item_description"
                ))
            if not tags_text:
                tags_text = await self._text_of_first(root, (
                    ".tags", ".tag_list", ".product-tags", ".prod_tags"
                ))

            detail_price, detail_price_raw = parse_price(price_text)
            if detail_name and detail_name not in {"상품상세", "상품정보", "CU"}:
                product.name_ko = detail_name
            if detail_price is not None:
                product.price_krw = detail_price
                product.price_raw = detail_price_raw
            product.description_ko = clean(description)
            product.tags_ko = self._parse_tags(tags_text)
            product.detail_text = None
            product.detail_extraction_method = method
            product.product_url = detail_page.url if detail_page.url != SOURCE_URL else product.product_url
            # 僅從詳細頁商品內容區選取可見、具實際尺寸的主商品圖，排除頁首 logo 與圖示。
            image_candidates = await root.locator("img").evaluate_all("""els => els.map((e, order) => {
                const r = e.getBoundingClientRect();
                const style = window.getComputedStyle(e);
                const src = e.currentSrc || e.src || e.dataset.src || e.dataset.original || '';
                const meta = [e.className || '', e.id || '', e.alt || '', src].join(' ').toLowerCase();
                const productHost = e.closest(
                  '.product-view,.product_detail,.product-detail,.prod_detail,.prod-detail,' +
                  '.product-info,.product_info,.prod_info,.detail-view,.detail_view,' +
                  '.view-content,.view_cont,.goods-view,.goods_view,.goods-img,.goods_img,' +
                  '.product-img,.product_img,.prod-img,.prod_img'
                );
                return {src, order,
                  visible: style.display !== 'none' && style.visibility !== 'hidden' && r.width > 0 && r.height > 0,
                  width: Math.max(r.width, e.naturalWidth || 0),
                  height: Math.max(r.height, e.naturalHeight || 0),
                  inProductArea: Boolean(productHost), meta};
              }).filter(x => x.src && x.visible)""")
            excluded = re.compile(r"logo|header|footer|icon|ico_|btn_|banner|quick|sns|facebook|instagram|youtube|new\.(?:gif|png|jpg)", re.I)
            logging.info("[DIAG] #%d 可見 img 候選=%d", index + 1, len(image_candidates))
            for item in image_candidates:
                logging.debug("[DIAG] img order=%s size=%sx%s product_area=%s src=%s meta=%s", item.get("order"), item.get("width"), item.get("height"), item.get("inProductArea"), item.get("src"), (item.get("meta") or "")[:250])
            ranked_images = []
            for item in image_candidates:
                src_url = item.get("src")
                if not src_url or excluded.search(item.get("meta") or ""):
                    continue
                width = float(item.get("width") or 0)
                height = float(item.get("height") or 0)
                if width < 120 or height < 120:
                    continue
                score = (100000 if item.get("inProductArea") else 0) + min(width * height, 1000000) - int(item.get("order") or 0)
                ranked_images.append((score, src_url))
            ranked_images.sort(key=lambda value: value[0], reverse=True)
            product.detail_image_urls = list(dict.fromkeys(url for _, url in ranked_images))[:20]
            if product.detail_image_urls:
                product.image_url = product.detail_image_urls[0]
                logging.info("[DIAG] #%d 選定主圖=%s", index + 1, product.image_url)
            else:
                logging.warning("新品 #%d 詳細頁未找到合格的商品主圖", index + 1)
            focused = {
                "product_name": product.name_ko,
                "price_krw": product.price_krw,
                "description": product.description_ko,
                "tags": product.tags_ko or [],
            }
            (self.raw_dir / f"cu_detail_{index + 1:04d}.json").write_text(
                json.dumps(focused, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if self.save_detail_screenshots:
                await root.screenshot(path=str(self.raw_dir / f"cu_detail_{index + 1:04d}.png"))
        except Exception as exc:
            logging.warning("新品 #%d 詳細資訊解析失敗: %s", index + 1, exc)
            product.detail_extraction_method = "detail_parse_failed"
        finally:
            if detail_page is not page:
                await detail_page.close()
            elif page.url != old_url:
                await page.go_back(wait_until="domcontentloaded", timeout=int(self.timeout * 1000))
                await page.wait_for_timeout(self.wait_ms)
                await self._click_latest(page)
                await page.wait_for_timeout(self.wait_ms)
                await self._load_all(page)
            else:
                for selector in ("[role=dialog]:visible", ".modal:visible", ".popup:visible", ".layer:visible"):
                    modal = page.locator(selector).last
                    if await modal.count() and await modal.is_visible():
                        close = modal.locator('button:has-text("닫기"), .close, [aria-label*=close i], [aria-label*=닫기]').first
                        if await close.count():
                            try:
                                await close.click(timeout=3000)
                            except Exception:
                                await page.keyboard.press("Escape")
                        else:
                            await page.keyboard.press("Escape")
                        break

    async def _download_product_image(self, context, product: DOMProduct) -> None:
        """沿用 Playwright session/cookie 下載詳細頁主商品圖。"""
        urls = list(product.detail_image_urls or [])
        if not urls:
            logging.warning("商品 %s 沒有詳細頁驗證圖片，不使用列表圖 fallback", product.source_product_id or product.ordinal)
            return
        for url in urls:
            try:
                response = await context.request.get(
                    url,
                    headers={"Referer": product.product_url or SOURCE_URL},
                    timeout=int(self.timeout * 1000),
                )
                if not response.ok:
                    logging.warning("商品圖下載 HTTP %d: %s", response.status, url)
                    continue
                data = await response.body()
                content_type = (response.headers.get("content-type") or "").split(";", 1)[0].lower()
                ext = mimetypes.guess_extension(content_type) or Path(urlparse(url).path).suffix or ".jpg"
                if ext == ".jpe":
                    ext = ".jpg"
                pid = product.source_product_id or hashlib.sha256(url.encode()).hexdigest()[:16]
                outfile = self.image_dir / f"{pid}{ext}"
                outfile.write_bytes(data)
                product.local_image_path = str(outfile.relative_to(self.output_dir)).replace("/", "\\")
                product.image_url = url
                logging.info("已下載詳細頁商品圖: %s", outfile)
                return
            except Exception as exc:
                logging.warning("商品圖下載失敗 %s: %s", url, exc)
        logging.warning("商品 %s 未成功下載詳細頁商品圖", product.source_product_id or product.ordinal)

    async def _enrich_product_details(self, page, context, products: list[DOMProduct]) -> None:
        # 快速路徑：一次定位所有 New 卡片。舊版每個商品都重新掃描整頁 DOM。
        cached_cards = await self._live_new_cards(page)
        for index, product in enumerate(products):
            logging.info("[%d/%d] 點擊 CU 新品商品圖取得詳細資訊", index + 1, len(products))
            await self._extract_clicked_detail(page, context, product, index, cached_cards)
            await self._download_product_image(context, product)
            # 若曾離開列表頁，DOM 已重建，才重新定位一次。
            if product.detail_extraction_method in {"clicked_popup_page"}:
                continue
            if page.url != SOURCE_URL:
                cached_cards = await self._live_new_cards(page)

    async def crawl(self) -> tuple[list[DOMProduct], str, int]:
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            owned = False
            if self.cdp_url:
                browser = await p.chromium.connect_over_cdp(self.cdp_url)
                context = browser.contexts[0] if browser.contexts else await browser.new_context()
            else:
                browser = await p.chromium.launch(headless=not self.headed)
                owned = True
                context = await browser.new_context(locale="ko-KR", timezone_id="Asia/Seoul",
                                                    viewport={"width": 1440, "height": 1100})
            page = await context.new_page()
            try:
                response = await page.goto(SOURCE_URL, wait_until="domcontentloaded",
                                           timeout=int(self.timeout * 1000))
                if response and response.status >= 400:
                    raise RuntimeError(f"CU 商品搜尋頁回傳 HTTP {response.status}")
                await page.wait_for_timeout(self.wait_ms)
                await self._click_latest(page)
                await page.wait_for_timeout(self.wait_ms)
                more_clicks = await self._load_all(page)
                html = await page.content()
                (self.raw_dir / "cu_all_products.html").write_text(html, encoding="utf-8")
                await page.screenshot(path=str(self.raw_dir / "cu_all_products.png"), full_page=True)
                # 新品名單必須直接來自瀏覽器中「可見的明確 New badge」，不可再由完整 HTML 的
                # 任意 URL/class 關鍵字推斷，否則會把一般商品大量誤判為新品。
                live_cards = await self._live_new_cards(page)
                products = []
                for index, card in enumerate(live_cards, 1):
                    card_html = await card.evaluate("el => el.outerHTML")
                    product = self._product_from_live_card_html(card_html, index)
                    if product is None:
                        continue
                    if not product.product_url:
                        live_detail = await card.evaluate(r"""el => {
                          const nodes = [el, ...el.querySelectorAll('a,button,[onclick],[data-gdidx],[data-gd-idx]')];
                          for (const n of nodes) {
                            const href = n.href || n.getAttribute('href') || '';
                            const onclick = n.getAttribute('onclick') || '';
                            const data = n.getAttribute('data-gdidx') || n.getAttribute('data-gd-idx') || '';
                            const combined = [href, onclick, data].join(' ');
                            let m = combined.match(/gdIdx(?:=|%3D|['"\s,:()]+)(\d{1,10})/i);
                            if (!m) m = combined.match(/(?:view|detail|goods|prod)[^0-9]{0,40}(\d{1,10})/i);
                            if (m) return m[1];
                          }
                          return null;
                        }""")
                        if live_detail:
                            product.product_url = urljoin(SOURCE_URL, f"/product/view.do?category=event&gdIdx={live_detail}")
                            product.source_product_id = stable_source_id(product.product_url, product.image_url, product.ordinal)
                    if product.product_url:
                        logging.debug("新品 #%d 詳細頁 URL: %s", index, product.product_url)
                    else:
                        logging.warning("新品 #%d 商品卡未解析出 gdIdx；保存卡片 HTML，且不猜測點擊", index)
                        (self.raw_dir / f"cu_new_card_{index:04d}.html").write_text(card_html, encoding="utf-8")
                    path = self.card_dir / f"cu_new_{index:04d}.png"
                    try:
                        await card.screenshot(path=str(path))
                        product.screenshot_path = path
                    except Exception as exc:
                        logging.warning("商品卡截圖失敗 #%d: %s", index, exc)
                    products.append(product)
                if not products:
                    raise RuntimeError("展開所有商品後，未找到目前可見且語意明確的 New badge")
                logging.info("嚴格 New badge 驗證後共 %d 筆新品", len(products))

                # 每個 New 商品圖都點進去，取得彈窗或詳細頁的更多商品資訊。
                await self._enrich_product_details(page, context, products)
                return products, "playwright_cdp" if self.cdp_url else "playwright", more_clicks
            finally:
                await page.close()
                if owned:
                    await context.close(); await browser.close()

    def enrich_aoai(self, products: list[DOMProduct]) -> dict[int, AOAIResult]:
        results: dict[int, AOAIResult] = {}
        if not self.aoai:
            return results
        for index, product in enumerate(products, 1):
            # 詳細頁或列表已取得名稱與價格時，不傳送圖片、不呼叫 AOAI。
            if product.name_ko and product.price_krw is not None:
                logging.debug("[%d/%d] 詳細頁資料完整，略過 Azure OpenAI", index, len(products))
                continue
            if not product.screenshot_path or not product.screenshot_path.exists():
                logging.warning("商品 #%d 名稱或價格缺失且無截圖，無法使用 AOAI fallback", index)
                continue
            logging.info("[%d/%d] 名稱或價格缺失，使用 Azure OpenAI fallback", index, len(products))
            try:
                results[index - 1] = self.aoai.analyze(product.screenshot_path)
            except Exception as exc:
                logging.exception("Azure OpenAI fallback 失敗 #%d: %s", index, exc)
        return results

    def document(self, products: list[DOMProduct], aoai: dict[int, AOAIResult], method: str,
                 more_clicks: int, started: datetime, completed: datetime) -> dict[str, Any]:
        ts = completed.isoformat(timespec="seconds")
        rows: list[dict[str, Any]] = []
        for index, p in enumerate(products):
            ai = aoai.get(index)
            # DOM 的 New badge 是新品唯一必要條件。AOAI 只在名稱或價格缺失時 fallback，
            # 不再用 AOAI 推翻已由網站 New 標誌確認的新品。

            name_ko = ai.product_name_ko if ai and ai.product_name_ko else p.name_ko
            name_zh = ai.product_name_zh_tw if ai else None
            price = ai.price_krw if ai and ai.price_krw is not None else p.price_krw
            warnings: list[str] = []
            if not ai and self.use_aoai:
                warnings.append("Azure OpenAI 未成功分析此商品，採用 DOM 資料")
            if ai and p.price_krw is not None and ai.price_krw is not None and p.price_krw != ai.price_krw:
                warnings.append(f"DOM 價格 {p.price_krw} 與 AOAI 價格 {ai.price_krw} 不一致，採 AOAI")
            if not name_ko:
                warnings.append("未取得韓文商品名稱")
            if price is None:
                warnings.append("未取得韓元價格")
            identity = p.source_product_id or hashlib.sha256(
                f"{name_ko}|{price}|{p.image_url}|{p.ordinal}".encode("utf-8")
            ).hexdigest()[:24]
            digest = hashlib.sha256(
                f"{name_ko}|{name_zh}|{price}|{p.description_ko}|{p.tags_ko}|{p.image_url}|{p.new_evidence}".encode("utf-8")
            ).hexdigest()
            amount = float(price) if price is not None else None
            rows.append({
                "product_key": f"kr_cu:{identity}",
                "source_product_id": p.source_product_id,
                "product_name": name_ko,
                "product_name_zh_tw": name_zh,
                "description": p.description_ko,
                "description_zh_tw": None,
                "category": {
                    "code": "pb", "name": "PB 상품", "name_zh_tw": "自有品牌商品",
                    "tags": p.tags_ko or []
                },
                "price": {
                    "amount": amount, "min_amount": amount, "max_amount": amount,
                    "currency": "KRW", "tax_included": None,
                    "tax_excluded_amount": None, "tax_included_amount": None,
                    "unit_text": None,
                    "raw_text": f"{price:,}원" if price is not None else p.price_raw,
                },
                "release": {
                    "release_date": None, "release_date_text": None,
                    "release_date_precision": None, "release_date_status": "unknown",
                },
                "newness": {
                    "is_new": True,
                    "method": "new_badge_image",
                    "evidence_text": "New 圖示",
                    "evidence_url": SOURCE_URL,
                    "confidence": ai.confidence if ai else 1.0,
                },
                "availability": {
                    "sale_regions": [], "excluded_regions": [],
                    "store_limitations": [], "availability_text": None,
                },
                "nutrition": {"calories_kcal": None, "calories_basis": None, "raw_text": None},
                "media": {
                    "image_url": p.image_url,
                    "image_alt": p.name_ko,
                    "local_image_path": p.local_image_path,
                    "new_badge_image_url": None,
                    "detail_image_urls": p.detail_image_urls or [],
                },
                "links": {
                    "product_url": p.product_url,
                    "listing_url": SOURCE_URL,
                    "canonical_url": p.product_url or SOURCE_URL,
                },
                "observation": {
                    "first_seen_at": ts, "last_seen_at": ts, "scraped_at": ts,
                    "content_hash": f"sha256:{digest}", "source_type": "live",
                    "archive_capture_at": None, "archive_url": None,
                },
                "extraction": {
                    "status": "success" if name_ko and price is not None else "partial",
                    "method": method + ("_plus_aoai_fallback" if ai else "_plus_clicked_detail"),
                    "name_method": "azure_openai_vision" if ai and ai.product_name_ko else "dom_text",
                    "price_method": "azure_openai_vision" if ai and ai.price_krw is not None else "dom_text",
                    "description_method": p.detail_extraction_method if p.description_ko else None,
                    "release_date_method": None,
                    "warnings": warnings + ([ai.notes] if ai and ai.notes else [])
                        + ([] if p.description_ko else ["詳細頁未取得商品描述"])
                        + ([] if p.tags_ko else ["詳細頁未取得標籤"]),
                    "error": None,
                },
            })
        return {
            "schema_version": "1.0",
            "record_type": "convenience_store_product_collection",
            "source": {
                "source_id": "kr_cu", "retailer": "CU", "country_code": "KR",
                "language": "ko-KR", "source_url": SOURCE_URL,
            },
            "crawl_scope": {
                "type": "new_badge_after_latest_sort", "category": "pb_new_products",
                "start_date": None, "end_date": None, "page_count": 1,
                "more_click_count": more_clicks,
            },
            "run": {
                "run_id": "kr_cu_" + started.strftime("%Y%m%dT%H%M%S%z"),
                "started_at": started.isoformat(timespec="seconds"),
                "completed_at": completed.isoformat(timespec="seconds"),
                "status": "success" if rows else "failed",
            },
            "count": len(rows),
            "success_count": sum(r["extraction"]["status"] == "success" for r in rows),
            "failed_count": 0 if rows else 1,
            "products": rows,
        }


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="擷取韓國 CU PB 商品中的所有 New 新品")
    p.add_argument("--output", type=Path, default=Path("korea_cu_new_products.json"))
    p.add_argument("--work-dir", type=Path, default=Path("."), help="原始 HTML、截圖及商品卡目錄")
    p.add_argument("--timeout", type=float, default=35)
    p.add_argument("--wait-ms", type=int, default=1600)
    p.add_argument("--max-more-clicks", type=int, default=100)
    p.add_argument("--headed", action="store_true")
    p.add_argument("--cdp-url", help="連接既有 Chrome，例如 http://127.0.0.1:9222")
    p.add_argument("--aoai", action="store_true",
                   help="僅在詳細頁與列表缺少名稱或價格時使用 Azure OpenAI fallback")
    p.add_argument("--aoai-min-confidence", type=float, default=0.65)
    p.add_argument("--detail-wait-ms", type=int, default=250,
                   help="點擊商品圖後等待詳細內容毫秒數，預設 250")
    p.add_argument("--save-detail-screenshots", action="store_true",
                   help="保存每筆詳細介面 PNG；預設關閉以加速")
    p.add_argument("--verbose", action="store_true")
    return p.parse_args()


async def async_main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    started = datetime.now(TZ_TAIPEI)
    try:
        spider = KoreaCUSpider(
            output_dir=args.work_dir, timeout=args.timeout, wait_ms=args.wait_ms,
            max_more_clicks=args.max_more_clicks, headed=args.headed,
            cdp_url=args.cdp_url, use_aoai=args.aoai,
            aoai_min_confidence=args.aoai_min_confidence,
            detail_wait_ms=args.detail_wait_ms,
            save_detail_screenshots=args.save_detail_screenshots,
        )
        products, method, clicks = await spider.crawl()
        aoai_results = spider.enrich_aoai(products)
        doc = spider.document(products, aoai_results, method, clicks,
                              started, datetime.now(TZ_TAIPEI))
        args.output.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        logging.info("完成：點擊更多 %d 次、DOM New %d 筆、輸出 %d 筆，檔案 %s",
                     clicks, len(products), doc["count"], args.output)
        return 0 if doc["count"] else 2
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logging.exception("KoreaCUSpider 執行失敗: %s", exc)
        return 1


def main() -> int:
    return asyncio.run(async_main())


if __name__ == "__main__":
    sys.exit(main())
