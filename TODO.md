# 📋 MoziToolKit (Blender Addon) 开发计划与版本路线图 (Roadmap)

本文档为 `MoziToolKit` Blender 插件前端的功能演进与版本规划清单。底层核心算法、体素流与几何计算见 [`libmozitoolkit/TODO.md`](../libmozitoolkit/TODO.md)。实时协同服务端见 [`yefira/GEMINI.md`](../yefira/GEMINI.md)。

---

## 📌 版本演进总览 (Milestones Overview)

| 版本 | 阶段定位 | 核心主题与边界 | 状态 |
| :--- | :--- | :--- | :--- |
| **v2.0 基础发版** | **核心基石** | **核心世界资产与材质渲染基石 (Production Release)**<br>世界存档导入、Live Sync 实时同步、小三样核心工具、Biome 3D 染色、CTM 规则与静态/动态双图集端到端闭环。 | ✅ **完成交付 (2026-10-18)** |
| **v2.0 架构淬炼与公测演进** | **纯净化与原生工具链里程碑 (`v2.0.0-beta.2`)** | **B0–B7 架构收敛、预解码 PBR、统一原生 GUI (`libmtk_gui` / `mtk-gui`)、世界坐标锚点与 3D 视口 Gizmo、版本化 Wheel 隔离与高级实体打通**<br>完成 B0–B7 架构清理与 PBR 预解码；接入统一原生 GUI 套件 (`libmtk_gui`，当前含 `mtk-gui selector` 3D 存档选区器) 与每容器网格设置；落地世界坐标锚点 (`mtk:anchor_world`)、3D 视口交互式 Gizmo 与「应用为中心」双模式提交；实现原生引擎生命周期状态机与 Windows 无锁轮子更新；打通铜像、艺术画、物品展示框、填充地图与多层旗帜端到端渲染。 | 🚧 **公测收口中** |
| **v2.1** | **次级大版本** | **Mine-imator 深度集成、通用动作重定向与剩余实体 (Animation Ecosystem)**<br>以 Mine-imator 2.0 官方源码为底座，重构 `mi2bl`；构建**临时参考骨骼 + 通用动作重定向引擎**（直通 Rig2 / Ice Cube / BPS / Thomas）；补齐告示牌文字、盔甲架与铰链分体装配（铜像/悬挂实体/旗帜/场景交换包已提前交付）。 | 📋 **部分提前完成，持续推进** |
| **v2.2** | **高级生产力** | **从资产到代码：通用面部绑定系统与全能创作套件 (Universal Rigging & Tools)**<br>将 Blend shapes 映射解耦为通用代码规范（支持 Rig2 / Ice Cube / BPS / Thomas 等人模）；Rust 后端处理网络与滤波；交互式 2D 俯视微缩地图选区器；建筑蓝图 (`.litematic` / `.schematic`) 导入；GeckoLib 双向动画协同。 | 📋 **规划排期中** |
| **v2.3+** | **万能工作流** | **创作者全能生态 (Universal Creator Suite)**<br>角色皮肤 3D 立体挤出与预设 Rig 库、Mine-imator HLSL 渲染特性 1:1 复刻、原版环境日夜天空盒与渲染预设。 | 🔮 **远景规划** |

---

## 🏆 近期重大架构跃迁：v2.0 架构淬炼战役 (2026-10-18 ~ 2026-10-21)

> 详细设计与执行记录参见：
> - [`docs/planning/2026-10-20_deletion_and_surface_cleanup.md`](docs/planning/2026-10-20_deletion_and_surface_cleanup.md) (B0–B7 计划)
> - [`docs/planning/2026-10-21_legacy_material_isolation.md`](docs/planning/2026-10-21_legacy_material_isolation.md) (材质清洗记录)

