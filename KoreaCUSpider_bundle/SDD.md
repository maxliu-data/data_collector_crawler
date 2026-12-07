# KoreaCUSpider 規格驅動開發文件

## 1. 目的與相容基準

重建2026-12-07主版 `KoreaCUSpider.py`：操作韓國CU PB列表，切換最新上架排序、展開更多商品，僅保留瀏覽器中**可見且明確的New標誌**商品，逐筆讀詳細名稱、價格、描述、標籤及主圖。Azure OpenAI僅為可選缺值後備。

來源固定 `https://cu.bgfretail.com/product/pb.do?category=product`。不涵蓋 `KoreaCUSpider_v1.py` 或backup。主流程不能改用舊 `parse_dom` 的寬鬆HTML關鍵字判斷；該方法存在但不是目前線上新品名單來源。

## 2. 執行環境與CLI

Python 3.10+、BeautifulSoup、非同步Playwright／Chromium；AOAI直接使用標準函式庫urllib，不需額外Azure SDK。

```bash
python -m pip install -r requirements_korea_cu.txt
python -m playwright install chromium
python KoreaCUSpider.py --work-dir korea_cu_work --output korea_cu_new_products.json
```

| 參數 | 型別／預設 | 契約 |
|---|---|---|
| `--output` | 路徑／`korea_cu_new_products.json` | JSON，不自動移入work-dir；父目錄需存在 |
| `--work-dir` | 路徑／`.` | 中間資料及圖片根目錄 |
| `--timeout` | 秒數／35 | 列表／詳細導覽及圖片請求逾時 |
| `--wait-ms` | 毫秒／1600 | 列表載入、排序、更多等待 |
| `--max-more-clicks` | 整數／100 | 展開上限，達上限正常停止 |
| `--headed` | 旗標／關閉 | 顯示Chromium |
| `--cdp-url` | 字串／未指定 | 連接已授權現有Chromium |
| `--aoai` | 旗標／關閉 | 缺名或價時啟用視覺後備，並保存卡片截圖 |
| `--aoai-min-confidence` | 浮點／0.65 | 目前只儲存參數，**沒有用來過濾結果** |
| `--detail-wait-ms` | 毫秒／250 | 詳細頁等待，內部至少50 |
| `--save-detail-screenshots` | 旗標／關閉 | 保存詳細根節點截圖 |
| `--save-diagnostics` | 旗標／關閉 | 保存列表截圖、詳細HTML／全頁圖／圖片候選資訊 |
| `--save-card-screenshots` | 旗標／關閉 | 保存New商品卡圖 |
| `--verbose` | 旗標／關閉 | DEBUG；否則INFO |

相對路徑以工作目錄為準。work-dir下永遠建立 `raw_cu/`、`cu_product_cards/`、`images/`、`diagnostics/`，即使對應診斷未啟用。沒有list-only、no-download-images、raw-dir或通用delay參數。

## 3. 列表與可見New驗證

自建context為ko-KR、Asia/Seoul、1440×1100，預設無頭；CDP沿用首個context。入口goto等domcontentloaded，HTTP≥400失敗，等待wait-ms。排序先找精確文字최신등록순，再依文字a/button、data-sort含new、onclick含reg，找不到失敗。

展開더보기：按鈕不存在／不可見即停止；每次捲到按鈕點擊、等待wait-ms，記點擊次數。以全頁img總數判斷成長，連續兩次無增加或與前次相同即停止；點擊例外warning後停止；到上限不拋錯。因此不能保證超過上限後仍覆蓋全部商品。

保存 `raw_cu/cu_all_products.html`，只有diagnostics時保存同名png。即時候選使用：

`ul.prod_list > li`、`ul.product_list > li`、`.prodList > li`、`.product_list > li`、`.product-list > li`、`.prod_list > li`、`.product-item`、`.prod_item`、`li.prod_item`。

對每卡img、完整new class、含badge/label/flag class的節點檢查：display非none、visibility非hidden、opacity>0、寬高>0，且符合任一：

