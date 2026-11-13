# HiLifeSpider

擷取萊爾富鮮食新品頁的現有商品，輸出統一的 `convenience_store_product_collection` JSON Schema 1.0。

來源：`https://www.hilife.com.tw/page/detail-product/58/c000162`

## 安裝

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements_hilife.txt
playwright install chromium
```

Windows PowerShell：

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements_hilife.txt
playwright install chromium
```

## 執行

```bash
python HiLifeSpider.py --raw-dir raw_hilife --verbose
```

預設輸出 `hilife_new_products.json`。`--raw-dir` 會保存渲染後 HTML 與全頁截圖，正式上線前建議至少執行一次。

## 輸出必要資料

- `product_name`：產品名
- `price.amount`、`price.currency`、`price.raw_text`：價格
- `description`：產品描述，官網沒有時為 `null`
- `release.release_date`：發售日，官網沒有時為 `null`

同時保存新品證據、圖片、商品連結、第一次觀測時間、內容雜湊與解析警告。

## 新品判定

本來源屬於「顯示檔期新品，但檔期過期仍可能保留」類型。爬蟲只在商品卡找到「新品」、「新上市」或獨立 `New` 標誌時設定 `newness.is_new=true`。沒有個別新品證據的商品仍保留，但設定為 `false` 並加入警告，供後續觀察。

## 動態網頁與防護

程式預設使用 Playwright 渲染 JavaScript，並向下捲動以觸發延遲載入。Playwright 不可用時可退回 requests，但動態商品可能不完整。程式不繞過 CAPTCHA、登入、HTTP 403 或其他存取控制。

如果正式環境取得 HTTP 403：

1. 確認萊爾富 robots.txt 與使用條款。
2. 從一般瀏覽器開發者工具確認商品是否由公開 XHR/JSON API 載入。
3. 若需要授權、Cookie 或 CAPTCHA，停止自動化並向網站取得許可，不實作繞過。

## 離線解析測試

```bash
python HiLifeSpider.py --input-html saved_page.html --output test.json --verbose
```

## 定期執行

建議每週抓取一次以避免兩週內上下架商品遺漏，再每兩週彙整輸出。本程式只輸出本次現有商品，跨次的 `first_seen_at`、`last_seen_at` 歷史合併應由資料庫或上游 pipeline 處理。
