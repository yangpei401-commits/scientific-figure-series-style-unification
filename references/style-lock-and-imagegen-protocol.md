# 风格锁定与生图/图编模型协作协议

## 1. 何时使用本协议

以下情况不能只靠确定性 SVG 改写完成，需按本协议调用环境中实际可用的生图/图编模型，或如实记录限制：

- 输入系列图是位图（PNG/JPG/WebP），而不是可编辑 SVG；
- 案例 `task.md` / `case.json` 明确要求重绘、生成或替换为新的位图稿件；
- 输入 SVG 中包含无法通过属性/样式修改统一的复杂栅格特效，且任务要求视觉统一。

若输入是可编辑 SVG 且只需统一配色、字体、描边、图标、背景与标签，优先走确定性 SVG 路径：它通过独立 raw-XML 签名检查节点、拓扑、布局和文本是否守恒，避免生成模型引入错字或多余对象。

## 2. 先核查真实可用的模型接口

1. 读取输入环境中 `environment/resources.yaml`（以及 `inspect_series.py` 输出的 `resources` 字段），确认是否存在可用的图像生成/图像编辑工具、模型名或端点。
2. 只记录工具/模型名称与调用方式，不得把账号、密码、令牌或 API Key 写入交付文件。
3. 若环境提供了图像工具，**必须实际调用工具完成要求的图编，不得只生成提示词后结束**：
   - 按其接口要求传入源图、参考图、素材图和提示词；
   - 若工具需要输出路径，直接保存到 `/app/output` 的契约要求文件名；
   - 每次调用记录源图、输出图、工具/模型名、完成状态和文件 SHA-256；
   - 目视核对后再记录 `visual_review`，并将真实结果写入 `/app/work/image_generation_record.json`。
4. 若环境没有可用图像工具：
   - **不得伪造调用或声称已生成位图统一稿**；
   - 对 SVG 仍可走确定性路径；
   - 对位图只能保留原图/生成自包含 SVG 包装，并在 `limitations` 写明需要生图/图编模型与人工视觉复核。

## 3. 五项风格锁不变量

给生图/图编模型的提示词必须显式锁定以下五项，并与 `unified_style.json`、`reusable_assets_map.json` 一致：

1. **固定调色板**：列出所有 Hex 主色、辅色、强调色、文字色、背景色及各自用途；禁止新增无关颜色。
2. **固定字体与字号层级**：指定字体族、节点标签字号、标题字号、字重；禁止换成装饰性字体或改变字号层级。
3. **固定对象与素材映射**：每个科学对象必须使用 `reusable_assets_map.json` 指定的同一图形/图标；保持相同外形、描边线宽、填充规则与比例，不得用近似图标替代。
4. **严格保留清单**：逐图列出全部节点标签、数字、单位、限定词、箭头方向、连线端点、流程阶段顺序；不得增加/删除/合并/改写节点，不得翻转布局主轴。
5. **同尺寸与留白比例**：同一系列使用一致的画布宽高比、背景色、边距与标题/图例位置；需要并排展示时保持视觉基线一致。

## 4. 单张图的生图/图编提示词模板

从 `/app/output/result.json` 读取 `style_lock_prompt`，再按图稿补充：

```text
任务：统一科研系列图中的一张图稿，保持科学内容与拓扑完全不变。

源图：<输入图稿路径或附件>
参考样式图：<reference.svg / 参考图路径，若有>
可用素材：<assets_map 中的素材文件路径或附件>

风格锁（必须严格遵守）：
- 调色板：<style.palette / colors 中的 Hex 列表及角色>
- 节点填充/描边：<node_fill / node_stroke / stroke_width>
- 连线颜色/线宽：<edge_color / edge_width>
- 背景：<background>
- 字体与字号：<font_family / font_size / title_size / font_weight>
- 素材映射：每个对象必须使用指定素材文件，不得替换为相近图标

需要原样保留的标签（逐字）：<figures[].labels>
需要保留的节点数量与连线数量：<node_count / edge_count>
布局方向：<horizontal / vertical>
输出文件：<契约要求的输出路径，含 Canvas 尺寸/比例>

禁止事项：不得新增、删除或合并科学对象；不得改动数字、单位、限定词；
不得反转箭头或翻转布局；不得残留旧配色、旧字体或外部素材链接；
不得添加原图中不存在的科学信息。
```

