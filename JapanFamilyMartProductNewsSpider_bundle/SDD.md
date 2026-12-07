# JapanFamilyMartProductNewsSpider 規格驅動開發文件

## 1. 目標與相容基準

重建2026-12-07主版 `JapanFamilyMartProductNewsSpider.py`，擷取指定年月FamilyMart「商品」新聞稿，解析商品詳細欄位及圖片，輸出依新聞分組JSON。不等同每週新品列表；沒有必須有價格才保留商品的限制。

年度來源為 `https://www.family.co.jp/company/news_releases/{year}.html`。年月以**新聞URL中的發布日期**篩選，而非商品発売日。

## 2. 環境及CLI

Python 3.10+、BeautifulSoup、非同步Playwright／Chromium與可用Asia/Tokyo時區資料：

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
python JapanFamilyMartProductNewsSpider.py --year 2026 --month 12 --output familymart_product_news.json --images-dir images
```

| 參數 | 型別／預設 | 契約 |
|---|---|---|
| `--year` | 整數／日本當年 | 切換年度列表 |
| `--month` | 整數／日本當月 | 1～12 |
| `--output` | 路徑／`familymart_product_news.json` | 父目錄自動建立 |
| `--images-dir` | 路徑／`images` | 下載時自動建立 |
| `--headed` | 旗標／關閉 | 顯示瀏覽器 |
| `--timeout` | 整數毫秒／45000 | 頁面預設逾時；**不是秒數** |
| `--log-level` | DEBUG/INFO/WARNING/ERROR／INFO | 日誌層級 |

相對路徑以工作目錄計算。沒有limit、url、raw-dir、verbose、list-only、jsonl或圖片停用選項。

## 3. 載入及新聞發現

以Chromium開頁，locale=ja-JP及桌面Chrome User-Agent。goto等domcontentloaded，response不存在或HTTP≥400即失敗；接著等networkidle，**僅networkidle逾時可warning後使用既有DOM**。不提供自動重試或額外限速。

列表a[href]解成絕對URL，匹配 `/YYYYMMDD_<數字>.html`，允許後接query／fragment；年份為20xx，年月必須符合目標。從anchor祖先找最近li/article/div/section，文字不超過1600字元、所含帶日期的不同新聞URL恰為一個，且以換行切出的獨立文字行精確為「商品」。寬泛月列表不能因鄰項有商品分類而誤收。

同URL去重，最後以URL字串反向排序；沒有新聞可成功輸出空集合。每篇另開page，finally關閉；任何新聞載入／解析未處理例外會使整批失敗，不跳過後續繼續。

## 4. 新聞與商品欄位

標題取第一h1，否則title，壓縮水平空白但保留換行。發布日期直接由URL年月日組成YYYY-MM-DD，**未另驗證日曆有效性**。

1. 找所有h1～h6文字包含「商品詳細」的標題，範圍至下一個同級或更高標題之前。
2. 找含 `【商品名】` 的文字節點；若存在上述範圍，只處理範圍內的節點或其祖先位於範圍者。**完全沒有商品詳細標題時，不限制範圍，仍掃全頁商品名標籤**。
3. 從商品名父節點向上擴容，遇body/html停止；父層文字超過5000或包含多於一個 `【商品名】` 停止。遇tr/li/article立即選用，否則保留可接受最大祖先，避免混多商品。
4. 解析 `【商品名】、【価格】、【発売日】、【販売日】、【発売地域】、【内容】`，值到下一個任意【標籤】或結尾；同標籤首值優先。
5. 商品名非空才納入；price、sale_date、region、description皆可null。sale_date優先発売日，再販売日。保留原文而非數值／ISO轉換。
6. 每篇依 `(name, price或空字串)` 去重，保留首筆；不同新聞不跨篇合併。

## 5. 圖片歸屬與儲存

容器有img時使用容器內全部圖並去重。沒有圖時由商品名節點向前遍歷DOM，直到先前元素**直接文字**含 `【商品名】`，或遇商品詳細h1～h6。不得用祖先遞迴文字判斷前商品邊界，否則會在包含目前商品名的祖先提早停止。所收圖片反轉成文件順序並去重；無候選warning。

圖片URL優先data-src→data-original→data-lazy-src→src，忽略data URI；皆無才取data-srcset／srcset最後一候選，不按描述值排序。使用新聞URL解相對路徑，依URL去重。沒有額外尺寸、Logo或外站篩選。

下載經page.request.get，帶新聞Referer、要求response.ok。副檔名先用URL的jpg/jpeg/png/webp/gif，否則MIME的png/webp/gif，最後jpg；**不檢查bytes非空、image MIME或magic bytes**。

檔名 `<新聞序號兩位>_<商品序號兩位>_<安全商品名最多80字>_<圖片序號>_<URL的SHA1前8位><副檔名>`。安全名稱替換路徑及控制字元、去頭尾空白點底線，空則product。直接write_bytes覆寫，image_files存目標as_posix字串，基準為工作目錄／使用者指定images-dir，而不是相對JSON所在目錄。

每張下載例外warning後續跑，保留來源image_url但不加image_files；兩陣列不保證等長。舊圖片不清理，沒有part暫存或內容去重。

## 6. JSON契約

UTF-8、ensure_ascii=false、縮排2，完整欄位：

| 層級 | 欄位／型別 |
|---|---|
| 頂層 | `source` 年度列表URL、`year/month` 整數、`scraped_at` 日本UTC+09:00 ISO秒精度、`release_count` 整數、`releases` 陣列 |
| 新聞 | `title` 字串、`published_date` 字串或null、`url` 字串、`products` 陣列 |
| 商品 | `name` 字串、`price/sale_date/region/description` 字串或null、`image_files` 字串陣列、`image_url` URL字串陣列 |

內部Product的image_urls序列化時必須改為**單數鍵 `image_url`，值仍是陣列**；不能漏改或兩者都輸出。沒有獨立Schema檔、schema_version、status/error、商品集合包裝或content_hash。

release_count為新聞篇數；**零商品的新聞也保留**。無新聞為0及[]，可覆寫舊JSON。每次完整抓指定月份，不保存增量或首次發現時間。

## 7. 錯誤與資源

run的browser在finally關閉；圖片局部錯誤僅warning。列表或任一新聞未處理例外使async_main記錄並退出1，整批JSON不寫，但先前已下載圖片保留。成功（含空集合、空商品新聞、部分圖失敗）退出0；CLI型別／月份／log選項錯誤2。沒有顯式KeyboardInterrupt→130分支。

頁面判斷與圖片診斷日誌保留足夠URL及商品資訊，不記錄憑證。連線前確認來源條款、robots.txt及內容授權；不繞過存取控制。

## 8. 驗收與重建順序

| 編號 | 合成情境 | 預期 |
|---|---|---|
| JFN-01 | 同月商品與非商品新聞同一大div | 只收自身單新聞卡有獨立商品標籤者 |
| JFN-02 | 正確DOM已載入但networkidle逾時 | 警告後繼續；HTTP≥400仍失敗 |
| JFN-03 | 多個商品詳細標題及同級非商品標題 | 各自範圍解析，範圍外排除 |
| JFN-04 | 無商品詳細標題但有商品名標籤 | 仍解析，不輸出必然空陣列 |
| JFN-05 | 商品名有值、缺價格／地域 | 商品保留，對應欄位null |
| JFN-06 | 圖格在文字容器前，祖先含目前商品名 | 向前找到圖，不因祖先遞迴文字提早停止 |
| JFN-07 | 兩商品之間各有圖 | 前商品直接標籤為界，不混用前商品圖 |
| JFN-08 | 同名同價格重複，圖片下載一張失敗 | 商品只一筆，image_url保留、image_files較短 |
| JFN-09 | 一篇新聞載入失敗／新聞成功零商品 | 前者整批失敗不寫JSON；後者保留新聞 |
| JFN-10 | 無符合新聞 | 正常寫release_count=0、releases=[] |

先做 `parse_archive/_detail_ranges/_candidate_container/_product_image_tags/parse_release` 純解析，再做下載、run與CLI；以合成HTML、mock Playwright及固定日本時鐘驗收。本表是規劃，不宣稱已有測試。
