# Japan7ElevenProductNewsSpider 規格驅動開發文件

## 1. 目的與相容基準

重建 2026-12-07 主版 `Japan7ElevenProductNewsSpider.py`：依發布年月選取日本7-ELEVEN「商品」新聞稿，從內文切出有價格且有地域或圖片的商品，下載圖片，輸出依新聞稿分組的JSON及JSON Schema。

**年度列表固定為 `https://www.sej.co.jp/company/news_release/news/2026.html`，新聞URL格式也限定 `/2026/<8～12位數字>.html`。`--year` 只改日期過濾，不會換來源年度。** 本規格不擴充跨年度、不擷取每週新品列表。

## 2. 執行介面

採Python 3.10+、requests、urllib3、BeautifulSoup與同步Playwright。套件沒有獨立requirements，從本目錄執行：

```bash
python -m pip install -r ../requirements.txt
python -m playwright install chromium
python Japan7ElevenProductNewsSpider.py --year 2026 --month 12 --output-dir output
```

| 參數 | 型別／預設 | 契約 |
|---|---|---|
| `--output-dir` | 路徑／`output` | JSON、Schema及images根目錄，遞迴建立 |
| `--year` | 整數／2026 | 目標新聞發布年 |
| `--month` | 整數／執行環境當月 | 1～12；不是固定日本時區取月 |
| `--url` | 可重複字串／未指定 | 指定新聞URL，跳過列表及分類／年月篩選；不去重輸入 |
| `--timeout` | 整數秒／30 | 瀏覽器預設與導覽逾時 |
| `--delay` | 秒數／0.5 | 新聞處理之間等待，正值才sleep |
| `--debug` | 旗標／關閉 | DEBUG；否則INFO |
| `--headed` | 旗標／關閉 | 顯示瀏覽器 |
| `--browser-channel` | chrome／msedge／未指定 | 未指定使用Playwright Chromium；指定時需已安裝該瀏覽器 |

相對路徑從工作目錄計算。沒有raw-dir、jsonl、list-only、verbose或停用圖旗標。雖建立requests重試Session，目前頁面及圖片實際都經瀏覽器，不能宣稱它提供requests後備。

## 3. 頁面取得與新聞篩選

自建Chromium context：ja-JP、Asia/Tokyo、1440×1200，整批重用context，每次導覽新建page並關掉上一個。goto等commit，再等body attached；domcontentloaded最多等min(timeout,15秒)。

可用DOM必須HTML字元數至少5000、含■或符合2026新聞URL，且正文不含 `Additional security check`、`Imperva`、`hCaptcha`。導覽逾時／RuntimeError可在已有可用DOM時續用；否則最多兩次，間隔2秒。HTTP≥400一般視為RuntimeError，但仍套用可用DOM挽救判定。這是現有載入判準，不能宣稱□單獨就足以通過頁面檢查。

列表掃所有a[href]，必須符合2026新聞URL並位於li。日期先讀該li顯示的20xx年日期（點、斜線、連字號、年月日），無效或缺少才用URL前八碼。年月相符且**同一li的span/em/strong精確文字為「商品」**才納入；標題含商品不足以成立。依URL去重保留原插入順序，不額外日期排序。顯示日期優先於URL日期，會傳入新聞輸出。

## 4. DOM事件及商品切段

根節點依序main article、article、main .news-detail、main .newsDetail、main .content、main，需包含■及価格:／価格：；沒有則body，無body報錯。

將根的descendants轉成有序文字／圖片事件，文字壓縮水平空白、全形空白轉半形，跳過直接父層為script/style/noscript/template/svg的文字。圖片data-src→data-original→src，排除data URI，使用新聞URL解相對路徑；排除URL／class／alt中的logo、icon、ico_、bnr、banner、breadcrumb、header、footer、sns、社群平台、mailmaga、btn_pagetop、library/common等。

1. 以整段文字開頭■或□後的非空名稱為新商品段落；nav/header/footer/aside中的標記不生效。
2. 第一個標記前緊鄰的圖片可帶入第一段；圖片後若有其他文字則清空暫存。
3. 下一標記前連續尾端圖片，只在目前段落**更早已有圖片**時移交下一商品。只有一張且位於段尾的正常商品圖不能被挪走。
4. 再做補平衡：目前與上一段皆有價格、目前無圖且前段至少兩張圖時，只移前段最後一張到目前段。
5. 同一段有多個價格時，為每個價格向前尋找子名稱，不跨圖片或上個價格。子名2～120字，非群組名、※、價格／日期／地域、以上／注意事項／ニュースリリース／PDFファイル，且不以です／ます／ございます結尾。全部價格都能定位遞增子名才拆，否則維持群組、取第一價格。
6. 第一價格之前出現至少三張連續圖片且其間沒有文字時，只保留第一張，避免拼圖群重複。

## 5. 商品欄位與圖片

價格只認 `価格／販売価格` 冒號後非空文字，原樣保留，不轉成數值。發售欄認発売日／販売日／発売期間／販売期間，地域認販売エリア／販売地域，皆取首次匹配。價格之後才收描述，移除重複行、※與欄位／活動中繼資料（価格、販売価格、発売日、販売日、発売期間、販売期間、販売エリア、実施期間、応募締切、対象者、賞品、内容：、対象商品：），排除以上／ニュースリリース／PDFファイル，剩餘至少兩字，以單換行串接。

