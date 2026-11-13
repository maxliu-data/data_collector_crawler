# Japan7ElevenSpider

擷取日本 7-ELEVEN「今週の新商品」，由入口探索北海道、東北、關東、甲信越、北陸、東海、近畿、中國、四國、九州與沖繩地區頁，再將跨地區重複商品合併。

## 安裝

```powershell
pip install -r requirements_japan_7eleven.txt
```

## 執行

```powershell
python .\Japan7ElevenSpider.py `
  --raw-dir ".\raw_sej" `
  --output ".\japan_7eleven_new_products.json" `
  --verbose
```

## 擷取欄位

- 日文商品名稱
- 未稅價格、含稅價格、原始價格文字
- 官方發售日
- 販售地區
- 商品圖片
- 商品連結，若官方卡片提供
- 本次觀測時間、內容雜湊與解析品質

## 去重

同一商品可能出現在多個地區頁。優先用官方商品 ID 去重；無 ID 時以商品名、價格、發售日與圖片網址建立雜湊，並把各地區合併到 `availability.sale_regions`。

## 更新排程

官方頁面標示每週二更新。建議每週三執行一次，而不是每兩週才抓，以避免漏掉只展示一週的商品。
