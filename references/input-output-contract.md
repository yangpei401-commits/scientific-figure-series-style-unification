# 输入、输出契约与复用说明

## 1. 运行时输入

默认从 `/input` 读取：

- `/input/task.md`：任务说明、案例特殊要求、可能写明的输出文件名或字段；
- `/input/case.json`：结构化案例输入，通常包含 `case_id`、图稿清单、样式规则、素材映射、术语表与 `output_contract`；
- 图稿文件（`.svg` / `.png` / `.jpg` / `.jpeg` / `.webp` / `.gif`）；非 PNG 位图会真实解码并转码为 PNG，不只改扩展名；
- 样式/主题文件（`style.json`、`theme.yaml`、`style_config.json` 等）；
- 素材映射与素材文件（`assets_map.json`、`assets/*.svg` 等）；
- 术语表（`terms.csv`、`terms.json`、`terms.yaml` / `.yml` 等）；
- 参考图（`reference.svg`、PNG/JPG/WebP 静态参考，或案例显式指定的参考文件）；可用 `reference_images` / `style_references` 提供附加参考；
- 可选 `environment/resources.yaml`：运行环境提供的工具/模型线索。

脚本会递归扫描输入目录并兼容常见字段别名；若 `case.json` 显式列出图稿、素材、样式或契约，显式信息优先。

## 2. 图稿清单与输出文件名

`case.json` 中的图稿可能位于：

- `figures`、`series`、`images`、`panels`、`diagrams`、`input_figures`、`sources`、`inputs`；
- 或 `new_figure` / `new_figures` / `replacement_figure` / `replacement_figures`。

每个图稿条目可以是路径字符串，也可以是对象，路径字段兼容 `path`、`file`、`source`、`input`、`filename`、`name`、`svg`、`png`；输出字段兼容 `output`、`output_svg`、`svg_output`、`output_png`、`png_output`、`target`、`output_path`。

若条目没有显式输出名，脚本按以下顺序确定：

1. `output_contract.required_files` 中与输入图稿同词干的 `.svg` / `.png`；
2. 输出契约为每个图稿列出了同数量的文件时，按图稿顺序对应；
3. 默认使用输入图稿的词干作为输出名（如 `series_1.svg` → `series_1.svg` + `series_1.png`）。

输出路径保留契约中的子目录（如 `figures/unified_A.svg`）。输入和输出目录不得相同。混合位图/SVG 系列分别按类型匹配输出索引；所有 SVG/PNG 路径做规范化唯一性检查，重复、大小写冲突、父目录逃逸和未授权绝对路径均失败关闭。不同目录的同 basename 图稿使用相对 POSIX 源身份，避免范围、证据和生图记录串图。

## 3. 样式配置

支持的文件与字段：

- 文件：`style.json`、`style.yaml` / `.yml`、`theme.*`、`style_config.json`、`style_rules.*`、`visual_rules.*` 等；
- `case.json` 内嵌：`style`、`style_rules`、`style_config`、`theme`、`visual_style`、`palette`、`colors`、`color_scheme`、`typography`、`font`、`stroke` 等；
- `output_contract` 中命名的 `style_config.json` / `unified_style.json` 等输出文件。

常见键名兼容：

- 颜色：`palette` / `colors` / `color_scheme`（列表或角色字典），以及 `primary`、`secondary`、`accent`、`background`、`text_color`、`node_fill`、`node_stroke`、`edge_color` 等；
- 字体：`font_family` / `font` / `fontFamily` / `family`，`font_size` / `fontSize` / `base_font_size` / `label_size`，`title_size` / `titleFontSize`；
- 线宽：`stroke_width` / `strokeWidth` / `line_width` / `lineWidth` / `node_width`，`edge_width` / `edgeWidth`；
- 背景：`background` / `background_color` / `canvas_background`。

若没有结构化样式文件，脚本会从矢量参考图提取主要文字色、节点填充/描边、连线色、字体与线宽，并从 `task.md` 中的十六进制色值与字体描述补充。位图参考记录尺寸、哈希和观察到的主色，并可用主色给出 `text/node_fill/node_stroke/edge/accent` 的颜色角色提示；这只是风格推断，不把颜色频率直接当成科学角色或精确字体证据。多参考图分别物化为附件。

