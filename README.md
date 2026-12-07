# Data Collector Crawler 資料蒐集爬蟲集

便利商店與食品媒體網站的新商品、商品新聞稿與文章爬蟲合集。商品列表爬蟲採用 `convenience_store_product_collection` JSON Schema；商品新聞稿套件則依新聞稿分組輸出 JSON。

## 規格驅動開發文件（SDD）

以下 12 份文件以各套件目前的主版程式為基準，描述可據以重建相同功能的執行介面、來源探索、解析與去重規則、圖片處理、完整輸出欄位、錯誤邊界及驗收案例。範圍不包含同目錄替代版本、`backup/` 歷史版本、升級工具或測試程式。

| 主版爬蟲 | 規格文件 |
|---|---|
| DailyViewSpider | [SDD](DailyViewSpider_bundle/SDD.md) |
| FoodNextSpider | [SDD](FoodNextSpider_bundle/SDD.md) |
| Taiwan7ElevenSpider | [SDD](Taiwan7ElevenSpider_bundle/SDD.md) |
| TaiwanFamilyMartSpider | [SDD](TaiwanFamilyMartSpider_bundle/SDD.md) |
| HiLifeSpider | [SDD](HiLifeSpider_bundle/SDD.md) |
| Japan7ElevenSpider | [SDD](Japan7ElevenSpider_bundle/SDD.md) |
| JapanFamilyMartSpider | [SDD](JapanFamilyMartSpider_bundle/SDD.md) |
| LawsonSpider | [SDD](LawsonSpider_bundle/SDD.md) |
| KoreaCUSpider | [SDD](KoreaCUSpider_bundle/SDD.md) |
| Japan7ElevenProductNewsSpider | [SDD](Japan7ElevenProductNewsSpider_bundle/SDD.md) |
| JapanFamilyMartProductNewsSpider | [SDD](JapanFamilyMartProductNewsSpider_bundle/SDD.md) |
| JapanLawsonProductNewsSpider | [SDD](JapanLawsonProductNewsSpider_bundle/SDD.md) |

SDD 明列現行實作與舊說明不同之處及已知限制；重建時不得直接假設所有套件共用參數、圖片欄位或錯誤策略。驗收案例為重建時應落實的測試規劃，不代表已有對應自動測試。後續調整主版行為時，應同步更新其規格文件。

## 🌐 爬蟲列表

### 台灣

#### [Taiwan7ElevenSpider_bundle](Taiwan7ElevenSpider_bundle)
擷取台灣 7-ELEVEN 新商品列表。

- **來源**：7-ELEVEN 官網商品頁
- **主要欄位**：商品名、價格、商品描述、商品圖片
- **版本**：v1.6 修正價格內層誤認問題
- **執行**：`python Taiwan7ElevenSpider.py`

#### [TaiwanFamilyMartSpider_bundle](TaiwanFamilyMartSpider_bundle)
擷取台灣全家便利商店「美味鮮食」完整商品資訊。

- **來源**：Family Mart 官網「美味鮮食」分類
- **特色**：逐筆點擊商品卡取得完整描述（非卡片省略版）
- **主要欄位**：商品名、價格、完整描述、商品分類、商品圖片
- **執行**：`python TaiwanFamilyMartSpider.py --headed --raw-dir ./raw_tfm --output ./taiwan_familymart_new_products.json --verbose`

#### [HiLifeSpider_bundle](HiLifeSpider_bundle)
擷取萊爾富鮮食新品。

- **來源**：萊爾富官網鮮食新品頁
- **技術**：Playwright 渲染 JavaScript，支援向下捲動觸發延遲載入
- **主要欄位**：商品名、價格、商品描述、發售日、商品圖片
- **新品判定**：商品卡需有「新品」、「新上市」或 `New` 標誌
- **執行**：`python HiLifeSpider.py --raw-dir raw_hilife --verbose`

#### [DailyViewSpider_bundle](DailyViewSpider_bundle)
擷取網路溫度計（DailyView）過去一年美食文章。