### 1. B0–B7 架构大清理战役 (✅ 全部通过验证)
- [x] **B0：基准快照与自动化冒烟守护**：记录 184 原生 API 与 344 项测试基线，建立零回归守护网。
- [x] **B1：剔除废弃菜单操作符与注册表垫片**：清除无用操作符与 legacy registry shims。
- [x] **B2：胶水层虚假降级与旧轮子回退彻底归零**：删除 Python bridge fake 分支，杜绝运行时“静默吞错”与假数据污染。
- [x] **B3：Rust 核心零调用方绑定与废弃管线收敛**：删除 Python 未消费的 47 个绑定方法，`libmtk` 从 175 符号收敛至 9 个核心符号，彻底废弃 `mtk-ffi`。
- [x] **B4：物理剔除遗留 `unified_mesh` 胶水与废弃格式**。
- [x] **B5：收敛网格与体素点云数据模型**：全面统一为基于调色板索引（Palette）的内存高效表达。
- [x] **B6：API 握手契约与业务编排彻底归位**：网格创建、集合装配、材质节点生成等宿主逻辑全部移入 `utils/`，`bridge/` 彻底纯化为纯数据转换桥梁；全面暴露 Palette Biome APIs。
- [x] **B7：拆分宿主内存适配器为独立 Wheel**：Blender C++ 内存直写被剥离为独立的 `libmtk_blender_dna` wheel，计算核保持 100% 宿主无关。

### 2. 材质管线现代化与旧实现物理清除 (✅ 全部完成)
- [x] **PBR 图集预解码全面接管**：Rust 预编译期（`ASSET_CACHE_FORMAT_VERSION = 6`）将 LabPBR 解码为规范图集通道（Albedo, Normal_GL, Roughness, Metallic, Aux/Emission），丢弃原始 `_n` / `_s`。
- [x] **彻底删除 `mtk_material_props`**：移除物理属性注册表、`properties_config.py` 与外部 JSON，移除逐面材质属性字符串展开，每面少存一份 Float4。
- [x] **着色器现代化**：前端着色器全面适配原生 Principled BSDF，节点图全面迁移至现代 `ShaderNodeMix`（彻底消除过时的 `ShaderNodeMixRGB` 与 `use_nodes = True` 警告）。
- [x] **材质视觉回归测试框架**：增加 `test(material): add legacy-vs-baked visual regression harness`，保障材质渲染 100% 视觉对齐。

### 3. 原生 C++/Rust 几何切分与拓扑修复 (✅ 全部完成)
- [x] **移除 Python 切分降级**：自适应像素网格切分 (`op_pixel_split.py`) 全面交由原生底层驱动。
- [x] **切片三角形转 Quads**：像素切分后的网格三角面自动重构为规范四边形，优化视口与着色。
- [x] **任意旋转像素切片与 UV 修复**：解决带旋转网格切片时的 UV 扭曲问题；统一动画长条贴图截断。

### 4. 全链路执行诊断与探针体系 (✅ 全部完成)
- [x] Rust 核心与 Python 前端 (`bridge/diagnostics.py`) 全链路接入执行探针。
- [x] 操作符报告中拆分并输出 Rust 耗时与 Blender 宿主耗时，消除黑盒。

### 5. 权威原版客户端资产门禁 (✅ 全部完成)
- [x] 强制校验真正的 Minecraft 原版客户端资产（JAR / 解包目录），杜绝因资产缺失导致的无 UV 灰模。

### 6. Live Sync 实时协同 Protocol v3 闭环 (✅ 全部完成)
- [x] 与 `yefira` 伴生模组全面对接 Protocol v3：XXHash64 校验自愈、增量分片批量推送、选区原子化与软限制。
- [x] 客户端支持安全 Token 鉴权与 Loopback 本地连接免密直连。
- [x] 握手决策码 (`decision_code`) 与进度归一化由 Rust 权威掌控。

### 7. 6 平台 Native Wheels 自动化构建与发布矩阵 (✅ 全部完成)
- [x] Windows x64, macOS (arm64/x64), Linux (glibc/musl) CI 验证全绿，支持 rolling release 自动注入。

