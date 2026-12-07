# DailyViewSpider 規格驅動開發文件

## 1. 目的與相容基準

依本文件重建 `DailyViewSpider.py`：發現 DailyView「每日調查－美食」指定日期範圍內的文章，取得標題、正文、日期與作者，輸出 JSON 與可選 JSONL。基準為 2026-12-07 儲存庫主版；不包含 `DailyViewSpider_v2.2.py`，**主版不擷取或下載圖片**。

本文件的「必須」表示相容要求，不代表新增功能。網站內容與執行時間可變；同一組 HTML、時鐘與網路回應下，重建結果的欄位、排序、篩選及失敗語意必須一致。

## 2. 執行介面

使用 Python 3.10+ 作為重建環境，依賴 `requests`、`beautifulsoup4`、`urllib3`；版本範圍見 `requirements_dailyview.txt`。不需要瀏覽器。

```bash
python -m pip install -r requirements_dailyview.txt
python DailyViewSpider.py --start-date 2026-11-01 --end-date 2026-11-30 --output dailyview_food_articles.json --jsonl dailyview_food_articles.jsonl --raw-dir raw_html
```

指令從本目錄執行；相對路徑以執行時工作目錄為基準。

| 參數 | 型別／預設 | 契約 |
|---|---|---|
| `--months` | 整數／12 | 未指定開始日期時回溯的月數 |
| `--start-date` | 日期／未指定 | `YYYY-MM-DD`，含當日 |
| `--end-date` | 日期／台北當日 | `YYYY-MM-DD`，含當日 |
| `--output` | 路徑／`dailyview_food_articles.json` | 完整覆寫集合 |
| `--jsonl` | 路徑／未指定 | 每行一筆文章，與 JSON 陣列同序 |
| `--raw-dir` | 路徑／未指定 | 自動建立，保存 `<article_id>.html` |
| `--max-pages` | 整數／200 | 列表頁安全上限 |
| `--timeout` | 秒數／20.0 | HTTP 逾時，必須大於 0 |
| `--delay` | 秒數／1.5 | 頁面及文章之間等待，必須非負 |
| `--verbose` | 旗標／關閉 | DEBUG；否則 INFO |

開始日期不可晚於結束日期；頁數至少 1。回溯月份須大於 0，月底日期須縮至目標月份最後一天，例如 3 月 31 日回溯一個月為 2 月最後一天。明確開始日期優先於月數。內部抖動固定為均勻分布 0～0.5 秒，沒有對應 CLI。

## 3. 來源與發現流程

來源為 `https://dailyview.tw/history/food`，文章只接受 `https://dailyview.tw/daily/<數字ID>`。網址正規化須小寫化協定及主機、移除尾斜線、查詢字串與片段。

1. 從第一頁開始掃描全部 `a[href]`；同頁網址去重。從連結本身向上最多檢查六層文字，找 `20xx` 年的 `YYYY/MM/DD`、`YYYY.MM.DD` 或 `YYYY-MM-DD`。無有效日期則警告並略過，不猜日期。
2. 只收開始與結束日期之間的網址，跨頁去重。當頁最舊日期嚴格早於開始日即停止，等於開始日仍可繼續。
3. 下一頁優先為 `rel=next`、`aria-label` 或 `title` 含「下一」的連結，再找文字 `下一頁`、`下頁`、`>`、`»`、`Next`；皆無則使用來源加 `?page=N`。
4. 首頁沒有可解析文章須失敗；後續空頁、下一頁等於目前頁或達頁數上限則停止。沒有符合日期文章須失敗。上限耗盡不額外報錯，也沒有完整的已造訪頁集合。
5. 收集結果依 `(列表日期, 正規化網址)` 反向排序，再逐篇抓取。次序是網址字串排序，**不是 ID 數值排序**。

日期停止規則假定列表由新到舊；不能宣稱可處理任意亂序列表。文章內日期只用於輸出，不會再次套用日期篩選。

## 4. 文章解析規則

| 欄位 | 解析優先序 |
|---|---|
| 標題 | `article h1` → `main h1` → `h1` → `meta[property="og:title"]` |
| 日期 | `article:published_time` → `meta[name=date]` → `time[datetime]` → h1 起最多四層文字；使用與列表相同日期解析 |
| 作者 | `meta[name=author]`，否則 h1 父層中的 `by` 或「作者」後 2～20 個非空白、非分隔符字元 |
| 正文 | 依下述容器與長度門檻 |

正文依序檢查 `article` 下 `.article-content`、`.article_body`、`.article-body`、`.content`，`main` 下前三者，再檢查全域 `.article-content`、`.article_body`、`.article-body`、`.post-content`、`.editor-content`、`article`。第一個產生至少 150 字元候選的選擇器即停止，取該選擇器中最長正文。皆無則在 `main` 或 `body` 的 `section/div` 找至少 300 字元的最長正文。