- **來源**：DailyView 美食頻道
- **特色**：依文章日期而非固定頁數翻頁，可涵蓋完整年份
- **主要欄位**：文章標題、內文、發布日期、作者、文章連結
- **輸出格式**：JSON、JSONL、原始 HTML
- **執行**：`python DailyViewSpider.py`
- **進階**：`python DailyViewSpider.py --start-date 2025-10-29 --end-date 2026-10-29 --output dailyview_food_articles.json --verbose`

#### [FoodNextSpider_bundle](FoodNextSpider_bundle)
擷取食力（FoodNEXT）最新 30 篇美食文章。

- **來源**：食力「美味食勢」版塊
- **主要欄位**：文章標題、清理後內文、發布日期、文章連結
- **特色**：可選圖片下載、支援 HTML 原始保存
- **執行**：`python FoodNextSpider.py`
- **含圖片**：`python FoodNextSpider.py --limit 30 --images-dir images --output foodnext_articles.json --verbose`

### 日本

#### [Japan7ElevenSpider_bundle](Japan7ElevenSpider_bundle)
擷取日本 7-ELEVEN 每週新商品，跨地區去重。

- **來源**：7-ELEVEN 官網「今週の新商品」
- **覆蓋範圍**：北海道、東北、關東、甲信越、北陸、東海、近畿、中國、四國、九州、沖繩
- **去重方式**：優先用官方商品 ID；無 ID 時以商品名、價格、發售日、圖片建立雜湊
- **主要欄位**：日文商品名、未稅/含稅價格、發售日、販售地區、商品圖片、商品連結
- **更新週期**：官網每週二更新，建議每週三執行
- **執行**：`python Japan7ElevenSpider.py --raw-dir ./raw_sej --output ./japan_7eleven_new_products.json --verbose`

#### [JapanFamilyMartSpider_bundle](JapanFamilyMartSpider_bundle)
擷取日本 FamilyMart 每週新商品。

- **來源**：FamilyMart 官網「今週の新商品」
- **特色**：全商品抓取，可選逐筆進入詳細頁補抓完整資訊
- **主要欄位**：日文商品名、商品分類、未稅/含稅價格、發售地域、發售日、商品描述、規格、商品圖片
- **執行模式**：
  - 完整模式（逐筆詳細頁）：`python JapanFamilyMartSpider.py --raw-dir ./raw_jfm --output ./japan_familymart_new_products.json --verbose`
  - 列表模式（快速）：`python JapanFamilyMartSpider.py --list-only --output ./japan_familymart_new_products.json --verbose`

#### [LawsonSpider_bundle](LawsonSpider_bundle)
擷取日本 Lawson 新商品，逐日期頁抓取。

- **來源**：Lawson 官網「新商品」頁面
- **流程**：讀取所有「發售開始日」分頁 → 逐頁擷取商品 → 進入商品詳細頁補抓描述與規格
- **主要欄位**：商品名、含稅價格、發售日、熱量、限制說明、商品圖片、商品網址、商品描述、規格
- **去重**：使用官方商品 ID
- **執行**：
  - 完整模式：`python LawsonSpider.py --output ./lawson_new_products.json --image-dir ./images --raw-dir ./raw_html --verbose`
  - 列表模式：`python LawsonSpider.py --list-only --output lawson_new_products.json --verbose`

### 日本商品新聞稿

以下三個 `ProductNewsSpider` 套件依**新聞稿發布年月**篩選「商品」新聞，再解析內文中的商品，與上述每週新品列表爬蟲用途不同。執行指令請在各套件目錄內使用；三者均需安裝 Playwright 與 Chromium。

#### [Japan7ElevenProductNewsSpider_bundle](Japan7ElevenProductNewsSpider_bundle)
擷取日本 7-ELEVEN 商品新聞稿，解析具有價格的商品並下載圖片。

- **來源**：7-ELEVEN 官網 2026 年新聞稿列表中的「商品」分類
- **主要欄位**：新聞標題、發布日期、原文網址，以及商品名、價格文字、發售日、販售地域、描述與圖片
- **執行**：`python Japan7ElevenProductNewsSpider.py --year 2026 --month 12 --output-dir ./output`
- **預設輸出**：`output/japan_7eleven_products.json`、`output/japan_7eleven_products.schema.json` 與 `output/images/`
- **診斷選項**：`--debug` 顯示詳細日誌、`--headed` 顯示瀏覽器；可重複使用 `--url <新聞網址>` 直接指定新聞稿，略過列表篩選
- **年份限制**：目前列表網址固定為 2026 年；`--year` 只調整日期篩選，不會切換年度列表。未指定月份時使用執行環境當月

