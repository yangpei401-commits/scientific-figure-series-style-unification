# SUBMISSION — 科研绘图｜G01 系列图的素材与风格统一

## 好任务

本 Skill 面向科研论文、汇报和项目材料中的系列科研插图：统一同类对象画法、指定素材、配色、字体、描边与背景，同时保留科学标签、数字、单位、限定词、节点数量、连线拓扑和布局方向。输入通常为 `/input/case.json`、`/input/task.md`、系列图稿、参考图、素材、术语表和 `output_contract`；输出为契约要求的 SVG/PNG、可复用样式与素材配置、`result.json` 及可审计的模型调用证据。

任务边界是不创造科学内容、不擅自改术语、不把确定性 SVG 转换或位图复制冒充模型图编、不以综合色板/结构指标代替科学核对。新增或替换图稿必须继承已确认风格和素材映射，并重新完成该图的模型调用与验收。

## 好作品

包由入口 `SKILL.md`、两份参考文档和十一个纯文本 Python 脚本组成，无二进制、凭据、符号链接或缓存。

- **`SKILL.md`**：规定本题每图真实模型调用的任务级不变量，以及契约读取、基线准备、原生工具/CLI 调用、视觉复核、候选提升和二次审计流程。
- **`references/input-output-contract.md`**：说明输入别名、输出规划、Schema 根级约束、语义配色、素材范围/数量、字体、渲染、路径与复用规则。
- **`references/style-lock-and-imagegen-protocol.md`**：规定资源解析、64 请求/900 秒账本、角色附件、逐图提示词、状态机、候选记录、严格视觉复核和最终派生链。
- **`scripts/series_core.py`**：实现 SVG 安全解析、CSS 级联与失败关闭、语义角色、数据定义色保护、素材视口与仿射包围盒、术语/上下标处理、通用位图转码、字体核验和多后端渲染。
- **`scripts/series_case.py`**：解析显式案例、矢量/位图/多参考图、样式、素材、术语和契约；处理混合输出索引、唯一图稿身份、路径冲突、YAML 块标量/列表降级、稳定类别色和结构化资源发现。
- **`scripts/science_integrity.py`**：提供确定性严格签名与模型语义审计；覆盖计算后 CSS 几何、marker/use、类别编码、渐变/pattern/clip、tspan 和素材载荷。
- **`scripts/model_workflow.py`**：提供资源状态、附件物化、模型提示词、严格视觉复核、job/call/candidate/final 绑定、请求账本和 checkpoint/resume。
- **`scripts/inspect_series.py`**：只读报告图稿、样式差异、素材、术语、契约、字体和运行资源。
- **`scripts/unify_svg_series.py`**：生成确定性基线、每图模型 job、样式/素材配置和初始结果；默认所有图都要求模型调用，并完成契约最终化。
- **`scripts/render_and_audit_series.py`**：只读审计或在 `build-result` 中提升已验收候选，重渲染最终 PNG，独立重算证据、文件清单和指标，持久化 `audit_report.json`。
- **`scripts/run_image_generation_jobs.py`**：执行明确提供的真实 CLI，只写按 call_id 版本化的候选区；原子保存调用与脱敏响应证据，区分 `CALL_FAILED/AUTO_REJECTED`，支持 resume，不虚构 Harness 工具或模型端点。
- **`scripts/vector_reconstruction.py`**：在模型返回位图时，以源图科学几何、确定性矢量基线和受限制样式 recipe 派生可编辑 SVG，并记录模型位图哈希与严格完整性结果。
- **`scripts/review_image_generation.py`**：将实际全分辨率视觉观察绑定到指定调用，维护验收/拒绝状态和可选的显式系列风格参考传播。
- **`scripts/native_generation_ledger.py`**：为 Harness 原生调用提供跨进程 `begin/finish/status` 请求账本，持久化开始时间并幂等完成记录。

普通 SVG 的确定性输出只作为基线。生产默认没有 `not_required` 完成路径；只有每图 `job_id + call_id + candidate_output + final_output + sha256 + visual_review` 全部匹配，且独立审计无硬错误，才写 `stage=AUDITED` 和成功状态。

## 好效果

本机验证均使用自建合成案例，未接触平台隐藏案例。

