---
name: scientific-figure-series-style-unification
description: Reusable workflow and offline scripts to unify scientific figure series with mandatory per-figure image-model workflows, deterministic SVG baselines, exact asset reuse, scientific integrity audits, and reusable style/asset configurations, including newly added or replaced figures.
---

# 科研系列图素材复用与风格统一

本 Skill 处理多张关联科研插图的对象画法、图标、配色、字体、描边和背景统一，同时保留标签、数字、单位、节点数量、连线拓扑与布局方向。适用于 SVG 或位图系列、指定素材复用、术语校准以及新增/替换图稿；不适用于自由创作科学内容或仅编辑单张图而没有系列约束的任务。

## 硬性红线

1. **本题每张图都必须有真实图像模型调用**。普通 SVG 也不能仅凭确定性转换报告成功。确定性脚本只生成科学约束、统一样式和候选基线；没有已验收模型调用时，状态必须保持 `partial/PREPARED`。
2. **科学内容守恒**：不得增删或改写节点、标签、数字、单位、限定词、连线端点、箭头方向和布局主轴；只有明确术语表授权的替换才可执行。
3. **素材精确复用**：对象—素材—图稿范围—逐图数量必须一一落实。不得用近似图标替代，也不得仅凭 `data-series-icon` 名称宣称素材正确。
4. **系列风格一致**：普通节点、连线、字体层级、背景和显式类别使用跨图一致规则；数据系列、图例、色阶等语义颜色及其 paint server/marker/symbol 定义必须保留。
5. **真实交付**：在 `/app/output` 生成契约要求的 SVG/PNG、可复用样式和素材配置、`result.json`；在 `/app/work` 保存候选、调用记录、请求账本和对照证据。不得伪造模型、视觉复核、token、费用或原生会话事件。
6. **失败关闭**：显式案例损坏、图稿漏解析、未支持 CSS、科学签名变化、素材载荷/数量错误、输出冲突、占位契约字段或近似渲染冒充真实预览时，不得成功。

## 路由

| 场景 | 行动 |
|---|---|
| 本题的 SVG/位图系列统一 | `inspect_series.py` → `unify_svg_series.py` 准备基线与每图 job → Harness 原生图像工具逐图调用 → 严格视觉复核 → `build-result` → 独立审计 |
| 新增/替换第 N+1 张图 | 复用 `unified_style.json`、`reusable_assets_map.json` 和已验收参考图；仍须为新图调用模型 |
| 环境明确提供真实 CLI | 使用 `run_image_generation_jobs.py --command-file`；输出只进入 `/app/work/model_candidates` |
| 只有 Harness 原生工具 | 直接调用该工具，不要求也不虚构 command-file；按本文件记录相同调用链 |
| 无可用模型或调用失败 | 保留基线、job 和失败记录，`status=partial`；不得把 `PREPARED` 当作完成 |
| 样式/素材/术语解析不全 | 在 `/app/work` 写覆盖文件，通过 `--style`、`--assets-map`、`--terms` 重跑 |

## Step 0 — 读取契约并冻结预算

完整读取 `/input/task.md`、`/input/case.json` 和 `environment/resources.yaml`，记录：

- `case_id`、图稿清单、参考图、素材映射、术语表和 `output_contract`；
- 每张图的输入、输出、标签、数量、拓扑、画布及可编辑 SVG 要求；
- 全局最多 64 次模型请求、900 秒总时间，预留至少 120 秒用于导出和审计。

所有图先完成首轮调用，再按失败原因定向重试。每次调用立即写 checkpoint；已验收图续跑时跳过。外部 CLI 内部实际模型请求数不可见时，只能记录“工具调用 1 次、内部请求数未知”。

## Step 1 — 只读勘察与资源解析

```bash
python3 /skills/weekly-skill/scripts/inspect_series.py /input \
  --case /input/case.json --output /app/output
```

检查 `figures`、`style`、`assets`、`terms`、`required_files`、`required_fields`、`result_schemas` 和 `resources`。`resources.image_tools[]` 只保留结构化工具字段；状态含义为：

- `declared`：发现工具声明，但输入/能力尚不完整；
- `resolved`：工具 ID 与类型/能力/输入信息可解析，可以尝试真实调用；
- `call_succeeded`：实际调用成功并通过自动检查；
- `accepted`：科学语义、素材、最终哈希与视觉复核均通过。

