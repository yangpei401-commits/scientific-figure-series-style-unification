# 风格锁定与逐图模型调用协议

## 1. 本题适用范围

本题所有输入图，包括普通 SVG，都必须有真实图像生成/编辑模型调用。确定性 SVG 处理用于提取约束、统一风格、嵌入素材和生成基线，不能替代模型调用。无可用工具或调用未验收时，交付只能是 `partial/PREPARED`。

## 2. 资源解析与调用证据

读取 `environment/resources.yaml`，使用 `inspect_series.py` 的结构化 `resources.image_tools`。工具记录只保留 ID、类型、模型、能力、输入/输出 Schema 和超时等非敏感字段；凭据由宿主工具管理。

状态必须依次有证据支持：

```text
declared → resolved → call_succeeded → accepted
```

- 工具名称或注释不构成 resolved；
- 进程退出或返回文件只构成 call_succeeded 的一部分；
- accepted 还要求自动科学检查、严格视觉复核和最终文件哈希匹配。

优先使用 Harness 原生图像工具。只有资源明确提供 CLI 时才使用命令适配器；不得为了运行脚本虚构 CLI。

## 3. 全局请求与时间预算

- 全案例最多 64 次模型请求、900 秒，预留至少 120 秒导出与审计；
- 所有图先首轮覆盖，再按 `CALL_FAILED/AUTO_REJECTED/VISUAL_REJECTED` 定向重试；
- 每次调用前后立即更新 `/app/work/image_generation_request_ledger.json`；
- 已完成候选和已验收 job 在续跑时跳过；
- 外部 CLI 只记录工具调用次数，内部模型请求数标为 `unknown`，不得宣称精确满足请求预算。

## 4. 每图附件和提示词

每个 job 至少包含以下角色附件：

| 角色 | 内容 |
|---|---|
| `source` | 原始图稿，科学内容的首要依据 |
| `style_reference` | 案例参考图；首张验收后附加该已验收图 |
| `deterministic_baseline` | 统一风格、术语与素材后的基线 |
| `asset[]` | 每个指定素材的独立文件，附对象映射与精确数量 |

内联素材物化到 `/app/work/model_inputs`，记录 MIME、路径和 SHA-256。工具不接受 SVG 时，以真实渲染 PNG 作为附件，并保留矢量源用于最终重建。

提示词必须展开：

1. 要求以 `deterministic_baseline` 为底图做编辑，保持画布、标签坐标和原有科学对象；
2. 调色板及角色、普通节点/连线样式、背景、字体族与字号层级，以及 `linecap/linejoin/dasharray/opacity/letter-spacing/text-anchor` 等显式样式字段；
3. 全部标签、数字、单位、限定词和上下标；位图标签只来自案例说明或人工核实的转录；
4. 节点数、连线端点、箭头方向、阶段顺序、布局主轴、画布和留白；
5. `目标对象 → asset_id/附件 → 逐图精确数量 → 适用范围`，以及基线中匹配到的标签位置；
6. 禁止新增对象、改字、改单位、翻转布局、裁切、加水印、替换素材和残留旧风格。
7. 明确要求返回可编辑 SVG；工具只能返回位图时，要求同宽高比、非空白、无裁剪的 PNG 供矢量重建。

质量最高的已验收图可显式选作后续调用的附加风格参考，同时保留案例参考图。新增/替换图继承同一风格配置、持久化类别色和素材映射，不重新生成一套风格。

## 5. 状态机与候选目录

```text
DISCOVERED → PREPARED → MODEL_CALL_COMPLETED → AUTO_CHECKED
→ VISUALLY_ACCEPTED → FINAL_EXPORTED → AUDITED
```

失败进入 `CALL_FAILED`、`AUTO_REJECTED` 或 `VISUAL_REJECTED`，只有这些状态可定向重试。模型候选写 `/app/work/model_candidates/<job_id>/<call_id>.<ext>`，不得直接写最终交付文件，也不得覆盖前次候选。记录派生链：

```text
model_candidate → final_svg → rendered_png
```

模型 SVG 允许普通对象画法、内部序列化 ID 和 XML 顺序变化，但标签多重集、显式科学对象身份、类别绑定、拓扑、方向和素材必须守恒；连线端点按画布归一化比较。确定性转换仍执行严格几何签名。若模型只返回 PNG，保留该文件并用 `vector_reconstruction.py` 派生真实矢量；若契约要求可编辑 SVG，不能用 base64 位图包装冒充。位图派生默认要求宽高比偏差不超过 3%，可在 `/app/work/vector_recipes/<job_id>.json` 中用 `aspect_tolerance`（0–0.25）显式放宽或收紧，并保留模型位图哈希与严格完整性结果。

