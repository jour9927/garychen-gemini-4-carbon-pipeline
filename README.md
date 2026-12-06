# Ricky Huang Gemini 4 Carbon 產線 (`@rickyhuang`)

全自動**無人值守（Unattended）** YouTube 長片（`1920x1080 @ 60fps`）＋ 對應長片推流 Shorts（`1080x1920 @ 60fps`）實戰內容產線。  
全面升級為 **Ricky Huang (`@rickyhuang`)** 品牌視覺系統、白話實測口語敘事結構、PyTorch 台灣男聲語音克隆配音、PyTorch AI 產圖，並融合**即時公開資訊爬蟲 + 畫面與資訊欄雙重來源標註**。

---

## ✨ 核心能力與產線規格

1. **100% 高密度 `@rickyhuang` 視覺與聲學規格**
   - **畫布與幀率**：長片 `1920x1080 @ 60fps`、推流 Shorts `1080x1920 @ 60fps`（H.264 High Profile `yuv420p`）。
   - **標準色票**：深空午夜藍背景 `#0D1321`（AI 教學系列）／`#090E1A`（美股財報評論系列 + 右下圓形錄音室頭像 PiP）、招牌電光青 `#06B6D4` 頂部即時進度條與發光邊框、底部圓角深藍黑字幕膠囊 `#060A12`（`Y=922..1019`）。
   - **高密度 Remotion 動態資訊圖表版型**：隨口播行數自動切換高亮節點、60fps 即時打字、瀏覽器鏡頭推進與轉場動畫。
   - **廣播級響度標準**：EBU R128 `-20.5 LUFS`（44.1kHz Stereo AAC），乾淨男聲母帶與錄音室環境音混音。

2. **無人值守選題 + 公開資訊爬蟲與來源附上 (`crawler.py` & `topic_scout.py`)**
   - 自動爬取 **GitHub API / README、Hacker News Algolia、arXiv 最新論文與官方技術部落格**。
   - 自動比對 `reference_channel/all_tabs.jsonl` 避免重複主題，無須人工介入直接選出最高分題目開工。
   - **雙重來源標註**：每個畫面右上角與重點卡內嵌 `來源 [S1] domain · 日期｜標題` 膠囊標籤，並於 `youtube_publish_pack.md` 自動輸出完整可點擊引用清單。

3. **PyTorch 台灣男聲克隆 (`voice_cloner.py`) & 語音候選切換 (`scripts/switch_voice_candidate.py`)**
   - 依段落語氣自動切換 7 種真人高起伏參考音檔（`ricky_hook.wav`、`ricky_question.wav`、`ricky_warning.wav`、`ricky_excited.wav`、`ricky_explainer.wav`、`ricky_warm.wav`、`ricky_stocks.wav`），優先透過 **`Fun-CosyVoice3-0.5B-2512`（CosyVoice 3）** 合成道地台灣口音、中英夾雜與富有抑揚頓挫的口語配音（並保留 `Qwen3-TTS-1.7B` 備援）。
   - 內建多組 YouTube 男聲試聽包（`assets/voice_candidates/`），取得創作者授權後可一鍵切換生效。

4. **B850M 全權主控（所有重活＋輕活＋原生 `agy` CLI＋YouTube/Telegram 上傳）＋ `alan-hub` 輕量 Git Push 同步中樞**
   - **主控與算力核心 (`b850` / `b850-ubuntu`, `100.100.230.119`, RTX 5070 Ti 16GB)**：所有重活與輕活全面優先在 B850M 執行——包含無人值守選題爬蟲、Playwright 暗色截圖、**B850M 原生 `agy` CLI（Gemini 4 Neon 多模型自動容錯）產稿**、常駐 systemd GPU Worker (`:18793`, `Fun-CosyVoice3-0.5B-2512` 語音克隆＋SDXL 產圖)、60fps 長短片渲染、QA 稽核，以及 **YouTube OAuth (`Ricky Huang` / `@rickyhuang-g9l`) 與 Telegram Bot 直傳**（憑證皆已遷移至 B850M `~/.config/rickyhuang/` 與 `configs/`，無須重新授權）。
   - **可選備援節點 (`RTX PRO 6000 Blackwell 96GB` Colab `:19743`)**：僅在 B850M 無法使用時作為第二順位容錯備援。
   - **本機 (`alan-hub`)**：僅保留輕量雙向同步（`com.rickyhuang.git-sync` LaunchAgent 每 2 分鐘與 B850M 同步）與 GitHub `git push`（`./bin/hub-sync-push`），不再承擔任何重活、輕活或 `agy` CLI 產稿；在 `alan-hub` 執行 `./bin/rickyhuang-run`、 `./bin/rickyhuang-upload`、`./bin/rickyhuang-telegram` 會自動派工至 B850M 執行。