普通节点使用统一填充/描边；`data-role` / 语义角色标记为数据系列、图例、色阶或坐标轴的元素保留数据驱动颜色。显式 `data-category`、`data-series`、`data-group`、`data-type` 等类别键在整个系列中映射到稳定的 `category_colors`；复用时旧映射优先保留，新增类别只分配未使用颜色。复杂开放路径只有在角色或简单连线几何支持时才归为 connector；图标、数据曲线和科学符号不按开放路径一律归类。样式文件还可声明 `linecap`、`linejoin`、`dasharray`、`fill_opacity`、`stroke_opacity`、`opacity`、`font_style`、`letter_spacing`、`text_anchor`，用于统一线型、透明度和排版细节。

需要覆盖样式时，在 `/app/work/style_override.json` 写一个合法 JSON，例如：

```json
{
  "palette": ["#1f4e79", "#dceefb", "#c55a11", "#1a1a1a", "#ffffff"],
  "primary": "#1f4e79",
  "node_fill": "#dceefb",
  "node_stroke": "#1f4e79",
  "accent": "#c55a11",
  "text_color": "#1a1a1a",
  "background": "#ffffff",
  "edge_color": "#1f4e79",
  "stroke_width": "2",
  "edge_width": "3",
  "font_family": "Arial",
  "font_size": "16",
  "title_size": "22"
}
```

然后重跑：

```bash
python3 /skills/weekly-skill/scripts/unify_svg_series.py /input /app/output \
  --case /input/case.json --style /app/work/style_override.json
```

PNG 默认从矢量源按 2× 渲染。案例或样式可设置 `png_scale` / `render_scale`，或设置 `png_width` / `target_width`、`png_height` / `target_height`；目标宽度优先，按比例计算另一维。每张图记录源尺寸、请求缩放和实际缩放，审计检查显式目标尺寸。

字体会通过 `fc-match`、Matplotlib 字体管理器或 Windows 字体目录解析。请求字体不可用时，统一采用可解析的回退字体并记录 `font.requested/resolved/substituted`；无可用后端时明确写 `verification=unavailable`。文字越界、可能超出节点、矩形 clip-path 裁剪、文字—图标与文字—文字重叠作为保守警告报告；文本与素材检查使用仿射后的包围盒，复杂 mask/裁切仍需全分辨率视觉复核。上下标和原始相对字号保留比例，不要求所有 tspan 与正文同字号。

## 4. 素材映射

支持：

- 键值映射：`{"mitochondrion": "assets/mito.svg", "nucleus": "assets/nucleus.svg"}`；
- 记录列表：`[{"id": "mitochondrion", "file": "assets/mito.svg", "aliases": ["mito", "线粒体"], "series_scope": ["series_1.svg"], "count": 1, "required": true}]`；
- 嵌套包装：`assets`、`icons`、`materials`、`mapping`、`mappings`、`asset_map`、`assets_map`、`asset_mapping`；
- 内联 SVG：字段 `source_svg` / `inline_svg` / `svg_text`；
- 位图素材：`.png` / `.jpg` / `.jpeg` / `.webp`，以内嵌 data URI 写入 SVG。

匹配按素材 `id`、别名、文件名词干与图稿元素的 `id`、`class`、`data-name`、`data-asset`、`data-icon`、`data-node`、`data-label`、`aria-label`、`role`、`href` 词干、`inkscape:label` 等属性进行；外部 `<image>` / `<use>` 占位符会被替换为自包含图标。

嵌入保留占位元素的 transform、透明度、clip-path、mask 和 id。`preserveAspectRatio="none"` 使用非均匀缩放，`meet` 按原比例完整放入，`slice` 按原比例铺满并由嵌套视口裁切；`xMin/xMid/xMax` 与 `YMin/YMid/YMax` 对齐均参与定位。