- textContent／alt／title／aria-label去頭尾空白後精確為new、new product、신상품、신제품（不分大小寫）。
- 圖片檔名符合可選ico_／ico-前綴的new，可選_badge/-badge/_icon/-icon後綴，副檔名gif/png/jpeg/jpg/webp/svg。

一般URL或class含字串new不足以成立，不根據圖片色彩推斷。無合格商品則失敗。

## 4. 卡片與詳細資料

每張已驗證卡以outerHTML建立資料；名稱選 `.name/.prod_name/.product_name/.tit/.title/strong/h3/h4`，價格選 `.price/.prod_price/.product_price/.won`或全卡文字中的 `整數[千分位]원`。沒有名稱可取非New圖片alt；商品圖跳過alt/title/src/data-src/class匹配New關鍵字者，取首張其他圖。

商品URL先用含view.do或gdIdx的a[href]，其次從HTML、onclick或即時DOM解析gdIdx或view/detail/goods/prod附近的1～10位數字，組 `/product/view.do?category=event&gdIdx=<值>`。無URL保存 `raw_cu/cu_new_card_0001.html` 並warning，**不猜測點擊位置**。

來源ID函式依商品URL、圖片URL查pId/productId/code/idx query或至少六字元尾路徑；**目前未直接辨識gdIdx query**，可能由圖片路徑取得ID或為null。不應把詳細URL已解析等同來源ID一定有值。

### 詳細頁

每商品獨立建立page，僅URL同時含view.do與gdIdx=才導覽；無URL記detail_url_not_resolved，導覽例外記direct_navigation_failed。現行詳細導覽只記錄HTTP狀態，**沒有像列表一樣對≥400顯式拋錯**。

等待max(50,detail-wait-ms)後，通常method=direct_detail_url；兼容同網址modal、額外popup及同頁根節點情境。根優先可見dialog/modal/popup/layer/product-detail/prod_detail，否則main/#contents/.contents/body。

| 欄位 | 規則 |
|---|---|
| 名稱 | .product-name/.prod_name/.name/.title，product_info或prod_info內h1/h2/h3，再一般h1/h2/h3；排除상품상세、상품정보、CU，非空覆蓋列表 |
| 價格 | 韓國標籤가격、판매가相鄰值，解析원整數，成功覆蓋 |
| 描述 | 상품설명／상품 설명標籤，否則.product-description/.product_desc/.prod_desc/.description/.item_description |
| 標籤 | 태그／TAG標籤，否則.tags/.tag_list/.product-tags/.prod_tags；依逗號、直線、斜線、空白切分去重，排除태그/TAG |

標籤值由dt/dd、th/td，或最近tr/dl/li/.row/.info/.detail/.product-info/.prod_info中的dd/td/.value/.txt/.text/p/span，否則相鄰或父層去標籤文字取得。**不把整頁文字放進描述或detail_text**。

主圖候選只取根內可見img，以currentSrc/src/dataset取得URL；排除logo/header/footer/icon/ico_/btn_/banner/quick/sns/社群/new圖示，寬高取顯示與原圖最大值且均至少120。分數為「在商品內容區+100000」加min(面積,1000000)減DOM順序；排序去重取最多20個detail_image_urls，第一張為主圖。沒有候選保留原列表image_url，但下載器不使用列表圖後備。

商品內容區以最近祖先符合以下選擇器認定：`.product-view/.product_detail/.product-detail/.prod_detail/.prod-detail/.product-info/.product_info/.prod_info/.detail-view/.detail_view/.view-content/.view_cont/.goods-view/.goods_view/.goods-img/.goods_img/.product-img/.product_img/.prod-img/.prod_img`。可見性於此圖片階段只檢查display、visibility及非零顯示尺寸，與New標誌階段另檢查opacity的規則不同。

每筆保存 `raw_cu/cu_detail_0001.json`，只有 `product_name/price_krw/description/tags`。可選同名根節點png；diagnostics另保存詳細html、全頁png及 `_images.json` 圖片幾何／祖先資訊。局部解析失敗記detail_parse_failed，保留已取得資料。逐頁finally關閉，不返回重新展開列表。

