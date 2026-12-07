# Japan7ElevenSpider 規格驅動開發文件

## 1. 目的與基準

依 2026-12-07 主版 `Japan7ElevenSpider.py` 重建日本 7-ELEVEN 今週新品爬蟲：探索官方地區與各地全部分頁、跨地區合併商品、逐筆補詳細頁描述／營養／過敏原、下載商品圖。排除 backup 與升級工具。

入口 `https://www.sej.co.jp/products/a/thisweek/`。本程式抓每週新品列表，**不是商品新聞稿**；不需瀏覽器，不提供 `--list-only`。下述規則是既有相容要求，不能用名稱模糊合併或自動翻譯取代。

## 2. 執行介面

Python 3.10+ 作為重建環境，依賴 requests、BeautifulSoup、urllib3：

```bash
python -m pip install -r requirements_japan_7eleven.txt
python Japan7ElevenSpider.py --raw-dir raw_sej --image-dir japan_7eleven_images --output japan_7eleven_new_products.json
```

| 參數 | 型別／預設 | 契約 |
|---|---|---|
| `--output` | 路徑／`japan_7eleven_new_products.json` | 覆寫 JSON，父目錄需存在 |
| `--raw-dir` | 路徑／未指定 | 入口、各頁、詳細頁原始 HTML |
| `--image-dir` | 路徑／`japan_7eleven_images` | 圖片目錄 |
| `--no-download-images` | 旗標／關閉 | 不下載圖，但仍抓詳細頁 |
| `--timeout` | 秒數／25 | 單次 HTTP 逾時 |
| `--delay` | 秒數／0.6 | 頁面／地區／商品之間間隔，加 0～0.3 秒抖動 |
| `--max-pages-per-area` | 整數／100 | 建構時至少設為 1 |
| `--verbose` | 旗標／關閉 | DEBUG；否則 INFO |

相對路徑從工作目錄計算，raw/image 自動建立。GET 重試總額3、退避係數1、狀態429/500/502/503/504、遵守 Retry-After；重試後 HTTP 錯誤失敗。缺編碼或 ISO-8859-1 時推測編碼或 UTF-8。

## 3. 地區探索與分頁

1. 入口掃描 `/products/a/thisweek/area/<代碼>` 連結，限定 www.sej.co.jp，網址去重。依官方順序 hokkaido、tohoku、kanto、koshinetsu、hokuriku、tokai、kinki、chugoku、shikoku、kyushu、okinawa 排序，未知代碼放後面；沒有地區即失敗。
2. 顯示名稱依序對應北海道、東北、関東、甲信越、北陸、東海、近畿、中国、四国、九州、沖縄。未知代碼以清理連結文字或代碼為名稱。
3. 每地區採 BFS 佇列，canonical URL 保留 query、去 fragment 與尾斜線、小寫主機／協定。初始與分頁 URL 不重複造訪。
4. 分頁候選為數字標籤、次へ／次／NEXT／Next／>／»、rel 含 next 或 aria-label 含次，且 path 含目前地區路徑；相對連結以目前頁解析。
5. 繼續直到佇列空。達上限仍有佇列必須報錯，不把截斷結果當完整成功。當頁零商品不立即停止分頁，所有地區都沒有觀測才失敗。
6. 保存 `sej_thisweek_index.html`、`area_<地區序號兩位>_<代碼>_page_<頁序號三位>.html`。記錄所有實際地區頁 URL；page_count 不含入口及詳細頁。

目前分頁檢查依 path 而非完整 origin，這是既有邊界；重建若增加來源白名單，應另外標示行為變更。

## 4. 列表商品、去重與詳細頁

卡片選擇器 `.itemBox/.product-item/.productItem/.product_list > li/.product-list > li/.list_inner > li/article`；完全沒有候選時才從 li/div 找有圖、價、年月日且文字少於1800的容器。去除重複節點與包住其他候選的外容器。

