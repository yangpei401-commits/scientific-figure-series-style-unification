# SUBMISSION — 科研绘图｜G01 系列图的素材与风格统一

## 好任务

本 Skill 面向科研论文、汇报与项目材料中“同一系列多张科研插图”的素材复用与风格统一任务，典型输入是 `/input/case.json`、`/input/task.md`、若干已有或待增补/替换的图稿（以可编辑 SVG 为主）、对象说明、素材文件、样式或参考图、术语表以及 `output_contract`。期望产出是风格统一后的系列图稿（SVG 与所需 PNG 预览）、可继续复用的素材对应关系与样式配置，以及满足契约的 `/app/output/result.json`。

它明确不处理以下情况：不自行创造科学内容，不修改原始科学结论、数值、单位与限定词（除非案例明确给出术语映射）；不把没有图像模型接口的位图原样复制宣称为像素级风格统一；不替代人工对复杂位图的最终科学复核。该任务值得做，因为科研系列图常由不同阶段、不同作者或不同工具制作，同类对象画法、图标、配色、字体与描边不一致会降低可读性；新增或替换图稿时又难以保持既有视觉规范。把素材映射、样式锁定、保真校验与契约交付固化成可执行 Skill，能让 Agent 在变化案例中稳定复用规则，而不是每张图重新临场发挥。

## 好作品

本作品由入口 `SKILL.md`、两份参考文档与三个纯文本离线 Python 脚本构成，所有脚本只依赖标准库，并在可用时调用 Pillow、CairoSVG、SVG 光栅化 CLI 或 QtSvg：

- **`SKILL.md`**：给出任务路由表、五条硬性红线（科学内容守恒、素材准确复用、系列风格统一、真实交付、诚实限制）与“读题锁定契约 → 只读勘察 → 统一与导出 → 独立审计 → 交付核对”的最短闭环。
- **`references/input-output-contract.md`**：说明 `case.json`、`style.*`、`assets_map.*`、`terms.*`、`reference.svg` 与 `output_contract` 的常见字段别名、覆盖文件写法和新增/替换图稿的复用命令。
- **`references/style-lock-and-imagegen-protocol.md`**：说明位图或明确要求生图/图编时的协议：先核查 `environment/resources.yaml` 的真实可用工具，再以五项风格锁不变量约束提示词，生成后重装元数据、审计并如实记录限制；没有模型接口时不伪造调用。
- **`scripts/series_core.py`**：实现 SVG 安全解析（拒绝脚本/活动元素/外部 CSS）、CSS 级联与内联样式物化、调色板与字体/描边统一、SVG/PNG 素材自包含内嵌、PNG 校验、多后端渲染与近似几何回退。
- **`scripts/series_case.py`**：实现宽容的案例解析：从 `case.json`、独立配置文件、参考图、任务说明中提取样式、素材、术语、图稿清单与 `output_contract`；支持素材键值映射/记录列表/内联 SVG/位图素材、多属性匹配（`id`、`class`、`data-name`、`data-asset`、`inkscape:label`、`href` 词干等）、范围与数量要求、嵌套输出路径与结果字段别名。
- **`scripts/inspect_series.py`**：只读勘察图稿、样式差异、素材、术语、契约字段与运行环境资源，输出紧凑 JSON。
- **`scripts/unify_svg_series.py`**：执行确定性统一：保留几何与箭头 marker，只替换填充/描边/字体/背景等视觉属性；嵌入指定素材；输出统一 SVG、PNG 预览、`unified_style.json`、`reusable_assets_map.json`、契约命名的样式/素材配置别名与 `result.json`。新增或替换图稿时可通过 `--style`、`--assets-map` 传入已确认配置实现零漂移复用。
- **`scripts/render_and_audit_series.py`**：独立比较原始与成品，检查画布/节点数/连线数/布局方向、连线几何、术语规范化后的标签、外部引用、风格离群值、素材使用、PNG 有效性与契约文件/字段；生成原始/统一并排对照拼图；支持 `build-result` 在人工修订后用真实导出文件重装 `result.json`。

主要判断规则是：可编辑 SVG 优先走确定性路径以最大化科学保真；只有位图或明确要求生图/图编时才走图像模型协议；任何自动解析的偏差都以结构化 `warnings`/`limitations` 暴露，硬错误以非零退出码阻止交付。

## 好效果

本机用 5 个自建合成案例完成了端到端验证（均为自备样例，未接触平台隐藏评测案例）：

1. **多图 SVG 系列统一**：2 张不同配色、字体、描边与方向（水平/垂直）的 SVG，带外部 SVG 图标、CSS 样式与术语表；统一下来色板重合度、节点守恒率、标签守恒率与术语命中率均为 1.0，审计 `errors: []`。
2. **内嵌配置与 JSON Schema 契约**：`case.json` 内嵌嵌套 `colors`/`typography`/`stroke` 别名、键值素材映射、嵌套输出子目录与 `result_json_schema`；成功解析并写出全部契约文件，审计 `errors: []`。
3. **新增图稿复用**：将案例 1 导出的 `unified_style.json` 与 `reusable_assets_map.json` 用于一张新图，成功复用同一 Arial 字体、`#dceefb` 节点填充与两个素材图标，审计 `errors: []`。
4. **栅格输入**：对 PNG 输入生成保真 PNG 与自包含 SVG 包装，如实写入“未做像素级风格再生、需生图模型与视觉复核”的 `limitations`，审计报告无硬错误并标记人工复核。
5. **仅参考图推样式**：无独立 `style.json` 时从 `reference.svg` 推断字体、节点填充/描边与连线色，并成功统一，审计 `errors: []`。

诚实限制：本机测试环境没有安装 CairoSVG、rsvg-convert、resvg、Inkscape、QtSvg 或 svglib，因此本地 PNG 预览走的是脚本内置的近似几何回退（会报告 warning），仅验证了文件生成、结构与契约闭合；在具备真实光栅化器的运行环境中脚本会优先使用真实渲染后端。本机也未实际调用图像生成/图编模型，未验证位图内部的 OCR 级标签保真；Wenyon 上的平台测试数据集需要额外登录，未能下载查看，因此不报告任何隐藏案例得分或基准分数。
