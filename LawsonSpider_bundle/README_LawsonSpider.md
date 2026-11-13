# LawsonSpider

從 `https://www.lawson.co.jp/recommend/new/` 進入 Lawson 新商品頁，讀取所有目前顯示的「発売開始日」分頁，逐頁擷取新品。預設還會進入產品詳細頁補齊描述與規格。

## 安裝

```powershell
pip install -r requirements_lawson.txt
```

## 執行

```powershell

python .\LawsonSpider.py --output .\lawson_new_products.json --image-dir .\images --raw-dir .\raw_html --verbose
```

僅抓列表，跳過詳細描述：

```powershell
python LawsonSpider.py --list-only --output lawson_new_products.json --verbose
```

## 流程

1. 進入新品入口。
2. 找出「発売開始日」區域中的所有日期分頁。
3. 逐一進入每個日期頁。
4. 擷取商品名、含稅價格、發售日、熱量、限制說明、圖片、商品網址。
5. 預設進入商品詳細頁，補抓描述與規格。
6. 以官方商品 ID 去重。
7. 輸出統一的 `convenience_store_product_collection` JSON Schema 1.0。

## 注意

- 發售日分頁會隨 Lawson 更新而改變，因此程式不寫死 list URL。
- `first_seen_at` 是本次觀測時間，不會冒充發售日。
- 不存在的描述或日期使用 `null`，不推測。
- 預設請求間隔 0.8 秒，可用 `--delay` 調整。
