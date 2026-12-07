# HiLifeSpider 規格驅動開發文件

## 1. 目標與相容基準

依 2026-12-07 主版 `HiLifeSpider.py` 重建：由鮮食商品情報頁探索當期「期間新品」網址，擷取商品與圖片，輸出商品集合。不涵蓋 backup。**目前保留沒有個別新品標誌的商品，僅將 `is_new` 設 false 並警告**，不是只輸出 New 商品。

入口固定 `https://www.hilife.com.tw/page/product/58`；後備詳細網址 `https://www.hilife.com.tw/page/detail-product/58/c000162` 只供離線模式、來源證據／Referer 後備，不是線上找不到分類時自動跳轉的網址。

## 2. 執行環境與介面

重建環境採 Python 3.10+、requests、BeautifulSoup、urllib3、Playwright／Chromium。

```bash
python -m pip install -r requirements_hilife.txt
python -m playwright install chromium
python HiLifeSpider.py --raw-dir raw_hilife --output hilife_new_products.json
python HiLifeSpider.py --input-html raw_hilife/hilife_rendered.html --no-download-images
```

| 參數 | 型別／預設 | 行為 |
|---|---|---|
| `--output` | 路徑／`hilife_new_products.json` | 覆寫 JSON，父目錄須存在 |
| `--raw-dir` | 路徑／未指定 | 原始 HTML 與截圖 |
| `--timeout` | 秒數／30 | HTTP、導覽與等待選擇器逾時 |
| `--wait-ms` | 毫秒／2500 | 入口及詳細頁等待 |
| `--headed` | 旗標／關閉 | 顯示瀏覽器 |
| `--cdp-url` | 字串／未指定 | 連接已授權現有 Chromium |
| `--no-fallback` | 旗標／關閉 | 禁止 Playwright 失敗改 requests |
| `--input-html` | 路徑／未指定 | 解析 UTF-8 HTML，method=offline_html |
| `--image-dir` | 路徑／`images` | 圖片目錄，自動建立 |
| `--no-download-images` | 旗標／關閉 | 停用所有圖片下載 |
| `--verbose` | 旗標／關閉 | DEBUG；否則 INFO |

路徑相對工作目錄。**僅 `--input-html` 不代表完全離線**：預設仍下載圖片；離線需合用 `--no-download-images`。沒有 delay、列表模式或日期篩選參數。

## 3. 擷取與後備流程

1. 預設以 Playwright 建立 zh-TW、Asia/Taipei、1440×1200 context，或 CDP 沿用首個 context。載入入口到 domcontentloaded，等待 wait-ms。
2. 入口 403 拋出專用拒絕存取錯誤，**不可退回 requests**。入口其他 HTTP ≥400 亦報錯。
3. 在 `.product-item[data-id][data-code]` 搜尋卡片文字與圖片 alt 含「期間新品／本檔期間新品」，以 `/page/detail-product/<data-id>/<data-code>` 組 URL；找不到必須報錯，不能硬用 c000162。
4. 載入詳細頁，HTTP ≥400 為一般錯誤；等待 `.content-product > .product`，等待失敗只警告。再等 wait-ms、最多捲底 12 次，每次 600ms，高度不變停止。
5. 關頁前以瀏覽器內 fetch、`credentials=include, cache=no-cache` 下載圖片，將 Base64 bytes 傳回程式。不是商品元素截圖。
6. raw 檔為 `hilife_landing.html/.png`、`hilife_rendered.html`、`hilife_page.png`；requests 後備為 `hilife_response.html`。
7. 缺 Playwright 或一般瀏覽器例外，若未停用後備，警告後 requests GET **入口頁**，不再做期間新品探索。詳細頁 403 目前屬一般例外，與入口 403 的專用處理不同。
8. 後備 requests GET 對 429/500/502/503/504 重試總額 3、退避係數 1、遵守 Retry-After；重試後 HTTP 錯誤拋出。編碼用 apparent_encoding 或 UTF-8。
9. 解析零筆即整體失敗；有商品則補下載尚無本機路徑的圖片並寫 JSON。自行建立的瀏覽器須釋放；外部 CDP 只關本程式頁面。

## 4. 解析規則

優先完整選取 `.content-product > .product`；存在時直接逐卡解析。否則找 `.product-item/.product-card/.product_list li/.product-list li/.products li/.item/article/.card`，需文字 4～3000 字元、有圖片及可辨識價格；去重節點並剔除外層容器。

價格僅接受有「售價／原價／特價／價格」、NT$/NTD/$ 或尾「元」的片段，取首個，Decimal 去千分位；不得把裸熱量／日期當價格。名稱依 `.product-name/.product_name/.name/.title/h2/h3/h4` → 圖 alt → 連結 title；排除新品、NEW、詳細介紹、了解更多、更多、回上一頁、商品介紹。缺名稱／價格不收錄。

描述依 `.product-description/.product_desc/.description/.desc/.content/p`；若與名稱或價格相同，或含價格且總長小於 30，設 null。日期匹配上市／發售／販售／開賣日期語境，支援 2～4 位年、點斜線連字號或年月日；年小於 1911 加 1911，無效日期保留原文但設日期 null。

新品成立條件任一：卡片全文含「新品／新上市」、new/badge類別文字含獨立New，或圖片alt/title/class/src含new。否則保留商品且confidence=0；證據依序取「新品」、「新上市」、badge文字、存在New圖片時的「New 圖示」，皆無才為null，因此is_new=false仍可能保留非New的badge文字。圖片取data-src→data-original→src；所有相對URL以origin解析，保留query、移除fragment與尾斜線。

