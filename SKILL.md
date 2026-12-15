---
name: scientific-figure-series-style-unification
description: Reusable workflow and offline scripts to unify the visual style, reuse provided assets, preserve scientific content and topology, and export reusable style/asset configurations across a series of scientific figures, including newly added or replaced figures.
---

# 科研系列图素材复用与风格统一

本 Skill 面向“多张关联科研插图（SVG 系列图为主）统一对象画法、图标、配色、字体、描边与背景，同时保留原有科学内容、节点数量、连线拓扑与布局方向”的任务。脚本离线运行，支持案例输入 `case.json`、`style.*`、`assets_map.*`、`terms.*`、参考图 `reference.svg` 及 `output_contract` 的多种常见字段别名。

## 硬性红线（不可违背）

1. **科学内容守恒**：不得删除、增加或改写科学节点、标签、数字、单位、限定词、箭头方向、连线端点或布局主轴方向；仅当案例明确给出术语映射（如 `terms.csv` / `terms.json`）时才替换对应术语。
2. **素材准确复用**：案例指定的对象、素材文件、使用图稿范围和数量必须落实；外部 SVG/PNG 素材必须内嵌为自包含内容，不得残留失效外部链接，也不得用相近图标替代指定素材。
3. **系列风格统一**：同一系列图稿共用同一套调色板、普通节点填充/描边、连线颜色/线宽、字体族与字号层级、背景；不得保留普通对象中的旧配色、旧字体或隐藏 CSS 离群值。数据系列、图例、色阶等语义颜色必须保留，显式类别按跨图一致的类别调色板映射，不得为统一外观而抹平科学编码。
4. **真实交付**：必须在 `/app/output` 生成实际图稿、可复用的样式配置与素材对应关系，以及包含 `case_id` 并满足案例 `output_contract` 的 `/app/output/result.json`；不得只给建议或伪造已完成的结果。
5. **诚实限制**：无可用 SVG 光栅化器、无可用生图模型或源图为位图时，如实写入 `limitations`，不得宣称已做未做的像素级统一或视觉验证。

## 任务快速路由表

| 场景 | 推荐入口 | 参考文档 |
|---|---|---|
| SVG 系列图统一 + 素材内嵌 + 术语校准 + 配置导出 | `inspect_series.py` → `unify_svg_series.py` → `render_and_audit_series.py` | 本文件 |
| 新增/替换第 N+1 张图，沿用已确认风格与素材 | 重跑 `unify_svg_series.py`，追加 `--style /app/output/unified_style.json --assets-map /app/output/reusable_assets_map.json` | `references/input-output-contract.md` |
| 位图输入、或任务明确要求调用生图/图编模型 | 读取 `references/style-lock-and-imagegen-protocol.md`，实际调用 `resources.yaml` 提供的工具；可用 `run_image_generation_jobs.py --command-file ...` 执行逐图任务，再用 `--image-generation-record` 绑定输出与哈希 | `references/style-lock-and-imagegen-protocol.md` |
| `output_contract` 字段或文件名特殊、需要单独重装 `result.json` | `render_and_audit_series.py build-result /input /app/output --case /input/case.json` | `references/input-output-contract.md` |
| 样式/素材/术语自动解析不全 | 在 `/app/work/` 写覆盖文件，通过 `--style`、`--assets-map` 或 `--terms` 传入后重跑 | `references/input-output-contract.md` |

## 最短 4 步闭环

### Step 0 — 读题与锁定契约

先完整读取 `/input/task.md` 和 `/input/case.json`，记录：

- `case_id`（必须原样写入 `result.json`）；
- 系列图数量、输入路径、哪些图是新增或待替换；
- 指定对象、可用素材及数量、素材到图稿的对应关系；
- 样式规则（调色板、字体、字号、线宽、背景）与参考图；
- `output_contract` 要求的全部输出文件名、目录与 `result.json` 字段；
- 是否要求 PNG 预览、是否要求调用生图/图编模型。

不要先假设文件名；以 `/input/case.json` 和 `/input/task.md` 的显式要求优先。

### Step 1 — 只读勘察

```bash
python3 /skills/weekly-skill/scripts/inspect_series.py /input \
  --case /input/case.json --output /app/output
```

查看返回的紧凑 JSON：

