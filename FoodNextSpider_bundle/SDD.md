# FoodNextSpider 規格驅動開發文件

## 1. 目的與相容基準

重建 `FoodNextSpider.py`：依 FoodNEXT「美味食勢」輪播的實際顯示順序收集文章，擷取正文、主圖與正文圖，輸出文章集合及本機圖片。基準為 2026-12-07 主版，不涵蓋 `backup/` 或升級工具。

本文件描述既有行為，而非願望清單。**主版需要 Playwright，預設且必定嘗試下載圖片；沒有日期範圍、純 requests 列表或停用圖片的 CLI**。相同 HTML、瀏覽器幾何資料、時鐘及回應應產生相同邏輯結果。

## 2. 執行環境與 CLI

重建環境採 Python 3.10+；依賴 requests、BeautifulSoup、urllib3、Playwright／Chromium，以及 `Pillow`。現有 `requirements_foodnext.txt` 與根依賴檔**未列 Pillow**，但程式匯入 `PIL.Image`；部署時須補裝，不應把這個缺漏當成可不需要 Pillow。

```bash
python -m pip install -r requirements_foodnext.txt
python -m pip install Pillow
python -m playwright install chromium
python FoodNextSpider.py --limit 30 --output foodnext_articles.json --images-dir images --raw-dir raw_html
```

| 參數 | 型別／預設 | 行為 |
|---|---|---|
| `--limit` | 整數／30 | 大於 0，最多收集篇數，非保證成功篇數 |
| `--output` | 路徑／`foodnext_articles.json` | 集合 JSON |
| `--jsonl` | 路徑／未指定 | 另寫逐篇 JSONL |
| `--raw-dir` | 路徑／未指定 | 保存 `<article_id>.html` |
| `--images-dir` | 路徑／`images` | 圖片根目錄，會自動建立 |
| `--timeout` | 秒數／20.0 | 大於 0，HTTP 與瀏覽器導覽逾時 |
| `--delay` | 秒數／1.5 | 非負；非零時文章之間再加 0～0.5 秒抖動 |
| `--verbose` | 旗標／關閉 | DEBUG，否則 INFO |

指令於本目錄執行，所有相對路徑基於工作目錄。JSON／JSONL 父目錄需預先存在。

## 3. 列表發現與排序

來源固定 `https://www.foodnext.net/life#recipes`；只接受 `https://www.foodnext.net/life/recipes/<單一路徑片段>/paper/<數字ID>`。正規化文章網址須移除 query、fragment、尾斜線，主機與協定小寫。

1. 以無頭 Chromium、`zh-TW`、1440×1600 視窗載入來源，等待 1200ms。找可見「美味食勢」h1～h4，否則以第一個食譜文章連結捲動定位；向上偏移 90px，再等待 800ms。找不到目標即失敗。
2. 從標題父層向上最多十層找同時含文章與頁碼的區塊。頁碼支援 `.slick-dots`、`.swiper-pagination`、`.owl-dots`、class 含 `pagination/pager`；圓點支援 button/li/bullet/owl-dot/role=tab/a，必要時用直接子元素，去除巢狀重複。
3. 僅取顯示、非透明、有尺寸的卡片，卡片上緣須位於標題底端減 8px 之後、頁碼上緣減 4px 之前，且視窗可見面積比例至少 0.55。卡片定位向上最多八層，候選寬至少 120px、高至少 100px，內含唯一文章網址；遇多文章或寬超過區塊 55% 停止擴張。
4. 先依 top/left 排序，top 差不超過 12px 歸同列，每列由左至右。跨頁依圓點順序附加，不依 ID 或日期重排。
5. 每次讀頁最多 16 次、每次等待 150ms；內容連續兩輪相同、活動圓點符合目前頁（或無活動資訊）且篇數足夠才視為穩定。第一頁決定完整頁大小，最後一頁可較少。
6. 切頁後最多等待 16 次內容變更；非末頁不足篇數時重新定位並讀取一次，仍不足則停止，**不以後頁補位**。不存在圓點、點擊後未切頁、重複頁簽章也停止。
7. 依正規化網址跨頁去重，達 limit 立即返回；少於 limit 可正常返回已收集結果，完全沒有文章才失敗。瀏覽器須在 finally 關閉。

