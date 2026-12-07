# Taiwan7ElevenSpider 規格驅動開發文件

## 1. 目標與基準

重建 `Taiwan7ElevenSpider.py`，擷取 `https://www.7-11.com.tw/freshfoods/hot.aspx` 的鮮食新品及商品圖片。基準為 2026-12-07 主版，不含 backup。**目前以鮮食新品頁本身判定新品，不要求每張卡片有「新上市」圖示**；這優先於舊 README 與模組開頭的描述。

相容性涵蓋 CLI、解析結果、去重、圖片儲存、輸出欄位與錯誤邊界；不要求相同內部類別。未知描述、地區或日期不可自行補造。

## 2. 執行介面

重建環境建議 Python 3.10+，依賴 requests、BeautifulSoup、urllib3、Playwright。於本目錄執行：

```bash
python -m pip install -r requirements_taiwan_7eleven.txt
python -m playwright install chromium
python Taiwan7ElevenSpider.py --raw-dir raw_html --output taiwan_7eleven_new_products.json
```

| 參數 | 型別／預設 | 行為 |
|---|---|---|
| `--output` | 路徑／`taiwan_7eleven_new_products.json` | 覆寫集合；父目錄須存在 |
| `--raw-dir` | 路徑／未指定 | 原始、渲染 HTML 與截圖，自動建立 |
| `--image-dir` | 路徑／`images/taiwan_7eleven` | 商品圖，自動建立；無停用下載旗標 |
| `--timeout` | 秒數／25 | HTTP／瀏覽器導覽逾時 |
| `--delay` | 秒數／0.5 | 圖片處理後等待；大於 0 時加 0～min(delay,0.25) 抖動 |
| `--playwright` | 旗標／關閉 | 直接使用 Chromium |
| `--headed` | 旗標／關閉 | 顯示 Chromium，且自動啟用 Playwright |
| `--cdp-url` | 字串／未指定 | 連接使用者已授權的現有 Chromium |
| `--verbose` | 旗標／關閉 | DEBUG；否則 INFO |

相對路徑以工作目錄為準。參數未額外驗證正負值，不能宣稱有完整的數值防呆。

## 3. 擷取狀態機

1. 預設 requests GET；若指定任一瀏覽器參數則直接使用 Playwright。**只有 requests 成功但解析為零筆**才自動改用 Playwright；HTTP 例外不走此後備分支。
2. requests 使用 GET 重試總額 3、退避係數 1，針對 429/500/502/503/504，尊重 Retry-After。重試後 429 明確報錯，其他 HTTP 錯誤拋出；編碼缺少或 ISO-8859-1 時推測編碼或 UTF-8。
3. 瀏覽器使用 zh-TW、Asia/Taipei、1440×1100，自建時預設無頭；CDP 優先沿用第一個 context。導覽到 domcontentloaded，HTTP ≥400 失敗，等待 1800ms。
4. 最多向底部捲動 15 次，每次 350ms；頁高不變即停止。期間收集成功 `image/*` response 的原始 bytes，不使用元素截圖替代商品圖片。
5. 圖片快取別名為完整正規化 URL、`path:<路徑>`、`path-lower:<小寫路徑>`，不使用 basename。等待所有圖片讀取 task，並把 DOM `currentSrc/src` 別名連至既有快取。
6. 保存 `taiwan_7eleven_response.html` 或 `taiwan_7eleven_rendered.html` 與 `taiwan_7eleven_page.png`。最後關閉自己建立的 page；僅自建 browser/context 才關閉它們。
7. 再次零筆則失敗、不寫空成功集合；有商品則下載圖並序列化。

## 4. 商品解析及去重

價格須符合數字（可含千分位與小數）後接「元」，可附 `/個、份、杯、盒、包`。由價格文字向上最多 14 層尋找同時含圖片、價格、名稱訊號且總文字少於 4000 字元的最小完整卡片；另補 `.product-item/.product_item/.product-list > li/.product_list > li/.freshfood-list > li/.food-list > li/.item/.card/article`。依節點去重，移除包含其他候選的外容器。

