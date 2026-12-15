# 生物机制与通路图绘制 Skill 提交说明（`challenge-83d4f050`）

## Skill 信息
- **Skill 名称**：`biological-mechanism-pathway-studio`
- **入口文档**：`SKILL.md`
- **公开仓库**：`https://github.com/SanJin-Z/bohrium-z03-bio-pathway-studio`（见 `GITHUB_URL.txt`）

## 核心设计
1. **亚细胞区室与实体文法（`presets/bio_symbols.json` + `scripts/pathway_engine.py`）**：严格按 `extracellular → plasma_membrane（脂质双分子层）→ cytoplasm → organelle / mitochondria → nucleus` 排布；区分基因斜体、蛋白胶囊、跨膜受体、双边框复合物、代谢小分子菱形及生物学过程标签。
2. **显式矢量调控端点与反馈通道（零 `<marker>` 丢失）**：激活实心三角、抑制垂直 T-bar、磷酸化 `P`/泛素化 `Ub`/转录 `TX` 徽章、结合双端圆圈、转运虚线与不确定 `?` 箭头均用显式矢量几何绘制，确保 PyMuPDF/PDF/PNG 与 SVG 视觉极性 100% 一致，反馈回路自动走外侧通道避让。
3. **数据编码与同步图例**：支持 `data_value` 表达/变化色阶映射、`confidence` 线宽映射，自动生成仅包含已用交互类型与数值色阶的同步图例及 `pathway_source_map.json`。
4. **全路径兼容与 6 步核验**：除结构化通路引擎外，内置 `svg_studio.py adopt`（复杂 `figure03` 机理图接纳）、`chart_engine.py`（定量图表）与 `svg_studio.py edit`（保源编辑），通过 `audit` 独立检验可编辑 `<text>`、DOM `id` 覆盖率、PNG/PDF 回读与同批次 SHA-256。

## 本地实测
- 已实际执行 `PYTHONDONTWRITEBYTECODE=1 python3 selftest/test_pathway_studio.py`，**7/7 项端到端测试全部通过**（2.162s），覆盖区室分级与跨膜受体/激活抑制/反馈通道/数值映射图例、异常端点与越界拦截、定量图表、保源 SVG 编辑、自定义图接纳及包卫生；并用 `examples/minimal_example/` 实跑生成 `figure.svg`/`figure.png`/`figure.pdf` 并通过 `audit` 全部校验（`errors=0, warnings=0`）。
