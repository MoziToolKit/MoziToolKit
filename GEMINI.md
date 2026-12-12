# GEMINI.md - MoziToolKit (Blender Addon) 架构与开发规范

本文档是 `MoziToolKit` 工作区的核心架构准则与开发铁律。全局通用开发规范与 CLI 工具偏好遵循用户全局规则。

---

## 1. 项目定位与协同拓扑

- **本工作区职责**：基于 Blender 4.2+ / 5.x LTS 的 DCC 插件前端，负责 UI 交互、操作符 (Operators)、标准 PBR 着色器节点构建、场景装配与 Save/Sync/.mtkscene 编排。
- **纯粹插件前端定位 (No Third-Party Consumers)**：
  - MoziToolKit 是纯正的 Blender 插件前端，**没有任何第三方外部 Python 消费者**；
  - 胶水层 (`bridge/`, `utils/`, `operators/`) 完全依托 Blender 宿主运行，**不需要也不支持脱离 Blender 运行，无需稳定 ABI**；
  - 内部胶水代码、Python-Rust FFI、`.mtkcache` 派生缓存与已废弃旧设计**严禁保留任何 legacy 实现、冗余兼容层或过渡 shim**；但面向外部用户持久化的 `.mtkscene` 场景交换包与 `.blend` 场景产物须遵守下方规则 8 的公测兼容边界。
- **协同边界**：
  - 底层计算与 3D 选区器消费相对路径 `../libmozitoolkit` 产出的三枚独立平台 wheel (`libmtk_py` / `libmtk_blender_dna` / `libmtk_selector`)；
  - 实时世界协同对接相对路径 `../yefira` 服务端 (RFC v3.1 / v3.2)，并支持依托 `SyncBridgeServer` 桥接 Rust 原生 `LiveSyncServer` 控制面。

---

## 2. 核心架构规约与铁律 (Golden Rules)

### 规则 1：严禁前端重写核心算法 (No Re-inventing the Wheel)
- 网格切分、UV 智能修复、挤出噪声、面遮挡剔除、图集装箱、Biome 映射、Mini-Atlas 裁剪与场景包解算等密集计算**必须由底层原生核心处理**，严禁在 Python 端自行实现几何裁剪或像素色彩解算。

### 规则 2：Bridge 胶水层纯数据交换规范 (Pure Data Bridge)
- **层级隔离**：`ui/`、`operators/` 和 `utils/` **绝不允许直接 import `libmtk_py`、`libmtk_blender_dna` 或 `libmtk_selector`**，必须统一经由 `bridge/`。
- **Data-In, Data-Out**：`bridge/` 严禁编写 Blender 宿主业务编排（如物体创建、材质节点树链接，统一收敛在 `utils/`）。
- **零假降级 (No Fake Fallbacks)**：全面移除 Python 假数据生成与静默吞错，原生核心未就绪或参数非法时抛出明确异常或走统一门禁。

### 规则 3：双通道批量灌入与安全降级规范 (Dual-Channel Ingestion & Safe Fallback)
- **双通道架构**：
  1. **Fast-Path (DNA 直写零拷贝)**：通过 `libmtk_blender_dna` 直写 C++ 内存指针，作为极速加速插件。
  2. **Safe-Path (官方安全批量通道)**：基于 Blender 官方稳定 `foreach_set` / `Attribute.data.foreach_set` 批量灌入。
- **解耦与降级铁律**：严禁将 DNA 直写作为不可替代的硬性依赖。当未来 Blender 版本 DNA 结构变化、指针校验失败或用户手动关闭零拷贝（`use_dna=False`）时，系统必须无缝回退至官方批量通道，且保证几何、UV、属性 100% 一致。严禁在 Python 中逐顶点/面循环修改。