### 8. DNA 双向极速通道与状态持久化跃迁 (2026-11-01 ~ 2026-11-03 ✅ 全部完成)
- [x] **DNA 直写与直读双向优化**：实现基于 Blender DNA 指针的网格几何、面材质、循环 UV 与点云属性零拷贝直读（`read_mesh_geometry` / `read_point_cloud_attributes`），彻底消除 Python 包装对象开销。
- [x] **Live Sync 0ms 零重建重连**：基于体素状态指纹与 SHA-256 哈希持久化，实现与服务端（RFC v3.1）握手后的 0ms 零几何重建秒级恢复。
- [x] **统一 JSON 配置存储**：废弃 Blender 原生 `AddonPreferences` 属性存储，全面迁移至原子持久化的统一 JSON 配置引擎。
- [x] **存档容器化与原地刷新闭环**：完善 Minecraft 存档导入的 Empty 根容器、选区 AABB 属性持久化与原地无感刷新模型算子。
- [x] **自包含场景交换格式 (.mtkscene)**：打通轻量场景导出、Mini-Atlas 自动重映射、伴生体素点云挂载与无依赖独立渲染。

### 9. v2.0 公测演进：原生 3D 选区器接入与引擎可靠性加固 (`v2.0.0-beta.1 ~ beta.2` ✅ 全部完成)
- [x] **原生 3D 存档选区器闭环 (`bridge/gui.py` / `bridge/selector.py` / `operators/save/`)**：接入 `libmtk_gui` 统一原生程序 (`mtk-gui selector`)，支持多容器目标切换、Blender 5.x 实时主题同步、每容器独立网格选项与无缝回传刷新。
- [x] **引擎生命周期状态机与无锁更新**：重构原生模块注册与重启安全状态机；实现版本化 Wheel 隔离目录，解决 Windows 动态库占用更新问题。
- [x] **Beta 渠道发布与零遥测诊断**：接入 R2 CDN Beta 渠道分发与一键诊断报告导出。

---

## 🎯 世界坐标锚点与 3D 视口 Gizmo (✅ 全部完成)

> **目标**：以锁定在 Minecraft 世界坐标系下的「世界坐标锚点 (`mtk:anchor_world`)」统一取代旧 `origin_centered` 机制，同时覆盖 **Live Sync**、**存档导入/刷新**、**`.mtkscene` 导入**与 **3D 选区器**，确保后续任意扩缩选区时已有建筑在 Blender 中绝对不漂移。

### 1. 创建期原点 3 选 1 与容器持久化
- [x] 存档导入面板、Live Sync、`.mtkscene` 导入、3D 选区器与偏好设置统一提供 3 种创建期原点模式（物理移除旧 `origin_centered` 开关）：
  - [x] **底部中心（默认）**：首次创建网格时按当前选区计算底部中心 MC 坐标，并自动冻结写入容器的 `mtk:anchor_world`；
  - [x] **手动输入坐标**：直接输入 Minecraft 世界坐标 `[X, Y, Z]` 作为容器锚点；
  - [x] **Minecraft 世界原点**：等价 `mtk:anchor_world = [0, 0, 0]`；
- [x] 容器根物体、子网格与点云统一持久化 `mtk:anchor_world`，Live Sync 选区变更与存档「刷新模型」默认沿用已锁定锚点。

### 2. Blender 3D 视口交互式锚点 Gizmo (`bpy.types.Gizmo` + `GizmoGroup` + `gpu`)
- [x] 基于原生 `bpy.types.GizmoGroup`（`{'3D', 'PERSISTENT'}`）与 `gpu` 模块绘制自定义 3D 锚点，天然隔离鼠标事件优先级，避免与 Blender 3D 视口旋转/选择冲突；
- [x] 侧边栏提供「编辑锚点」模式开关与坐标读数面板：点击锚点即可拖动（支持轴向约束与方块网格 `1.0` / `0.5` m 吸附），拖拽过程仅更新临时预览位置，零重算、不卡顿。

