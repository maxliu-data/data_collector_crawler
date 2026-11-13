# Data Collector Crawler 資料蒐集爬蟲集

便利商店與食品媒體網站的新商品爬蟲合集，統一輸出為 `convenience_store_product_collection` JSON Schema。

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

所有便利商店爬蟲統一輸出 `convenience_store_product_collection` JSON Schema 1.0，包含：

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

### 共同特性

- **防控重試**：針對 HTTP 429、5xx 提供受控重試
- **單筆失敗不中斷**：一筆商品失敗不會停止整批爬蟲，錯誤會寫入輸出
- **原始 HTML 保存**：支援 `--raw-dir` 保存原始 HTML，便於網站改版後重新解析
- **限速保護**：預設請求間隔 0.8～1.5 秒，可調整
- **詳細模式**：多數爬蟲支援列表模式（快速）與詳細模式（完整資訊）

---

## 🛠️ 通用環境設置

### 基礎環境

所有爬蟲均需 Python 3.8+。建議使用虛擬環境：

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

需要動態渲染的爬蟲（HiLife、Korea CU、Taiwan FamilyMart）需安裝 Playwright 瀏覽器：

```bash
pip install playwright
playwright install chromium
```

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
| Korea CU | 每週 | 新品更新週期 |

注：文章爬蟲（DailyView、FoodNext）支援自訂日期範圍，可與便利商店爬蟲錯開執行時間避免負載集中。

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