清理須複製容器，移除 `script/style/noscript/svg/iframe/form/button/nav/footer/aside` 與 `.breadcrumb/.share/.social/.recommend/.related/.advertisement/.ad/.tags/.pagination/.newsletter`。以 `p/h2/h3/h4/li/blockquote` 為段落，沒有段落則使用容器全文。壓縮空白、略過重複段落；長度不超過 14 且含「熱門文章、推薦文章、延伸閱讀、上一篇、下一篇、分享、訂閱電子報、回首頁、看更多」的段落剔除。最後以兩個換行連接。

標題或正文缺失即整筆失敗；日期及作者可為 `null`。`content_hash` 為 UTF-8 正文的 SHA-256，前綴 `sha256:`。

## 5. 輸出契約

JSON 採 UTF-8、保留非 ASCII 字元、縮排 2；不自動建立 JSON／JSONL 的父目錄。頂層完整欄位：

| 欄位 | 型別／值 |
|---|---|
| `schema_version`、`record_type` | `"1.1"`、`"article_collection"` |
| `source`、`source_section`、`source_url` | `"DailyView"`、`"每日調查－美食"`、來源網址 |
| `crawl_scope` | `{type:"date_range", limit:null, start_date:日期字串, end_date:日期字串}` |
| `count`、`success_count`、`failed_count` | 整數；總筆數及依文章狀態計數，總數包含失敗文章 |
| `articles` | 以下文章物件陣列 |

文章的完整欄位為 `title`、`content`、`url`、`published_date`、`author`、`article_id`、`scraped_at`、`content_hash`、`status`、`error`。`url/article_id/scraped_at/status` 為字串，其餘為字串或 `null`；日期為 `YYYY-MM-DD`，時間為台北 UTC+08:00 ISO 8601 秒精度。

成功時 `status="success"`、`error=null`。失敗時保留網址、ID、開始處理該篇的時間，其餘擷取欄位及雜湊均為 `null`，`status="failed"`、`error` 為例外文字。JSONL 只寫文章物件，不含集合資訊。

## 6. 網路、錯誤及副作用

GET 使用 Session，連線／讀取／狀態重試總額 3、退避係數 1，針對 429、500、502、503、504，遵守 `Retry-After`。重試後 429 明確報錯，其他 HTTP 錯誤由 HTTP 狀態檢查拋出；缺少編碼或為 ISO-8859-1 時採推測編碼或 UTF-8。

列表錯誤中止全程；文章錯誤記錄日誌及失敗列，繼續後續文章。退出碼：全部文章成功為 0、有失敗文章且完成輸出為 2、主流程例外為 1、捕捉到中斷為 130；CLI 格式錯誤由 argparse 回傳 2。無效回溯月數在主流程 try 外拋錯，不能期待一份錯誤 JSON。

無增量資料庫，時間及輸出每次重建。原始 HTML 於解析前保存，因此文章解析失敗仍可能留下 HTML。不得以抓取日補齊發布日；正式連線須遵守來源網站條款、robots.txt 與圖文授權。

## 7. 驗收案例

採合成 HTML、固定時鐘、模擬 Session 與 sleep，不以網站即時篇數作斷言。

| 編號 | 輸入／情境 | 必須得到的結果 |
|---|---|---|
| DV-01 | 結束日 2026-03-31、回溯 1 月 | 開始日 2026-02-28 |
| DV-02 | 列表含起訖當日、範圍外、重複及無日期連結 | 邊界納入、範圍外與無日期排除、網址僅一次 |
| DV-03 | 當頁最舊等於開始日，下一頁早一天 | 仍讀下一頁，之後停止 |
| DV-04 | 同選擇器有 149、150、180 字元正文 | 選 180 字元；清理後才計算門檻 |
| DV-05 | 一篇正常、一篇無標題 | 輸出 2 筆，成功 1、失敗 1，退出 2；JSONL 同序 |
| DV-06 | 首頁空或範圍內無文章 | 退出 1，不產生成功的空集合 |
| DV-07 | 正文含重複段落與分享導覽 | 噪音移除，正文雜湊對清理後內容計算 |

## 8. 重建步驟與追溯

依序實作日期與網址工具、列表發現、文章純解析、HTTP 包裝、輸出及 CLI；先使 DV-01～DV-07 在離線夾具通過，再以獲准的少量連線確認 DOM。可採不同內部架構，不得擅加圖片欄位或變更日期停止規則。

對照入口：`subtract_months`、`discover_article_urls`、`_extract_content`、`parse_article`、`write_json`、`write_jsonl`、`main`。本節案例是重建驗收規劃，不表示儲存庫已有對應自動測試。