### 3. 「应用为中心」双模式提交算子
- [x] **开启「原地补偿偏移」**：将容器根物体、所有 MTK 子网格（Unified / Region）与点云原点统一迁移至新锚点位置，网格与点云视觉上保持原地不动；同时反向补偿绑定在容器下的**非 MTK 子物体**（灯光、摄像机、道具等）的 `matrix_parent_inverse` / 局部变换，确保场景资产零错位；
- [x] **关闭「原地补偿偏移」**：保持容器世界位置不变，直接以新锚点为局部 `(0, 0, 0)` 重构网格与点云；
- [x] 同步更新 `bridge/engine.py`（`REQUIRED_API_VERSION`）、`bridge/meshing_options.py`、`bridge/sync/`、`bridge/save.py`、`bridge/scene.py`、`bridge/selector.py`、i18n 字典与自动化测试。

---

## 🧭 当前待办与持续优化清单

### 📋 性能持续微调
- [ ] **1M faces 渲染与导入进一步优化**：进一步减少 source-key 展开，推进全流程 Palette-native 优化。
- [ ] **C-ABI 独立头文件（可选/按需）**：按 C4D 或独立查看器实际需求提供轻量级 C-ABI 头文件示例。

---

## 🎯 v2.0 正式版：核心世界资产与材质渲染基石 (✅ 已交付并淬炼)

### 1. 动画材质系统端到端串联 (✅ 已完成)
- [x] 偏好设置与导入面板提供 `enable_animated_textures` 选项；
- [x] “静态图集保底 + 动态图集专用寻址”双通道机制；
- [x] 时间线驱动与双帧插值混合。

### 2. 存档导入容器化与稳定性闭环 (✅ 已完成)
- [x] 顶部主菜单接入（`File -> Import -> Minecraft World / Save (.mca / level.dat)`）；
- [x] 3D 轴对齐选区坐标输入与方块体积统计；
- [x] 独立 Empty 根容器化与多选区自动递增；
- [x] 本地隐私注册表（UUID 存储，防工程泄漏本地路径）；
- [x] “🔄 刷新模型 (Refresh Model)”原地无感重构算子。

### 3. 真实生态 3D Biome 染色与平滑过渡管线 (✅ 已完成)
- [x] 真实 3D Quart Biome 染色采样（沼泽特异水色、双色草、热带雨林、黑森林等）；
- [x] 5×5 原版均匀盒式平滑滤波；
- [x] Rust 扁平 memoryview 零拷贝直写（498k faces 耗时降至 ~2.1 ms）。

### 4. CTM 连接纹理端到端验证 (✅ 已完成)
- [x] OptiFine / Continuity 47-tile 拓扑解算与 UV 渲染。

### 5. 现代 Blender 5.0+ 零拷贝内存直写 (✅ 已完成)
- [x] 独立 `libmtk_blender_dna` 实现硬件带宽级连续内存拷贝；
- [x] 通用属性（Generic Attributes）向量化批量灌入与 Palette 调色板化。

### 6. 小三样核心网格与 UV 工具库 (✅ 已完成)
- [x] 自适应像素网格切分 (`op_pixel_split.py`)；
- [x] 智能挤出与 UV 修复系统 (`operators/extrude/`)；
- [x] 外部网格面遮挡剔除（`op_cull.py` 已彻底废弃并移除，面遮挡判定全面收敛至权威体素级 `FaceCuller`）。

---

## 🚀 v2.1 版本：Mine-imator 深度集成、通用动作重定向与高级实体 (📋 启动推进中)

> **2.1 版本主题**：以官方停更的 Mine-imator 2.0 源码为权威参考，构建“临时参考骨骼 + 通用动作重定向”管道，将角色动作自由映射到 Rig2 / Ice Cube / BPS / Thomas 等主流人模，并攻坚 1.21.4+ 客户端特殊模型与场景交换包。