## 4. 文字與日期解析

逐篇以 requests 取得 HTML，標題優先 `article h1` → `main h1` → `h1` → `og:title`。日期優先 `article:published_time`、`meta[name=date]`、`time[datetime]`，再取 h1 父層文字；接受 20xx 年的分隔日期或八位數日期，驗證日曆有效性。作者固定 `null`。

正文選擇器依序為 article 下 `.article-content/.article_body/.article-body/.content`、main 下前三者、全域 `.article-content/.article_body/.article-body/.paper-content/.editor-content/.post-content`、`article`。第一個有清理後至少 80 字元候選的選擇器取最長者；全部失敗才於 main/body 的 section/div 取至少 200 字元最長者。

複製 DOM 後移除 script/style/noscript/svg/iframe/form/button/nav/footer/aside，以及 breadcrumb、share、social、recommend、related、advertisement、ad、tags、pagination、copyright、newsletter 類別。以 p/h2/h3/h4/li/blockquote 分段，否則取容器全文；壓縮空白、段落去重、以兩個換行連接。長度不超過 12 且含「加入收藏、分享、延伸閱讀、推薦文章、熱門文章、看更多、回上一頁、上一篇、下一篇、訂閱電子報、食力、FoodNEXT」的段落排除。

標題或正文缺失則整篇失敗；日期可為 `null`。雜湊為清理後正文 UTF-8 的 SHA-256，加 `sha256:`。

## 5. 圖片選取、合併及儲存

最終來源依序為：**靜態候選第一張**、圖片說明反查候選、渲染 DOM 候選；依完整來源字串去重。不能用渲染結果覆蓋靜態來源，也不能直接輸出全部靜態候選。

### 5.1 靜態與說明反查

主圖先依 `og:image`、`og:image:secure_url`、`og:image:url`、`twitter:image`、`twitter:image:src` 找第一個，再以 JSON-LD `image` 字串／陣列／物件 `url` 補足。其他靜態來源支援 lazy-load、最高描述值 srcset、picture/source、原圖連結、CSS background、noscript。

靜態內容範圍限正文容器或含 h1 的 article/main；排除導覽、推薦、廣告、分享、頭像、Logo、小圖示、其他文章連結及寬高都不超過 32px 的圖片。Ckeditor 補抓只可在 h1 祖先中「文字至少 500、至少一張 Ckeditor 圖、無其他文章連結」的最小外殼進行。

圖片說明必須在 h1 後、「審稿編輯：」直接文字節點前，說明不超過 300 字元且符合「圖片來源／照片來源／提供／攝影」語意。優先 figure 圖，再向前最多 16 張圖片；圖片與說明 DOM 位置差不得超過 100 個元素。來源可為 HTTP(S) 或 `data:image/`。

### 5.2 渲染補圖

每篇另開無頭 Chromium 1440×1200，等待 800ms，最多捲動 40 次、每次 180ms；到底且高度穩定三次後停止，最後等待 500ms。主圖優先 h1 後與 OG URL 相同者，否則 h1 後、正文結束前至少 480×240 的圖片。

正文圖需在 h1 後、「審稿編輯」前，排除噪音區及別篇文章連結；非內嵌圖限同 origin。顯示尺寸至少 100×80、原始尺寸至少 240×140，且具圖片說明、已知正文容器，或前後各至少 20 字元敘事文字之一。使用 `currentSrc` 優先，保留主圖先於正文圖。渲染失敗僅警告並回傳空候選。

### 5.3 下載副作用

每篇寫入 `<images-dir>/<article_id>/`。**每次重抓先刪除此文章目錄內所有一般檔案**，不只刪自動產生檔；不可放人工檔案於該目錄。

HTTP(S) 圖需成功 HTTP 與 `Content-Type: image/*`，帶文章 Referer；檔名為三位序號、清理後來源檔名（stem 最長 80）、URL SHA-256 前 10 位及副檔名。Base64 僅接受 jpeg/png/webp/gif/avif，嚴格解碼、Pillow 驗證，尺寸至少 240×140 且位元組數至少 8000；命名 `<序號>_embedded_<內容SHA256前10位>.<副檔名>`。

