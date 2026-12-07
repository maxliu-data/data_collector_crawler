# LawsonSpider 規格驅動開發文件

## 1. 目的與相容基準

重建 2026-12-07 主版 `LawsonSpider.py`：從 `https://www.lawson.co.jp/recommend/new/` 探索所有目前顯示的発売開始日分頁，依官方ID去重，補抓詳細頁及商品圖，輸出商品集合。不含backup，也不是Lawson商品新聞稿爬蟲。

規格以主程式行為為準，包括列表缺價格時先以0暫存、有限的用戶端轉址、過敏原黑色標記判定等相容特性；不可把不完整商品靜默丟棄。

## 2. 執行介面

Python 3.10+重建環境，requests、BeautifulSoup、urllib3，不需Playwright：

```bash
python -m pip install -r requirements_lawson.txt
python LawsonSpider.py --raw-dir raw_html --image-dir images --output lawson_new_products.json
python LawsonSpider.py --list-only --no-download-images
```

| 參數 | 型別／預設 | 契約 |
|---|---|---|
| `--output` | 路徑／`lawson_new_products.json` | 覆寫JSON，父目錄須存在 |
| `--raw-dir` | 路徑／未指定 | 入口、日期頁、詳細HTML |
| `--image-dir` | 路徑／`images` | 圖片目錄 |
| `--no-download-images` | 旗標／關閉 | 不下載圖 |
| `--timeout` | 秒數／25 | HTTP逾時 |
| `--delay` | 秒數／0.8 | 日期頁／完整模式商品之間加0～0.3秒抖動 |
| `--max-release-pages` | 整數／30 | 發現頁數上限，達上限停止收集，不額外報錯 |
| `--list-only` | 旗標／關閉 | 不讀詳細，仍可下載列表圖 |
| `--verbose` | 旗標／關閉 | DEBUG；否則INFO |

raw/image自動建立，相對路徑以工作目錄為準。未對max-release-pages做正值驗證；第一個最終入口頁可能在上限判斷前加入。

## 3. HTTP、網址與日期頁

GET以Session重試總額3、退避1，針對429/500/502/503/504，遵守Retry-After。HTTP錯誤拋出；缺編碼或ISO-8859-1時推測／UTF-8。入口Referer為網站根，其餘為新品入口。

URL正規化須處理重複origin，例如 `https://www.lawson.co.jphttps://www.lawson.co.jp/...`，支援protocol-relative與相對網址；移除query、fragment、尾斜線，協定／host小寫。

HTTP 200短頁也可能是轉址：僅UTF-8 bytes不超過4096時解析meta refresh與location、location.href、location.replace、location.assign；相對轉址以實際回應URL解析。最多六次GET，重複目標／超限失敗，不執行任意JavaScript。

保存 `lawson_new_index.html`。最終URL若符合 `/recommend/new/`、`/recommend/new/index.html` 或 `/recommend/new/list/<數字>_5162.html` 先加入；label取h1或current，日期提示取頁面「発売日 YYYY.MM.DD／YYYY年M月D日」。

再找発売開始日附近及全頁文字符合 `M/D発売` 的同格式連結，依URL去重、DOM發現順序收集直到上限；**不是遞迴探索所有歷史分頁**。無頁面失敗。逐頁重新GET並保存 `release_01.html` 等。

## 4. 商品列表與詳細補抓

商品URL只接受官方host的 `/recommend/detail/<數字_數字>.html` 或 `/recommend/original/detail/<數字_數字>.html`。連結可相對日期頁，依正規化URL同頁去重。

由anchor向上最多八層找有 `數值円（税込）` 且僅一個商品URL的容器；找不到就用anchor。名稱依h2/h3/h4/.ttl/.title/.name/.item-name/.item_name，然後非價格／熱量anchor文字、img alt、非價格／日期／熱量／※文字行。

缺名先用官方ID，缺價先用Decimal(0)、raw_text空字串，分別warning，**仍建立商品**。日期取卡片発売日，否則頁日期提示；不從tab的M/D推算日期。熱量以kcal解析並保留「當たり」基準；以※開頭文字為限制。圖取data-src/data-original/data-lazy/src。

全域依官方ID保留首筆，不合併後續分頁資訊。未指定list-only才依序補詳細，保存 `product_<ID>.html`：

| 欄位 | 詳細頁規則 |
|---|---|
| 根節點 | #recommendDetail → article.recommend → main article → main → #contents → body |
| 名稱 | #recommendDetail、main、article、#contents的h1/h2；排除商品情報／オリジナル商品／新商品，覆蓋列表 |
| 價格 | 根內首個數值円（税込），覆蓋列表 |
| 日期 | 発売日完整年月日，否則可帶年份的M月D日発売；缺年用台北當年 |
| 描述 | .description/.desc/.lead/.txt/.detail-txt/.product-description/.item-description，排除價／※／同名；後備ローソン標準価格後最多12個p/div，至少8字，遇規格／營養／過敏原停止 |
| 規格與原料 | 規格（内容量）、原材料／原材料名標籤，以dt/dd、th/td、父層去標籤或相鄰元素取值 |
| 備註 | li/p開頭※，去重，若有則取代列表availability文字 |
| 圖片 | og:image優先，否則根內.img/.image/.photo或一般img，保留原列表圖作後備 |

營養由「栄養成分」h2/h3/h4/dt之後至同級或更高標題的葉節點文字擷取，解析calories_kcal、protein_g、fat_g、carbohydrate_g、sugars_g、dietary_fiber_g、salt_equivalent_g；基準取營養標題【】或[]內容。詳細熱量以真值回填，因此詳細0kcal目前會退回列表熱量，是既有相容限制。