### 1. Mine-imator 深度集成与全能动作重定向管线 (`mi2bl` - P1 核心 🌟)
- [ ] **Mine-imator 2.0 官方源码参考与逆向分析**
  - [ ] 剖析关键帧过渡曲线（Linear, Instant, Bézier 速度与张力参数算法）；
  - [ ] 剖析摄像机物理参数（FOV、景深焦距/光圈、散景叶片、Camera Shake 随机噪声）；
  - [ ] 剖析灯光能量换算（Strength × Range² × 4π 物理辐射照度映射）；
- [ ] **MI 标准临时参考骨骼 (Template Intermediate Armature)**
  - [ ] 导入 `.miproject` / `.miobject` / `.miframes` 时现场动态构建 1:1 对齐 Mine-imator 关节命名与层级的标准临时骨骼；
  - [ ] 将 MI 原始关键帧无损灌入该参考骨骼；
- [ ] **通用动作重定向引擎 (Universal Minecraft Action Retargeting Engine)**
  - [ ] 预置主流人模映射 Profile：**Rig2**, **Ice Cube**, **BPS**, **Thomas**, **Custom Armature**；
  - [ ] 一键重定向、解算轴心偏移并烘焙为目标人模的 FK/IK 动作；
  - [ ] 动作重定向完成后一键安全清理/隐藏临时中介骨骼；
- [ ] **场景材质与物理相机一键映射**
  - [ ] 将 MI 材质轨道转换为标准 Principled BSDF 节点树；
  - [ ] 生成对齐 MI 渲染特性的物理摄像机与 Cycles/Eevee 灯光阵列。

### 2. 1.21.4+ 客户端特殊模型攻坚 (Special Renderers & Copper Golem Statue) (✅ 已提前完成)
- [x] **解析客户端模型新规范 (`mtk-model::item::selector`)**
  - [x] 支持 `"type": "minecraft:special"`、`"type": "minecraft:select"` 等新语法；
- [x] **铜像 / 铜傀儡像 (Copper Golem Statue) 网格重构**
  - [x] 解决铜像在缺少传统 `"elements"` 字段时的网格丢失，全量纳入预烘焙缓存与统一网格化管线；
  - [x] 内置铜傀儡像 4 种氧化态与各姿态盒模型几何与贴图映射。

### 3. 原版静态与悬挂实体导入系统 (P1 — 主体已完成，剩余盔甲架)
- [x] **艺术画 (Painting)**：生成带木质背板与四边木框的 1/16 像素三维画框网格，支持官方 51 种画作变种、UV 分段寻址与 DNA 双通道注入，存档导入与同步自动网格化；
- [x] **物品展示框 (Item Frame & Glow Item Frame)**：通过核心静态实体管线完整支持 6 方向旋转、发光/隐形状态与内部物品/地图网格装配；
- [x] **填充地图 (Filled Map Data) 像素图像解码**：由 Rust 动态图集管线实时解码 128×128 RGBA8 像素并自动绑定至世界材质槽位；
- [ ] **盔甲架 (Armor Stand)**：导入支架骨架与 `Pose` 姿态角度，挂载装备。

### 4. 复杂方块实体 NBT 图元与动画分体铰链装配 (P2)
- [x] **旗帜多层花纹合成 (Banner Patterns)**：由 Rust `BannerBaker` 动态烘焙并无缝灌入 Blender 动态实体图集材质；
- [ ] **告示牌与悬挂告示牌文字生成器 (Sign Text)**：支持 16 色染料与发光墨囊；
- [ ] **动画铰链分体装配选项**：门、栅栏门、箱子顶盖、钟体生成为独立子物体并预留精确轴心。

