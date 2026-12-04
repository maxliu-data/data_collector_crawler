# JapanLawsonProductNewsSpider

## 安裝

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
```

## 執行

```bash
python JapanLawsonProductNewsSpider.py --year 2026 --month 12
```

預設輸出：
- `lawson_product_news.json`
- `images/`

診斷執行（只抓前 2 篇並顯示瀏覽器）：

```bash
python JapanLawsonProductNewsSpider.py --year 2026 --month 12 --limit 2 --headed --log-level DEBUG
```
