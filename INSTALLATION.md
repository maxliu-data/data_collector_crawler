# Data Collector Crawler - 安裝指南

## 📦 Requirements 檔案說明

本專案提供多個 `requirements.txt` 檔案，以應對不同的使用場景。

### 1. **requirements.txt**（推薦 - 全功能）

包含所有爬蟲的完整依賴。

```bash
# 建立虛擬環境
python -m venv .venv

# 激活虛擬環境
source .venv/bin/activate  # Linux/macOS
# 或
.venv\Scripts\Activate.ps1  # Windows PowerShell

# 安裝依賴
pip install -r requirements.txt

# 若需動態網頁渲染，額外執行
playwright install chromium
```

**支援的爬蟲**：全部 9 個爬蟲

---

### 2. **requirements-minimal.txt**（最輕量）

僅 HTML 解析，不含 Playwright。適合只使用純 HTML 爬蟲。

```bash
pip install -r requirements-minimal.txt
```

**支援的爬蟲**：
- `Taiwan7ElevenSpider` - 台灣 7-ELEVEN
- `JapanFamilyMartSpider` - 日本 FamilyMart  
- `Japan7ElevenSpider` - 日本 7-ELEVEN
- `LawsonSpider` - 日本 Lawson
- `DailyViewSpider` - DailyView 文章
- `FoodNextSpider` - FoodNext 文章

**不支援**（需要 Playwright）：
- `HiLifeSpider` - 萊爾富
- `TaiwanFamilyMartSpider` - 台灣全家
- `KoreaCUSpider` - 韓國 CU

---

### 3. **requirements-azure.txt**（可選 - Azure OpenAI）

KoreaCUSpider 的視覺確認功能（可選）。

```bash
# 先安裝基礎依賴
pip install -r requirements.txt

# 再安裝 Azure 依賴
pip install -r requirements-azure.txt

# 設置環境變數（PowerShell）
$env:AZURE_OPENAI_ENDPOINT="https://YOUR-RESOURCE.openai.azure.com"
$env:AZURE_OPENAI_API_KEY="YOUR-KEY"
$env:AZURE_OPENAI_DEPLOYMENT="YOUR-GPT-5.4-DEPLOYMENT"
$env:AZURE_OPENAI_API_VERSION="2025-04-01-preview"

# 執行爬蟲
python .\KoreaCUSpider.py --aoai --detail-wait-ms 250 \
  --work-dir .\korea_cu_work \
  --output .\korea_cu_new_products.json \
  --verbose
```

**備註**：v1.3 以後預設不使用 AOAI，只在加上 `--aoai` 旗標時才啟用。

---

### 4. **requirements-dev.txt**（開發環境）

包含測試、格式化和類型檢查工具。

```bash
pip install -r requirements-dev.txt
```

**包含工具**：
- `pytest` - 單元測試框架
- `black` - 程式碼格式化
- `flake8` - 程式碼檢查
- `mypy` - 靜態型別檢查
- `ipython` - 互動式終端

**使用範例**：
```bash
# 執行測試
pytest

# 格式化程式碼
black .
isort .

# 檢查程式碼品質
flake8 .
mypy .

# 互動式除錯
ipython
%run Taiwan7ElevenSpider.py
```

---

## 🚀 快速開始步驟

### 方案 A：全功能安裝（推薦）

適合想使用所有爬蟲的用戶：

```bash
# 1. 建立虛擬環境
python -m venv .venv
source .venv/bin/activate

# 2. 安裝依賴
pip install -r requirements.txt

# 3. 安裝 Playwright 瀏覽器
playwright install chromium

# 4. 執行爬蟲
cd Taiwan7ElevenSpider_bundle
python Taiwan7ElevenSpider.py --verbose
```

---

### 方案 B：輕量安裝（僅 HTML 爬蟲）

適合不需動態渲染的爬蟲：

```bash
# 1. 建立虛擬環境
python -m venv .venv
source .venv/bin/activate

# 2. 安裝最小依賴
pip install -r requirements-minimal.txt

# 3. 執行爬蟲
cd Japan7ElevenSpider_bundle
python Japan7ElevenSpider.py --verbose
```

---

### 方案 C：開發環境

