# SOFC Competitor Report

每天自动收集 SOFC / SOEC 竞品公开情报，使用 **免费检索 + Playwright Chromium 浏览器归档**，尽量完整保存网页正文、动态加载后的图片和页面原貌，然后按厂商分类打包为 ZIP，并通过 Gmail 发送附件。

**不需要 OpenAI API，也不需要 GPT API 充值。**

## 当前默认竞品

- Bloom Energy
- FuelCell Energy
- Ceres
- Bosch
- Elcogen

可编辑 `config/competitors.yaml` 增删厂商、官网域名、检索词、每家最大文章数和每篇单独保存的图片数。

## 自动执行时间

GitHub Actions 默认每天 `00:00 UTC` 执行，即北京时间 `08:00`。

也可以进入：

**Actions → SOFC competitor intelligence → Run workflow**

手工运行，并指定回溯天数和是否发送邮件。

## 检索方式（全部免费）

每家竞品会组合使用：

1. **官网 sitemap / robots.txt**：优先发现官网近期更新和新闻类页面。
2. **DuckDuckGo HTML 搜索**：补充公开网页搜索结果。
3. **Google News RSS**：补充媒体新闻和检索遗漏。
4. 按 URL / 标题去重，并优先归档官网近期页面。

不依赖任何付费大模型 API。

## Playwright 高保真归档

每篇文章由 Chromium 真正打开网页：

1. 等待 JavaScript 执行。
2. 自动滚动页面，触发懒加载。
3. 保存浏览器渲染后的 DOM。
4. 使用 Chrome DevTools Protocol 生成 `page.mhtml`。
5. 保存整页 `screenshot.jpg`。
6. 从渲染后的 HTML 提取正文生成 `article.md`。
7. 抓取 `img`、`srcset`、`picture`、OG/Twitter 主图和 CSS `background-image`。
8. 保存可离线阅读的 `index.html`。

### 每篇文章目录

```text
01_xxx/
├── index.html          # 整理后的离线阅读版
├── article.md          # 干净正文
├── rendered.html       # JavaScript 执行后的完整 DOM
├── page.mhtml          # 浏览器高保真离线快照，优先打开
├── screenshot.jpg      # 整页视觉兜底
├── metadata.json       # 原链接、抓取状态、图片列表等
└── assets/
    ├── image_001.jpg
    ├── image_002.webp
    └── ...
```

`page.mhtml` 推荐用 Chrome 或 Edge 打开。它通常比单纯保存 HTML 更接近原网页，因为页面资源会被一并封装进去。

`screenshot.jpg` 用来兜底保存网页当时的视觉效果，即使某些 CSS、脚本或资源后续失效，也能看到归档时页面长什么样。

## 完整性说明

目标是：

- 正文：优先完整保存；
- 正文图片：尽量完整保存；
- JS / 懒加载页面：由真实浏览器加载后再归档；
- 页面原貌：MHTML + 整页截图双重兜底。

以下情况仍可能无法 100% 自动保存：

- 登录后才能访问的页面；
- CAPTCHA / Cloudflare 强验证；
- 地区或账号限制；
- DRM 视频；
- 网站明确阻止自动访问；
- 页面加载资源本身已失效。

单篇失败不会导致整份日报失败，错误会记录在 `metadata.json` / `FAILED.txt` 中。

## GitHub Secrets

进入：

`Repository → Settings → Secrets and variables → Actions → New repository secret`

只需要邮件相关配置：

| Secret | 用途 |
| --- | --- |
| `GMAIL_USER` | Gmail 发件邮箱 |
| `GMAIL_APP_PASSWORD` | Gmail App Password，不是 Gmail 登录密码 |
| `REPORT_TO` | 收件人邮箱；多个地址可用英文逗号分隔 |

**不需要 `OPENAI_API_KEY`。**

## Gmail App Password

Gmail SMTP 推荐使用 App Password。Google 账号通常需要先启用两步验证，再创建 App Password。

不要把密码写进代码，只放 GitHub Actions Secret。

## 可选 Variables

`Repository → Settings → Secrets and variables → Actions → Variables`

| Variable | 默认值 | 用途 |
| --- | --- | --- |
| `MAX_EMAIL_ATTACHMENT_MB` | `22` | ZIP 超过该大小时跳过 Gmail 附件，完整 ZIP 仍保留在 Actions Artifact |

Gmail 邮件附件有大小限制。因为 MHTML、截图和图片会让高保真归档体积变大，所以**GitHub Actions Artifact 是完整归档的最终兜底**，默认保留 30 天。

## 最终目录

```text
output/2026-09-17/
├── summary.md
├── manifest.json
├── Bloom_Energy/
│   ├── 01_xxx/
│   │   ├── index.html
│   │   ├── article.md
│   │   ├── rendered.html
│   │   ├── page.mhtml
│   │   ├── screenshot.jpg
│   │   ├── metadata.json
│   │   └── assets/
│   └── ...
├── FuelCell_Energy/
└── ...

dist/
└── SOFC_competitor_intelligence_2026-09-17.zip
```

## 本地运行

Linux/macOS：

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
python scripts/main.py --lookback-days 3
```

Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
python scripts/main.py --lookback-days 3
```

## 建议第一次测试

先不要配 Gmail，也可以测试完整抓取：

1. 打开 Actions。
2. 手动 `Run workflow`。
3. `lookback_days` 先填 `1`。
4. `send_email` 选择 `false`。
5. 运行结束后下载 Actions 页面底部的 Artifact ZIP。

先检查 `page.mhtml`、`article.md`、`assets/` 和 `screenshot.jpg` 的效果，再配置 Gmail 发信。
