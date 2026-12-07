# TaiwanFamilyMartSpider 規格驅動開發文件

## 1. 目標與相容範圍

重建主版 `TaiwanFamilyMartSpider.py`，從台灣全家「最夯新品」頁只擷取 `classList0`「美味鮮食」，逐筆開啟 more 取得完整描述並下載商品圖。基準為 2026-12-07，不包含 backup，不擴充其他分類。

入口 `https://www.family.com.tw/Marketing/zh/FreshFood/Product`；來源／分類網址為入口加 `#classList0`。新品依此分類所在新品頁認定，不需逐卡 New 標誌。重建須保留目前的欄位與錯誤行為，而非把每筆都當作成功取得完整描述。

## 2. 執行環境與 CLI

使用 Python 3.10+、BeautifulSoup、Playwright／Chromium：

```bash
python -m pip install -r requirements_taiwan_familymart.txt
python -m playwright install chromium
python TaiwanFamilyMartSpider.py --raw-dir raw_tfm --image-dir images --output taiwan_familymart_new_products.json
```

| 參數 | 型別／預設 | 說明 |
|---|---|---|
| `--output` | 路徑／`taiwan_familymart_new_products.json` | UTF-8 JSON；父目錄須存在 |
| `--raw-dir` | 路徑／未指定 | HTML、截圖、詳細資料 JSON |
| `--image-dir` | 路徑／`images` | 圖片；無停用下載旗標 |
| `--timeout` | 秒數／35 | 導覽、點擊、圖片請求逾時 |
| `--wait-ms` | 毫秒／1200 | 頁面與分類切換等待 |
| `--headed` | 旗標／關閉 | 顯示瀏覽器 |
| `--cdp-url` | 字串／未指定 | 使用已授權現有 Chromium context |
| `--verbose` | 旗標／關閉 | DEBUG；否則 INFO |

相對路徑基於工作目錄；raw/image 目錄自動建立。沒有 `--list-only`、requests 後備或自動 HTTP 重試。

## 3. 瀏覽器與卡片流程

1. 自建 Chromium 預設無頭，context 為 zh-TW、Asia/Taipei、1440×1100；CDP 沿用第一個 context。載入入口到 domcontentloaded，HTTP ≥400 失敗，等待 wait-ms。
2. 找 `a[href="#classList0"]`，其次精確文字「美味鮮食」；點擊失敗或找不到時以 location.hash 切換。等待 wait-ms，捲到底，再等 350ms。
3. 保存 `familymart_classList0.html` 及 `.png`，解析分類。範圍優先 `#classList0`，否則 main/body/整份 HTML。
4. 由價格文字向上最多 12 層尋找有圖、價、文字少於 5000 的卡片；須有名稱元素、非噪音 alt 或文字長度大於 10 的訊號。另補 `.product-item/.product_item/.product-list > li/.product_list > li/.productBox/.product-box/.item/.card/article`；去除重複節點與外層容器。
5. 解析完按商品名定位即時 DOM，逐筆開啟 more；完成後去重、下載圖。visited category 為 1，非商品頁數。
6. finally 關閉自己建立的 page；僅自建的 browser/context 一併關閉，不關閉外部 CDP 瀏覽器。

## 4. 欄位與完整描述解析

價格正規式允許「原價／售價／特價」、`$`、千分位、小數與可選「元」，取卡片第一個數值並轉 Decimal。**此模式容許無價格語境的數字**，是既有相容限制，不應宣稱已全面排除日期或編號。

名稱依 `.product-name/.product_name/.name/.title/.item-title/.product-title/h2/h3/h4`，再 img alt/title，最後非價格、至少兩字文字行。排除 more、Share、美味鮮食、FamiCollection、發燒新品、最夯新品。沒有名稱／價格則略過。

描述先讀 `.product-description/.product_desc/.description/.desc/.intro/.content/.txt/p` 中至少八字、非名稱／價格／噪音的文字，再逐行後備；暫記 `description_method="card_preview"`。圖片取第一個匹配 img[data-src], img[data-original], img[src]，值以 lazy 屬性優先；連結取第一個 a[href]。相對 URL 以網站 origin 解析，保留 query、去 fragment 與尾斜線。

日期僅取「上市／販售／發售／開賣」日期語境中的 2～4 位年及月日；年份小於 1911 加 1911，無效日期保留原文但日期為 null。限制文字逐行收含「限店販售、限量、限定、部分店舖」者去重。來源 ID 依 URL、圖片 URL 的 id/pid/productid/productId/code/sn 或至少六字元尾路徑取得。

### more 狀態機

先精確、再部分名稱定位；找最近含 more 連結／按鈕或 more 類別的祖先。按鈕可為 more 文字、`#detailModal` href/data-target/data-bs-target 或 more class。點擊後等待 min(wait-ms,500)：

| 情境 | 內容根節點及方法 |
|---|---|
| 新分頁 | 最新 context page，等 domcontentloaded；`clicked_more_popup_page` |
| 同網址有可見 modal | `#detailModal/.modal/[role=dialog]/.fancybox-container/.mfp-wrap/.popup/.layer/.product-detail/.product_detail`；`clicked_more_modal` |
| 其他 | 第一個 main/#contents/.contents/body；`clicked_more_same_page` |

從 inner_text 逐行清理，移除重複行、商品名、純價格、more/close/share/關閉/返回/商品詳細，再以單一空白連接。非空結果取代預覽，移除原缺描述警告；空結果保留預覽並警告。保存 `familymart_detail_0001.json`，含 `product_name/price/description/description_method`。

