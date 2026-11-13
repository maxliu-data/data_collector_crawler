# TaiwanFamilyMartSpider 美味鮮食完整描述版

本版本只抓取「美味鮮食」分類，並逐筆點擊商品卡的 `more`，用詳細彈窗或詳細頁中的完整文字覆蓋卡片上的省略描述。

## 行為

- 商品卡預覽：`description_method = card_preview`
- 成功點擊 more 彈窗：`description_method = clicked_more_modal`
- 新頁籤：`clicked_more_popup_page`
- 同頁詳細內容：`clicked_more_same_page`

每筆詳細內容會另存：

```text
raw_tfm\familymart_detail_0001.json
```

其中 `description` 不應再以 `...` 結尾。

## 執行

```powershell
python .\TaiwanFamilyMartSpider.py `
  --headed `
  --raw-dir ".\raw_tfm" `
  --output ".\taiwan_familymart_new_products.json" `
  --verbose
```