### 规则 4：多轮子开发态直通与发布态隔离 (Multi-Wheel Architecture)
- **开发态**：通过 `dev/lib/` 软链接直连相对路径 `../libmozitoolkit` 的 Rust 构建产物（`libmtk_py.so`, `libmtk_blender_dna.so`），并通过 `dev/bin/mtk-selector` + `../libmozitoolkit/crates/mtk-selector/python` 挂载 `libmtk_selector`，由 `dev/loader.py` 动态加载，即改即生效。
- **后端修改强制重编铁律 (Mandatory `cargo build-all-py`)**：任何对相对路径 `../libmozitoolkit`（核心计算库、模型解析、体素管线或 Python 绑定层）的代码修改或重构，**必须在任务交付前无条件执行 `(cd ../libmozitoolkit && cargo build-all-py)` 全量编译**。确保 `dev/lib/` 软链接指向的原生动态链接库（macOS `.dylib` / Linux `.so` / Windows `.pyd`）处于最新状态，供前端 Blender 插件与用户无缝即时测试，严禁遗漏后端编译让前端运行陈旧二进制。
- **发布态**：由 `python3 build.py` 物理剔除 `dev/` 目录并注入平台 wheels，更新 `blender_manifest.toml`。
- **严禁全局安装**：严禁通过 `pip install` 将轮子安装到宿主全局 bpy 或系统环境中。

### 规则 5：标准预解码 PBR 材质管线 (Canonical PBR Pipeline)
- 所有材质统一基于标准 `Principled BSDF` + 属性向量化驱动；严禁在运行期动态生成 LabPBR 复杂解码节点树，严禁使用过时的 `mtk_material_props` 物理属性表。

### 规则 6：Blender 4.2+ / 5.x / 6.0 前瞻兼容与结构体规范
- **禁止废弃 API**：严禁编写 `mat.use_nodes = True`（5.2 废弃，6.0 移除），必须直接操作/判断 `mat.node_tree`。
- **现代节点**：严禁使用 `ShaderNodeMixRGB`，统一使用 modern `ShaderNodeMix` (`data_type='RGBA'`)。
- **结构体属性只读**：在真实 Blender 中，`Object.type` 是只读属性（在创建时由 `bpy.data.objects.new(name, data)` 自动确定，传入 `None` 为 `"EMPTY"`，传入 mesh 数据块为 `"MESH"`），严禁对其进行直接赋值。
- **操作符架构规范**：复杂操作符必须采用独立子包架构（如 `operators/scene/`、`operators/extrude/`、`operators/sync/`），严禁巨石单文件。测试中由于 Blender `bpy.types.Operator` 无法直接实例化，统一采用 `MOZI_OT_xxx.execute(mock_op, context)` 模式。

### 规则 7：RFC v3.1 / v3.2 协议与权威资产门禁
- Live Sync 严格遵循 RFC v3.1 / v3.2 契约、服务端权威机制与状态机，支持通过伴生体素点云（`_VoxelCloud`）与 `start_with_cache` 实现 0ms 零重建直连；
- 世界构建与网格重构必须依赖 Minecraft 原版权威资产门禁，严禁无资产灰模降级。

### 规则 8：场景交换格式 (.mtkscene) 与伴生体素点云
- **自包含场景包**：`.mtkscene` 作为中间场景交换格式，内含紧凑稀疏体素 (Sparse Voxels)、按需裁剪装箱的自包含 Mini-Atlas (含 UV 自动重映射)、Tree-Shaken 方块模型库，实现脱离原版资源的独立便携共享。
- **公测只读向下兼容契约**：自公测基线（`MIN_SUPPORTED_SCENE_FORMAT_VERSION`）起，`.mtkscene` 对 `[MIN_SUPPORTED_SCENE_FORMAT_VERSION ..= SCENE_PACKAGE_FORMAT_VERSION]` 区间提供**只读向下兼容**（读取与网格化由 `../libmozitoolkit` 的 `mtk-package` 统一解包归一化；写入/导出始终且仅生成当前 `SCENE_PACKAGE_FORMAT_VERSION`，严禁写入旧版本）。`.mtkcache` 派生缓存仍保持严格单版本匹配、不向下兼容。
- **伴生体素点云 (Voxel Point Cloud)**：几何网格与体素数据通过 companion point cloud 建立 0ms 快速链接（标识属性 `mtk:is_voxel_cloud`），支持非破坏性视口遮罩、体素雕刻与重连 `VoxelStorage` 拓扑原生恢复；`.blend` 内生成的标准 PBR 材质节点与网格资产须保持脱离插件也可独立渲染，关联自定义属性字段变更时不得静默破坏已有工程。