`series_scope` 可写图稿文件名、词干、图稿 `id`、1 起始序号或 `*` / `all` / `all_figures`；通配范围会展开为全部实际图稿。`count` 必须是非负整数，表示每张适用图稿中的精确出现次数，少于或多于该值均会失败；匹配位置超过数量时不截断，同一元素匹配多个资产时按歧义失败。范围外或素材表未声明的内嵌图标也会被审计拒绝。嵌入素材同时核对源 SHA-256 和规范化矢量/位图载荷，保留同名 ID 但篡改 path 或 data URI 不能通过。只有通过 `--assets-map` 显式导入带 `reusable: true` 的已导出映射、且新案例没有自己的显式素材表时，只指向旧图稿的范围才可泛化到当前系列；普通案例中的失配范围保持失配并报告缺少素材。

需要调整素材映射时，写 `/app/work/assets_map_adjusted.json` 并重跑：

```bash
python3 /skills/weekly-skill/scripts/unify_svg_series.py /input /app/output \
  --case /input/case.json --assets-map /app/work/assets_map_adjusted.json
```

## 5. 术语表

支持：

- CSV/TSV：列名兼容 `old/new`、`source/target`、`term/canonical`、`原词/规范术语` 等；无表头时第一列原词、第二列新词；
- JSON/YAML：`{"旧词": "规范词"}` 或 `[{"old": "...", "new": "..."}]`；无 PyYAML 时支持嵌套映射、列表对象、flow mapping/list 和块字符串，未支持锚点/标签等结构明确报错；
- `case.json` 中的 `terms`、`terminology`、`replacements` 等字段。

仅替换整词（ASCII 词按词边界）且仅在明确给出的术语映射内替换；不会自动改写其他科学标签。需要额外术语表时：

```bash
python3 /skills/weekly-skill/scripts/unify_svg_series.py /input /app/output \
  --case /input/case.json --terms /app/work/terms.csv
```

## 6. `output_contract` 与 `result.json`

脚本从 `case.json.output_contract`、独立的 `output_contract.json` 或 `task.md` 中收集：

- 必需文件：`required_files`、`files`、`outputs`、`deliverables`、`artifacts`、`expected_outputs` 等字段中的 `.svg` / `.png` / `.json` / `.csv` / `.yaml` 路径；
- 必需字段：`required_fields`、`required_keys`、`required_result_keys`、`result_required_fields`，以及根结果 JSON Schema 的根级 `required` / `allOf`；`properties` 本身不表示必填，嵌套 `required` 不会被错误提升到根级；
- 结果 Schema：`result_schema`、`result_json_schema`、`schema` 等。

`result.json` 默认包含：

- `case_id`（原样保留输入类型与值）；
- `status`（`success` 或 `partial`）、`stage`（`PREPARED/AUTO_CHECKED/VISUALLY_ACCEPTED/FINAL_EXPORTED/AUDITED` 等）、`next_action` 与派生 `ok`；
- `figures`：每张源图与输出 SVG/PNG、渲染器、预览摘要、已用素材、标签、结构摘要、raw-XML 完整性、布局警告、PNG 缩放与 SHA-256；
- `files` / `outputs`：实际交付文件列表；
- `unified_style`、`style_config`、`style_config_path`、`reusable_assets_map`、`asset_mapping`、`asset_map`；
- `metrics`：色板重合度、逐角色风格一致性、字号/线宽方差、节点守恒率、标签守恒率、术语命中率；`metric_scope` 限定这些启发式指标的适用范围，数据/图例色不参与统一性评分；
- `evidence`：逐图计算后 XML 几何/文本/引用/数据编码签名、素材载荷、实际渲染器、字体可用性、PNG 缩放、布局警告与视觉复核状态；模型候选另记录语义/拓扑审计；
- `limitations` 与 `warnings`：前者记录能力限制、契约问题和阻断原因，后者保留非致命排版/复用提示，不再复制同一列表；
- `image_generation`：是否必须生图、执行状态、逐图任务、真实工具/模型、视觉复核与文件哈希绑定的调用记录；需要时另写 `image_generation_jobs.json`；
- `output_contract`、`style_lock_prompt`、`resources`、`raster_inputs`、`file_manifest`；
- `contract_fields_present`、`contract_fields_valid`、`contract_placeholder_fields` 与 `contract_files_present`。