適合貢獻代碼的開發者：

```bash
# 1. 建立虛擬環境
python -m venv .venv
source .venv/bin/activate

# 2. 安裝開發依賴
pip install -r requirements-dev.txt

# 3. 安裝 Playwright 瀏覽器
playwright install chromium

# 4. 執行測試
pytest

# 5. 執行爬蟲
cd Taiwan7ElevenSpider_bundle
python Taiwan7ElevenSpider.py --verbose
```

---

### 方案 D：含 Azure OpenAI

適合使用 KoreaCUSpider 進階功能的用戶：

```bash
# 1. 建立虛擬環境
python -m venv .venv
source .venv/bin/activate

# 2. 安裝全部依賴
pip install -r requirements.txt
pip install -r requirements-azure.txt

# 3. 安裝 Playwright 瀏覽器
playwright install chromium

# 4. 設置環境變數
export AZURE_OPENAI_ENDPOINT="https://YOUR-RESOURCE.openai.azure.com"
export AZURE_OPENAI_API_KEY="YOUR-KEY"
export AZURE_OPENAI_DEPLOYMENT="YOUR-GPT-5.4-DEPLOYMENT"

# 5. 執行爬蟲
cd KoreaCUSpider_bundle
python KoreaCUSpider.py --aoai --work-dir ./korea_cu_work --verbose
```

---

## 📋 依賴清單速查表

| 套件 | 版本 | 用途 | 必需 |
|------|------|------|------|
| `requests` | >=2.32,<3 | HTTP 請求 | ✅ 全部 |
| `beautifulsoup4` | >=4.12,<5 | HTML 解析 | ✅ 全部 |
| `urllib3` | >=2.2,<3 | HTTP 連接池 | ✅ 全部 |
| `playwright` | >=1.48,<2 | 動態渲染 | ✅ HiLife, TW FamilyMart, Korea CU |
| `azure-identity` | >=1.17,<2 | Azure 認證 | ⚪ 可選（Korea CU AOAI） |
| `azure-openai` | >=2.0,<3 | Azure OpenAI | ⚪ 可選（Korea CU AOAI） |
| `pytest` | >=7.4,<8 | 單元測試 | ⚪ 開發用 |
| `black` | >=23.0,<24 | 格式化 | ⚪ 開發用 |

---

## ✅ 安裝驗證

### 驗證基礎依賴

```bash
python -c "import requests, bs4, urllib3; print('✅ 基礎依賴 OK')"
```

### 驗證 Playwright

```bash
python -c "from playwright.sync_api import sync_playwright; print('✅ Playwright OK')"
```

### 驗證所有依賴

```bash
pip check
```

---

## 🐛 常見問題

### Q1：`ModuleNotFoundError: No module named 'requests'`

**A**：確認虛擬環境已激活，重新執行安裝：
```bash
source .venv/bin/activate  # 或 .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Q2：`playwright._impl._errors.Error: Chromium not found`

**A**：執行 Playwright 瀏覽器安裝：
```bash
playwright install chromium
```

### Q3：需要特定版本的 Python？

**A**：所有爬蟲需要 Python 3.8+。檢查版本：
```bash
python --version
```

### Q4：我只想用某一個爬蟲，需要裝所有依賴嗎？

**A**：不需要。查看爬蟲目錄內的 `requirements_*.txt`，或參考本指南的「依賴清單速查表」。

---

## 📖 更多資訊

- 詳細爬蟲說明：查看各爬蟲目錄下的 `README_*.md`
- 命令行參數：參考主 README.md 的「通用命令行參數」段
- 合規注意事項：參考主 README.md 的「合規與授權」段

---

## 🔄 更新依賴

若要更新所有套件至最新版本（在相容範圍內）：

```bash
pip install --upgrade -r requirements.txt
```

若要查看可升級的套件：

```bash
pip list --outdated
```

---

## 🚨 安全建議

1. **不要在程式或設定檔中存儲 API Key**，使用環境變數
2. **定期更新依賴**以修補安全漏洞：`pip install --upgrade -r requirements.txt`
3. **使用虛擬環境**隔離專案依賴
4. **檢查依賴的授權條款**，確保合規使用
