# KoreaCUSpider

從韓國 CU PB 商品搜尋頁擷取全部新品：

1. 進入 `https://cu.bgfretail.com/product/pb.do?category=product`。
2. 點選 `최신등록순`（最新上架優先）。
3. 持續點選 `더보기`（更多商品），直到按鈕消失或商品不再增加。
4. 只保留商品圖片區有 `New` 標誌的商品。
5. 可將每張新品商品卡截圖送至 Azure OpenAI GPT-5.4，確認 New、OCR 韓文名稱、翻譯繁體中文、讀取韓元價格。
6. 輸出統一的 `convenience_store_product_collection` JSON Schema 1.0。

## 安裝

```powershell
pip install -r requirements_korea_cu.txt
playwright install chromium
```

## 先以 DOM 模式測試
python .\KoreaCUSpider.py --headed --work-dir ".\korea_cu_work" --output ".\korea_cu_new_products.json"  --verbose
```powershell
python .\KoreaCUSpider.py `
  --headed `
  --work-dir ".\korea_cu_work" `
  --output ".\korea_cu_new_products.json" `
  --verbose
```

## Azure OpenAI GPT-5.4

請將部署名稱設為 Azure AI Foundry / Azure OpenAI 上實際建立的 GPT-5.4 deployment 名稱，不一定等於基礎模型名稱。

```powershell
$env:AZURE_OPENAI_ENDPOINT="https://YOUR-RESOURCE.openai.azure.com"
$env:AZURE_OPENAI_API_KEY="YOUR-KEY"
$env:AZURE_OPENAI_DEPLOYMENT="YOUR-GPT-5.4-DEPLOYMENT"
$env:AZURE_OPENAI_API_VERSION="2025-04-01-preview"

python .\KoreaCUSpider.py `
  --aoai `
  --headed `
  --work-dir ".\korea_cu_work" `
  --output ".\korea_cu_new_products.json" `
  --verbose
```

## CDP 模式

若網站拒絕 Playwright 新瀏覽器，可連接已啟動的 Chrome：

```powershell
python .\KoreaCUSpider.py `
  --cdp-url "http://127.0.0.1:9222" `
  --aoai `
  --work-dir ".\korea_cu_work" `
  --output ".\korea_cu_new_products.json" `
  --verbose
```

## 資料判定

- DOM 中的 New 標誌是初步篩選條件。
- 啟用 AOAI 後，GPT-5.4 再做視覺確認、OCR 與翻譯。
- AOAI 高信心判定非新品時才排除，預設門檻 `0.65`。
- DOM 與 AOAI 價格不同時，輸出 AOAI 價格並加入 warning。
- CU 頁面沒有正式發售日，因此 `release.release_date` 輸出 `null`，不可用爬取日冒充。

## 注意

商品卡圖片會傳送至 Azure OpenAI。正式使用前請確認組織的資料治理、區域部署、日誌保留及成本政策。API key 只讀取環境變數，不寫入程式或 JSON。

## 點擊每個新品商品圖取得更多資訊（v1.1）

在全部商品展開並完成 New 篩選後，程式會逐筆點擊新品商品圖，支援三種介面：

- 同頁商品詳細彈窗
- 另開新頁籤
- 原頁導向商品詳細頁

程式會保存：

- `raw_cu/cu_detail_0001.txt`：詳細介面的原始可見文字
- `raw_cu/cu_detail_0001.png`：詳細介面截圖
- JSON `description`：清理後的韓文商品描述
- JSON `media.detail_image_urls`：詳細介面中的圖片網址
- JSON `links.product_url`：實際商品詳細頁網址，若有
- JSON `extraction.description_method`：`clicked_modal`、`clicked_popup_page` 或 `clicked_same_page`

如果商品以原頁導向詳細頁，程式取得資料後會返回商品搜尋頁，重新套用最新上架排序並重新展開所有商品，再繼續處理下一筆。

## 詳細內容效能優化（v1.2）

- New 商品卡只定位一次，不再每筆重新掃描整頁 DOM。
- 詳細內容等待時間與列表等待分離，預設由 1,600 ms 降為 250 ms。
- 預設不保存每筆詳細介面 PNG，只保存文字，避免大量全元素截圖 I/O。
- 仍保留原本的每筆商品卡截圖，供 Azure OpenAI 分析。

快速模式：

```powershell
python .\KoreaCUSpider.py --aoai --detail-wait-ms 250 --work-dir .\korea_cu_work --output .\korea_cu_new_products.json --verbose
```

如需詳細頁截圖稽核：

```powershell
python .\KoreaCUSpider.py --save-detail-screenshots --detail-wait-ms 500 ...
```

若網站/網路較慢，可把 `--detail-wait-ms` 調至 500 或 800；不建議再使用列表頁的 1,600 ms。

## 詳細頁優先，不送 AOAI（v1.3）

v1.3 的主要資料來源改為商品詳細介面：

1. 列表商品圖的 `New` 標誌判定新品。
2. 點擊商品圖。
3. 從詳細頁或彈窗 DOM 直接取得韓文商品名稱、韓元價格、韓文描述、詳細圖片與商品網址。
4. 預設不呼叫 Azure OpenAI，也不傳送商品圖片。
5. 只有加上 `--aoai`，且詳細頁與列表仍缺少商品名稱或價格時，才以 AOAI 作為 fallback。

建議執行方式，不使用 AOAI：

```powershell
python .\KoreaCUSpider.py `
  --detail-wait-ms 250 `
  --work-dir ".\korea_cu_work" `
  --output ".\korea_cu_new_products.json" `
  --verbose
```

此模式不需要設定 `AZURE_OPENAI_ENDPOINT`、`AZURE_OPENAI_API_KEY` 或 deployment。

注意：不使用翻譯服務時，`product_name_zh_tw` 與 `description_zh_tw` 保持 `null`；韓文原文仍完整保存在 `product_name` 與 `description`。若未來需要繁體中文，可另外對純文字做批次翻譯，不必把商品圖片送至 AOAI。

## 詳細頁僅擷取紅框四欄（v1.4）

點擊 New 商品圖後，詳細頁只取得以下四項：

1. 商品名稱
2. 價格
3. 商品描述
4. 標籤

程式不再保存或解析整個頁面的導覽列、分類選單、頁尾、社群按鈕與其他背景文字。每筆詳細資料會保存為：

```text
raw_cu/cu_detail_0001.json
```

格式：

```json
{
  "product_name": "도)과도토라강정떡",
  "price_krw": 9900,
  "description": "韓文商品描述",
  "tags": ["도시락", "간편식"]
}
```

統一輸出 JSON 中：

- `product_name`：韓文商品名稱
- `price.amount`：韓元價格
- `description`：韓文商品描述
- `category.tags`：韓文標籤陣列
