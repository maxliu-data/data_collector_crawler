# JapanFamilyMartSpider

擷取日本 FamilyMart「今週の新商品」全部商品，輸出與其他便利商店爬蟲相同的 `convenience_store_product_collection` JSON Schema 1.0。

來源：`https://www.family.co.jp/goods/newgoods.html`

## 安裝

```powershell
pip install -r requirements_japan_familymart.txt
```

## 完整執行
python .\JapanFamilyMartSpider.py --raw-dir ".\raw_jfm"  --output ".\japan_familymart_new_products.json"  --verbose

```powershell
python .\JapanFamilyMartSpider.py `
  --raw-dir ".\raw_jfm" `
  --output ".\japan_familymart_new_products.json" `
  --verbose
```

## 只抓列表

```powershell
python .\JapanFamilyMartSpider.py `
  --list-only `
  --output ".\japan_familymart_new_products.json" `
  --verbose
```

完整模式會逐筆進入商品詳細頁，補抓官方發售日、描述、規格和較完整圖片。列表模式較快，但沒有的欄位會輸出 `null`。

## 擷取欄位

- 日文商品名稱
- 商品分類
- 未稅價格、含稅價格
- 發售地域，寫入 `availability.sale_regions`
- 官網限制說明，寫入 `availability.store_limitations`
- 發售日，詳細頁有提供時填入
- 商品描述、規格、商品圖片及商品網址

### 價格擷取

`JapanFamilyMartSpider.py` 與 `JapanFamilyMartSpider_detail_product_name.py` 均從各自商品卡片擷取未稅、含稅價格及原始價格文字。向上尋找卡片時，不會跨入包含其他商品網址的共同容器，避免將第一件商品的價格套用到整份列表；同一商品的重複連結仍視為同一張卡片。無法辨識價格時，會記錄含商品網址的警告並略過該商品，不借用其他商品的價格。

此規則同時適用於完整模式與 `--list-only`。既有 JSON 不會自動修正，需重新執行爬蟲產生。

## 地區處理

網站的「全国、北海道、東北、関東、東海、北陸、関西、中国・四国、九州、沖縄」是前端篩選，同一頁已包含商品和每筆 `発売地域`。爬蟲直接擷取完整總表，不需要逐一點擊地區按鈕，也不會因此漏掉地區限定商品。