- `figures`：识别到的系列图、输入类型与计划输出文件名；
- `style`：解析后的调色板、节点/连线/文字色、字体与线宽；
- `assets`：素材清单、别名、适用图稿范围与数量要求；
- `terms`、`required_files`、`required_fields`、`result_schemas`；
- `resources`：`environment/resources.yaml` 中与生图/图编有关的线索，以及本地可用渲染器、Chromium 浏览器与 Python 模块；
- `warnings`：非致命提示。

如发现系列图被漏选、参考图被误选或素材范围不对，按 `references/input-output-contract.md` 调整参数或传入覆盖文件。

### Step 2 — 执行风格统一与可复用配置导出

```bash
python3 /skills/weekly-skill/scripts/unify_svg_series.py /input /app/output \
  --case /input/case.json
```

默认完成：

1. 读取并宽容解析 `case.json`、`style.*`、`assets_map.*`、`terms.*`、参考图与 `output_contract`；
2. 将 SVG 的 CSS/内联样式/呈现属性物化为统一风格，只改视觉属性，不移动几何对象；按 `connector`、`node`、`icon`、`data_mark`、`legend`、`background` 分类处理，开放路径不再仅凭外形被视为连线；
3. 按术语表替换标签文本（若提供），不改未授权术语；保留数据驱动颜色与图例色，显式 `data-category` / `data-series` 等类别跨图映射到稳定调色板；
4. 按别名与多属性（`id`、`class`、`data-name`、`data-asset`、`inkscape:label`、`href` 等）匹配并内嵌外部素材，`data-series-icon` 标识的图标不计入科学节点；逐图数量必须精确相等，范围不得越界；
5. 保留素材原有 transform、透明度、clip/mask 与对齐，支持 `preserveAspectRatio` 的 `none`、`meet`、`slice`；`slice` 使用嵌套视口裁切；
6. 检查字体实际可用性，字体替换与文字越界、clip-path 裁剪、文字—图标/文字重叠写入结果；不自动移动科学内容来消除警告；
7. 输出统一后的 SVG、默认 2× 的 PNG 预览、`unified_style.json`、`reusable_assets_map.json`、按契约命名的样式/素材 JSON 别名，以及初始 `/app/output/result.json`；可用 `png_scale`、`png_width` 或 `png_height` 控制分辨率并保持宽高比。PNG 优先使用 CairoSVG、resvg、rsvg-convert、Inkscape、QtSvg、Chromium 等真实渲染后端，近似几何回退只作最后降级；
8. 每张图写入独立 raw-XML 科学完整性签名与渲染证据；位图或显式生图要求同时生成 `/app/output/image_generation_jobs.json` 逐图任务清单。

新增或替换图稿复用既有风格时：

```bash
python3 /skills/weekly-skill/scripts/unify_svg_series.py /input_new /app/output \
  --case /input_new/case.json \
  --style /app/output/unified_style.json \
  --assets-map /app/output/reusable_assets_map.json
```

若案例样式/素材映射未被自动识别，先在 `/app/work/` 写覆盖文件并传入：

```bash
python3 /skills/weekly-skill/scripts/unify_svg_series.py /input /app/output \
  --case /input/case.json \
  --style /app/work/style_override.json \
  --assets-map /app/work/assets_map_adjusted.json \
  --terms /app/work/terms.csv
```

### Step 3 — 独立审计与并排对照

```bash
python3 /skills/weekly-skill/scripts/render_and_audit_series.py /input /app/output \
  --case /input/case.json \
  --comparison-sheet-out /app/work/series_comparison_sheet.png
```

审计器独立重开原始图和成品并检查：

- `viewBox`/尺寸、节点数、连线数、布局方向（水平/垂直）未改变；
- 独立 raw-XML 签名逐项比较科学元素、路径/节点几何、祖先 transform、marker、文本、数字、单位、限定词与上下标；该签名不复用统一器的元素分类；
- 成品无外部引用，SVG 自包含；
- 普通对象调色板、描边宽度、字体族、字号、背景无离群值；语义数据色与图例色单独保留；
- 必需素材已使用，显式数量逐图精确相等，未声明或跨范围素材会被拒绝；
- PNG 预览存在、非空白且尺寸符合默认缩放或显式目标宽高；字体替换与文字布局警告单独列出；
- `result.json` 的 `case_id`、`figures`、`files`、契约要求字段与文件齐全；`contract_fields_valid` 全部有效且 `contract_placeholder_fields` 为空，不把空占位当作已交付；
- 位图或显式生图要求有真实的 `image_generation` 调用记录，输出路径与 SHA-256 一致，且每个完成调用含实际 `visual_review`；未执行或未复核时审计失败。