#### [JapanFamilyMartProductNewsSpider_bundle](JapanFamilyMartProductNewsSpider_bundle)
擷取日本 FamilyMart 指定年月的「商品」新聞稿，解析各「【商品詳細】」區段並下載商品圖片。

- **來源**：FamilyMart 官網對應年度新聞稿列表
- **主要欄位**：新聞標題、發布日期、原文網址，以及商品名、價格文字、發售日、販售地域、描述與圖片
- **執行**：`python JapanFamilyMartProductNewsSpider.py --year 2026 --month 12`
- **預設年月**：日本時間當月
- **預設輸出**：`familymart_product_news.json` 與 `images/`；可用 `--output`、`--images-dir` 更改路徑
- **診斷選項**：`--headed --log-level DEBUG`
- **套件說明**：[README_JapanFamilyMartProductNewsSpider.md](JapanFamilyMartProductNewsSpider_bundle/README_JapanFamilyMartProductNewsSpider.md)

#### [JapanLawsonProductNewsSpider_bundle](JapanLawsonProductNewsSpider_bundle)
擷取日本 Lawson 指定年月、標示為「商品」的新聞稿，僅保留商品相關區段中具有價格的商品，並下載圖片。

- **來源**：Lawson 官網對應年度新聞稿列表；當年度列表無符合項目時，再查詢目前新聞首頁
- **主要欄位**：新聞標題、發布日期、原文網址，以及商品名、價格文字、發售日、描述與圖片
- **執行**：`python JapanLawsonProductNewsSpider.py --year 2026 --month 12`
- **預設年月**：台北時間當月
- **預設輸出**：`lawson_product_news.json` 與 `images/`；可用 `--output`、`--images-dir` 更改路徑
- **診斷選項**：`--limit 2 --headed --log-level DEBUG` 僅處理前兩篇；`--limit 0` 為全部
- **套件說明**：[README_JapanLawsonProductNewsSpider.md](JapanLawsonProductNewsSpider_bundle/README_JapanLawsonProductNewsSpider.md)

### 韓國

#### [KoreaCUSpider_bundle](KoreaCUSpider_bundle)
擷取韓國 CU 便利商店 PB 新商品。

- **來源**：CU 官網 PB 商品搜尋頁
- **新品判定**：商品圖片需有 `New` 標誌
- **主要欄位**：韓文商品名、韓元價格、商品描述、商品標籤、商品圖片、商品網址
- **執行模式**：
  - **基礎模式（推薦）**：直接擷取詳細頁資訊，不需 AOAI
    ```powershell
    python KoreaCUSpider.py --detail-wait-ms 250 --work-dir ./korea_cu_work --output ./korea_cu_new_products.json --verbose
    ```
  - **含視覺確認模式**：搭配 Azure OpenAI GPT-5.4 確認新品、OCR 與翻譯
    ```powershell
    $env:AZURE_OPENAI_ENDPOINT="https://YOUR-RESOURCE.openai.azure.com"
    $env:AZURE_OPENAI_API_KEY="YOUR-KEY"
    $env:AZURE_OPENAI_DEPLOYMENT="YOUR-GPT-5.4-DEPLOYMENT"
    
    python KoreaCUSpider.py --aoai --detail-wait-ms 250 --work-dir ./korea_cu_work --output ./korea_cu_new_products.json --verbose
    ```
  - **瀏覽器除錯模式**：`python KoreaCUSpider.py --headed --work-dir ./korea_cu_work --output ./korea_cu_new_products.json --verbose`

- **版本特性**：
  - v1.3：詳細頁優先，詳細資訊不送 AOAI
  - v1.4：詳細頁只擷取商品名、價格、描述、標籤四欄，不保存整頁背景

---

## 📋 通用功能

### 共同輸出格式

便利商店商品列表爬蟲輸出 `convenience_store_product_collection` JSON Schema 1.0，包含：