名称或注释中出现“image/generate”不等于 `ready_for_model`。不得读取或复制凭据到输出。

## Step 2 — 生成确定性基线与每图模型任务

```bash
python3 /skills/weekly-skill/scripts/unify_svg_series.py /input /app/output \
  --case /input/case.json
```

该步骤会：

1. 物化支持的 CSS；未支持选择器、`var()` 或条件样式失败关闭；
2. 统一普通节点、连线、字体和背景，保留数据/图例及其引用定义的科学颜色；
3. 按授权术语表替换文本，保留上下标和相对字号；
4. 内嵌素材并验证源 SHA-256、规范化矢量/位图载荷、范围与逐图精确数量；
5. 输出确定性 SVG/PNG 基线、样式/素材配置、`image_generation_jobs.json` 和 `partial` 状态的初始 `result.json`。

每个 job 包含 `job_id`、源图、参考图、确定性基线、完整素材源、角色附件、逐字标签、节点/连线/方向、画布、逐资产数量和风格锁。生产默认所有 job 为 `PREPARED` 且 `model_invocation_required=true`。`SERIES_DETERMINISTIC_TEST=1` 只供本地算法单元测试，本题执行禁止设置。

新增/替换图复用配置：

```bash
python3 /skills/weekly-skill/scripts/unify_svg_series.py /input_new /app/output \
  --case /input_new/case.json \
  --style /app/output/unified_style.json \
  --assets-map /app/output/reusable_assets_map.json
```

`style` 可显式给出 `linecap`、`linejoin`、`dasharray`、`opacity`、`font_style`、`letter_spacing`、`text_anchor` 等字段；参考图为位图时脚本会用主色推断角色提示，但仍把参考图作为模型风格证据，不把颜色推断当作科学内容或精确字体证据。

## Step 3 — 逐图真实模型调用

详细记录格式见 `references/style-lock-and-imagegen-protocol.md`。

### Harness 原生工具路径

1. 从 `resources.image_tools` 选择 resolved 工具并直接调用宿主图像生成/编辑工具；没有真实 CLI 时不要生成 command-file。
2. 把原图作为 `source`、参考图作为 `style_reference`、确定性基线作为 `deterministic_baseline`，每个素材作为独立 `asset` 附件。内联 SVG/data URI 先物化到 `/app/work/model_inputs` 并核对 MIME 与 SHA-256；工具不接受 SVG 时先真实渲染。
3. 质量最高的已验收图可由代理显式选作后续图的附加风格参考；所有图仍使用同一冻结风格配置，不逐图重新推断。
4. 候选只写 `/app/work/model_candidates/<job_id>/<call_id>.<ext>`，每次重试使用新路径，不得覆盖历史候选或最终图。
5. 每次记录工具、实际模型、请求 ID（若返回）、时间、耗时、附件、提示词摘要、候选与最终路径及 SHA-256。同步更新 `/app/work/image_generation_request_ledger.json`。
6. 模型 SVG 使用语义/拓扑审计，序列化 ID 和 XML 顺序可以变化，但科学对象、类别绑定、标签、显式端点和规范化连线几何不能变化；确定性转换仍使用严格几何签名。
7. 模型返回 PNG 时，保留 PNG 及哈希，用 `vector_reconstruction.py` 从原图科学几何和确定性矢量基线派生可编辑 SVG；可选 recipe 只能改视觉样式。禁止用位图包装代替可编辑 SVG。

原生调用前后分别执行以下命令；`begin` 返回的 `request_index` 用于 finish。账本按持久化墙钟时间跨进程计算 900 秒，不能通过重启重置：

```bash
python3 /skills/weekly-skill/scripts/native_generation_ledger.py begin \
  --ledger /app/work/image_generation_request_ledger.json --job-id <job_id>
python3 /skills/weekly-skill/scripts/native_generation_ledger.py finish \
  --ledger /app/work/image_generation_request_ledger.json \
  --request-index <request_index> --status completed
```

### 显式 CLI 路径

仅在资源确实声明命令行接口时，按参考文档写 `image_tool_command.json`：

