# 可选的 Virtuoso 与 Spectre 接口

已有 GDS 和工艺文件时，可以直接[运行 EMX](../README.md)，再用 ModelGen 拟合 Y 参数。Virtuoso Bridge（VB）可从 OpenAccess（OA）库导出版图，并将模型写回库中。

## 各步骤使用的接口

| 步骤 | 接口 | 用途 |
| --- | --- | --- |
| 从 OA 版图准备 GDS | `emx_bridge.handoff.export_layout` 调用 `layout.export_gds` | 由 XStream 生成 GDS，返回求解需要的 `gds_file`、`top_cell` 和 `source_oa`。 |
| 回放拟合模型 | `simulator.run_simulation(deck, {})` | [replay.py](../src/emx_bridge/replay.py) 写入 Spectre 测试网表，在拟合频点上仿真，并将结果与原始 Y 数据比较。调用者可以提供 VB 的 `SpectreSimulator`。 |
| 创建和检查 OA 视图 | `execute_skill` 和 `virtuoso_bridge.virtuoso.skill_output.parse_sexpr` | [handoff.py](../src/emx_bridge/handoff.py) 通过 SKILL 读写 cellview，调用 `parse_sexpr` 解析回读的端口、器件、几何和参数。 |
| 复用或生成共用 symbol | `symbol.read_ports` 和 `symbol.generate_from_schematic` | 检查现有 symbol 与两种新视图是否共用同一接口。 |
| 回放写入后的实际电路 | `schematic.export_netlist(..., view=...)` | [示例](../examples/oa_workflow.py) 分别导出两份网表目录，将每份目录中的 `netlist` 交给回放函数，检查 OA 写入和重新网表化的结果。 |

单独回放模型时，`replay` 可通过仿真器接口调用 Spectre，无需连接 Virtuoso CIW。仿真器须返回带 `ok`、`errors`、`warnings` 和 `metadata` 的对象，并把网表指定的 Touchstone 文件写入 EB 能读取的共享路径。

## 从 OA 版图开始

在 EB 所在的 Python 环境安装 [virtuoso-bridge-lite 主线](https://github.com/Arcadia-1/virtuoso-bridge-lite)，为远端 Virtuoso 配置 CIW profile。若已有求解和拟合作业，可直接[运行 OA 示例](#运行-oa-示例)。

按[求解示例](../examples/solve.json)在 `solve.local.json` 中填写工艺、端口、参考端、频率和网格。下面的 `request.update` 会用本次导出的版图字段覆盖请求中的同名字段。

运行前，在仓库根目录建好 `private/` 和 `output/`，将本地层表放到 `private/process.layermap`。请将 `VB_REMOTE_SCRATCH_ROOT` 设为 Virtuoso 和 EMX 主机都能访问的共享目录。

```python
import json
from pathlib import Path
from virtuoso_bridge import VirtuosoClient
from emx_bridge import EmxClient
from emx_bridge.handoff import export_layout

request = json.loads(Path("solve.local.json").read_text(encoding="utf-8"))
with VirtuosoClient.from_env(profile="design") as vb:
    request.update(export_layout(
        vb, "worklib", "coil", "output/coil.gds", stream_map="private/process.layermap",
    ))
with EmxClient.from_config(".emx-bridge.local.json") as eb:
    job = eb.run(request)
    print(job["run_id"])
```

VB 会上传 `stream_map` 指定的层表，再把 GDS 下载到 `output/coil.gds`。`export_layout` 设置了 `cleanup_policy="never"`，因此 EMX 可以直接读取服务器上的副本。

[VB 的 XStream 实现](https://github.com/Arcadia-1/virtuoso-bridge-lite/blob/main/src/virtuoso_bridge/virtuoso/layout/streamout.py)将 GDS 保存在 `remote_run_dir` 下，文件名为 `output.gds`。EB 在提交前会从 EMX 主机检查这个文件。请保留它直到求解结束。如果两台主机无法共享目录，可将本地 GDS 上传到 EMX 主机，并在调用 `eb.run` 前将 `gds_file` 改为上传后的路径。

求解报告中 `data_validity` 为 `valid` 时，就可以用该求解 ID [拟合模型](../README.md)。`create_views` 默认将模型写回求解报告的 `source_oa` 指定的库和 cell。

## 运行 OA 示例

1. 检查两份报告，确认 `data_validity` 都是 `valid`，且拟合的 `source_run` 与求解 ID 一致。请确认 VB 的 profile 能连接运行中的 Virtuoso 并启动 Spectre。EMX 和 Spectre 主机须能通过相同的绝对路径访问模型和回放结果。
2. 在 Virtuoso 中配置只读模板库和可写的目标库。默认模板来自 `EMX_models` 库的 `new_schematic` 视图。如果拟合模型没有对应的默认模板，可用 `--template-cell` 指定与模型组件、端口顺序匹配的模板。
3. 从能读取 VB 配置的项目根目录运行以下示例。将 `design`、`worklib`、`coil` 和两个作业 ID 换成自己的值。

```sh
python examples/oa_workflow.py --config .emx-bridge.local.json --vb-profile design --solve SOLVE_ID --fit FIT_ID --library worklib --cell coil --assessment examples/assessment.json --characterization examples/characterization.json --output output/oa
```

原始模型回放成功后，EB 会把 R/L/C/K 参数填入原理图模板，生成 `EMX_model`，再用 `analogLib/nport` 创建 `EMX_spar`，将所有负端接到公共参考端。两个视图共用同一个 symbol。

`EMX_spar` 直接引用求解目录中的 Touchstone 文件。只要视图在使用该文件，就不能清理对应目录。

目标库中若已有同名模型视图，`create_views` 会报告冲突。可通过 Python 接口指定新视图名。端口匹配的 symbol 会自动复用，覆盖端口不同的 symbol 必须显式指定 `--update-symbol`。创建中途出错时，已写入的视图会保留在目标库中，重试前请先检查。

## 结果判读

`replay.status` 为 `passed` 表示仿真完成且结果可解析。示例据此创建 OA 视图，即使 `accuracy.status` 为 `failed` 或 `not_assessed` 也会继续。要判断模型是否达到设计要求，请在 `assessment.json` 中设置工作频段和误差容差，检查 `accuracy.status`。

`eb report FIT_ID` 只显示最近一次回放的结果。每轮回放都会在本地输出目录下单独保存 `report.json`、测试网表和可选的指标 CSV。

要单独检查写入 OA 和重新导出网表对响应的影响，请比较 `EMX_model` 与原始 ModelGen 模型的回放结果。若直接与 EMX 数据比较，结果也会包含拟合误差。具体数值见[验证记录](validation.md)。