- `product_name`：商品名
- `price.amount`、`price.currency`、`price.raw_text`：價格
- `description`：商品描述
- `release.release_date`：發售日
- `availability.sale_regions`：販售地域/地區
- `media.image_urls`、`media.image_paths`：商品圖片
- `links.product_url`：商品連結
- `first_seen_at`：第一次觀測時間
- `content_hash`：內容雜湊
- 其他欄位：`status`、`error`、`extraction`、`newness` 等

### 商品新聞稿輸出格式

三個 `ProductNewsSpider` 套件使用新聞稿分組格式，**不是** `convenience_store_product_collection`，匯入下游系統時需分別處理：

- 頂層：`source`、`year`、`month`、`scraped_at`、`release_count`、`releases`
- 每篇新聞：`title`、`published_date`、`url`、`products`
- 每項商品：`name`、`price`、`sale_date`、`description`；`price` 為文字，不是 `price.amount` 物件
- 7-ELEVEN 與 FamilyMart 另有 `region`，圖片欄位為陣列 `image_url`、`image_files`
- Lawson 的圖片欄位為字串 `image_url`、`image_path`，沒有 `region` 欄位

`release_count` 是新聞稿篇數，不是商品數；新聞發布日期與商品發售日期分別保存。

### 共同特性

以下為既有商品列表與食品媒體爬蟲的常見功能；新增商品新聞稿套件的參數與錯誤處理依各自實作，不應直接套用。

- **防控重試**：針對 HTTP 429、5xx 提供受控重試
- **單筆失敗不中斷**：一筆商品失敗不會停止整批爬蟲，錯誤會寫入輸出
- **原始 HTML 保存**：支援 `--raw-dir` 保存原始 HTML，便於網站改版後重新解析
- **限速保護**：預設請求間隔 0.8～1.5 秒，可調整
- **詳細模式**：多數爬蟲支援列表模式（快速）與詳細模式（完整資訊）

---

## 🛠️ 通用環境設置

### 基礎環境

既有爬蟲的基礎環境為 Python 3.8+；新增商品新聞稿套件建議使用 Python 3.10+，並依所安裝依賴的版本要求選擇 Python。建議使用虛擬環境：

```bash
python -m venv .venv
source .venv/bin/activate  # Linux/macOS
# 或
.venv\Scripts\Activate.ps1  # Windows PowerShell
```

### 一鍵安裝（推薦）

根目錄提供統一的 `requirements.txt`，包含所有爬蟲所需的依賴：

```bash
# 安裝所有依賴
pip install -r requirements.txt

# 若需動態網頁渲染，額外執行
playwright install chromium
```

### 分類安裝（選擇性）

| 場景 | 檔案 | 說明 |
|------|------|------|
| 全功能 | `requirements.txt` | 所有爬蟲（包含 Playwright） |
| 最輕量 | `requirements-minimal.txt` | 僅 HTML 爬蟲（不含 Playwright） |
| Azure OpenAI | `requirements-azure.txt` | KoreaCUSpider 可選功能（需先裝基礎） |
| 開發環境 | `requirements-dev.txt` | 包含測試、格式化工具 |

### Playwright 瀏覽器

需要瀏覽器的爬蟲（HiLife、Korea CU、Taiwan FamilyMart，以及三個日本商品新聞稿套件）需安裝 Playwright 瀏覽器：

```bash
pip install playwright
playwright install chromium
```

### 日本商品新聞稿套件安裝

可在儲存庫根目錄依上述方式安裝統一的 `requirements.txt` 與 Chromium。若只安裝單一套件，請先進入對應目錄：

- **7-ELEVEN**：未附獨立依賴檔，執行 `python -m pip install -r ../requirements.txt`
- **FamilyMart、Lawson**：各自附有依賴檔，執行 `python -m pip install -r requirements.txt`

接著執行 `python -m playwright install chromium`。可用各程式的 `--help` 查看完整參數；這三個套件不使用通用的 `--verbose`、`--raw-dir` 或 `--list-only`。

### 詳細安裝指南

完整的安裝步驟與選項說明請參考 [INSTALLATION.md](INSTALLATION.md)。

---

## 📝 通用命令行參數

大多數爬蟲支援以下參數：