## 5. 圖片與AOAI後備

### 圖片

僅嘗試已驗證detail_image_urls，由高分至低分以context.request GET，Referer為商品URL或來源。非成功HTTP／例外warning後試下一張；第一個成功回應直接保存並作為image_url。**目前不檢查非空、image MIME或magic bytes**。

副檔名取mimetypes（.jpe轉.jpg）→URL suffix→.jpg；檔名來源ID或URL SHA-256前16位。直接覆寫work-dir/images，無part。`local_image_path` 相對work-dir並強制使用反斜線，例如 `images\item.jpg`，不改成POSIX。完全沒詳細候選只warning，不抓列表圖；下載警告通常只在日誌，不進輸出warnings。

### Azure OpenAI

啟用時需環境變數 `AZURE_OPENAI_ENDPOINT`、`AZURE_OPENAI_API_KEY`、`AZURE_OPENAI_DEPLOYMENT`；可選 `AZURE_OPENAI_API_VERSION`，預設 `2025-04-01-preview`。缺必要值在開始抓取前失敗。憑證不得寫入程式、文件、輸出或日誌。

有名稱且price非null時**不呼叫AOAI**；只有缺任一且已有卡片截圖才分析。不傳送詳細頁內容或整頁背景。呼叫部署的 `/openai/deployments/<deployment>/responses?api-version=<version>`，POST、api-key標頭、90秒逾時、max_output_tokens=500，輸入為說明文字及卡片Base64圖片。

回覆契約：`is_new` 布林、`product_name_ko/product_name_zh_tw` 字串或null、`price_krw` 整數或null、`confidence` 0～1、`notes` 字串或null。解析output_text或output[].content[].text，允許Markdown code fence／嵌入JSON物件。價格去逗號轉int，無法解析設null；confidence轉float並夾0～1，無效0。

AOAI結果不推翻DOM已驗證New，即使is_new=false或低於min-confidence仍保留。非空AI韓文名與非null價格優先於DOM；不一致時warning。AI失敗僅日誌，回用DOM。啟用AOAI但未呼叫（資料已完整）目前也會輸出「未成功分析、採用DOM」警告，這是既有相容行為。

傳送第三方分析前需組織批准、資料治理與成本評估；預設停用，驗收使用mock，不傳真實資料或金鑰。

## 6. JSON契約

UTF-8、保留非ASCII、縮排2，時間台北ISO 8601秒精度；瀏覽器使用韓國時區，不混用。

| 頂層欄位 | 契約 |
|---|---|
| `schema_version/record_type` | `"1.0"`／`"convenience_store_product_collection"` |
| `source` | `source_id="kr_cu", retailer="CU", country_code="KR", language="ko-KR", source_url=來源` |
| `crawl_scope` | `type="new_badge_after_latest_sort", category="pb_new_products", start_date/end_date=null, page_count=1, more_click_count=實際點擊數` |
| `run` | `run_id="kr_cu_"+開始時間(%Y%m%dT%H%M%S%z), started_at, completed_at, status=有列success否則failed` |
| `count/success_count/failed_count/products` | 全部列數／extraction.success列數／有列0否則1／商品陣列 |

每筆完整鍵：

