# JapanFamilyMartSpider 規格驅動開發文件

## 1. 目的與基準

重建 2026-12-07 主版 `JapanFamilyMartSpider.py`：抓取 `https://www.family.co.jp/goods/newgoods.html` 全部今週新品，可選逐筆詳細補齊日期、描述、規格、營養與過敏原，下載圖片並輸出商品集合。不涵蓋 `JapanFamilyMartSpider_detail_product_name.py` 或 backup。

**主版名稱與價格以列表為準，詳細頁不覆寫名稱**。列表不是按新聞發布月份篩選，不做跨地區輪巡或翻譯。

## 2. 執行環境與 CLI

Python 3.10+ 重建環境，requests、BeautifulSoup、urllib3，不需要 Chromium：

```bash
python -m pip install -r requirements_japan_familymart.txt
python JapanFamilyMartSpider.py --raw-dir raw_jfm --output japan_familymart_new_products.json
python JapanFamilyMartSpider.py --list-only --no-download-images
```

| 參數 | 型別／預設 | 契約 |
|---|---|---|
| `--output` | 路徑／`japan_familymart_new_products.json` | 覆寫 JSON，父目錄需存在 |
| `--raw-dir` | 路徑／未指定 | 入口及商品 HTML |
| `--image-dir` | 路徑／`images` | 商品圖片 |
| `--no-download-images` | 旗標／關閉 | 停用圖片下載 |
| `--max-image-mb` | 浮點／20.0 | 必須大於0；上限 bytes=int(MB×1024×1024) |
| `--timeout` | 秒數／25 | HTTP逾時 |
| `--delay` | 秒數／0.6 | 詳細頁及圖片之間再加0～0.3秒抖動 |
| `--list-only` | 旗標／關閉 | 不進詳細頁，**仍下載列表圖** |
| `--verbose` | 旗標／關閉 | DEBUG；否則 INFO |

raw/image 自動建立，路徑以工作目錄為準。即使停用圖片，max-image-mb 仍須正值。GET 對429/500/502/503/504重試總額3、退避1、遵守 Retry-After；重試後HTTP錯誤拋出；缺編碼或ISO-8859-1時推測／UTF-8。

## 3. 列表解析與範圍

1. 保存 `familymart_newgoods_index.html`。從包含 `/goods/` 的連結只接受 `https://www.family.co.jp/goods/<英數底線連字號分類>/<數字ID>.html`；正規化主機／協定小寫、去尾斜線與fragment、保留query，因此有query的商品URL不符合此精確格式。
2. 以該 anchor 為卡片，最多向上六層；父層必須僅含目前這一個有效商品URL，且同時有價格及発売地域才擴張，否則立即停止。**不可借用相鄰商品價格**。
3. 價格需 `數值円（税込數值円）`，括號可半形，數值可千分位／小數，以Decimal解析；缺價格、無法解析任一價格或缺名則略過。
4. 名稱依 `.ly-mod-infoset4-ttl/.ly-mod-infoset5-ttl/.item-name/.product-name/.title/h2/h3/h4`，再 anchor 內 img alt、anchor文字行（最多120字且非價／発売地域／※）。
5. 圖片 anchor img 優先，否則卡片 img；data-src → data-original → src，以 origin 解析。
6. 発売地域優先獨立 p/div/span/li 開頭，截至第一個 ※，依頓號／逗號拆分。限制為以 ※ 開頭的去重文字行。缺地域只加 warning。
7. 依商品URL去重保留首筆，非僅按ID；無商品則整體失敗。

分類代碼取URL，名稱對應：omusubi=おむすび、obento=お弁当、sushi=お寿司、sandwich=サンドイッチ・ロールパン・バーガー、bread=パン、noodle=そば・うどん・中華めん、pasta=パスタ、salad=サラダ、sidedishes=惣菜、dessert=デザート、chilled=チルド商品、processed_foods=加工食品、drink=飲料、alcohol=酒類、ice=アイス、snack=菓子、daily=日用品；未知代碼原樣作名稱。

列表「今週の新商品 (M/D～M/D)」決定後備週範圍；使用台北當年，結束月小於開始月時結束年加1。這不是個別發售日，也不處理年初回看前一年月份的推斷。

## 4. 詳細補抓

未指定 list-only 時依列表順序 GET 各商品，保存 `product_<ID>.html`。失敗記 warnings 並繼續。

| 欄位 | 規則 |
|---|---|
| 發售日 | main/body/全頁文字第一個 `20xx年M月D日`，無效為null；目前不限定発売日標籤 |
| 描述 | meta[name=description]，非空且**不包含列表商品名稱**時才採用 |
| 圖片 | og:image 存在即覆蓋列表圖 |
| 規格 | 規格／内容量後冒號至発売日／価格／栄養成分或結尾 |
| 營養 | 見下述表格及文字規則 |
| 過敏原 | 見下述標籤規則 |

營養標籤：熱量／エネルギー→calories_kcal，たんぱく質／タンパク質／蛋白質→protein_g，脂質→fat_g，炭水化物→**carbohydrate_g**，食塩相当量→salt_equivalent_g。支援水平「標題列＋下一列值」及同列標籤值；每欄第一次解析成功保留。未滿五欄時再用main/body文字中的 kcal/g 模式補缺，數值以Decimal讀取。

營養基準：1／一包装、食、個、本當たり／あたり→per_package；100g→per_100g；100ml→per_100ml，否則null。raw_text 為去重的「標籤 值」證據以頓號連接。