### 5. 自包含轻量场景交换包交互与 Mini-Atlas 彻底重构 (`.mtkscene`) (✅ 全部完成 🌟)
> 详细设计与重构方案详见：[`docs/planning/2026-11-03_mtkscene_miniatlas_comprehensive_refactor.md`](docs/planning/2026-11-03_mtkscene_miniatlas_comprehensive_refactor.md) 与规范文档 [`docs/scene/scene_interchange.md`](docs/scene/scene_interchange.md)
- [x] **Mini-Atlas 动静双模与实体图集自包含装箱 (Rust / Python)**：
  - [x] 导出时同时装箱「静态卷 Frame 0」与「动态卷 Strip」，无论当前世界是否开启动图均自包含打包；
  - [x] 修复 UV 坐标系垂直颠倒数学公式（`v_min = 1.0 - (y+h)/H`, `v_max = 1.0 - y/H`）；
  - [x] 完整支持 Overlay 通道（草方块侧面草皮）裁剪、装箱与着色器混合；
  - [x] 动态实体平民化装箱：透传并裁剪玩家头颅 64x64 皮肤与合成旗帜进 Mini-Atlas，消除 0xFFF0 槽位越界；
  - [x] 流体方块（水/熔岩）贴图自动防御收集；
- [x] **Blender 前端架构 SSOT 纯净化与体验对齐 (Python)**：
  - [x] 废弃 `MoziToolKit_Scenes` 专属集合，统一严格挂载在当前激活集合（`context.collection`）；
  - [x] 彻底移除 `utils/scene/materials.py` 私有材质节点树，复用成熟的 `ensure_world_materials` / `build_atlas_chunk_material`；
  - [x] 升级 `op_import_scene.py`：加入对标存档导入的多属性定制面板（Animated Textures 开关、Smooth AO、Mesh Fluids、Weld Vertices、Origin Centered、信息预览盒）；
  - [x] 升级 `op_export_scene.py`：自动提取当前网格绑定的 `dynamic_entity_atlases` 内存缓冲并透传给导出器。

---

## 🛠️ v2.2 版本：通用面部绑定系统与全能创作套件 (📋 规划排期中)

### 1. 通用 Minecraft 面部绑定与驱动系统 (Universal Facial Engine - P1 核心 🌟)
- [ ] **从资产强绑定解耦为通用代码规范**：将 ARKit 52 Blendshapes 抽象为通用骨骼变换映射表；
- [ ] **主流人模全覆盖预设 Profile**：Rig2, Ice Cube, BPS, Thomas 及可视化映射编辑器；
- [ ] **一键装配模式 vs 实时驱动模式**：生成原生 Blender Driver 或实时写入 PoseBone；
- [ ] **Rust 高性能网络与平滑滤波后端 (`mtk-face` / `mtk-net`)**：LiveLinkFace (UDP 11111) 与 WebSocket 异步接收，One Euro Filter 抗抖动。

### 2. GeckoLib 动画双向协同 (`.animation.json`) (P2)
- [ ] Rig2 / 通用骨骼导出至 Blockbench / GeckoLib；
- [ ] GeckoLib 动画导入至 Blender 并重定向至主流骨骼。

### 3. 交互式 2D 俯视微型地图选区器 (Interactive 2D Minimap Selector) — ✅ 已被原生 3D 存档选区器替代
- [x] 已由统一原生 GUI 3D 存档选区器 (`libmtk_gui` + `bridge/gui.py` + `bridge/selector.py`) 超前替代并完成全流程接入。

### 4. 建筑投影与蓝图文件直接导入 (`.litematic` / `.schematic` / `.nbt`) (P1)
- [ ] 直接解包 Litematica 区域并现场生成带完整材质、CTM 与 Biome 的建筑网格。

---

## 🔮 v2.3+ 远景：万能创作者全能生态 (Future Vision)

- [ ] 玩家角色与原版生物绑定库（皮肤 3D 双层立体挤出与预设 Rig）；
- [ ] Mine-imator 渲染特性 1:1 深度复刻预设（光影衰减、高光反光率、卡通描边）；
- [ ] 原版环境日夜循环天空盒节点树与渲染优化预设。