| 參數 | 說明 |
|------|------|
| `--output <file>` | 輸出 JSON 檔案路徑（預設：`<spider>_new_products.json`） |
| `--raw-dir <dir>` | 保存原始 HTML 的目錄 |
| `--jsonl <file>` | 同時輸出 JSONL 格式 |
| `--verbose` | 詳細日誌輸出 |
| `--delay <秒>` | 請求間隔秒數 |
| `--images-dir <dir>` | 圖片下載目錄（支援的爬蟲） |
| `--list-only` | 僅抓列表，跳過詳細頁（支援的爬蟲） |
| `--headed` | 瀏覽器視窗模式（Playwright 爬蟲） |

---

## ⚖️ 合規與授權

- **DailyView**：文章圖文未經授權不得轉載、改寫，建議只顯示標題、摘要、日期與原文連結
- **FoodNext**：正式排程前確認網站 robots.txt、使用條款與內容授權
- **萊爾富（HiLife）**：
  - 若取得 HTTP 403，先確認 robots.txt 與使用條款
  - 程式不實作 CAPTCHA、登入繞過或其他存取控制繞過
  - 正式環境建議向網站取得許可
- **Korea CU**：商品卡圖片會傳送至 Azure OpenAI（若啟用 AOAI），正式使用前確認組織資料治理、區域部署、日誌保留及成本政策
- **所有爬蟲**：正式排程前請確認相關網站的 robots.txt、使用條款與內容授權

---

## 📊 定期執行建議

| 爬蟲 | 週期 | 原因 |
|------|------|------|
| Taiwan 7-ELEVEN | 每週 | 新品更新週期 |
| Taiwan FamilyMart | 每週 | 新品更新週期 |
| HiLife | 每週 | 建議每週一次，兩週內商品可能上下架 |
| DailyView | 每天或每週 | 即時文章發布 |
| FoodNext | 每天或每週 | 即時文章發布 |
| Japan 7-ELEVEN | 每週三 | 官網每週二更新 |
| Japan FamilyMart | 每週 | 新品更新週期 |
| Lawson | 每週 | 新品更新週期 |
| Japan 7-ELEVEN 商品新聞稿 | 每天一次 | 追蹤指定月份新增的商品新聞稿，不依每週新品列表更新日 |
| Japan FamilyMart 商品新聞稿 | 每天一次 | 追蹤指定月份新增的商品新聞稿與商品詳細資訊 |
| Japan Lawson 商品新聞稿 | 每天一次 | 追蹤指定月份新增的商品新聞稿與有價格的商品資訊 |
| Korea CU | 每週 | 新品更新週期 |

注：文章爬蟲（DailyView、FoodNext）支援自訂日期範圍，可與便利商店爬蟲錯開執行時間避免負載集中。

商品新聞稿排程建議明確傳入 `--year`、`--month`，並錯開三個套件的執行時間。每次會重新抓取指定月份，而非只抓增量；建議依年月分開保存輸出，避免覆蓋歷史資料。月初可額外補抓前一個月，以補齊月底發布或後續更新的內容。7-ELEVEN 目前固定讀取 2026 年列表，跨年度排程前須先調整程式，僅修改 `--year` 不會切換來源年度。

---

## 🔍 資料品質保證

### 去重機制

- **優先級排序**：官方商品 ID > 商品名/價格/日期組合 > 圖片網址組合
- **跨地區合併**：日本爬蟲支援多地區商品去重並合併到 `availability.sale_regions`

### 新品判定

- **便利商店**：依據網站標誌（`New`、「新品」標籤等），不推測
- **食品媒體**：文章自動視為新內容（依發布日期）

### 缺失值處理

- **不推測、不冒充**：缺失欄位使用 `null`，而非推測值或用發布日冒充
- **警告記錄**：異常或不完整資訊會在 `extraction.warnings` 中記錄

---

## 📚 目錄結構