名稱訊號與擷取優先序為 `.product-name/.product_name/.name/.title/.item-name/.prod-name/h2/h3/h4`，再 img alt/title，最後逐行中文文字；排除純價格、「新上市、鮮食新品、區域販售、了解更多、更多」。候選訊號亦可由移除價格、熱量、區域販售後至少兩字且含中文的殘餘文字成立。不可把價格內層當完整商品卡。

| 資料 | 規則 |
|---|---|
| 價格 | 第一個符合價格，Decimal 去千分位；無價格／名稱則略過 |
| 描述 | `.product-description/.product_desc/.description/.desc/.intro/.content/.txt` 中至少 8 字元，排除名稱、價格、熱量、噪音；後備逐行至少 12 字元且非價格／熱量 |
| 圖片 | 先找 img[data-src]、img[data-original]、img[src]；取 data-src → data-original → src |
| 商品連結 | 卡片第一個 a[href]；必要時 title 補名稱 |
| 熱量 | `熱量[:：]數值 kcal[/單位]`，保存數值、單位及原文 |
| 地區 | 出現「區域販售」僅記限制與警告，不能產生地區名單 |
| 發售日 | 永遠未知，不從抓取時間推定 |

圖片與連結的相對 URL 必須以完整來源文件網址解析，例如 `19_star/images/x.png` 應落在 `/freshfoods/19_star/images/x.png`。正規化主機／協定小寫、移除 fragment 和尾斜線，保留 query。

官方 ID 依商品 URL、圖片 URL 順序，匹配 query 的 id/pid/productid/sn/no（不分大小寫）或最後路徑至少五個英數底線連字號。去重鍵依序為 ID、商品 URL、`SHA256(name|Decimal價格|image_url)`，保留首筆。

## 5. 圖片儲存契約

優先瀏覽器快取；瀏覽器模式快取未命中必須警告，**不再獨立 requests 抓圖**。純 requests 模式帶來源 Referer 與圖片 Accept，須成功 HTTP、`image/*` 及可辨識副檔名。

支援 jpeg/png/webp/gif/bmp/avif，副檔名優先 MIME 再 URL。檔名為清理後 ID 或名稱（最多 80 字元）加 `_` 與圖片 URL（無則名稱）的 SHA-256 前 10 位。已存在且非空的目標檔沿用；目前取得快取／HTTP 內容後才做存在檢查，不代表完全不發請求。

先寫 `.part`，不得為零位元組，完成後改名；失敗移除暫存檔、加入商品 warnings，繼續下一筆。`image_local_path` 能相對工作目錄時採相對路徑，使用 POSIX 分隔符。圖片失敗不把商品變成 failed。

## 6. JSON 契約

UTF-8、保留非 ASCII、縮排 2。頂層完整欄位：

| 欄位 | 值／型別 |
|---|---|
| `schema_version`、`record_type` | `"1.0"`、`"convenience_store_product_collection"` |
| `source` | `{source_id:"tw_7eleven", retailer:"7-ELEVEN Taiwan", country_code:"TW", language:"zh-TW", source_url:來源}` |
| `crawl_scope` | `{type:"new_product_page", category:"fresh_food_new_products", start_date:null, end_date:null, page_count:1}` |
| `run` | `run_id/started_at/completed_at/status`；ID 為 `tw_7eleven_` 加開始時間 `%Y%m%dT%H%M%S%z` |
| `count/success_count/failed_count/products` | 商品數／商品數／0／商品陣列；直接呼叫序列化空陣列時 failed_count=1、run.status=failed，但 CLI 禁止此路徑 |

商品每筆必須含下列所有鍵；可缺資料使用 `null`，集合使用空陣列：