過敏原讀「アレルギー情報」區塊與其後table；僅已知項目且儲存格有■、bgblack、black、active、checked、allergy_on／allergy-on或class的on時納入，**不能只因表格出現名稱就判定含有**。項目順序依表格；有區塊但判不出標記，保留raw_text並warning。

已知項目為えび、かに、くるみ、小麦、そば、卵、乳成分、落花生、アーモンド、あわび、いか、いくら、オレンジ、カシューナッツ、キウイフルーツ、牛肉、ごま、さけ、さば、大豆、鶏肉、バナナ、豚肉、マカダミアナッツ、もも、やまいも、りんご、ゼラチン。

## 5. 圖片與檔案

完整模式每筆詳細之後下載圖，即使詳細失敗仍嘗試列表圖；list-only亦下載但此迴圈沒有額外delay。圖片需有效HTTP(S)、成功HTTP、MIME image/*、非空內容。帶商品Referer，檔名`<ID><副檔名>`，URL允許jpg/jpeg/png/webp/gif，其他依MIME，最後jpg。

串流寫 `.part`，成功os.replace，finally清理暫存；本機路徑為POSIX文字。缺image_url只回null，下載失敗才加warnings；無圖片魔術位元驗證或大小限制。

## 6. JSON 契約

UTF-8、保留非ASCII、縮排2，時間台北ISO 8601秒精度。

| 頂層欄位 | 契約 |
|---|---|
| `schema_version/record_type` | `"1.0"`／`"convenience_store_product_collection"` |
| `source` | `source_id="jp_lawson", retailer="Lawson", country_code="JP", language="ja-JP", source_url=入口` |
| `crawl_scope` | `type="release_date_tabs", category="new_products", start_date/end_date=有效商品日期最小/最大或null, page_count=日期頁數` |
| `run` | `run_id="jp_lawson_"+開始時間(%Y%m%dT%H%M%S%z), started_at, completed_at, status="success"` |
| `count/success_count/failed_count/products` | 商品數／商品數／0／商品陣列 |

商品完整形狀：

| 欄位 | 契約 |
|---|---|
| `product_key/source_product_id` | `jp_lawson:<ID>`／ID |
| `product_name/product_name_zh_tw` | 名稱／null |
| `description/description_zh_tw/ingredients_text/detail_notes` | 描述或null／null／原料或null／※字串陣列 |
| `category` | `code/name/name_zh_tw=null` |
| `price` | `amount/min_amount/max_amount/tax_included_amount` 同數值；currency=JPY、tax_included=true、tax_excluded_amount=null、unit_text=規格或null、raw_text=價格 |
| `release` | `release_date/release_date_text/detail_release_text` 日期與原文或null；`release_date_precision="day"` 或null、`release_date_status="official"` 或unknown |
| `newness` | `is_new=true, method="release_date_page", evidence_text=來源頁label, evidence_url=來源頁, confidence=1.0` |
| `availability` | `sale_regions=[]`；`excluded_regions` 見下文；`store_limitations=[availability_text]` 或[]；`availability_text` 文字或null |
| `nutrition` | `calories_kcal/protein_g/fat_g/carbohydrate_g/sugars_g/dietary_fiber_g/salt_equivalent_g` 數值或null、`calories_basis`、`raw_text` |
| `allergens` | `items` 陣列、`raw_text` 文字或null |
| `media` | `image_url/image_alt/local_image_path/new_badge_image_url`；alt=名稱、badge=null |
| `links` | `product_url/canonical_url` 商品URL，`listing_url` 首筆來源頁 |
| `observation` | `first_seen_at/last_seen_at/scraped_at=本次完成時間`，`content_hash`；`source_type="live", archive_capture_at=null, archive_url=null` |
| `extraction` | `status="success", method="html", name_method="dom_text", price_method="dom_text"`；有描述時description_method=detail_dom_text、有日期時release_date_method=dom_text，否則null；`warnings` 陣列、`error=null` |

excluded_regions：availability文字同時含「取り扱いしておりません」時，依固定順序收其中出現的北海道、東北、関東、中部、近畿、中国、四国、九州、沖縄，沒有更精細語意判讀。

內容hash為 `SHA256(name|str(Decimal價格)|release_date或空字串|description或空字串|image_url或空字串|availability_text或空字串)` 加`sha256:`；不含營養與過敏原。first_seen不是跨次歷史。

## 7. 失敗與驗收

必要頁面錯誤、空商品或輸出錯誤退出1；成功0，即使詳細或圖有warnings；中斷130、CLI解析錯誤2。缺價格保留0及warnings，不增加failed_count；詳細成功後原列表缺值warnings目前也不移除。document直接空輸入會run.failed／failed_count=1，CLI不寫此空集合。連線前確認條款與授權。

| 編號 | 情境 | 預期 |
|---|---|---|
| LW-01 | 短JS／meta轉址、循環轉址、大於4096bytes頁 | 前者跟隨、循環失敗、大頁不解析轉址 |
| LW-02 | 重複origin及相對商品網址 | 正規化為單一有效官方商品URL |
| LW-03 | 可靠商品URL但缺名價，詳細可補 | 不丟商品；詳細覆蓋ID暫名與0價格 |
| LW-04 | list-only缺價商品 | 輸出0與warning，不謊稱已補齊 |
| LW-05 | 過敏原表含未標記文字及黑色標記 | 僅標記項目納入 |
| LW-06 | 同ID出現在兩日期頁 | 保留首筆來源，詳細只抓一次 |
| LW-07 | 圖片回HTML／空內容 | 清part、warning、商品保留 |

先完成URL／轉址／列表純解析，再做詳細與document、圖片器及CLI。對照 `_extract_client_redirect/discover_release_pages/_extract_listing_product/_enrich_detail/_parse_allergens/document`；固定時鐘、合成HTML與mock回應驗收，本表不表示已有測試。