價格需同時匹配 `未稅數值円（税込含稅數值円）`，括號可半形，千分位及小數用 Decimal。名稱依 `.item_ttl/.item-name/.product-name/.title/h2/h3/h4` → img alt → 非價／日期／地域、最多100字的文字行；排除今週の新商品、来週の新商品はこちら、商品情報、セブン‐イレブン。缺名稱或任一價格略過。

發售日期為卡片第一個 `20xx年M月D日`，無效則 null。販売地域後依頓號／逗號切分；沒有則使用目前地區名稱。圖片 data-src → data-original → src → srcset 最後候選；連結優先 `/products/a/item/`。列表相對圖以網站 origin 解析。

來源 ID 為商品路徑 `/products/a/item/<ID>`，否則末段至少五字元英數／底線／連字號。合併鍵：

- 有 ID：`id:<ID>`。
- 無 ID：`hash:` 加 `SHA256(name|net_price|tax_price|release_date|圖片path或空字串)`。

保留第一筆主要資料與來源頁，合併地域（依首次出現順序）、補缺商品／圖片 URL，警告去重。不同地域的相同 ID 僅抓一次詳細頁。

### 詳細頁補抓

僅接受商品 path 含 `/products/a/item/`；無效連結記 warning。保存 `detail_<ID或URL雜湊前16位>_<地區代碼>.html`。

描述優先 `.itemDetail .itemTxt/.itemDetail .description/.productDetail .description/.product-detail .description/.detail .description/.item-info p/.product-info p/main .description/#main .description`，再以含商品名 h1/h2 的最近 main/section/div 中 p 後備。取第一個15～600字、不含税込／販売地域／発売／掲載商品／栄養成分／アレルギー或價格模式者。

過敏原及營養由 th/td、dt/dd 或表格標籤讀「アレルギー／アレルギー物質」與「栄養成分」。過敏原移除標籤後按頓號、逗號、斜線、中點、空白切分。營養解析熱量／エネルギー kcal、たんぱく質、脂質、炭水化物、糖質、食物繊維、食塩相当量 g。缺值記 warnings，不能推算。

### 詳細圖片選擇

收集 img lazy/src、srcset 及 picture/source，排除 data/blob 與 common、logo、icon、arrow、loading、dummy、placeholder、noimage、spacer、banner、btn、header/footer/breadcrumb/sns 等非商品 URL。

候選分數：官方 `img-afd.7api-01.dp1.sej.co.jp/item-image/` +100；URL 含來源 ID +80；每個 item-image、/item/、/products/、product、detail 命中 +15；元素或祖先 class/id 含 item/product/detail +20；width 或 height 至少200 +10。取最高且至少20分；否則保留列表圖並警告。詳細頁不更新名稱或價格。

## 5. 圖片下載

拒絕共用或替代圖 URL（common、img_link_01、placeholder、noimage、dummy），並清空 image_url。帶商品／列表 Referer，以串流首塊 magic bytes 驗證 JPEG、PNG、GIF、WebP、AVIF；**即使 MIME 為 application/octet-stream 也可接受真圖片，不能只靠副檔名／MIME**。未知格式、HTML、空內容拒絕。

檔名為清理 ID，無則 `SHA256(name|image_url)` 前20位；副檔名依 magic bytes。先寫 `.part` 再改名，失敗刪暫存。設定 `local_image_path=str(target)`，單圖失敗只加 warnings。每次重新下載，不以存在即跳過。

## 6. JSON 契約

UTF-8、保留非 ASCII、縮排2。頂層為：

| 欄位 | 值 |
|---|---|
| `schema_version/record_type` | `"1.0"`／`"convenience_store_product_collection"` |
| `source` | `source_id="jp_7eleven", retailer="7-ELEVEN Japan", country_code="JP", language="ja-JP", source_url=入口` |
| `crawl_scope` | `type="weekly_new_products_by_region", category="new_products", start_date/end_date=商品有效日期最小/最大或null, page_count=地區頁數, area_count=地區數, visited_pages=URL陣列` |
| `run` | `run_id="jp_7eleven_"+開始時間(%Y%m%dT%H%M%S%z), started_at, completed_at, status="success"` |
| `count/success_count/failed_count/products` | 合併後數量／同數量／0／商品陣列 |

