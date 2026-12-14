# 从电磁数据到等效电路

## 求解输入

`gds_file` 填写 GDS 在服务器上的绝对路径。`process` 可填写 profile 的 `processes` 中定义的名称或服务器上 `.proc` 文件的绝对路径。

从 Virtuoso 导出版图时，可用 `source_oa` 记录来源 `library`、`cell` 和 `view`。创建 OA 视图时，EB 默认使用这里的库和 cell。

- 按端口名的字典序填写 `ports`。每个端口的 `signals` 和 `grounds` 都使用 GDS 标签。将 `grounds` 留为空列表时，EMX 会使用工艺堆叠底部的无限地平面。EB 会核对原生日志中的实际端口顺序，顺序不符时将数据标为无效。
- `reference_terminal` 指定等效电路的公共参考端名，如 `SUB`。每个 EMX 端口的返回导体在 `grounds` 中指定。
- `frequency` 支持有序离散频点和线性扫频。例如 `{"kind":"points","values_hz":[1000000000.0]}` 只求一个频点。拟合至少需要两个样本。
- `mesh` 的边缘、厚度和过孔尺寸使用微米。`three_d` 指定三维导体。仅当 GDS 携带 Cadence pin property 时，才在 `cadence_pin_property` 中填写属性编号。

## 选择模型和拟合频段

运行 `eb --config .emx-bridge.local.json models` 或调用 `eb.models()`，可以查询服务器上的 ModelGen 版本和模型名。请按当前版本的拓扑图核对绕组、抽头、屏蔽端和引脚顺序，再选择模型。

[fit.json](../examples/fit.json) 通过 `source_run` 引用一次有效求解的 Y 参数、端口和参考端。已有 Y 文件时，可以直接在请求中给出文件路径和端口信息。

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

`band` 必须落在已有频率范围内，且至少包含两个采样点。EB 直接选取区间内的原始样本，不做插值。

要用自定义拓扑，请将 `model_type` 换成 `user_model`，填入拓扑文件在服务器上的绝对路径。一次 `fit` 使用一组 Y 数据。跨几何参数的 Continuum 拟合需准备多组数据并使用原生工具。

直接用 Y 文件拟合时，EB 可以生成子电路并回放，比较 S 参数时采用 50 Ω 参考阻抗。如果要创建 [OA 视图](virtuoso.md)，请用 `source_run` 关联求解作业。这样 EB 就能按求解时的参考阻抗回放模型，并找到 S 参数视图引用的 Touchstone 文件。

## 计算器件指标

`eb.network(run_id)` 返回含实际频率、端口、Y 和 S 的 `Network`。`Characterization` 规定绕组正负端、接地端口以及有限电阻并联负载。`negative: null` 选用公共参考端。差分激励注入 +I 和 −I，测两端电压差。接地端口从 Y 矩阵中消去，其他未端接端口的外部电流为零。

每个绕组的结果包括 `R_ohm`、`L_H` 或 `C_F` 以及 `Q`。MOM 电容的 `R_ohm` 表示等效串联电阻（ESR）。变压器的结果也包含带符号的互感 `M_H` 和耦合系数 `k`。

电感和电容的计算含有 `1/f` 项，因此 EB 会跳过 DC，在正频率上计算器件指标。EB 根据扫频范围内的电抗过零点估计自谐振频率。CSV 中的空白表示该指标在这个频点没有定义。

## 判定误差

`emx_bridge.network.compare` 要求两组数据的频率网格、端口顺序和参考阻抗一致。比较复数 S 参数时可传入 `settings=None`。如果同时需要器件指标的误差，请传入 `Characterization`。

[assessment.json](../examples/assessment.json) 指定了比较频段，`tolerances` 为空，因此报告会给出误差数值，`accuracy.status` 为 `not_assessed`。

要判定模型是否合格，请按 `metrics` 中的名称（例如 `S`、`coil.L_H`、`coil.Q`）填写 `tolerances`。每个频点的误差上限是 `absolute + relative * abs(reference)`。设置了容差的指标只要有一个值超限或未定义，`accuracy.status` 就会变为 `failed`。回放时可以传入完整设置或 profile 中的评估配置名。