| 欄位 | 契約 |
|---|---|
| `product_key/source_product_id` | `tw_7eleven:<ID或後備hash前24位>`／來源 ID 或 null |
| `product_name/product_name_zh_tw` | 同一名稱字串 |
| `description/description_zh_tw` | 同一描述或 null |
| `category` | `{code:"fresh_food", name:"鮮食新品", name_zh_tw:"鮮食新品"}` |
| `price` | `amount/min_amount/max_amount` 同數值；currency=TWD；`tax_included/tax_excluded_amount/tax_included_amount=null`；`unit_text` 為價格單位，`raw_text` 為價格原文 |
| `release` | `release_date/release_date_text/release_date_precision=null`，`release_date_status="unknown"` |
| `newness` | `is_new=true, method="new_product_page", evidence_text="鮮食新品頁", evidence_url=來源, confidence=1.0` |
| `availability` | `sale_regions/excluded_regions=[]`；`store_limitations` 為 `["區域販售"]` 或 []；`availability_text` 為該文字或 null |
| `nutrition` | `calories_kcal` 數值或 null、`calories_basis` 單位或 null、`raw_text` 熱量原文或 null |
| `media` | `image_url/image_alt/image_local_path/new_badge_image_url`；alt 缺失補商品名、badge 永遠 null |
| `links` | `product_url/listing_url/canonical_url`；listing=來源，canonical=商品 URL 或來源 |
| `observation` | `first_seen_at/last_seen_at/scraped_at` 都是本次完成時間；`content_hash`；`source_type="live", archive_capture_at=null, archive_url=null` |
| `extraction` | `status="success"`、`method` 為 requests/playwright/playwright_cdp；`name_method="dom_text_or_image_alt", price_method="dom_text"`；有描述時 `description_method="dom_text"` 否則 null；`release_date_method=null, warnings=字串陣列, error=null` |

時間採台北 ISO 8601 秒精度。後備 ID hash 與去重後備 hash 使用相同 `name|amount|image_url`。內容 hash 為 `SHA256(name|amount|description|calories|image_url)` 加 `sha256:`；採 Python 插值表示，缺值是 `None` 字串、Decimal 保留原表示，不是 JSON 序列化。沒有跨執行保存 first_seen 的資料庫。

## 7. 錯誤與安全界線

必要頁面錯誤或無商品、輸出失敗退出 1；成功輸出退出 0，即使圖片失敗；中斷 130，CLI 型別錯誤 2。缺描述、僅區域標示與圖片問題保留商品並記 warnings。不得自行實作 CAPTCHA、登入或存取控制繞過；CDP 僅可使用已授權工作階段。

## 8. 驗收及重建順序

| 編號 | 合成情境 | 必須符合 |
|---|---|---|
| TW7-01 | 外卡有名圖價，內層只有價圖 | 產生完整商品，不以價格當名稱 |
| TW7-02 | 沒有新上市圖示、但符合來源卡片格式 | 仍納入且 is_new=true |
| TW7-03 | requests 空解析，瀏覽器有商品；另測 requests 403 | 前者改瀏覽器，後者直接失敗 |
| TW7-04 | 相對圖片路徑與不同 host/query/大小寫的快取路徑 | 文件基準 URL 正確，命中路徑別名 |
| TW7-05 | 瀏覽器快取未命中 | 不呼叫 requests 圖片下載，保留商品警告 |
| TW7-06 | 價格 1,200.5 元/盒、熱量 250 kcal/盒 | 金額 1200.5、熱量 250、單位盒 |
| TW7-07 | 圖片空內容、已有非空檔、重複官方 ID | 暫存清理、沿用既有檔、只保留首筆商品 |
| TW7-08 | 僅有區域販售無日期 | 地區陣列空、日期 null，不補造資訊 |

先實作 `_candidate_cards/parse`、URL 與 hash，再實作 fetch／快取、圖片保存、`document` 與 CLI。以固定時鐘、合成 HTML、mock response 驗收；以上為規格案例，不表示已有自動測試。後續網站調整需同步修訂本文件。
