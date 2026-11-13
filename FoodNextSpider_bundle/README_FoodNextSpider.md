# FoodNextSpider

擷取「食力 FoodNEXT－美味食勢」最新 30 篇文章，輸出文章標題、內文與文章連結，並附加發布日期、文章 ID、抓取時間及內容雜湊。

## 安裝

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements_foodnext.txt
```

Windows PowerShell：

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements_foodnext.txt
```

## 執行

```bash
python FoodNextSpider.py
```

預設輸出 `foodnext_articles.json`。

完整範例：

```bash
python FoodNextSpider.py \
  --limit 30 \
  --output foodnext_articles.json \
  --jsonl foodnext_articles.jsonl \
  --raw-dir raw_html \
  --delay 1.5 \
  --verbose
```

python FoodNextSpider.py --limit 30  --output foodnext_articles.json  --jsonl foodnext_articles.jsonl  --raw-dir raw_html  --delay 1.5  --verbose

## 核心輸出欄位

- `title`：文章標題
- `content`：清理後文章內文
- `url`：文章連結

額外欄位：`published_date`、`article_id`、`scraped_at`、`content_hash`、`status`、`error`。

## 設計重點

- 僅接受 `/life/recipes/<分類>/paper/<文章 ID>` 的文章網址。
- 優先定位「美味食勢」區段，不混入健康營養、飲食文化等其他專欄。
- 預設最新 30 篇、請求間隔 1.5 秒。
- 對 HTTP 429、5xx 提供受控重試；單篇失敗不會中斷整批。
- 可保留原始 HTML，以便網站改版後重新解析。
- 欄位缺失時不推測，失敗紀錄會保留 URL 與錯誤原因。

## 注意事項

正式排程前請確認網站 robots.txt、使用條款與內容授權。若網站 DOM 改版，請依保存的原始 HTML 調整 `CONTENT_SELECTORS`。


# FoodNextSpider 圖片下載版

Schema 升級為 `1.2`，每篇文章新增：

```json
{
  "image_urls": ["https://.../article-image.jpg"],
  "image_paths": ["images/123456/001_article-image_xxxxxxxxxx.jpg"]
}
```

圖片預設下載到：

```text
images/<article_id>/
```

執行：
python FoodNextSpider.py --limit 30 --images-dir images  --output foodnext_articles.json  --jsonl foodnext_articles.jsonl  --raw-dir raw_html  --delay 1.5  --verbose

```powershell
python .\FoodNextSpider.py `
  --limit 30 `
  --output .\foodnext_articles.json `
  --raw-dir .\raw_html `
  --images-dir .\images `
  --verbose
```

擷取順序：正文 `<img>` 的 `data-src`、`data-original`、`data-lazy-src`、`src`、`srcset`。正文沒有圖片時才使用 `og:image` 或 `twitter:image`。