同篇依圖片內容 SHA-256 去重（含 HTTP 與內嵌圖）。序號來自候選位置，不重新壓縮，可能跳號。`image_paths` 只含成功寫入路徑；`image_urls` 只保留 HTTP(S)，不把 data URI 寫入 JSON，因此兩陣列不保證等長或逐項對應。HTTP 圖片失敗僅警告；內嵌圖寫檔例外可上升為文章失敗。圖片下載發生在標題／正文必要欄位檢查之前。

## 6. 輸出契約

UTF-8、非 ASCII 原樣、JSON 縮排 2。頂層為：

| 欄位 | 型別／值 |
|---|---|
| `schema_version`、`record_type` | `"2.2.1"`、`"article_collection"` |
| `source`、`source_section`、`source_url` | `"FoodNEXT"`、`"美味食勢"`、來源網址 |
| `crawl_scope` | `{type:"latest_count", limit:實際文章筆數, start_date:null, end_date:null}` |
| `count`、`success_count`、`failed_count` | 整數；全部列數、成功列數、失敗列數 |
| `articles` | 文章陣列，維持 UI 順序 |

文章完整鍵：`title/content/url/published_date/author/article_id/scraped_at/content_hash/image_urls/image_paths/status/error`。`url/article_id/scraped_at/status` 是字串；文字及日期／雜湊／error 為字串或 `null`；圖片欄位為字串陣列。時間為台北 ISO 8601 秒精度，日期為 `YYYY-MM-DD`。

成功為 `status="success", error=null`；失敗保留 URL、ID、抓取時間，其餘文字欄位及 hash 設 null、圖片陣列清空、`status="failed", error=例外文字`。已下載實體檔不因失敗列而回滾。JSONL 每行為同一文章物件，不帶集合包裝。

## 7. 失敗處理與限制

requests GET 對 429/500/502/503/504 重試總額 3、退避係數 1、尊重 `Retry-After`；重試後 HTTP 錯誤拋出。編碼缺少或 ISO-8859-1 時採推測編碼／UTF-8。單篇錯誤不阻止後續文章；列表無資料或依賴缺失中止。

退出 0 表示文章均成功，2 表示有失敗文章但已寫檔，1 表示整體例外，130 表示中斷；argparse 格式錯誤為 2。圖片警告不單獨改變文章狀態。無增量紀錄、發布日排序或資料庫；重跑覆寫輸出與圖片。執行前確認來源條款、robots.txt 及圖文授權。

## 8. 驗收與重建順序

使用合成 DOM、固定幾何位置、模擬 HTTP／瀏覽器及自建圖片，不以現站篇數作保證。

| 編號 | 情境 | 預期 |
|---|---|---|
| FN-01 | 兩列卡片 top 差 12px／13px，DOM 與視覺順序不同 | 12px 同列、13px 下一列；以 UI 排序 |
| FN-02 | 非末頁少一篇，重讀仍不足 | 停於該頁之前已收集結果，不用後頁補滿 |
| FN-03 | 輪播回到已見頁、或 limit 已滿 | 停止且網址不重複 |
| FN-04 | 靜態正文 79／80 字元；後備容器 199／200 | 精確遵守 80／200 門檻 |
| FN-05 | 圖片說明反查成功、瀏覽器結果為空 | 保留主圖及說明反查圖，不被清空 |
| FN-06 | Base64 圖 240×140 且至少 8000 bytes；另有小佔位圖 | 前者寫檔不輸出 data URI，後者略過 |
| FN-07 | 不同 URL 的相同圖片內容、其他文章推薦圖 | 內容只存一次，推薦圖不混入正文 |
| FN-08 | 一篇缺正文，另一篇圖下載失敗但正文有效 | 前者失敗、後者成功，總退出 2 |
| FN-09 | 指定文章圖片目錄已有舊檔 | 重抓先清除舊一般檔，其他文章目錄不變 |

先重建純文字及圖片解析器，再實作輪播狀態機、下載器、集合序列化及 CLI。對照 `discover_article_urls`、`_extract_content`、三組圖片擷取方法、`_decode_data_image`、`_download_images`、`parse_article`、`write_json`。以上為待實作的驗收規劃，非既有測試執行紀錄。