| 欄位 | 契約 |
|---|---|
| `product_key/source_product_id` | `kr_cu:<ID或後備hash前24位>`／來源ID或null |
| `product_name/product_name_zh_tw` | AI優先韓文名或null／AI繁中名或null |
| `description/description_zh_tw` | 詳細描述或null／null |
| `category` | `code="pb", name="PB 상품", name_zh_tw="自有品牌商品", tags=字串陣列` |
| `price` | `amount/min_amount/max_amount` 同float或null，currency=KRW；`tax_included/tax_excluded_amount/tax_included_amount/unit_text=null`；raw_text為千分位價格+원，無值則DOM原文 |
| `release` | `release_date/release_date_text/release_date_precision=null, release_date_status="unknown"` |
| `newness` | `is_new=true, method="new_badge_image", evidence_text="New 圖示", evidence_url=來源, confidence=AI信心或1.0` |
| `availability` | `sale_regions/excluded_regions/store_limitations=[], availability_text=null` |
| `nutrition` | `calories_kcal/calories_basis/raw_text=null` |
| `media` | `image_url`、`image_alt=DOM韓文名`、`local_image_path`或null、`new_badge_image_url=null`、`detail_image_urls`陣列 |
| `links` | `product_url`或null、`listing_url=來源`、`canonical_url=商品URL或來源` |
| `observation` | `first_seen_at/last_seen_at/scraped_at=本次完成時間`，`content_hash`；`source_type="live", archive_capture_at=null, archive_url=null` |
| `extraction` | `status` 有名且價格非null為success，否則partial；`method=playwright或playwright_cdp`加`_plus_aoai_fallback`或`_plus_clicked_detail` |
| `extraction`其餘鍵 | `name_method/price_method` 各依AI有效欄為azure_openai_vision否則dom_text；有描述時`description_method=詳細方法`否則null；`release_date_method=null, warnings=字串陣列, error=null` |

warnings含缺名／價、AI不可用／價格衝突／notes、缺描述／標籤等。partial不計入failed_count，因此**count不必等於success_count+failed_count**。

沒有商品去重階段，不能承諾product_key唯一。無ID後備hash為 `SHA256(最終韓文名|最終整數價格|image_url|ordinal)` 前24位；內容hash為 `SHA256(最終韓文名|繁中名|整數價格|description_ko|tags_ko|image_url|new_evidence)` 加`sha256:`。使用Python None/list字串表示，new_evidence內部為visible_exact_new_badge；不使用輸出「New 圖示」作hash。first_seen每次重設。

## 7. 錯誤與生命週期

列表／排序／無New或輸出錯誤退出1；一般有資料完成退出0，即使partial或圖片／AOAI失敗。主函式另有count=0回2分支，但正常crawl已對零商品拋錯。中斷130、argparse錯誤2。沒有通用HTTP重試；更多按鈕失敗可提早停止而仍成功。

finally關閉本程式列表頁與自建browser/context，不關外部CDP。舊圖片／診斷不清理，可能留歷史檔。不得繞過登入／驗證或把拒絕存取頁假稱商品。

## 8. 驗收與重建順序

| 編號 | 合成情境 | 預期 |
|---|---|---|
| CU-01 | 可見精確New圖示、隱藏New、一般URL含new | 僅第一種成為新品 |
| CU-02 | 더보기點兩次後img數不增、達上限 | 正確停止，保存實際click次數，不無限循環 |
| CU-03 | gdIdx在onclick／缺URL | 前者組詳細URL；後者保存卡HTML、不猜點擊 |
| CU-04 | 詳細只提供名稱價格、頁面有背景長文 | 描述null，不把整頁文字當描述 |
| CU-05 | logo及多張商品圖、尺寸119／120 | logo排除、120門檻生效、依分數選主圖 |
| CU-06 | 無詳細驗證圖但有列表圖 | 不下載列表圖，local_image_path=null |
| CU-07 | 名價完整且aoai啟用 | 不發AOAI請求；保留現有相容warning |
| CU-08 | 缺價且AOAI低信心或is_new=false | 仍保留DOM新品並採有效AI價，不用min-confidence篩選 |
| CU-09 | 一筆success、一筆partial | count=2、success_count=1、failed_count=0 |
| CU-10 | 圖片成功、work-dir與output分離 | 路徑相對work-dir並用反斜線，JSON仍寫output |

先實作可見標誌／卡片／詳細純資料規則與document，接著瀏覽器狀態機及圖片，最後隔離AOAI client與CLI。對照 `_live_new_cards/_product_from_live_card_html/_extract_clicked_detail/_download_product_image/enrich_aoai/document`；固定時鐘、mock DOM與AOAI驗收，本表不表示已有測試覆蓋。
