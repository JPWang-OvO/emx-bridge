# EMX Bridge

Run Cadence EMX and ModelGen on a remote Linux host from Python or a JSON CLI. Compare fitted models against the original electromagnetic data.

EMX Bridge（EB）从服务器上的 GDS 和工艺文件生成 S/Y 参数，调用 ModelGen 拟合等效电路，并计算电感、电容和变压器指标。求解与拟合可分开运行。对同一组数据尝试不同模型或频段时，可以复用求解结果。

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

`eb` 和 `emx-bridge` 是同一入口。以上检查可以离线完成。求解、拟合、作业管理和指标计算都能独立于 Virtuoso Bridge（VB）使用。

## 从安装自带的电感示例开始

远端需要 Linux、Python 3、EMX、ModelGen 及相应许可证。EB 在提交时上传任务所需的 Python 文件。SSH 使用密钥和已知主机记录，可配置跳板机。

1. 将 [examples/config.json](examples/config.json) 复制为根目录的 `.emx-bridge.local.json`，填写 SSH 主机、可执行文件路径和可写的 `runs_root`。需要加载环境时配置 `setup_script`。
2. 将 [examples/solve.json](examples/solve.json) 复制为 `solve.local.json`。把 `gds_file` 和 `process` 改为服务器上 EMX 示例 `exind.gds`、`exproc.proc` 的实际路径。核对顶层、端口标签和扫频范围。
3. 提交求解，用返回的 `run_id` 替换下面的 `SOLVE_ID`。

```sh
eb --config .emx-bridge.local.json run solve.local.json
eb --config .emx-bridge.local.json wait SOLVE_ID --timeout 600
eb --config .emx-bridge.local.json report SOLVE_ID
```

确认 `run.status` 为 `completed`，且 `data_validity` 为 `valid`。报告包含服务器上的 Touchstone S、EMX MATLAB Y 和实际频率网格。用 [characterization.json](examples/characterization.json) 计算差分电感指标。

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

每个任务在独立目录后台运行。关闭客户端或断开 SSH 后，可用 `eb --config .emx-bridge.local.json status RUN_ID` 查询。`wait` 超时返回退出码 2，远程任务继续运行。若提交确认丢失，退出码 3 的响应中包含 `run_id`，先查询该 ID。`cancel RUN_ID` 会终止指定任务的进程组并保留日志。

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

从 OA 版图开始时，[`export_layout`](docs/virtuoso.md#从-oa-版图开始) 通过主线 VB 导出 GDS，返回求解所需的版图字段。需要验证拟合模型时，`replay` 通过调用者提供的仿真器运行 Spectre。需要写入 Virtuoso 时，`create_views` 借助 VB 创建 `EMX_spar`、展开的 `EMX_model` 和共用的 symbol。[OA 示例](examples/oa_workflow.py) 从已完成的求解和拟合开始，分别导出两种视图的实际网表并回放。

- [VB 接口、共享路径与示例命令](docs/virtuoso.md)
- [实机验证的条件与覆盖范围](docs/validation.md)

## 许可

项目代码采用 [MIT License](LICENSE)。EMX、ModelGen、Spectre、Virtuoso、工艺文件、示例 GDS 和原生 OA 模板由使用者在获许可的环境中提供。将私有输入放在仓库外或 `private/` 中，连接配置和本地请求使用 `*.local.json`。分享报告前请移除账号、主机、路径和设计数据。
