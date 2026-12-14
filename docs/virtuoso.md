# 可选的 Virtuoso 与 Spectre 接口

已有 GDS 和工艺文件时，可以直接运行 EMX。ModelGen 读取 Y 参数。即使未安装 Virtuoso Bridge（VB），也能生成子电路、计算器件指标并比较已有网络。

## 每个步骤用到了什么

| 步骤 | 接口 | 用途 |
| --- | --- | --- |
| 从 OA 版图准备 GDS | `emx_bridge.handoff.export_layout` 调用 `layout.export_gds` | 由 XStream 生成 GDS，返回求解需要的 `gds_file`、`top_cell` 和 `source_oa`。 |
| 回放拟合模型 | `simulator.run_simulation(deck, {})` | [replay.py](../src/emx_bridge/replay.py) 写入 Spectre 测试网表，在拟合频点上仿真，并将结果与原始 Y 数据比较。调用者可以提供 VB 的 `SpectreSimulator`。 |
| 创建和检查 OA 视图 | `execute_skill` 和 `virtuoso_bridge.virtuoso.skill_output.parse_sexpr` | [handoff.py](../src/emx_bridge/handoff.py) 通过 SKILL 读写 cellview，回读端口、器件、几何和参数。`parse_sexpr` 在读取时才导入，用于解析返回的列表。 |
| 复用或生成共用 symbol | `symbol.read_ports` 和 `symbol.generate_from_schematic` | 检查现有 symbol 与两种新视图是否共用同一接口。 |
| 回放写入后的实际电路 | `schematic.export_netlist(..., view=...)` | [示例](../examples/oa_workflow.py) 分别导出两份网表目录，将每份目录中的 `netlist` 交给回放函数，检查 OA 写入和重新网表化的结果。 |

单独使用 `replay` 无需连接 Virtuoso CIW。仿真器须运行给定的 Spectre 网表，返回带 `ok`、`errors`、`warnings` 和 `metadata` 的对象，并让 EB 能从共享路径读到网表指定的 Touchstone 文件。OA 操作还需运行中的 Virtuoso 和可写的目标库。

## 从 OA 版图开始

在 EB 所在的 Python 环境安装 [virtuoso-bridge-lite 主线](https://github.com/Arcadia-1/virtuoso-bridge-lite)，为远端 Virtuoso 配置 CIW profile。若已有求解和拟合作业，可直接[运行 OA 示例](#运行-oa-示例)。

准备 `solve.local.json`，按[求解示例](../examples/solve.json)填写工艺、端口、参考端、频率和网格。下例用当前版图的导出结果填入或替换三个版图字段。

```python
import json
from pathlib import Path
from virtuoso_bridge import VirtuosoClient
from emx_bridge import EmxClient
from emx_bridge.handoff import export_layout

request = json.loads(Path("solve.local.json").read_text(encoding="utf-8"))
with VirtuosoClient.from_env(profile="design") as vb:
    request.update(export_layout(
        vb, "worklib", "coil", "coil.gds", stream_map="process.layermap",
    ))
with EmxClient.from_config(".emx-bridge.local.json") as eb:
    job = eb.run(request)
    print(job["run_id"])
```

`stream_map` 和 `coil.gds` 是本地路径。主线 VB 上传层表并下载 GDS。`export_layout` 使用 `cleanup_policy="never"`，让 EMX 直接读取服务器副本。请将 `VB_REMOTE_SCRATCH_ROOT` 设在两台主机均能访问的共享目录。

VB 返回 `remote_run_dir`，其中的 `output.gds` 是[本次验证的主线实现](https://github.com/Arcadia-1/virtuoso-bridge-lite/blob/main/src/virtuoso_bridge/virtuoso/layout/streamout.py)使用的文件名。EB 提交前会在 EMX 主机上检查文件。保留远端副本直至求解结束。若两台主机无法共享该目录，可自行上传本地 GDS 并填写 `gds_file`。

确认数据有效后，用该求解 ID [拟合模型](../README.md)。求解报告保留 `source_oa`，后续 `create_views` 默认写回该库和 cell。

## 运行 OA 示例

1. 确保两个作业的数据均有效，且拟合的 `source_run` 就是该求解 ID。确认 VB 的 profile 可以连接 Virtuoso 并运行 Spectre。两台主机须能通过相同绝对路径读取模型和写入回放结果。
2. 在 Virtuoso 中配置只读模板库和目标库。模板默认使用 `EMX_models` 库的 `new_schematic` 视图。若没有内置对应关系，通过 `--template-cell` 指定与模型组件、端口顺序匹配的模板。
3. 从能读取 VB 配置的项目根目录运行以下示例。将 `design`、`worklib`、`coil` 和两个作业 ID 换成自己的值。

```sh
python examples/oa_workflow.py --config .emx-bridge.local.json --vb-profile design --solve SOLVE_ID --fit FIT_ID --library worklib --cell coil --assessment examples/assessment.json --characterization examples/characterization.json --output output/oa
```

示例先验证原始模型可回放，再创建 `EMX_model`、`EMX_spar` 和 symbol。随后用主线 VB 的 `schematic.export_netlist(..., view=...)` 导出两个完整目录，分别读取其中的 `netlist` 做 Spectre 回放。模型视图复制原生原理图模板并回填 R/L/C/K，S 参数视图使用 `analogLib/nport`，负端共接显式参考端。保留原始 Touchstone 文件，只要视图仍在引用它就不能清理对应作业。

已有模型视图会产生冲突。Python 的 `create_views` 可指定新视图名。已有 symbol 的接口匹配时会复用，只有显式指定 `--update-symbol` 才能覆盖接口不同的 symbol。发生错误时可能留下已创建的视图，重新运行前请检查目标库。

## 结果判读

`replay.status` 表示仿真完成且结果可解析。`accuracy.status` 单独记录是否达到设置的误差阈值。即使精度为 `failed` 或 `not_assessed`，成功回放后仍可创建 OA 视图。示例的 `assessment.json` 留空了阈值，请根据设计要求设置。

每次回放的 `report.json`、测试网表和可选的指标 CSV 保存在本地输出目录下。`eb report FIT_ID` 返回最近一次回放。要区分模型拟合误差和 OA 交接误差，请保留原模型与两个视图各自的结果，分别比较。[验证记录](validation.md) 给出了两种比较的含义。
