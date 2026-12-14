# Galgame 剧本审稿台

## 启动

### Windows
双击 [start.bat](start.bat)，或在项目目录执行 `python app.py`。需要 Python 3.9 或更新版本与现代浏览器（纯标准库，无需安装任何第三方依赖）。默认地址为 http://127.0.0.1:8780/ 。

```bat
start.bat --no-browser
start.bat --no-browser --port 8790
```

### macOS / Linux
```bash
chmod +x start.sh
./start.sh
```

```text
galgame-review/
├── app.py
├── index.html
├── start.bat
├── start.sh
├── README.md
├── LICENSE
└── data/
    ├── prompts.json  （首次写入秘典时自动生成）
    └── chapters/
        └── <id>.json  （首次保存章节时自动生成）
```

支持独立浏览器页面运行，也支持内嵌到本机工具总站（无 `X-Frame-Options` 限制）。浏览器跨域请求支持 HTTP(S) 回环来源；通过本机 HTTP 客户端直接请求时可省略 Origin。修改端口后，复制出的 AI 指令随页面端口更新。

导入支持 UTF-8、带 BOM 的 UTF-16 及 GB18030 文本。正文支持标题、引用、列表选项、粗体、斜体、行内代码和中式引号对话。导出保留版本正文的 Markdown。AI 提交修订后，点击「刷新」即可拉取修订和最新批注状态。

审稿页打开「连划模式」即可选择四种默认颜色之一，再连续划选正文。每处划选自动保存为待处理批注，跨段划选按段保存。新增颜色可自定义用途标签，例如用蓝色标记「删除废话」。用途标签也会作为初始批注意见，之后可从右侧编辑。自定义配色保存在当前浏览器。再次点击「连划模式」或按 Esc 可恢复划选弹窗。

## 熔炼与跨对话同步

在审稿页点击「熔炼提示词」，选择版本区间并预览素材。可以复制指令给能够访问本机端口的 AI，或在弹窗里填写写作规则后直接存入教训库。复制操作由本地页面完成。

「提示词秘典」可检索、编辑和启停条目。导出的 Markdown 文件包含全部条目和启用状态，供作者存档。发给新对话的同步指令使用只汇总已启用条目的总纲接口。外部 AI 写入后，可点击秘典页的「刷新」。

## HTTP API

请求和响应使用 UTF-8 JSON。路径中包含中文 ID 时应使用百分号编码。失败响应格式为 `{"error":"原因"}`。创建章节、批注或修订成功时返回 201，其他成功读写返回 200。

| 方法 | 路径 | 请求参数与响应 |
| --- | --- | --- |
| GET | /api/chapters?sort=updated | 返回章节摘要数组。每条包括 `id`、`title`、`status`、`current_version`、`version_count`、`open_annotations`、`updated_at`。使用 `sort=name` 可按章节名称自然排序。 |
| POST | /api/chapters | JSON 含 `title`、`content`。可选 `id`、`note`、`author`，默认作者为「作者」。返回完整章节及 v1。 |
| GET | /api/chapters/{id} | 返回 `id`、`title`、`status`、`current_version`、`created_at`、`updated_at`、`versions` 和 `annotations`。 |
| PATCH | /api/chapters/{id} | JSON 含待修改的 `title` 或 `status`。返回更新后的完整章节。 |
| DELETE | /api/chapters/{id} | 删除整章，返回 `id` 和 `deleted: true`。 |
| GET | /api/chapters/{id}/annotations?status=open | 返回精简批注数组，默认仅含待处理批注，`status=all` 返回全部。 |
| POST | /api/chapters/{id}/annotations | JSON 含 `version`、`paragraph_index`、`start_offset`、`end_offset`、`quote`、`color`、`tag`、`comment`。可选 `status`，默认为 `open`。返回批注。 |
| PUT | /api/chapters/{id}/annotations/{ann_id} | JSON 含待更新的 `color`、`tag`、`comment` 或 `status`。返回批注。 |
| DELETE | /api/chapters/{id}/annotations/{ann_id} | 删除批注，返回 `id` 和 `deleted: true`。 |
| POST | /api/chapters/{id}/revisions | JSON 含完整修订正文 `content`、修改说明 `note`、可选 `resolved_annotation_ids` 和 `author`（默认 `AI`）。返回已追加版本的完整章节。 |
| GET | /api/chapters/{id}/diff?left=1&right=2 | 返回 `left_version`、`right_version` 和 `rows`。省略版本号时默认对比上一版与最新版，只有 v1 时两侧均为 v1。 |
| GET | /api/chapters/{id}/distill-source?from=1&to=3 | 返回所选区间的批注、版本说明、段落对照和 Markdown 摘要。区间包含两端，默认 v1 至最新版。 |
| GET | /api/prompts?category=all&enabled=all | 返回按分类和优先级排序的条目数组。分类可选 `style`、`character`、`lore`、`lesson`，`enabled=true` 仅返回启用条目。 |
| POST | /api/prompts | 新增条目，必填 `title`、`category`、`content`。可选 `enabled`（默认 `true`）、`priority`（`high`、`medium`、`low`，默认 `medium`）、`source_chapter` 和字符串数组 `tags`。返回完整条目及 `id`。 |
| PUT | /api/prompts/{id} | 编辑任意字段或以 `{"enabled":false}` 停用。返回更新后的条目。 |
| DELETE | /api/prompts/{id} | 删除条目，返回 `id` 和 `deleted: true`。 |
| GET | /api/prompts/bundle?format=md | 返回原始 UTF-8 Markdown，类型为 `text/markdown`。`format=json` 返回含 `count` 与 `categories` 的 JSON。两种格式均只包含启用条目，分类内按高、中、低排序。 |

版本号是从 1 开始的整数。版本对象含 `version`、`content`、`note`、`author`、`created_at`。章节状态为 `reviewing`、`needs_ai`、`revised` 或 `final`。修订提交成功后更新为 `revised`，所列批注在同一次保存中标为 `resolved`。

批注对象含 `id`、`version`、`paragraph_index`、`start_offset`、`end_offset`、`quote`、`context_before`、`context_after`、`color`、`tag`、`comment` 和 `status`。完整章节还含每条批注的 `created_at`。状态为 `open` 或 `resolved`。颜色为 `#RRGGBB`。

服务端将正文换行统一为 LF，以空白行分段。段落索引从 0 开始，字符偏移按该段原始 Markdown 的 Unicode 码点计数，起点包含、终点排除。划选跨越行内格式时，原文包含范围内的 Markdown 标记。前后文取同段内各至多 30 个码点。批注始终绑定创建时的版本。

Diff 行的 `type` 可为 `equal`、`replace`、`delete` 或 `insert`。行的 `left` / `right` 是 `null` 或包含 `paragraph_index`、`text`、`ranges` 的对象。每条区间为 `[start, end]`，使用与批注相同的原文偏移规则。

熔炼结果中的 `groups` 按标签及颜色分组，包含所有状态的批注，每条通过 `comparison_id` 指向 `comparisons` 中的原段与结束版本新段。对照状态为 `modified`、`unchanged`、`deleted`、`unmatched` 或 `no_later_version`。无法可靠对齐、段落被删或区间没有后续版本时，`after` 为 `null`。Markdown 给出节选，结构化字段保留全文。

示例修订请求体

```json
{
  "content": "# 第二章\n\n「我们回去吧。」",
  "note": "调整收束对白",
  "resolved_annotation_ids": []
}
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源，欢迎自由使用与二次开发。