### 规则 9：全面废除 Mock 测试，统一 Blender 宿主验证 (100% Real Blender Test, No Magic Mock)
- **严禁使用 MagicMock 伪造 Blender**：严禁在测试中通过 `unittest.mock.MagicMock` 伪造 `bpy`、`bmesh`、`mathutils`、`bpy_extras` 或 Blender 内部对象（`Object`、`Mesh`、`Material`、`Scene`、`Modifier` 等）。
- **统一在真实 Blender 宿主内运行**：所有测试必须且只能在 Blender 5.x LTS 宿主环境中执行（`blender --background --python tests/run_tests.py`）。脱离 Blender 的单体运行直接报错拒绝。
- **严禁手写伪造对象**：严禁编写 `MockObject`、`MockModifier`、`MockMeshesDict` 等模拟类，所有测试均使用原生 `bpy.data.objects.new`、`bpy.data.meshes.new` 等 Blender 真实 API 进行场景装配与断言。
- **坚决剔除 Legacy 兼容层**：前端胶水层绝不迎合脱离 Blender 的使用场景，无用的 legacy 垫片、fallback 分支和冗余判断一律坚决物理清理。

### 规则 10：版本契约单一事实源与跨仓对齐 (Version SSOT)
- **唯一预期版本声明**：`bridge/engine.py` 中的 `REQUIRED_API_VERSION`、`REQUIRED_DNA_API_VERSION` 与 `REQUIRED_SELECTOR_API_VERSION` 是本仓对原生绑定与选区器 wheel 接口契约的唯一声明入口；测试必须直接引用这三个常量（禁止硬编码魔数）。
- **打包态构建元数据**：`build.py` 生成的 `build_info.json` 仅记录 `channel`、`addon_version`、`libmtk_py_version`、`libmtk_blender_dna_version`、`libmtk_selector_version`，由 `bridge/engine.py::_validate_package_version` 执行 `.dev<unix_ts>` / 发布版精确锁定（不再写入冗余 `required_*_api_version`）。
- **文档与跨仓守卫**：文档中禁止写死动态递增的当前版本号数字；修改原生绑定或 `bridge/engine.py` 后，运行 `uv run python tools/ci_guardrails.py`（或上游 `../libmozitoolkit/tools/ci_guardrails.py`）立即核验跨仓对齐。

---

## 3. 插件目录架构

```
MoziToolKit/
├── blender_manifest.toml -> Blender 4.2+ 扩展清单
├── bridge/               -> 纯数据交换桥梁 (Data-In Data-Out，零宿主业务)
│   ├── scene.py          -> .mtkscene 场景交换与 Mini-Atlas 导出桥
│   ├── point_cloud/      -> 伴生点云双通道数据桥
│   └── ...
├── dev/                  -> 开发专用直连扩展与无头测试 (发布时物理剔除)
│   └── lib/              -> 软链接至 ../libmozitoolkit 的构建产物
├── operators/            -> Blender 操作符子包 (响应 UI，按功能解耦)
│   ├── scene/            -> .mtkscene 导入/导出操作符
│   ├── sync/             -> Live Sync 同步操作符
│   ├── extrude/          -> 像素挤出操作符
│   └── ...
├── ui/                   -> 3D 视图面板与上下文菜单 (含菜单挂载 menu_import/menu_export)
├── utils/                -> DCC 宿主业务装配 (世界注入器、PBR 节点树、层级管理)
│   ├── scene/            -> .mtkscene 层级装配与自包含材质挂载
│   ├── point_cloud/      -> 伴生点云层级、修改器与遮罩管理
│   └── ...
├── docs/                 -> 架构手册与 RFC 协议文档
└── tests/                -> 自动化测试套件 (统一在真实 Blender 宿主下运行)
```

---

## 4. 测试与推送前 CI 门禁 (Mandatory Pre-Push Gate)

所有测试命令均在 Blender 5.x LTS 宿主环境中通过 `uv` 虚拟环境支持执行，杜绝 Mock 与全局 Python 污染。