```bash
python3 /skills/weekly-skill/scripts/run_image_generation_jobs.py /input /app/output \
  --command-file /app/work/image_tool_command.json \
  --record-out /app/work/image_generation_record.json \
  --work-dir /app/work --max-requests 64 --total-seconds 900
```

适配器检查空输出、未改变输出、错误文件、目标位图尺寸、SVG 语义、真实候选预览和摘要，逐次原子保存记录并支持 resume。工具失败写 `CALL_FAILED`，候选自动检查失败写 `AUTO_REJECTED` 并移入 `/app/work/rejected_candidates/<call_id>` 供诊断。完成自动检查后状态为 `AUTO_CHECKED/AWAITING_VISUAL_REVIEW`，不是最终成功。

## Step 4 — 全分辨率视觉复核

逐图对照原图、候选和最终预期布局，不能只查看缩小对照行。五项必须根据实际观察分别填写 JSON 布尔 `true`：

- `labels_preserved`：全部文字、数字、单位、上下标和限定词；
- `topology_preserved`：节点、连线端点、箭头方向和布局主轴；
- `assets_preserved`：指定素材、对象映射与范围；
- `style_consistent`：与冻结风格及已验收系列图一致；
- `layout_clear`：无新增遮挡、裁切、溢出或不可读文字。

`false`、字符串 `"false"`、缺字段、空字典均拒绝。有精确素材数量时，`asset_reviews[]` 必须逐项记录 `asset_id`、非负整数 `expected_count/observed_count` 和 `confirmed:true`；重复或未知资产项也拒绝。失败时写 `VISUAL_REJECTED`，将具体原因用于下一次定向重试。

实际看图后，把观察写入 `/app/work/visual_review.json`，用统一命令更新状态，不手工清除重试字段：

```bash
python3 /skills/weekly-skill/scripts/review_image_generation.py \
  --record /app/work/image_generation_record.json \
  --jobs /app/output/image_generation_jobs.json \
  --job-id <job_id> --call-id <call_id> --review /app/work/visual_review.json
```

若该候选质量适合作为后续风格锚点，再加 `--propagate-style-reference --candidate-root /app/work/model_candidates`。拒绝后重试生成新 `call_id` 和新候选；旧视觉拒绝记录不会阻塞最终接受调用。

## Step 5 — 提升候选、导出与独立审计

```bash
python3 /skills/weekly-skill/scripts/render_and_audit_series.py build-result /input /app/output \
  --case /input/case.json \
  --image-generation-record /app/work/image_generation_record.json \
  --comparison-sheet-out /app/work/series_comparison_sheet.png
```

`build-result` 只有在 `job_id + call_id + candidate_output + final_output + sha256 + visual_review` 全部匹配时才提升当前接受候选，随后从最终 SVG 真实渲染 PNG、重算哈希和契约字段，并执行两次审计。没有 SVG 光栅化器时，可使用同一接受调用的模型 PNG 作为有哈希出处的预览；近似几何回退不能通过。状态依次为 `VISUALLY_ACCEPTED → FINAL_EXPORTED → AUDITED`；只有 `image_generation.status=completed`、契约无占位且 `audit_report.json.errors=[]` 时才可成功。

独立审计包括：

- 严格或模型模式的科学签名、文本、类别、连接和方向；
- `<use>` 目标、marker 本体、渐变/pattern/clip 参数、tspan 几何和素材载荷；
- 普通角色风格、数据/图例色、素材范围/数量和位图逐资产视觉证据；
- PNG 尺寸与同源关系、位图包装内嵌字节、文件清单哈希、Schema 和契约文件。

`file_manifest` 不包含必然失效的 `result.json` 自身哈希。结果别名只在最终序列化后复制相同字节。

## Step 6 — 交付核对

1. `case_id`、全部契约文件和字段一致，`contract_placeholder_fields=[]`；
2. 每图都有真实、已验收调用，`ok=true`、`status=success`、`stage=AUDITED`；
3. `audit_report.json.errors=[]`，对照图和逐图全分辨率证据已实际查看；
4. 位图包装标为 `raster-only`；若要求可编辑 SVG，必须提供真实文本/节点/连线等矢量元素，包装不能通过；
5. 无凭据、无伪造 usage/cost、无未经验证的成功声明。

脚本约定、字段别名和限制见 `references/input-output-contract.md`。