- **原 A–K 回归**：覆盖多图 SVG、配置与 Schema、跨案例复用、位图、参考图、跨 tspan 术语、CSS、复杂 SVG、素材范围/数量、未知字段、空文件和显式模型要求。
- **L/M/O/P 研究案例**：覆盖四张多面板科研图、类别色、数据/图例色、双箭头、坐标轴、多语种与科学记数法；`none/meet/slice`、裁切、失配范围、字体替换、目标宽度和文字布局警告。
- **6 个破坏性变体**：先独立重建阳性基线，再分别验证节点移动、尺寸改变、箭头翻转、单位删除、素材超量和跨范围复制被具体审计字段拒绝。
- **适配器独立分支**：成功、空输出、未改变输出、错误尺寸、错误文件和伪造哈希均隔离测试；成功后的 resume 会跳过有效候选。mock 仅标为合成文件编辑器，不是模型调用证据。
- **43 项扩展检查**：覆盖空心节点、未支持 CSS、数据 pattern/marker 色、use/marker 篡改、素材载荷、模型允许普通节点重绘但拒绝改字、Schema 根级语义、本地 `$ref`、混合输出、路径冲突、严格视觉复核、位图转码、不可编辑包装、精确 2× 渲染和请求账本。端到端合成 SVG 候选完成两图 `PREPARED → AUTO_CHECKED → VISUALLY_ACCEPTED → AUDITED`，字符串 `"false"` 视觉值会使最终结果失效。
- **27 项高级检查**：覆盖序列化 ID/XML 顺序变化、同 ID 连线改写、类别篡改、严格资产计数、响应元数据白名单与凭据脱敏、Schema/YAML 扩展、位图与多参考图、附件身份、原生账本、类别色复用、视觉拒绝后重试、版本化候选、精确接受链和模型 PNG → 可编辑 SVG 派生。
- **74 项压力与随机检查**：16 图完整生成及独立审计、60 组随机 CSS/几何完整性、路径穿越失败和 Schema 边界；16 图本机运行约 2 秒，使用真实 resvg，不包含模型耗时。
- **7 项真实隔离依赖检查**：在无 site-packages 的虚拟环境中确认 Pillow、PyYAML、jsonschema 均不可导入，验证本地引用、YAML 降级、位图/渲染/字体显式失败；另在该环境完成两图契约生成和独立审计。
- **真实原生模型两图试验**：通过当前环境实际 `generate_image` 工具完成 2 次图编调用；保留原始模型 PNG、工具特定底部黑带裁剪记录及规范化副本哈希，派生两图可编辑 SVG，使用 resvg 生成 1280×640 与 840×1280 预览并逐图人工读图复核。最终 `status=success`、`stage=AUDITED`、2 个接受调用、0 个硬错误。该试验验证真实模型派生链，但不是官方 Harness 运行或正式评分。
- 真实 SVG 渲染使用 resvg 0.51.0；默认 2× 与目标宽度均核对像素尺寸。`result.json` 不包含自身陈旧哈希，`audit_report.json` 独立保存最终审计。

## 诚实限制

已通过当前环境的真实 `generate_image` 工具完成两图原生模型试验，但尚未运行官方 DeepSeek Harness 的图像端点，也没有官方四个案例或案例级评分日志。因此，mock 测试只证明命令、状态、文件与审计机制；真实工具试验只覆盖本报告所述合成两图，不证明官方 Harness 能在无人工补参下完成，也不推断正式分数变化。本机 WSL 没有 Linux 发行版；GitHub Actions 工作流文件已准备在仓库外的 `work/linux-validation.yml`，但现有令牌只有 `repo` scope、缺少 `workflow`，上传工作流时返回 404，故 Linux clean-room 仍受环境权限限制。已完成 Windows 上真实无可选 Python 依赖的隔离环境测试。

复杂 mask、滤镜和模型位图内部科学内容仍需全分辨率人工视觉复核。内置 Schema 校验不声称覆盖完整 JSON Schema 规范；无法验证的关键约束失败关闭。位图包装只保证自包含和当前 PNG 字节一致，不具备真正矢量可编辑性。正式资源、原生模型或案例访问权限是本版本剩余外部验证的前置条件。
