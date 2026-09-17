# SOFC Competitor Report

每天自动收集 SOFC / SOEC 竞品公开情报，尽量归档原始网页正文和图片，按厂商分类打包为 ZIP，并通过 Gmail 发送附件。同时 ZIP 会保留为 GitHub Actions Artifact，便于邮件发送失败时手工下载。

## 当前默认竞品

- Bloom Energy
- FuelCell Energy
- Ceres
- Bosch
- Elcogen

可直接编辑 `config/competitors.yaml` 增删厂商、域名和检索词。

## 自动执行时间

GitHub Actions 默认每天 `00:00 UTC` 执行，也就是北京时间 `08:00`。

也可以进入仓库的 **Actions → SOFC competitor intelligence → Run workflow** 手工运行，并临时指定回溯天数以及是否发送邮件。

## 需要配置的 GitHub Secrets

进入：

`Repository → Settings → Secrets and variables → Actions → New repository secret`

至少配置：

| Secret | 用途 |
| --- | --- |
| `OPENAI_API_KEY` | 用 OpenAI Web Search 检索近期竞品信息；未配置时会自动退化为 Google News RSS |
| `GMAIL_USER` | Gmail 发件邮箱，例如 `name@gmail.com` |
| `GMAIL_APP_PASSWORD` | Gmail App Password，不是 Gmail 登录密码 |
| `REPORT_TO` | 收件人邮箱；多个地址可用英文逗号分隔 |

`OPENAI_API_KEY` 不是发送邮件所必需，但建议配置，否则检索质量会明显下降。

## 可选 Variables

进入：

`Repository → Settings → Secrets and variables → Actions → Variables`

可配置：

| Variable | 默认值 | 用途 |
| --- | --- | --- |
| `OPENAI_MODEL` | `gpt-5.6-luna` | Web Search 使用的模型 |
| `MAX_EMAIL_ATTACHMENT_MB` | `22` | 超过该大小时不再尝试 Gmail 附件，避免 Gmail 附件限制导致整次任务失败 |

## Gmail App Password

Gmail SMTP 推荐使用 App Password。Google 账号通常需要先启用两步验证，再创建 App Password。不要把 App Password 写进代码或提交到仓库，只放到 GitHub Actions Secret `GMAIL_APP_PASSWORD` 中。

## 归档结构

每次执行会生成类似：

```text
output/2026-09-17/
├── summary.md
├── manifest.json
├── Bloom_Energy/
│   ├── 01_xxx/
│   │   ├── index.html       # 可离线阅读的整理版
│   │   ├── source.html      # 抓取到的原始 HTML
│   │   ├── article.md       # 提取出的正文
│   │   ├── metadata.json
│   │   └── assets/
│   │       ├── image_01.jpg
│   │       └── ...
│   └── ...
├── FuelCell_Energy/
└── ...

dist/
└── SOFC_competitor_intelligence_2026-09-17.zip
```

如果某个网站有反爬、Cloudflare、登录墙或 JS 动态加载，程序会保留失败信息，不会因为单篇文章抓取失败而终止整份日报。

## 检索逻辑

1. 如果配置了 `OPENAI_API_KEY`：使用 OpenAI Responses API + Web Search 查找最近几天的重要公开更新，并优先要求官方来源。
2. 如果没有 API Key 或 Web Search 临时失败：自动退化到 Google News RSS。
3. 对候选文章去重。
4. 下载网页 HTML，使用正文提取器保存正文。
5. 尽可能下载网页主图及正文图片。
6. 生成 `summary.md` 和 `manifest.json`。
7. 打包 ZIP。
8. Gmail SMTP 发送 ZIP；即使发送失败，GitHub Actions Artifact 仍会保留 30 天。

## 本地运行

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python scripts/main.py --lookback-days 3
```

Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python scripts/main.py --lookback-days 3
```

## 说明

这个版本优先解决“自动检索 → 网页/图片落盘 → 分类 → ZIP → 邮件附件”这一整条链路。后续可以继续增强：Playwright 高保真网页归档、历史去重、只发送新增内容、竞品分类标签、中文 AI 摘要、失败重试、Google Drive 备份等。