```
data_collector_crawler/
├── Taiwan7ElevenSpider_bundle/
│   ├── Taiwan7ElevenSpider.py
│   ├── requirements_taiwan_7eleven.txt
│   └── README_Taiwan7ElevenSpider_v1.6.md
├── TaiwanFamilyMartSpider_bundle/
│   ├── TaiwanFamilyMartSpider.py
│   ├── requirements_taiwan_familymart.txt
│   └── README_TaiwanFamilyMartSpider_full_description.md
├── HiLifeSpider_bundle/
│   ├── HiLifeSpider.py
│   ├── requirements_hilife.txt
│   └── README_HiLifeSpider.md
├── DailyViewSpider_bundle/
│   ├── DailyViewSpider.py
│   ├── DailyViewSpider_v2.2.py
│   ├── requirements_dailyview.txt
│   └── README_DailyViewSpider.md
├── FoodNextSpider_bundle/
│   ├── FoodNextSpider.py
│   ├── upgrade_foodnext_v2_2_base64.py
│   ├── requirements_foodnext.txt
│   └── README_FoodNextSpider.md
├── Japan7ElevenSpider_bundle/
│   ├── Japan7ElevenSpider.py
│   ├── requirements_japan_7eleven.txt
│   └── README_Japan7ElevenSpider.md
├── JapanFamilyMartSpider_bundle/
│   ├── JapanFamilyMartSpider.py
│   ├── JapanFamilyMartSpider_detail_product_name.py
│   ├── requirements_japan_familymart.txt
│   └── README_JapanFamilyMartSpider.md
├── LawsonSpider_bundle/
│   ├── LawsonSpider.py
│   ├── requirements_lawson.txt
│   └── README_LawsonSpider.md
├── Japan7ElevenProductNewsSpider_bundle/
│   ├── Japan7ElevenProductNewsSpider.py
│   ├── japan_7eleven_products.json
│   └── japan_7eleven_products.schema.json
├── JapanFamilyMartProductNewsSpider_bundle/
│   ├── JapanFamilyMartProductNewsSpider.py
│   ├── familymart_product_news.json
│   ├── requirements.txt
│   └── README_JapanFamilyMartProductNewsSpider.md
├── JapanLawsonProductNewsSpider_bundle/
│   ├── JapanLawsonProductNewsSpider.py
│   ├── lawson_product_news.json
│   ├── requirements.txt
│   └── README_JapanLawsonProductNewsSpider.md
├── KoreaCUSpider_bundle/
│   ├── KoreaCUSpider.py
│   ├── KoreaCUSpider_v1.py
│   ├── requirements_korea_cu.txt
│   └── README_KoreaCUSpider.md
└── README.md
```

---

## 🚀 快速開始

### 1. 複製並進入目錄

```bash
cd data_collector_crawler
```

### 2. 選擇一個爬蟲

以台灣 7-ELEVEN 為例：

```bash
cd Taiwan7ElevenSpider_bundle
```

### 3. 安裝依賴

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements_taiwan_7eleven.txt
```

### 4. 執行爬蟲

```bash
python Taiwan7ElevenSpider.py --output taiwan_7eleven_products.json --verbose
```

### 5. 檢查輸出

```bash
# 查看前幾筆
head -50 taiwan_7eleven_products.json
```

---

## 🐛 故障排除

### 常見問題

| 問題 | 解決方案 |
|------|--------|
| `ModuleNotFoundError` | 確認虛擬環境已激活，重新執行 `pip install -r requirements_*.txt` |
| Playwright 錯誤 | 執行 `playwright install chromium` |
| HTTP 403 / 被拒絕存取 | 檢查網站 robots.txt，確認授權，不使用代理或繞過機制 |
| 網頁版面改變無法抓取 | 檢查 `--raw-dir` 中保存的 HTML，調整選擇器，或參考各爬蟲 README 的 DOM 結構說明 |
| 圖片下載失敗 | 檢查網路連接、磁碟空間與圖片 URL 有效性 |

### 調試技巧

- 使用 `--verbose` 查看詳細日誌
- 查看 `--raw-dir` 中的原始 HTML 與截圖
- 對單筆 URL 測試：大多數爬蟲支援 `--input-html` 或類似參數進行離線解析
- 檢查 JSON 輸出中的 `error` 與 `extraction.warnings` 欄位

---

## 📄 授權

各爬蟲程式按相關網站的 robots.txt、使用條款與內容授權提供。正式使用前請自行確認授權。

---

## 📧 聯絡

如有問題或建議，請提出 Issue 或 Pull Request。