若模型只接受简洁提示词，至少保留：调色板 Hex、字体与字号、素材映射、逐字标签、节点/连线数量、布局方向与禁止事项。

## 5. 逐图任务清单与可执行命令适配器

位图或显式生图要求会生成 `/app/output/image_generation_jobs.json`，每个任务包含源图、输出、参考图、相关素材及 SHA-256、画布、逐字标签、节点/连线数量、布局方向、完整风格锁和提示词。先生成清单，再调用工具，避免系列中漏图。

若环境提供的是命令行工具，可写 `/app/work/image_tool_command.json`（以下是结构模板，必须替换为实际工具和参数）：

```json
{
  "tool": "actual-command-name",
  "model": "actual-model-or-null",
  "argv": ["{python}", "actual_adapter.py", "--input", "{input}",
           "--output", "{output}", "--prompt", "{prompt}"]
}
```

支持的占位符为 `{python}`、`{input}`、`{output}`、`{reference}`、`{prompt}`、`{style_json}`、`{assets_json}`、`{source}`。适配器不读取凭据、不经过 shell，也不内置虚构模型端点：

```bash
python3 /skills/weekly-skill/scripts/run_image_generation_jobs.py /input /app/output \
  --command-file /app/work/image_tool_command.json \
  --record-out /app/work/image_generation_record.json
```

适配器逐图检查进程退出码、目标文件存在且非空、输出相对执行前发生变化、位图尺寸不变且非空白、SVG raw-XML 科学完整性及输出 SHA-256；失败时恢复执行前文件。SVG 成功后还会重渲染 PNG 预览。自动检查通过不代表视觉复核完成，记录中的 `visual_review` 初始为 `null`，必须实际看图后补写。

## 6. 生成后的验证与重装元数据

1. 把模型输出保存到 `/app/output` 的契约要求文件名，不得覆盖输入文件。
2. 若生成的是位图且契约还要求 SVG，用新的 PNG 重建自包含 SVG 包装；如契约只要求 PNG，则保留 PNG 并在 `result.json` 中记录实际文件。
3. 用视觉检查工具对照原图与成品，确认对象数量、箭头方向、连线关系、逐字标签、指定素材、配色、字体与布局均未偏离。未做检查时不得声称已完成视觉复核。
4. 创建真实调用记录 `/app/work/image_generation_record.json`（以下仅为字段结构示例，工具名、模型名和文件名必须替换为实际值）：

```json
{
  "tool": "actual-image-tool",
  "model": "actual-model-or-null",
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

脚本会重新计算输出 SHA-256；记录中的输出不存在、哈希不匹配、含凭据字段或缺少工具名时拒绝接受。没有实际目视检查时不得填写 `visual_review`；必需生图任务缺少视觉复核时审计失败。

5. 重装结果元数据并审计：

```bash
python3 /skills/weekly-skill/scripts/render_and_audit_series.py build-result /input /app/output \
  --case /input/case.json \
  --image-generation-record /app/work/image_generation_record.json
python3 /skills/weekly-skill/scripts/render_and_audit_series.py /input /app/output \
  --case /input/case.json \
  --comparison-sheet-out /app/work/series_comparison_sheet.png
```

6. 将实际观察到的限制写入 `result.json.limitations`，例如：
   - 使用的渲染器/生成模型名称与版本（若可知）；
   - 位图内部标签或拓扑仍需人工复核；
   - 某些素材/字体在环境中不可用；
   - 未实际调用模型时明确写“未调用图像生成模型”。

## 7. 不做什么

- 不把未修改的位图原样复制后宣称为“已统一风格”；
- 不通过生成模型创新科学内容、补画不存在的节点或改变箭头语义；
- 不为了画面好看删减科学限定词、单位或数字；
- 不在任何交付文件中写入账号、密码、令牌或 API Key。
