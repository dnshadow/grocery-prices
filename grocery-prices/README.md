# grocery-prices：每日行情與照片

GitHub Actions 每天兩次抓農業部的交易行情，整理成 `data/prices.json`；每週更新一次 `data/photos.json`。兩個檔案給挑実 App 讀。

## 資料來源（政府資料開放授權條款第 1 版）
- 農產品交易行情：蔬菜、水果
- 漁產品交易行情：虱目魚、蝦、蛤蜊、魷魚、鮭魚
- 毛豬交易行情：豬肉類只看漲跌
- 家禽交易行情（白肉雞／雞蛋）：雞肉、雞蛋只看漲跌
- 照片：英文維基百科條目的代表圖，Wikimedia Commons 自由授權，自動記錄作者與授權

## 設定步驟
1. 在 GitHub 建立一個**公開**的 repo，名稱 `grocery-prices`。
2. 把這個資料夾的檔案全部上傳。網頁上傳時隱藏資料夾可能被略過，可以用「Add file › Create new file」，路徑輸入 `.github/workflows/daily.yml`，再貼上內容。
3. Actions 分頁 › 每日行情 › Run workflow，「補抓過去幾天」填 `1100`。第一次要補三年、四種資料，大約 2～4 小時。
4. 跑完後把這個網址填進 App 的 `PRICES_URL`：
   `https://raw.githubusercontent.com/你的帳號/grocery-prices/main/data/prices.json`

## 輸出的檔案
- `data/prices.json`：全台平均；`prices-north.json`、`prices-central.json`、`prices-south.json`、`prices-east.json`：各地區（資料太少的品項自動改用全台）。App 裡選地區就會讀對應的檔案。
- 「便宜、偏貴」的基準是近三年同月份的**中位數**，颱風年的極端價格不會把基準拉偏。

## 之後
- 每天台灣時間 07:00、14:30 自動更新。
- 某個來源暫時抓不到時，其他來源照常更新；錯誤會記在 `prices.json` 的 `errors`。
- App 的「我的 › 資料檢查」會列出沒有價格的品項、抓取錯誤、還沒對應到的市場品名，按「複製檢查結果」貼給 Claude 就能調整。
- 想換某張照片：在 `scripts/photo_overrides.json` 寫 `{"cabbage": "File:檔名.jpg"}`（Wikimedia Commons 的檔名），再手動跑一次。