---

## 🚀 快速執行指南

### 1. 檢查 B850M 主控、GPU Worker、原生 `agy` CLI 與已遷移憑證健康狀態
```bash
./bin/rickyhuang-run --health --verify-credentials
./bin/ssh-b850 "hostname && uptime"
```

### 2. 每日一集全自動無人值守產出與「只傳新片」YouTube 上傳護欄
- **B850M 每日排程 (`rickyhuang-daily.timer`)**：每日 **18:30 (Asia/Taipei)**（避開 16:00 配額重置尖峰與其他產線波段）自動執行 `./bin/rickyhuang-daily`，每日嚴格產出並上傳 **1 支全新長片＋對應推流 Shorts**（以 `flock` 防重入、台北日曆日冪等防重複）。
- **嚴格只傳新片護欄 (`upload_new_only: true`)**：所有既有舊集數（`ep01..ep07`、`v2..v7`）及早於 `upload_min_created_at` 或缺少 `v8_*` 版本標記的目錄／影片檔一律被 `youtube_uploader.py` 硬性攔截，絕不補傳舊片至 YouTube。

```bash
# 演練每日排程檢查（鎖、OAuth、今日進度、最新不重複選題、舊片封鎖驗證），不渲染不上傳
./bin/rickyhuang-daily --dry-run

# 手動立即執行今日 1 集無人值守產出＋上傳（若今日已完成則自動跳過）
./bin/rickyhuang-daily

# 於 B850M 主控單次執行全流程，完成後預設以 private 草稿上傳長片＋縮圖＋zh-TW CC 字幕＋Shorts，並同步回 alan-hub
./bin/rickyhuang-run

# 若本次測試不想自動上傳 YouTube，可加上 --no-upload-youtube
./bin/rickyhuang-run --no-upload-youtube

# 同時推送 Telegram 驗收包，或指定排程發佈
./bin/rickyhuang-run --privacy private --send-telegram

# 單獨於 B850M 批次上傳（防重複、兩階段配額保護）、更新已上傳影片 SEO Metadata 或補掛 CC 字幕／播放清單／互動留言
./bin/rickyhuang-upload --verify-auth
./bin/rickyhuang-upload ricky_ep05_headroom_tokens ricky_ep06_api_webhook ricky_ep07_next_ai_drawio --privacy private
./bin/rickyhuang-upload --update-metadata
./bin/rickyhuang-upload --audit-seo
./bin/rickyhuang-upload --attach-extras
./bin/rickyhuang-telegram --verify-auth

# 本機 alan-hub 立即同步 B850M 並 git push 至 GitHub
./bin/hub-sync-push "chore: sync from b850"
```

### 3. 指定不同類型 AI 實戰主題（AI Agent 指南／大神 Skill 工作流拆解／非技術人基本功）
```bash
# 僅預覽即時對標選題雷達
./bin/rickyhuang-run --scout-only

# 主流 AI Agent / MCP 實戰指南模式（ai_agent）
./bin/rickyhuang-run --topic "Playwright MCP 新手教學，讓 Claude Code 與 Codex 直接幫你操作瀏覽器與驗收網頁！" --category ai_agent

# 大神開源 Skill / Vibe Coding 工作流拆解模式（vibe_coding）
./bin/rickyhuang-run --topic "Headroom 深度拆解！怎麼幫 Claude Code 壓縮上下文、大幅省下 Token 成本？" --category vibe_coding

# 給非技術人員的 Vibe Coding 工程基本功模式（ai_fundamentals）
./bin/rickyhuang-run --topic "給非技術人員的資料庫教學，Vibe Coding 做出真實產品必學的基本功" --category ai_fundamentals
```

---

## 📂 產出目錄結構 (`outputs/<episode_id>/`)

- `rickyhuang_long.mp4`：`1920x1080 @ 60fps` 完整教學／分析長片
- `rickyhuang_short_funnel.mp4`：`1080x1920 @ 60fps` 對應長片推流 YouTube Shorts（結尾內建左下角關聯影片導流卡）
- `thumbnail.png`：`1920x1080` 高清封面圖
- `crawled_sources.json`：爬蟲抓取之公開資訊、數據指標與原始網址查證紀錄
- `episode_script.json`：完整長短片結構化腳本與視覺分鏡定義
- `long_subtitles.vtt` / `short_subtitles.vtt`：精確時間軸繁體中文字幕檔
- `youtube_publish_pack.md`：一鍵複製上架標題、時間戳章節、公開資訊來源引用清單與 Shorts 關聯設定