每筆完整鍵：

| 欄位 | 契約 |
|---|---|
| `product_key/source_product_id` | `jp_7eleven:<ID或後備hash前24位>`／ID或null |
| `product_name/product_name_zh_tw` | 日文名稱／null |
| `description/description_zh_tw` | 描述或null／null |
| `category` | `code/name/name_zh_tw=null` |
| `price` | `amount/min_amount/max_amount/tax_included_amount` 均含稅數值；`tax_excluded_amount` 未稅數值、currency=JPY、tax_included=true、unit_text=null、raw_text=列表價格原文 |
| `release` | `release_date/release_date_text` 日期／原文或null；`release_date_precision="day"` 或null；`release_date_status="official"` 或unknown |
| `newness` | `is_new=true, method="new_product_page", evidence_text="今週の新商品", evidence_url=首筆列表頁, confidence=1.0` |
| `availability` | `sale_regions` 合併地區；`excluded_regions/store_limitations=[]`；`availability_text="販売地域："+地區以頓號連接` |
| `allergens` | `items` 字串陣列、`raw_text` 字串或null |
| `nutrition` | `calories_kcal/protein_g/fat_g/carbohydrates_g/sugars_g/dietary_fiber_g/salt_equivalent_g` 數值或null；`calories_basis="per_item"` 當有營養原文否則null；`raw_text` |
| `media` | `image_url/image_alt/local_image_path/new_badge_image_url`；alt=名稱、badge=null |
| `links` | `product_url/listing_url/canonical_url`；canonical 為商品URL或列表URL |
| `observation` | `first_seen_at/last_seen_at/scraped_at` 都是完成時間，`content_hash`；`source_type="live", archive_capture_at=null, archive_url=null` |
| `extraction` | `status="success", method="html", name_method="dom_text_or_image_alt", price_method="dom_text"`；`description_method="product_detail_dom"` 有描述時；`detail_page_method="product_detail_dom"` 詳細成功時；`release_date_method="dom_text"` 有有效日期時；否則各為null；`warnings` 陣列、`error=null` |

台北 ISO 8601 秒精度時間。輸出後備 ID 為 `SHA256(name|tax_price|release_date|image_url)` 前24位，與合併 hash **不同**。內容 hash 為 `SHA256(name|net_price|tax_price|release_date|sale_regions|image_url)` 加 `sha256:`；採 Python Decimal／list／None 字串表示；**不包含描述、營養、過敏原**。first_seen 每次重設。

## 7. 錯誤與驗收

地區／列表失敗中止，不輸出部分成功；詳細／圖片失敗保留商品、warnings，不增加 failed_count。退出0為完成、1為例外、130為中斷、argparse錯誤2。document 空輸入可標 run.failed、failed_count=1，但 CLI 前段已拒絕。連線須遵守條款與授權。

| 編號 | 情境 | 預期 |
|---|---|---|
| J7-01 | 多地區含相同ID、不同販売地域 | 一筆商品，地域順序合併，詳細僅一次 |
| J7-02 | 頁碼迴圈、query 不同、跨地區連結 | 已見URL不重抓、query保留、別區路徑排除 |
| J7-03 | 達頁數上限仍有待抓頁 | 退出1，不宣稱完整成功 |
| J7-04 | 詳細頁只有banner、列表有好圖 | 不以banner覆蓋，保留列表圖警告 |
| J7-05 | octet-stream 真JPEG／image/jpeg 假HTML | 前者存jpg，後者拒絕並清暫存 |
| J7-06 | 詳細無營養／單筆HTTP失敗 | 商品保留、欄位null與warnings，整體可成功 |
| J7-07 | 無ID但同名不同價格或日期 | 不錯誤合併 |

先重建解析／合併與 document，再實作 BFS、詳細補抓、圖片驗證、CLI。對照 `discover_area_pages/crawl_area_all_pages/merge_products/enrich_product_details/_detail_image_url/download_images/document`。以合成 HTML、固定時鐘、mock 網路及圖片 bytes 驗收；本表不是既有測試成果。
