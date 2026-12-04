# JapanFamilyMartProductNewsSpider

抓取日本全家指定年月的「商品」新聞稿，解析所有「【商品詳細】」商品，輸出 JSON 並下載商品圖片。

## 安裝

    python -m pip install -r requirements.txt
    python -m playwright install chromium

## 執行

預設抓取日本時間當月：

    python JapanFamilyMartProductNewsSpider.py

指定 2026 年 11 月：

    python JapanFamilyMartProductNewsSpider.py --year 2026 --month 11

顯示瀏覽器以便除錯：

    python JapanFamilyMartProductNewsSpider.py --year 2026 --month 11 --headed --log-level DEBUG

預設輸出：
- `familymart_product_news.json`
- `images/`

可用 `--output` 與 `--images-dir` 更改路徑。
