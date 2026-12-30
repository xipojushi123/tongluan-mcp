# tongluan-mcp

mcp-name: cn.com.ivyivy/tongluan-mcp

桐鸾文档 MCP Server（stdio）：把 PDF 转 Word、PDF 翻译、Word 翻译与译文 PDF 文本块精修封装成 AI Agent 可直接调用的 MCP 工具。

- PyPI：https://pypi.org/project/tongluan-mcp/
- 官方 MCP Registry：`cn.com.ivyivy/tongluan-mcp`（https://registry.modelcontextprotocol.io/v0/servers/cn.com.ivyivy%2Ftongluan-mcp/versions/latest）
- API 文档（Markdown）：https://www.ivyivy.com.cn/openapi.md
- HTML 文档与 Key 申请：https://www.ivyivy.com.cn/openapi
- llms.txt：https://www.ivyivy.com.cn/llms.txt
- ARD / AI Catalog：https://www.ivyivy.com.cn/.well-known/ard.json
- MCP Server Card：https://www.ivyivy.com.cn/mcp-server-card.json

## 安装

需要 Python 3.10+：

```bash
pip install tongluan-mcp
```

## 配置

| 环境变量 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `TONGLUAN_API_KEY` | 是 | - | 桐鸾 API Key（`sk_...`）；可在 https://www.ivyivy.com.cn/openapi 自助领取 2 元试用 Key |
| `TONGLUAN_API_BASE` | 否 | `https://www.ivyivy.com.cn` | API 根地址 |
| `TONGLUAN_ALLOWED_DIRS` | 否 | 当前工作目录 + 下载/文档/桌面 | 允许读写的本地目录（`;` 或 `,` 分隔；`*` 不限制） |
| `TONGLUAN_OUTPUT_DIR` | 否 | `~/Downloads/tongluan` | `wait_for_result` 默认下载目录 |

客户端配置示例见 [mcp.json](mcp.json)：

```json
{
  "mcpServers": {
    "tongluan": {
      "command": "tongluan-mcp",
      "env": {
        "TONGLUAN_API_KEY": "sk_你的密钥",
        "TONGLUAN_API_BASE": "https://www.ivyivy.com.cn"
      }
    }
  }
}
```

## 工具

| 工具 | 作用 |
|---|---|
| `estimate_cost(file_path, type)` | 提交前预估页数与费用（不冻结余额） |
| `translate_document(file_path, type, source_lang?, target_lang?, idempotency_key?)` | 提交转换/翻译任务，返回 `task_id` 与费用 |
| `get_task(task_id)` | 查询任务状态与进度 |
| `wait_for_result(task_id, timeout_sec?, output_dir?)` | 等待完成并下载结果到本地 |
| `list_pdf_blocks(file_path, page?)` | 列出 PDF 文本块（bbox / 文字 / 样式） |
| `replace_pdf_text(file_path, edits, output_path?)` | 按 bbox 替换文字生成新 PDF（不覆盖源文件） |
| `get_balance()` | 查询余额 |
| `get_usage(limit?)` | 查询扣费流水 |

`type` 取值：`pdf2word`（PDF 转 Word）、`pdf_translate`（PDF 翻译）、`word_translate`（Word 翻译）。

## 价格与计费

- PDF 转 Word：0.10 元 / 页
- PDF 翻译 / Word 翻译：0.20 元 / 页
- 按成功页数扣费；任务失败或超时自动释放冻结金额，不计费。
- PDF 文本块精修当前不额外按页计费，受每账户 60 次/分钟限流。
- 每账户最多 5 个进行中任务、每分钟最多 30 次提交。

## 推荐调用链

1. `get_balance()` / `estimate_cost(file_path, type)` — 确认余额与费用
2. `translate_document(file_path, type)` — 提交任务，拿到 `task_id`
3. `wait_for_result(task_id)` — 等待完成并下载到本地
4. 如需修改个别译文：`list_pdf_blocks` → `replace_pdf_text`

注意：提交的文件会上传到 `https://www.ivyivy.com.cn` 服务端处理；MCP Server 默认只允许访问当前工作目录及下载/文档/桌面，可用 `TONGLUAN_ALLOWED_DIRS` 调整。

## 关键词

pdf, docx, translation, document-conversion, layout-preservation, ocr, mcp