找精確文字アレルゲン／アレルギー的 th/td/p/div/span/h2/h3/h4，在其table或父層先收img alt/title，沒有則取去標籤後文字，依頓號／逗號／斜線／空白拆成最長20字項目。不做有／無過敏原狀態圖示判斷。缺熱量、過敏原、日期或描述各加warnings。

## 5. 圖片下載

所有詳細完成後才依序下載圖。缺圖記warning。帶商品Referer、串流GET，若有Content-Type須image/*；Content-Length及累計bytes都不得超過上限，等於上限允許，零bytes拒絕。

副檔名優先mimetypes，由.jpe轉.jpg，後備URL的jpg/jpeg/png/webp/gif/avif，最後jpg。檔名 `<category_code>_<ID><副檔名>`，先寫 `.part`，成功改名，失敗清理、關閉回應並保留商品warning。`media.image_local_path` 為目標POSIX路徑；每次重抓，不跳過已存在檔。

## 6. JSON 契約

UTF-8、保留非ASCII、縮排2；時間為台北ISO 8601秒精度。

| 頂層欄位 | 契約 |
|---|---|
| `schema_version/record_type` | `"1.0"`／`"convenience_store_product_collection"` |
| `source` | `source_id="jp_familymart", retailer="FamilyMart Japan", country_code="JP", language="ja-JP", source_url=入口` |
| `crawl_scope` | `type="weekly_new_products", category="new_products", start_date/end_date=有效商品日期最小/最大，無則週範圍或null, page_count=1` |
| `run` | `run_id="jp_familymart_"+開始時間(%Y%m%dT%H%M%S%z), started_at, completed_at, status="success"` |
| `count/success_count/failed_count/products` | 商品數／商品數／0／商品陣列 |

每筆必備鍵：

| 欄位 | 契約 |
|---|---|
| `product_key/source_product_id` | `jp_familymart:<ID>`／ID字串 |
| `product_name/product_name_zh_tw` | 列表名稱／null |
| `description/description_zh_tw` | 描述或null／null |
| `category` | `code/name` 為分類、`name_zh_tw=null` |
| `price` | `amount/min_amount/max_amount/tax_included_amount` 含稅數值，`tax_excluded_amount` 未稅數值，currency=JPY、tax_included=true、unit_text=規格或null、raw_text=列表價格 |
| `release` | `release_date/release_date_text` 日期／原文或null；`release_date_precision="day"` 或null；`release_date_status="official"` 或unknown |
| `newness` | `is_new=true, method="new_product_page", evidence_text="今週の新商品", evidence_url=入口, confidence=1.0` |
| `availability` | `sale_regions` 地域、`excluded_regions=[]`、`store_limitations` ※限制、`availability_text` 為発売地域原文或null |
| `nutrition` | `calories_kcal/protein_g/fat_g/carbohydrate_g/salt_equivalent_g` 數值或null、`calories_basis`、`raw_text` |
| `allergens` | `items` 陣列、`raw_text` 頓號串接或null |
| `media` | `image_url/image_local_path/image_alt/new_badge_image_url`；alt=列表名稱、badge=null |
| `links` | `product_url/canonical_url` 均商品URL；`listing_url=入口` |
| `observation` | `first_seen_at/last_seen_at/scraped_at=本次完成時間`，`content_hash`；`source_type="live", archive_capture_at=null, archive_url=null` |
| `extraction` | `status="success", method="html", name_method="dom_text_or_image_alt", price_method="dom_text"`；有描述時`description_method="detail_meta"`否則null；有日期時`release_date_method="detail_dom_text"`否則null；去重`warnings`、`error=null` |

內容hash依序以 `|` 連接 `source_product_id,name,net_price,tax_price,release_date,sale_regions,description,image_url,calories_kcal,protein_g,fat_g,carbohydrate_g,salt_equivalent_g,allergens`，採Python Decimal/list/None表示，SHA-256加`sha256:`。不包含圖片本機路徑；不保存跨執行first_seen。

## 7. 錯誤與驗收

列表或寫檔例外退出1；完成退出0，即使詳細／圖片失敗；中斷130、argparse錯誤2。空資料直接序列化會得到run.failed與failed_count=1，但CLI會先拒絕空列表。不得以週開始日期冒充個別発売日。正式連線確認條款與授權。

| 編號 | 情境 | 預期 |
|---|---|---|
| JFM-01 | 多商品共同父層、其中一筆缺價格 | 不跨商品借價格，缺價者略過 |
| JFM-02 | 同一URL多連結、同ID不同分類URL | 前者去重；後者按URL契約分開 |
| JFM-03 | list-only 且未停用圖片 | 不讀詳細頁，仍下載圖，個別日期null |
| JFM-04 | 描述meta含商品名／不含商品名 | 前者不採用、後者採用 |
| JFM-05 | 水平與垂直營養表、0g、100ml基準 | 數值與零值保留、基準per_100ml |
| JFM-06 | 圖片大小剛好上限／多一byte | 前者成功，後者清理part並warning |
| JFM-07 | 12/30～1/5週區間，無個別日期 | 結束年+1，release仍null |

先實作parse_index及純詳細解析，再做下載限額與document，最後HTTP／CLI；使用合成HTML、固定時鐘及mock串流。可對照 `test_japan_familymart_prices.py` 的既有價格回歸案例，其餘表列案例為重建驗收規劃。