- **推送前硬性门禁铁律 (Hard Pre-Push Gate — 参考 `.github/workflows/ci.yml`)**：
  在执行任何 `git push` 之前，**必须无条件在本地跑完以下与 `.github/workflows/ci.yml` 对齐的全部门禁并全部通过**；任意一项未跑或失败时，**严禁执行 `git push`**：
  ```bash
  # 1. 架构守卫、遗留符号清理与原生 API 快照契约检查 (对应 CI `Run architectural guardrails & API surface checks`)
  uv run python tools/check_legacy_symbols.py
  uv run python tools/ci_guardrails.py
  uv run python tools/b0_native_snapshot.py

  # 2. 全量真实资产 Blender 宿主测试套件 (见下方唯一权威测试门禁)
  ```

- **测试资产约定与本地就绪（与 GitHub Actions CI 100% 对齐）**：
  为避免测试因资产缺失跳过，工作区相邻父目录 (`..`，即 `/Volumes/Data/code_projects/mtk/`) 统一部署以下真实资产：
  - `../mc/`：解压后的原版客户端资产根目录（包含 `assets/minecraft/...`）；
  - `../26.2-Fabric.jar`：Vanilla + Fabric 客户端核心 Jar；
  - `../SPBR-21.zip`：权威 PBR 材质包与 OptiFine CTM 玻璃规则包；
  - `../mtk-save-world/`：标准测试存档目录（包含 `level.dat` 与 `region/*.mca`）；
  - `../scene_v11.mtkscene`：公测基线 v11 `.mtkscene` 黄金兼容性测试样本；
  - `.ci-cache/`：预编译好的二进制资产缓存包（通过 `precompile_cache.py` 生成）。

  资产准备与缓存预编译命令：
  ```bash
  # 1. 自动下载/解压 CI 测试资产至本地（若尚未存在）
  python .github/scripts/fetch_test_assets.py

  # 2. 预编译本地 .ci-cache 缓存（实现 0ms 高速测试，全真资产加载）
  MTK_TEST_JAR="../26.2-Fabric.jar" \
  MTK_TEST_RESOURCE_PACK="../SPBR-21.zip" \
    python .github/scripts/precompile_cache.py
  ```

- **Blender 宿主环境全套测试（唯一权威测试门禁）**：
  通过 `uv run python` 解析虚拟环境的 `site-packages`，注入环境变量后与 CI 完全一致执行：
  ```bash
  # 全量真实资产完整测试 (与 GitHub Actions CI 100% 对齐，609+ passed，0 资产跳过)
  MOZI_CACHE_DIR="$(pwd)/.ci-cache" \
  MTK_TEST_CACHE="$(pwd)/.ci-cache" \
  MTK_TEST_JAR="$(pwd)/../26.2-Fabric.jar" \
  MTK_TEST_ASSETS="$(pwd)/../mc" \
  MC_DIR="$(pwd)/../mc" \
  MC_ASSETS_DIR="$(pwd)/../mc" \
  MTK_TEST_RESOURCE_PACK="$(pwd)/../SPBR-21.zip" \
  MTK_TEST_CTM_PACK="$(pwd)/../SPBR-21.zip" \
  MTK_TEST_SAVE="$(pwd)/../mtk-save-world" \
  MTK_TEST_SCENE_V11="$(pwd)/../scene_v11.mtkscene" \
  MTK_TEST_SITE_PACKAGES="$(uv run python -c 'import site; print(site.getsitepackages()[0])')" \
    blender --background --python tests/run_tests.py -- -rs -q

  # 运行指定测试用例 (例如 CTM 测试)
  MOZI_CACHE_DIR="$(pwd)/.ci-cache" \
  MTK_TEST_SITE_PACKAGES="$(uv run python -c 'import site; print(site.getsitepackages()[0])')" \
    blender --background --python tests/run_tests.py -- -rs -q tests/test_ctm_bridge.py
  ```

- **Rust 原生模块热更新验证**：
  当相对路径 `../libmozitoolkit` 源码修改后，可一键重新编译并刷新 `dev/lib/` 软链接：
  ```bash
  (cd ../libmozitoolkit && cargo build-all-py)
  ```

- **测试资产定位**：
  测试资产统一走 `tests/_assets.py` 动态解析。测试严禁硬编码绝对路径。本地与 CI 均保证全套资产就绪，严禁在缺少资产导致的 `pytest.skip` 状态下交付代码。
