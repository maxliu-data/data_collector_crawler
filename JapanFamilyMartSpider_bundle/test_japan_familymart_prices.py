import re
from datetime import datetime, timezone
from decimal import Decimal
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup


@pytest.fixture(params=[
    "JapanFamilyMartSpider",
    "JapanFamilyMartSpider_detail_product_name",
])
def spider(request):
    module = import_module(f"JapanFamilyMartSpider_bundle.{request.param}")
    instance = module.JapanFamilyMartSpider(delay=0, jitter=0, image_dir=None)
    yield instance
    instance.session.close()


@pytest.mark.parametrize("fetch_details", [False, True])
def test_saved_page_prices_match_each_product(spider, monkeypatch, fetch_details):
    raw_dir = Path(__file__).parent / "raw_jfm"
    html = (raw_dir / "familymart_newgoods_index.html").read_text(encoding="utf-8")
    soup = BeautifulSoup(html, "html.parser")
    expected = {}
    for card in soup.select(".ly-mod-infoset3"):
        anchor = card.select_one("a.ly-mod-infoset3-link")
        raw = card.select_one(".ly-mod-infoset3-txt").get_text(strip=True)
        match = re.fullmatch(r"([0-9,.]+)円（税込([0-9,.]+)円）", raw)
        assert match is not None
        expected[anchor["href"]] = (
            Decimal(match[1].replace(",", "")),
            Decimal(match[2].replace(",", "")),
            raw,
        )
    assert len(expected) == 66

    def get_saved_page(url):
        if url.endswith("/newgoods.html"):
            return SimpleNamespace(text=html)
        product_id = Path(url).stem
        return SimpleNamespace(
            text=(raw_dir / f"product_{product_id}.html").read_text(encoding="utf-8")
        )

    monkeypatch.setattr(spider, "_get", get_saved_page)
    spider.fetch_details = fetch_details
    products, week = spider.crawl()
    assert {p.product_url for p in products} == set(expected)
    assert len(products) == len(expected)
    for product in products:
        assert (product.net_price, product.tax_price, product.price_raw) == expected[product.product_url]

    now = datetime.now(timezone.utc)
    document = spider.document(products, week, now, now)
    for row in document["products"]:
        net, tax, raw = expected[row["links"]["product_url"]]
        assert row["price"] == {
            "amount": float(tax),
            "min_amount": float(tax),
            "max_amount": float(tax),
            "currency": "JPY",
            "tax_included": True,
            "tax_excluded_amount": float(net),
            "tax_included_amount": float(tax),
            "unit_text": row["price"]["unit_text"],
            "raw_text": raw,
        }


def test_repeated_product_links_keep_their_own_card(spider):
    html = """
    <main><div>
      <article>
        <a href="/goods/bread/111.html"><img src="/111.jpg"></a>
        <a href="https://www.family.co.jp/goods/bread/111.html#detail"><h3>商品甲</h3></a>
        <p>1,000円（税込1,080円）</p><p>発売地域：関東</p><p>※甲限定</p>
        <a href="/goods/bread.html">分類</a>
      </article>
      <article>
        <a href="/goods/bread/222.html"><h3>商品乙</h3><img src="/222.jpg"></a>
        <p>200円（税込216円）</p><p>発売地域：関西</p><p>※乙限定</p>
      </article>
    </div></main>
    """
    products, _ = spider.parse_index(html)
    assert [
        (p.source_product_id, p.name, p.net_price, p.tax_price, p.sale_regions, p.store_limitations)
        for p in products
    ] == [
        ("111", "商品甲", Decimal("1000"), Decimal("1080"), ["関東"], ["※甲限定"]),
        ("222", "商品乙", Decimal("200"), Decimal("216"), ["関西"], ["※乙限定"]),
    ]


def test_missing_price_does_not_borrow_from_another_product(spider, caplog):
    html = """
    <main>
      <a href="/goods/bread/111.html"><h3>價格缺漏商品</h3></a>
      <a href="/goods/bread/222.html"><h3>正常商品</h3><p>200円（税込216円）</p></a>
      <p>発売地域：関西</p>
    </main>
    """
    products, _ = spider.parse_index(html)
    assert [(p.source_product_id, p.tax_price) for p in products] == [
        ("222", Decimal("216")),
    ]
    assert "https://www.family.co.jp/goods/bread/111.html" in caplog.text