`errors` 非空时退出码非 0，必须修正后重跑；仅有 `warnings` 时退出码为 0，但仍需阅读并把真实限制保留在 `limitations` 中。若可用视觉工具，打开 `/app/work/series_comparison_sheet.png` 做一次原始/统一并排目视确认。

`result.json.evidence` 分别记录原始 XML 完整性、实际渲染器、字体解析、PNG 缩放和视觉复核状态；`metric_scope` 限定启发式指标的含义。色板重合度或节点守恒率不能替代 raw-XML 签名与视觉检查。

如对成品做了人工修订或用生图模型重生成了图稿，先写真实调用记录，再重装元数据并审计。记录只写实际调用的工具/模型和真实输出，不写凭据；`visual_review` 必须在实际目视核对后才填写：

```json
{
  "tool": "实际图像工具名",
  "model": "实际模型名或 null",
  "calls": [{
    "source": "figure.png",
    "output": "figure_unified.png",
    "status": "completed",
    "visual_review": {
      "labels_preserved": true,
      "topology_preserved": true,
      "assets_preserved": true,
      "style_consistent": true
    }
  }]
}
```

```bash
python3 /skills/weekly-skill/scripts/render_and_audit_series.py build-result /input /app/output \
  --case /input/case.json \
  --image-generation-record /app/work/image_generation_record.json
```

没有调用记录时也可单独重建元数据：

```bash
python3 /skills/weekly-skill/scripts/render_and_audit_series.py build-result /input /app/output \
  --case /input/case.json
```

### Step 4 — 交付前核对

确认以下各项后再结束：

1. `/app/output/result.json` 存在，`case_id` 与输入完全一致；
2. `output_contract` 要求的每个文件都在 `/app/output` 下且非空；
3. `result.json` 含全部要求字段；`contract_fields_valid` 不得有 `false`，`contract_placeholder_fields` 必须为空；若案例规定了特殊字段结构，按 `case.json`/`task.md` 的具体说明补齐，不得删除已有字段；
4. `result.json` 的 `figures` 中每个条目指向真实的 SVG/PNG 文件；位图或显式生图任务的 `image_generation.status` 必须为 `completed`，且每个完成调用必须有实际 `visual_review`；
5. 若任务要求 PNG 而环境无真实光栅化器，成品仍须存在，并在 `status` 与 `limitations` 中如实记录降级；不得把近似几何预览当作真实渲染；
6. 不得在交付文件中写入账号、密码、令牌或 API Key。

## 文件与参数约定

- **输入目录**：默认 `/input`，包含 `case.json`、`task.md` 及图稿/素材/样式/术语文件。
- **输出目录**：默认 `/app/output`；不得把输出写回输入目录。
- **工作目录**：中间文件、覆盖配置、对照拼图写到 `/app/work`。
- **默认导出名**：`unified_style.json`、`reusable_assets_map.json`、`result.json`；若 `output_contract` 指定了 `style_config.json`、`asset_mapping.json` 等文件名，脚本会同时写出对应别名文件。
- **脚本共用参数**：`--input-dir`、`--output-dir`、`--case`、`--style`、`--assets-map`、`--terms`。
- **资源限制**：Skill 包仅包含 UTF-8 文本文件；运行生成的图像、JSON 等产物写到 `/app/output`，不计入 Skill 文本包。

## 常见错误与避免方式

- 把 `reference.svg` 或素材图标误当成系列图：脚本会按案例清单、目录、名称与素材路径排除；如仍误选，在 `case.json` 的图稿清单或 `--case` 中明确。
- 把外部图标 `<image>`/`<use>` 计入科学节点：输入阶段排除外部素材占位符，内嵌后的 `data-series-icon` 子树也不计入节点数。
- 只改颜色却删掉箭头 marker、`stroke-dasharray`、`text-anchor` 等属性：脚本只重置填充/描边/字体相关属性，保留几何与箭头标记。
- 位图直接复制却宣称已统一风格：位图必须走 `references/style-lock-and-imagegen-protocol.md`，没有模型接口时在 `limitations` 中如实说明。
- `result.json` 缺少契约字段：先读 `output_contract`，再运行审计；审计会逐项报告缺失文件与字段。
