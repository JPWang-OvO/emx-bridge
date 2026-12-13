# 从电磁数据到等效电路

## 求解输入

`gds_file` 使用服务器上的绝对路径。`process` 可以是 profile 的 `processes` 中的名称，也可以是服务器上的 `.proc` 路径。`source_oa` 是可选的来源记录，包含 `library`、`cell` 和 `view`。它可为后续 OA 写入提供默认库和 cell，导出 GDS 由调用者完成。

- `ports` 中的 `signals` 和 `grounds` 是 GDS 标签。空 `grounds` 选用工艺堆叠底部的无限地平面。按端口名的字典序填写，报告会核对原生日志的实际顺序。
- `reference_terminal` 指模型对外暴露的公共参考端，如 `SUB`。它和每个 EMX 端口的返回导体分别配置。
- `frequency` 支持有序离散频点和线性扫频。例如 `{"kind":"points","values_hz":[1000000000.0]}` 只求一个频点。拟合至少需要两个样本。
- `mesh` 的边缘、厚度和过孔尺寸使用微米。`three_d` 指定三维导体。仅当 GDS 携带 Cadence pin property 时，才在 `cadence_pin_property` 中填写属性编号。

## 选择模型和拟合频段

执行 `eb --config .emx-bridge.local.json models`，或调用 `eb.models()`，查询本机配置所指向的 ModelGen 版本和模型名。根据绕组、抽头、屏蔽端和引脚顺序选择拓扑。具体接口和拓扑图以安装版本的 ModelGen 文档为准。

[fit.json](../examples/fit.json) 使用 `source_run` 从有效求解中继承 Y、端口和参考端。另一种方式是直接指定 Y 文件与接口。

```json
{
  "operation": "fit",
  "y_file": "/project/data/coil.y",
  "ports": ["p1", "p2"],
  "reference_terminal": "SUB",
  "model_type": "inductor",
  "model_name": "extracted_inductor",
  "band": {"start_hz": 100000000.0, "stop_hz": 10000000000.0}
}
```

`band` 必须位于已有频率网格内。EB 选取该区间内的原始样本，不做插值。选择 `model_type` 或用 `user_model` 代替它，把自定义拓扑文件的服务器绝对路径传给 ModelGen。单次 `fit` 处理一组 Y 数据。跨几何参数的 Continuum 拟合需要自行准备数据集并使用原生工具。

直接输入 Y 可以独立产生子电路并回放，S 参数比较使用 50 Ω。按 `source_run` 拟合时使用求解的参考阻抗。创建 [OA 视图](virtuoso.md) 还需要关联的求解及其 Touchstone 文件。

## 计算器件指标

`eb.network(run_id)` 返回含实际频率、端口、Y 和 S 的 `Network`。`Characterization` 规定绕组正负端、接地端口以及有限电阻并联负载。`negative: null` 选用公共参考端。差分激励注入 +I 和 −I，测两端电压差。接地端口从 Y 矩阵中消去，其他未端接端口的外部电流为零。

每个绕组可得到 `R_ohm`、`L_H` 或 `C_F` 及 `Q`。变压器还可得到有符号的 `M_H` 和 `k`。MOM 的 `R_ohm` 表示 ESR。自谐振只在已模拟区间内根据电抗过零判断。含 `1/f` 的指标跳过 DC，未定义的值在 CSV 中留空。

## 判定误差

`emx_bridge.network.compare` 要求频率网格、端口顺序和参考阻抗一致。`settings=None` 时比较复数 S 参数，提供 `Characterization` 时还会比较器件指标。评估键以结果中的 `metrics` 为准，例如 `S`、`coil.L_H`、`coil.Q`。

[assessment.json](../examples/assessment.json) 只选择频段，未设置容差，精度状态为 `not_assessed`。可按项目要求填写 `tolerances`，每个频点允许的误差为 `absolute + relative * abs(reference)`。回放可接受完整设置或 profile 中的评估配置名。检查 `accuracy.status` 时同时核对数据有效性及实际工作频段。
