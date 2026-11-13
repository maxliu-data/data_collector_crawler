# DailyViewSpider

擷取「網路溫度計 DailyView－每日調查－美食」過去一年文章，而不是固定頁數。爬蟲會持續翻頁，直到列表中最舊文章早於開始日期。

## 安裝

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements_dailyview.txt
```

## 執行

```bash
python DailyViewSpider.py
```

預設以台北當日為結束日期，往前回溯 12 個月，輸出 `dailyview_food_articles.json`。

固定完整日期範圍：

```bash
python DailyViewSpider.py \
  --start-date 2025-10-29 \
  --end-date 2026-10-29 \
  --output dailyview_food_articles.json \
  --jsonl dailyview_food_articles.jsonl \
  --raw-dir raw_html \
  --verbose
```
python DailyViewSpider.py --start-date 2026-09-29  --end-date 2026-10-29  --output dailyview_food_articles.json  --jsonl dailyview_food_articles.jsonl  --raw-dir raw_html  --verbose
## 輸出欄位

必要欄位：

- `title`
- `content`
- `url`

附加欄位：`published_date`、`author`、`article_id`、`scraped_at`、`content_hash`、`status`、`error`。

## 設計重點

- 僅擷取 `https://dailyview.tw/daily/<數字 ID>`。
- 依文章日期停止翻頁，可涵蓋完整一年，不依賴固定頁數。
- 優先使用頁面的「下一頁」連結，找不到時退回 `?page=N`。
- 單篇失敗不會停止整批，錯誤會寫入輸出。
- 支援 HTTP 重試、限速、JSON、JSONL 與原始 HTML 保存。
- 預設不猜測缺失日期或內文。

## 合規提醒

DailyView 文章頁明示調查結果圖文未經授權不得轉載、改寫。正式環境請先確認授權用途；若提供給外部使用者，建議只顯示標題、摘要片段、日期與原文連結，不公開重製全文。
