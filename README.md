# EMX Bridge

Run Cadence EMX and ModelGen on a remote Linux host from Python or a JSON CLI. Compare fitted models against the original electromagnetic data.

EMX Bridge（EB）用服务器上的 GDS 和工艺文件求解 S 参数和 Y 参数，并计算电感、电容和变压器的指标。ModelGen 可以用同一组 Y 参数拟合不同的等效电路，也可以只拟合指定频段。

## 安装与离线检查

在项目根目录使用 Python 3.10+。创建虚拟环境后，Linux 和 macOS 用 `source .venv/bin/activate` 激活，Windows PowerShell 用 `.\.venv\Scripts\Activate.ps1` 激活。

```sh
python -m venv .venv
# Activate the environment before installing.
python -m pip install -e ".[test]"
eb schema
eb schema --config-schema
python -m pytest -q
```

`eb` 和 `emx-bridge` 调用同一套命令。安装后可以在本机检查请求和配置格式，运行离线测试。

## 从安装自带的电感示例开始

远端需要 Linux、Python 3、EMX、ModelGen 及相应许可证。EB 在提交时上传任务所需的 Python 文件。SSH 使用密钥和已知主机记录，可配置跳板机。

1. 将 [examples/config.json](examples/config.json) 复制为根目录的 `.emx-bridge.local.json`，填写 SSH 主机、可执行文件路径和可写的 `runs_root`。需要加载环境时配置 `setup_script`。
2. 将 [examples/solve.json](examples/solve.json) 复制为 `solve.local.json`。把 `gds_file` 和 `process` 改为服务器上 EMX 示例 `exind.gds`、`exproc.proc` 的实际路径。核对顶层、端口标签和扫频范围。
3. 先运行 `run` 命令提交求解。用返回的 `run_id` 替换后两条命令中的 `SOLVE_ID`。

```sh
eb --config .emx-bridge.local.json run solve.local.json
eb --config .emx-bridge.local.json wait SOLVE_ID --timeout 600
eb --config .emx-bridge.local.json report SOLVE_ID
```

当 `run.status` 为 `completed` 且 `data_validity` 为 `valid` 时，就可以用 [characterization.json](examples/characterization.json) 计算差分电感指标。报告的 `artifacts` 列出了 Touchstone S 文件、EMX MATLAB Y 文件和实际频率网格在服务器上的路径。

```sh
eb --config .emx-bridge.local.json characterize SOLVE_ID examples/characterization.json --output output/metrics
```

将 [examples/fit.json](examples/fit.json) 复制为 `fit.local.json`，把 `source_run` 改为同一 `SOLVE_ID`。先查询所在环境支持的模型，再提交拟合。用拟合任务返回的 ID 替换 `FIT_ID`。

```sh
eb --config .emx-bridge.local.json models
eb --config .emx-bridge.local.json run fit.local.json
eb --config .emx-bridge.local.json wait FIT_ID --timeout 600
eb --config .emx-bridge.local.json report FIT_ID
```

拟合生成 SPICE 和 Spectre 子电路。[模型指南](docs/models.md) 说明如何直接使用已有 Y 文件、选择自定义拓扑和设置精度阈值。

## 作业和配置

每个任务都在独立的服务器目录中运行。断开 SSH 后，可用 `eb --config .emx-bridge.local.json status RUN_ID` 查询进度。若提交确认丢失，命令会以退出码 3 结束。先查询响应中的 `run_id`，避免重复提交。

`wait` 超时会返回退出码 2，服务器会继续执行任务。要终止任务，可用 `cancel RUN_ID` 停止该任务的进程组。日志会保留在任务目录中。

配置文件按 `--config`、`EB_CONFIG`、`~/.emx-bridge/config.json` 的顺序选择。profile 按 `--profile`、`EB_PROFILE`、`default_profile` 的顺序选择。将全局参数放在子命令之前。

## Python

```python
import json
from pathlib import Path
from emx_bridge import EmxClient

request = json.loads(Path("solve.local.json").read_text(encoding="utf-8"))
settings = json.loads(Path("examples/characterization.json").read_text(encoding="utf-8"))
with EmxClient.from_config(".emx-bridge.local.json") as eb:
    job = eb.run(request)
    eb.wait(job["run_id"], timeout=600)
    report = eb.report(job["run_id"])
    if report["data_validity"] == "valid":
        summary = eb.characterize(job["run_id"], settings, output_dir="output/metrics")
        print(summary)
```

## Virtuoso 和 Spectre

EMX 求解、ModelGen 拟合和指标计算都能独立于 Virtuoso Bridge（VB）运行。设计保存在 Virtuoso 的 OpenAccess（OA）库中时，可以用 [`export_layout`](docs/virtuoso.md#从-oa-版图开始) 调用 VB 导出 GDS，并把返回的字段填入求解请求。

[OA 示例](examples/oa_workflow.py) 用 `replay` 在 Spectre 中仿真拟合模型，再用 `create_views` 创建 S 参数视图 `EMX_spar`、等效电路视图 `EMX_model` 和共用的 symbol。示例会导出两个视图的网表并分别回放，便于核对写入 OA 后的电路响应。

- [VB 接口、共享路径与示例命令](docs/virtuoso.md)
- [实机验证的条件与覆盖范围](docs/validation.md)

## 许可

项目代码采用 [MIT License](LICENSE)。运行示例时，请使用已获授权的 EMX、ModelGen、示例 GDS 和工艺文件。OA 示例会用到 Virtuoso、Spectre 和原生 OA 模板。

将私有输入放在仓库外或 `private/` 中，用 `*.local.json` 保存连接配置和本地请求。分享报告前请移除账号、主机、路径和设计数据。