## 6. 显式 CLI 适配器

`/app/work/image_tool_command.json` 结构示例，必须替换为真实命令：

```json
{
  "tool": "actual-command-name",
  "model": "actual-model-or-null",
  "argv": ["{python}", "actual_adapter.py", "--input", "{input}",
           "--baseline", "{deterministic_baseline}", "--output", "{output}",
           "--prompt", "{prompt}", "--attachments", "{attachments_json}"]
}
```

支持 `{python}`、`{input}`、`{output}`、`{reference}`、`{deterministic_baseline}`、`{prompt}`、`{style_json}`、`{assets_json}`、`{attachments_json}`、`{source}`、`{work}`。不经过 shell，不读取凭据。

```bash
python3 /skills/weekly-skill/scripts/run_image_generation_jobs.py /input /app/output \
  --command-file /app/work/image_tool_command.json \
  --record-out /app/work/image_generation_record.json \
  --work-dir /app/work --max-requests 64 --total-seconds 900
```

适配器逐次原子 checkpoint，检查候选存在且非空、未复制输入/基线、目标位图尺寸和非空白、SVG 模型语义及真实预览。失败候选移入 rejected 目录并保留证据；成功只进入 `AUTO_CHECKED`，resume 跳过已有有效候选。视觉拒绝后的重试使用新 call_id 和候选路径，旧记录不阻断新接受链。

## 7. 调用记录

以下为字段结构示例，所有 ID、模型、路径和摘要必须来自实际执行：

```json
{
  "version": 2,
  "tool": "actual-image-tool",
  "model": "actual-model",
  "evidence_type": "harness_native_tool",
  "calls": [{
    "call_id": "actual-call-id",
    "job_id": "figure-1",
    "source": "figure-1.svg",
    "output": "figure-1.svg",
    "candidate_output": "figure-1/actual-call-id.svg",
    "final_output": "figure-1.svg",
    "status": "completed",
    "request_id": "provider-request-id-or-null",
    "started_at": "actual-UTC-time",
    "finished_at": "actual-UTC-time",
    "duration_seconds": 0.0,
    "input_attachments": [],
    "prompt_sha256": "actual-sha256",
    "sha256": "actual-candidate-sha256",
    "visual_review": null
  }]
}
```

自动检查通过不代表视觉验收。模型身份或请求 ID 未由工具返回时写 `null`，不得编造。外部 CLI 的内部请求数写 `unknown`。

## 8. 严格视觉复核

实际查看原图、候选和最终图的全分辨率版本，必要时放大标签、图例和连接点。每个完成调用必须填写：

```json
{
  "labels_preserved": true,
  "topology_preserved": true,
  "assets_preserved": true,
  "style_consistent": true,
  "layout_clear": true,
  "asset_reviews": [{
    "asset_id": "mitochondrion",
    "expected_count": 1,
    "observed_count": 1,
    "confirmed": true
  }]
}
```

五项只接受 JSON 布尔 `true`。`false`、`"false"`、缺字段和空字典均拒绝。只有声明了精确数量的资产才需要 `asset_reviews`，但每个必需资产都必须有匹配记录，计数必须是非负整数，重复或未知 ID 拒绝。位图不能依赖 SVG `data-series-icon`，必须根据实际视觉观察逐项计数。

用 `review_image_generation.py` 将实际观察写入对应调用；它会写 `VISUALLY_ACCEPTED` 或可重试的 `VISUAL_REJECTED`，并记录候选哈希和复核时间。需要传播优质风格锚点时显式使用 `--propagate-style-reference`。

## 9. 最终提升与审计

```bash
python3 /skills/weekly-skill/scripts/render_and_audit_series.py build-result /input /app/output \
  --case /input/case.json \
  --image-generation-record /app/work/image_generation_record.json \
  --comparison-sheet-out /app/work/series_comparison_sheet.png
```

只有当前接受 job/call/candidate/final/hash/visual review 完全匹配时才复制候选到最终路径，历史失败、视觉拒绝和被替代调用只作诊断证据。最终 PNG 优先从最终 SVG 真实渲染；无渲染器时可使用同调用模型 PNG 并记录 provenance。位图包装从当前 PNG 重建。随后重算文件清单、契约字段和指标，写出 `audit_report.json`。只有二次审计无硬错误才写 `stage=AUDITED`。

不得把 mock 文件编辑器记录为真实模型，不得把未修改位图称为已统一，不得为美观删除科学限定词，也不得在记录或交付文件中写入账号、密码、令牌或 API Key。
