# JapanLawsonProductNewsSpider 規格驅動開發文件

## 1. 目的與基準

依2026-12-07主版 `JapanLawsonProductNewsSpider.py` 重建：擷取指定發布年月且有「商品」分類的Lawson新聞，解析商品相關區段中具有明確税込價格的商品，下載每商品一張圖，輸出新聞分組JSON。

年度來源 `https://www.lawson.co.jp/company/news/year/{year}/index.html`；目前首頁 `https://www.lawson.co.jp/company/news/index.html`。這不是每週新品列表；不輸出販售地域或數值價格物件。

## 2. 環境與CLI

Python 3.10+、BeautifulSoup、非同步Playwright／Chromium、Asia/Taipei與Asia/Tokyo時區資料：

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
python JapanLawsonProductNewsSpider.py --year 2026 --month 12 --output lawson_product_news.json --images-dir images
```

| 參數 | 型別／預設 | 契約 |
|---|---|---|
| `--year` | 整數／台北當年 | 年度來源與發布年篩選 |
| `--month` | 整數／台北當月 | 1～12 |
| `--output` | 路徑／`lawson_product_news.json` | 父目錄**不自動建立** |
| `--images-dir` | 路徑／`images` | 遞迴自動建立 |
| `--timeout-ms` | 整數毫秒／45000 | 頁面及圖片請求逾時 |
| `--limit` | 整數／0 | 大於0時只處理前N篇；0或負值均不限 |
| `--headed` | 旗標／關閉 | 顯示Chromium |
| `--log-level` | DEBUG/INFO/WARNING/ERROR／INFO | 日誌層級 |

相對路徑以工作目錄為準。沒有verbose、raw-dir、list-only、jsonl或停用圖片CLI。

## 3. 載入與新聞發現

context為ja-JP、Asia/Tokyo、1440×1200及桌面Chrome UA；預設無頭。單一page逐篇重用，goto等domcontentloaded，無response或HTTP≥400報錯，再固定等650ms，不等networkidle，無重試。

先讀年度頁；**只有年度頁成功但沒有符合項目，且目標年等於台北當年**才改讀目前首頁。年度頁HTTP失敗不觸發後備，歷史年度空結果也不查首頁。

連結匹配 `/company/news/detail/<數字>_<數字>.html`（可query／fragment）。scope依tr→li→article祖先，否則父層；最多三次向上擴張直到找到有效 `20xx年M月D日`，依該日期篩年月。

分類成立為scope或日期probe含獨立「商品」文字（空白或｜/|分隔），或img alt/title/src/class含商品或product樣式。依完整URL去重；結果按 `(published_date, url)` 反向排序，之後套limit。現有scope擴張可能讀到寬泛容器，不宣稱完全消除鄰卡誤判。

## 4. 商品區段辨識

價格僅接受 `税込[価格][:：]數值円`、`(税込)數值円` 或 `（税込）數值円`；數值為整數與半／全形逗號，不支援小數或只有未稅價格。輸出統一為 `税込<數值>円`，全形逗號換半形，不轉數字。

商品區段標記包含：商品詳細、商品情報、商品紹介、商品一覧、商品一覽、商品概要、商品特長、発売商品、発売商品一例、商品イメージ画像。這些是來源比對字串。

### 表格模式

每個table必須有價格，且符合任一：表格文字含商品區段標記、至少兩個價格、包含圖片，或向前15個元素中長度不超過120的文字含標記。表格前最多12個短元素（不超過160字）中有完整日期或M月D日発売時，保留其文字為共用sale_date。

按以下順序處理，每張表若某特殊模式成立，完成該模式後不再走一般模式：

1. **平行清單**：同tr有至少兩格，價格格有至少兩個價格；其前一個候選名稱格有至少兩行。清理■及系列N品前綴後，名稱數必須等於價格數，逐項配對；價格格後第一張圖作共用系列圖。description空字串、日期用表前提示。
2. **圖文交錯格**：逐tr將圖片格與其立即右側有價格格配對，可一列多組；只把該圖片給相鄰商品，不以整列重複解析。
3. **一般表格**：逐含價格格解析，圖片依目前格→上一列同欄→同列（僅一個價格格時）→整表唯一圖片補足。

### 非表格模式

掃h2/h3/h4/h5/p/div/li/strong/b/span；短文字含區段標記後開始收價格元素，遇お問い合わせ／会社概要／関連リンク／前のページに戻る停止。排除table內元素與直接子p/div/li/span仍含價格的外容器，只收最小價格元素。缺圖可取全頁向前第一張img；此後備不保證同商品邊界，是現行限制。

## 5. 商品欄位、合併與圖片

一般區塊按每個價格切分；價格前從上一價格末端開始取名稱，先取最後一個▽▼◆◇■●・之後文字、移除商品標記前綴。若有「引號名稱」取最後一組，否則清理括號及符號；移除開頭M月D日発売、店頭受取のみ等。名稱少於兩字或僅商品詳細／商品情報／商品名／商品名／税込価格者略過。

description取價格後至下一價格起點，遇▽▼◆◇■●截斷。sale_date優先區塊中M月D日（可星期）発売原文，否則共用表前日期，沒有為null。不把新聞發布日當發售日，也不正規化sale_date。

圖片取首img的data-src→data-original→src，排除data URI，以新聞URL解相對路徑；無則共用圖，最終無圖是空字串。每篇依 `(name,price,新聞URL)` 去重；後出現者只補較長description、缺image_url或缺sale_date，不抹除已有資料。不同新聞不合併。

圖片下載使用context.request，Referer固定目前新聞首頁，逾時timeout-ms；無URL回空字串，HTTP非成功／空body／例外不產生路徑。**不檢查image MIME或magic bytes**。檔名 `<新聞序號三位>_<商品序號三位>_<安全名稱最多72字>_<URL的SHA1前10位><副檔名>`，允許jpg/jpeg/png/webp/gif，其他jpg。安全名稱只留英數、日文假名、漢字及指定連字號底線等；空則product。直接覆寫、無part或快取跳過。

## 6. 輸出契約

UTF-8、非ASCII原樣、縮排2。頂層與子層完整鍵：

| 層級 | 欄位／型別 |
|---|---|
| 頂層 | `source` 固定目前新聞首頁（即使讀年度頁）、`year/month` 整數、`scraped_at` 台北ISO秒精度、`release_count` 整數、`releases` 陣列 |
| 新聞 | `title` 字串、`published_date` 日期字串、`url` 字串、`products` 陣列 |
| 商品 | `name` 字串、`price` 税込文字、`sale_date` 字串或null、`description` 字串（可空）、`image_url` 字串（可空）、`image_path` 字串（可空） |

**圖片是單一字串，不是陣列；沒有region/image_files欄位**。image_path為指定目標路徑的as_posix，不相對於JSON檔計算。沒有Schema檔、schema_version、status/error或hash欄位。

新聞標題優先h1、.ttl h1、.title h1、main h2、#contents h2，再title的｜之前，空則列表title。發布日採全文第一個有效日文年月日，無則列表日期；可能與列表篩選日期不同，不重新篩選。**只有含商品的新聞才輸出**；release_count為保留新聞數，不是商品數。

## 7. 失敗與生命週期

年度／後備列表錯誤中止全程；每篇錯誤記日誌後續跑，不輸出失敗新聞。零商品新聞略過並警告。部分乃至所有新聞失敗後仍可寫release_count=0並退出0；不是日本7-ELEVEN新聞稿的「全失敗不覆寫」規則。

圖片失敗保留商品、image_path空字串；無body的圖片回應可直接回空字串。瀏覽器finally關閉；JSON最後才寫，舊圖片不清理。整體成功0、外層例外1、中斷130、argparse錯誤2。發布年月依台北時鐘、瀏覽器使用日本時區，須區分。正式執行確認授權與條款，不繞過拒絕存取。

## 8. 驗收與重建順序

| 編號 | 合成情境 | 預期 |
|---|---|---|
| JLN-01 | 當年列表空／歷史年度空／年度HTTP錯誤 | 僅第一種查目前首頁 |
| JLN-02 | 月份相符但非商品分類 | 排除；分類圖片標示可成立 |
| JLN-03 | 平行13商品13價格及系列圖 | 13筆配對，不合成一商品 |
| JLN-04 | 圖文交錯四格 | 兩筆，各配立即左側圖片，不交叉 |
| JLN-05 | 同名同價多處出現 | 一筆，長描述優先且不抹除有效圖日期 |
| JLN-06 | 無價格區段／僅未稅數值 | 不產生商品 |
| JLN-07 | 正文後聯絡資訊有價格 | 商品區段停止，不收聯絡區價格 |
| JLN-08 | 兩新聞一失敗／兩者全失敗 | 寫成功子集／空集合，整體可退出0 |
| JLN-09 | 圖片HTTP失敗 | image_url保留，image_path="" |

先做 `parse_release_links/section_tables/section_text_blocks/extract_products`，再做圖片與run／CLI；使用合成表格、固定時鐘及mock Playwright驗收。本表是待重建驗收規劃，不代表已有對應測試。
