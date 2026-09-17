# SOFC competitor intelligence handoff

ChatGPT automation writes one UTF-8 JSON file per day here:

`handoff/YYYY-MM-DD.json`

A push containing a JSON handoff automatically triggers `.github/workflows/handoff-report.yml`.
GitHub Actions then downloads the referenced images/documents where possible, builds one categorized archive, uploads it as an Actions artifact, and sends the same ZIP through the configured SMTP account.

## Minimal schema

```json
{
  "date": "2026-09-18",
  "summary": "今日重点：……",
  "items": [
    {
      "category": "02_海外系统厂商与商业化",
      "company": "Bloom Energy",
      "title": "Example title",
      "published": "2026-09-17",
      "source": "Bloom Energy Newsroom",
      "source_url": "https://example.com/article",
      "why_relevant": "SOFC / data-center power project",
      "archive_status": "archived",
      "offline_html": "<!doctype html>...详细转述/意译后的离线阅读页...",
      "source_map": {
        "research_note": "正文已实际打开并核对"
      },
      "images": [
        {"url": "https://example.com/image.jpg", "caption": "official image"}
      ],
      "documents": [
        {"url": "https://example.com/report.pdf", "filename": "report.pdf"}
      ]
    }
  ]
}
```

Allowed category values are exactly:

- `01_国内竞品与产线建设`
- `02_海外系统厂商与商业化`
- `03_技术平台与供应链合作`
- `04_论文专利政策与行业趋势`

Do not place passwords, tokens, cookies, or other credentials in handoff files. Binary files should not be committed; provide their public source URLs and let Actions fetch them.