已取得價格與地域後，遇h2～h6或其中子節點，或strong/b/u文字以販売／実施／展開／コメント／お知らせ結尾，即停止該商品內容。無價格段丟棄；價格段需至少有地域或圖片URL才保留，排除類似服務價格項目。沒有全域商品去重，重複段仍可能保留。

圖片依段內URL去重保序，在保留商品判定前即嘗試下載。使用仍存活新聞page的fetch，credentials=include、cache=force-cache，需HTTP成功、MIME image/*、嚴格Base64解碼且非空。最多兩次、間隔1秒；失敗warning並回null，不讓整篇失敗。

檔名 `<新聞stamp或article>_p<商品序號兩位>_i<圖片序號兩位>_<URL的SHA1前10位><副檔名>`；URL允許jpg/jpeg/png/gif/webp/avif，否則jpg。已存在非空檔直接沿用；直接寫檔，不使用part。輸出路徑相對output-dir，如 `images/...jpg`。失敗來源仍在image_url陣列，但不進image_files，因此陣列不保證等長。

## 6. JSON與Schema契約

每次成功落盤：

- `<output-dir>/japan_7eleven_products.json`
- `<output-dir>/japan_7eleven_products.schema.json`
- `<output-dir>/images/` 中成功下載的圖片。

JSON採UTF-8、非ASCII原樣、縮排2，完整結構：

| 層級 | 欄位／型別 |
|---|---|
| 頂層 | `source` 固定2026列表URL、`year` 整數、`month` 整數、`scraped_at` 執行環境當地時區ISO秒精度、`release_count` 整數、`releases` 陣列 |
| 新聞 | `title` 字串、`published_date` YYYY-MM-DD字串或null、`url` 字串、`products` 陣列 |
| 商品 | `name` 字串、`price` 字串、`sale_date` 字串或null、`region` 字串或null、`description` 字串（可空）、`image_files` 字串陣列、`image_url` URL字串陣列 |

新聞標題取根h1→全頁h1→title於｜之前。發布日期取列表傳入值，無則2026 URL前八碼，無效null；商品發售日期不正規化，不能拿發布日期補。

Schema使用Draft 2020-12、title=`Japan7ElevenProductNews`，上述每層列出的欄位全部required。source/url/image_url元素有uri format，scraped_at有date-time，published_date為string/null及date format；month範圍1～12、release_count最小0。price/description不是nullable。未設定additionalProperties=false或minItems，不要求Schema驗證器自動執行；程式只是寫出Schema。

`release_count` 為保留新聞數，不是商品數；沒有schema_version、產品集合source物件、content_hash或跨次增量資料。

## 7. 失敗邊界

未選到新聞時報錯且不覆寫舊JSON。逐篇例外記錄並續跑；無價格商品的新聞略過。所有選定新聞均拋例外時報錯、不覆寫；**若新聞成功解析但零商品，仍可能輸出空集合**，不可與全失敗混淆。此略過分支目前亦跳過該次新聞間delay。

部分失敗只寫成功新聞、不含failed_urls欄位，退出仍為0；未捕捉一般例外退出1；argparse錯誤2。沒有顯式KeyboardInterrupt→130處理。finally關閉瀏覽器。既有圖片不清理，可能保留歷史檔。不得繞過驗證或把受阻頁偽裝成功，正式連線須遵守授權與條款。

## 8. 驗收與重建順序

| 編號 | 合成情境 | 預期 |
|---|---|---|
| J7N-01 | li顯示日期與URL日期不同、標題含商品但無badge | 日期以顯示為準；無badge者不收 |
| J7N-02 | year改為2027 | 不換2026來源；不得宣稱跨年支援 |
| J7N-03 | 商品唯一圖片位於下個標記前 | 留在原商品，不誤挪 |
| J7N-04 | 前段兩圖、目前有價格無圖 | 僅前段最後一張挪給目前 |
| J7N-05 | 群組有兩子名及兩價格／任一子名不可辨 | 完整時拆兩筆，不完整維持群組 |
| J7N-06 | 三張相鄰價格前圖、或圖間有文字 | 前者僅第一張，後者不縮減 |
| J7N-07 | 有價格但無地域也無圖片 | 排除服務樣式項目 |
| J7N-08 | 圖下載失敗但商品有效 | source URL保留、image_files可空、新聞成功 |
| J7N-09 | 無選定新聞／全例外／解析成功零商品 | 前兩者不覆寫；後者可寫release_count=0 |
| J7N-10 | 重複--url | 按輸入處理，略過列表年月篩選 |

先重建事件切段與parse_news（以mock下載隔離），再做瀏覽器載入、列表過濾、圖片與run落盤；對照 `_segment_products/_rebalance_missing_segment_images/_split_multi_product_segment/_parse_segment/get_current_month_product_news/run`。使用合成HTML、固定時鐘、mock頁面；本表是驗收規劃，不是已有測試紀錄。