返回時關閉新分頁、導覽回原頁，或點 modal 關閉按鈕，失敗按 Escape。找不到卡片／more、點擊失敗記 warnings 並保留預覽；取得內容或返回過程未被局部捕捉的例外可能中止整體。無 modal 時的整頁根後備可能混入其他文字，屬既有風險。

## 5. 去重與圖片

去重依來源 ID → 商品 URL → `SHA256(name|Decimal價格|image_url)`，保留首筆分類。圖片以 context.request GET，Referer 為不含 fragment 的入口、timeout 轉毫秒。要求 HTTP 成功、非空 body；有 Content-Type 時須為 image/*。

檔名為清理後來源 ID，無 ID 則圖片 URL 的 SHA-256 前 24 位。副檔名優先 URL 的 jpg/jpeg/png/webp/gif/avif，其次 MIME，最後 jpg。檔案不存在或內容不同才覆寫，**沒有 `.part` 原子寫入**。下載失敗只加 warnings。**JSON 不輸出本機圖片路徑欄位**，不可因有下載功能而新增它。

## 6. JSON 契約

UTF-8、ensure_ascii=false、縮排 2；日期 `YYYY-MM-DD`、時間為台北 ISO 8601 秒精度。

| 頂層欄位 | 契約 |
|---|---|
| `schema_version/record_type` | `"1.0"`／`"convenience_store_product_collection"` |
| `source` | `source_id="tw_familymart", retailer="FamilyMart Taiwan", country_code="TW", language="zh-TW", source_url=分類網址` |
| `crawl_scope` | `type="new_product_tabs", category="fresh_food_new_products", start_date=null, end_date=null, page_count=1, category_count=1, categories=[{anchor:"classList0",name:"美味鮮食",code:"fresh_food"}]` |
| `run` | `run_id="tw_familymart_"+開始時間(%Y%m%dT%H%M%S%z), started_at, completed_at, status="success"` |
| `count/success_count/failed_count/products` | 商品數／商品數／0／商品陣列 |

商品完整形狀：

| 欄位 | 契約 |
|---|---|
| `product_key/source_product_id` | `tw_familymart:<ID或後備hash前24位>`／ID或null |
| `product_name/product_name_zh_tw` | 同一名稱 |
| `description/description_zh_tw` | 同一描述或 null |
| `category` | `{code:"fresh_food", name:"美味鮮食", name_zh_tw:"美味鮮食"}` |
| `price` | `amount/min_amount/max_amount` 同數值，`currency="TWD"`；`tax_included/tax_excluded_amount/tax_included_amount/unit_text=null`；`raw_text` 原文 |
| `release` | `release_date/release_date_text` 日期／原文或null；`release_date_precision="day"` 有效時否則null；`release_date_status="official"` 有效時否則unknown |
| `newness` | `is_new=true, method="new_product_page", evidence_text="最夯新品頁", evidence_url=分類網址, confidence=1.0` |
| `availability` | `sale_regions/excluded_regions=[]`，`store_limitations=限制文字陣列`，`availability_text` 以「；」連接或null |
| `nutrition` | `calories_kcal/calories_basis/raw_text` 均 null |
| `media` | `image_url` 或null、`image_alt`（缺則名稱）、`new_badge_image_url=null`；無本機路徑 |
| `links` | `product_url` 或null、`listing_url=分類網址`、`canonical_url=商品URL或分類網址` |
| `observation` | `first_seen_at/last_seen_at/scraped_at` 都為完成時間；`content_hash`；`source_type="live", archive_capture_at=null, archive_url=null` |
| `extraction` | `status="success", method="playwright"` 或 playwright_cdp；`name_method="dom_text_or_image_alt", price_method="dom_text", description_method=預覽或點擊方法或null, release_date_method="dom_text"` 有效日期時否則null；`warnings` 字串陣列、`error=null` |

內容雜湊為 `SHA256(category_code|name|Decimal價格|description|release_date|image_url)` 加 `sha256:`。後備 ID 使用去重的相同三欄 hash 前 24 位。雜湊中的缺值採 Python `None` 表示，不是 JSON null。重跑會重設 first_seen。

## 7. 失敗及驗收

零商品時 CLI 退出 1、不寫集合；直接呼叫 document 空陣列會得到 run.status=failed、failed_count=1。一般成功退出 0、未捕捉流程例外退出 1、中斷 130、argparse 格式錯誤 2。圖片及可恢復描述問題不增加 failed_count。來源授權、robots.txt 與存取限制須事前確認。

| 編號 | 情境 | 預期 |
|---|---|---|
| TFM-01 | 其他分類也有商品 | 只讀 classList0；分類不混入 |
| TFM-02 | 卡片預覽短，modal 內文完整 | 描述取完整內容，method=clicked_more_modal |
| TFM-03 | more 開新分頁／同分頁導覽 | 正確擷取並關閉或返回；不破壞分類頁 |
| TFM-04 | 無 more 或點擊失敗 | 保留 card_preview，記 warnings，不假稱完整 |
| TFM-05 | 民國日期與不存在日期 | 民國轉西元；無效日期保留原文且日期 null |
| TFM-06 | 相同官方 ID 出現兩次 | 保留首筆；圖片 JSON 仍不含本機路徑 |
| TFM-07 | 圖片 HTTP 失敗或非圖片 | 商品保留、警告、整體可退出 0 |

先做 `parse_category`、`_clean_full_description` 與 `document` 純資料驗收，再模擬 `_click_more_for_product`、`crawl` 與圖片請求；固定時鐘及 HTML，不依賴即時商品數。這些案例是重建驗收規劃，非既有測試成果。