若契约字段名不在默认别名表中，脚本会按 JSON Schema 类型放入空占位，把字段列入 `contract_placeholder_fields`，将对应 `contract_fields_valid` 设为 `false` 并将状态设为 `partial`；审计会把它作为硬错误。`result_json`、`ok` 等可派生字段在占位判断前生成。此时应读取 `case.json`/`task.md` 的具体说明，把字段补成真实内容后运行。没有 `jsonschema` 时，内置校验器检查本地 `$ref/$defs`、组合器、布尔 Schema、类型、对象/数组/字符串/数值约束、`prefixItems/items`、`contains`、`uniqueItems`、`patternProperties`、`dependentSchemas` 和常见 `format`；真正未支持的校验关键字或外部引用失败关闭，不静默忽略。

```bash
python3 /skills/weekly-skill/scripts/render_and_audit_series.py build-result /input /app/output \
  --case /input/case.json
```

若图稿来自实际生图/图编工具，必须同时传入真实调用记录：

```bash
python3 /skills/weekly-skill/scripts/render_and_audit_series.py build-result /input /app/output \
  --case /input/case.json \
  --image-generation-record /app/work/image_generation_record.json
```

记录格式及视觉复核要求见 `style-lock-and-imagegen-protocol.md`。本题所有图稿均要求模型调用；`image_generation.status` 可能为 `ready_for_model`、`required_unavailable`、`awaiting_visual_review`、`partially_completed` 或 `completed`。只有逐 job 的调用 ID、候选、最终输出、哈希和严格视觉复核全部匹配时才为 `completed`；其他状态审计失败。

再执行审计，直到 `errors: []`。

## 7. 新增/替换图稿复用

首次运行后会生成：

- `/app/output/unified_style.json`（或契约指定的样式配置名）；
- `/app/output/reusable_assets_map.json`（含素材内联 SVG/data URI、别名、范围和 SHA-256）。

配置中的素材路径使用相对路径或内联内容加 SHA-256，不写开发机绝对路径；`result.json.figures[].source_path` 也使用相对输入目录的 POSIX 路径。字体文件路径等环境绝对路径仅作为本次运行证据，不作为复用配置依赖。

处理新增或替换图稿时，直接把这两个文件传给新案例：

```bash
python3 /skills/weekly-skill/scripts/unify_svg_series.py /input_new /app/output \
  --case /input_new/case.json \
  --style /app/output/unified_style.json \
  --assets-map /app/output/reusable_assets_map.json
```

脚本会沿用同一调色板、字体、描边、图标定义与别名映射，不重新发明样式；若新案例另有显式样式约束，以新案例 `case.json`/`task.md` 为准。

## 8. 限制

- 确定性 SVG 路径只准备基线和约束，本题不能据此跳过模型调用。模型候选使用语义/拓扑审计并必须视觉复核；不能由 XML 推导的位图科学内容不伪造自动结论。
- 复杂 SVG 特性（滤镜、渐变网格、外部字体、脚本动画）可能被拒绝或不支持；未支持 CSS 失败关闭，不删除样式后继续成功。
- 本地缺少 `jsonschema` 时使用内置常见规则校验，不声称完成完整 JSON Schema 规范验证；关键未知约束失败关闭。
- PNG 渲染优先调用 CairoSVG、resvg、rsvg-convert、Inkscape、QtSvg、svglib 或 Chromium；都不可用时才使用近似几何回退，近似结果不能作为最终成功渲染。
- 严格签名比较计算后 XML 的几何、祖先变换、marker/use 引用、类别/数据编码、渐变/pattern/clip 参数和文本子元素；只有确认已替换的占位符与背景被排除，素材载荷另行验证。模型模式允许普通形状、内部 ID 和 XML 顺序重绘，但比较科学对象键、标签多重集、类别绑定、显式/归一化端点和方向；启发式节点计数差异只作视觉复核警告。
- 节点/连线数量、逐角色风格指标和文字布局检查仍含启发式成分；位图内部科学内容必须全分辨率视觉复核。
- 位图包装 SVG 标为 `raster-only`，只保证自包含和当前 PNG 字节一致，不具备真正矢量可编辑性；案例明确要求可编辑 SVG 时会拒绝仅包装的交付。动画 GIF 不会静默取首帧；EXIF 方向和可用 ICC 配置在静态位图转码时处理。