來源 ID 僅取商品連結 `/product/` 或 `/detail-product/` 最後路徑。去重鍵為 ID → 商品 URL → `name|Decimal價格|image_url或空字串`，保留首筆。缺描述、日期、獨立商品連結或 New 各自加 warnings。

## 5. 圖片

瀏覽器下載對相同 URL 只做一次；要求若有 MIME 必須 image/*、bytes 非空，以 `.part` 寫入再改名。記錄 URL→本機路徑。此階段失敗先寫日誌；後續 requests 仍可補抓。

requests 只處理沒有 local_image_path 的商品，Referer 為探索詳細頁或後備詳細網址，同樣檢查 MIME、非空並清理 `.part`。失敗加入商品 warnings，不中斷。

檔名 stem 為清理後 ID，否則圖片 URL SHA-256 前 12 位；MIME 決定 jpg/png/webp/gif/avif/svg，後備取 URL 的允許副檔名，最後 jpg。本機路徑以 POSIX 文字寫入，欄位名稱為 **`media.local_image_path`**。

## 6. JSON 輸出契約

UTF-8、非 ASCII 原樣、縮排 2。頂層完整鍵：

| 欄位 | 值 |
|---|---|
| `schema_version/record_type` | `"1.0"`／`"convenience_store_product_collection"` |
| `source` | `{source_id:"tw_hilife", retailer:"Hi-Life", country_code:"TW", language:"zh-TW", source_url:入口}` |
| `crawl_scope` | `{type:"current_page", category:"new_products", start_date:null, end_date:null, page_count:1}` |
| `run` | `run_id="tw_hilife_"+開始時間(%Y%m%dT%H%M%S%z), started_at, completed_at, status` |
| `count/success_count/failed_count/products` | 商品數／商品數／0／商品陣列；空陣列序列化為 failed、failed_count=1，但 CLI 在寫檔前拒絕零筆 |

商品完整欄位：

| 欄位 | 契約 |
|---|---|
| `product_key/source_product_id` | `tw_hilife:<ID或後備hash前24位>`／ID或null |
| `product_name/product_name_zh_tw` | 相同名稱 |
| `description/description_zh_tw` | 相同描述或null |
| `category` | `code/name/name_zh_tw` 均 null |
| `price` | `amount/min_amount/max_amount` 同數值；currency=TWD；`tax_included/tax_excluded_amount/tax_included_amount/unit_text=null`；`raw_text` 價格原文 |
| `release` | `release_date` ISO 日期或null、`release_date_text` 原文或null、`release_date_precision="day"` 或null、`release_date_status="official"` 或unknown |
| `newness` | `is_new` 布林；`method="new_badge_dom"` 或unknown；`evidence_text` 證據或null、`evidence_url=詳細頁或後備網址`、`confidence=1.0` 或0.0 |
| `availability` | `sale_regions/excluded_regions/store_limitations=[]`，`availability_text=null` |
| `nutrition` | `calories_kcal/calories_basis/raw_text=null` |
| `media` | `image_url`、`image_alt=名稱`、`local_image_path`、`new_badge_image_url=null` |
| `links` | `product_url` 或null、`listing_url=詳細頁或後備網址`、`canonical_url=商品URL或listing_url` |
| `observation` | `first_seen_at/last_seen_at/scraped_at=本次完成時間`，`content_hash`，`source_type="live", archive_capture_at=null, archive_url=null` |
| `extraction` | `status="success", method=playwright/requests/offline_html`；`name_method="dom_text_or_image_alt", price_method="dom_text"`；`description_method/release_date_method` 有值時dom_text否則null；`warnings` 字串陣列、`error=null` |

即使 CDP，method 仍為 playwright；即使離線，source_type 仍為 live，屬現行相容值。時間台北 ISO 8601 秒精度；無跨執行觀測歷史。

後備 key 的 hash 為 `SHA256(name|Decimal價格|image_url或空字串)` 前24位；內容 hash 為 `SHA256(name|str(Decimal價格)|description或空字串|release_date或空字串|image_url或空字串)` 加 `sha256:`。

## 7. 錯誤與驗收

主流程成功 0、例外 1、中斷 130；CLI 解析錯誤 2。建構時目錄建立錯誤位於主 try 外，可能直接拋出。圖片失敗或無 New 不改商品 success。不要把 requests 後備視為存取控制繞過；不得破解驗證，連線前確認條款與授權。

| 編號 | 情境 | 預期 |
|---|---|---|
| HL-01 | 期間新品 data-code 改變 | 使用卡片 data-id/code，非硬編碼舊網址 |
| HL-02 | 入口 HTTP 403 | 不做 requests 後備，整體失敗 |
| HL-03 | 卡片無 New，但有名稱價格 | 保留，is_new=false、confidence=0、警告 |
| HL-04 | 卡片只有 250 kcal／日期，沒有價格語境 | 不誤當價格，不收商品 |
| HL-05 | 民國日期有效／無效日期 | 正確換算／保留原文與 null 日期 |
| HL-06 | 瀏覽器圖片下載失敗、requests 成功 | 路徑來自後備下載，商品仍成功 |
| HL-07 | input-html 加 no-download-images | 不連線；輸出 method=offline_html，source_type=live |
| HL-08 | 圖片為 HTML 或零 bytes | 清理暫存、保留商品及警告 |

先實作 `parse_price/parse_release_date/parse/to_document`，再串接來源探索、兩階段下載與 CLI；使用合成 DOM、mock browser／Session 與固定時鐘驗收。本表是重建測試規劃，不代表現有測試覆蓋。
