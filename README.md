# pairwise-refimage-weight

## 领域

应用开发

## 主题

参考图权重与生成

## 说明

权重按归一化参与、上限按比例分配、面板按图绑定、参数按提交快照、计算按每图
独立、结果按权重可复现。

- `rfw_normalize`：`wi / Σw` 归一化，权重和不为 1 时按比例参与而非截断丢图。
- `rfw_cap_alloc`：总和超 cap 时所有图等比缩放，每张图都保留。
- `rfw_panel_bind` / `rfw_panel_lookup` / `rfw_panel_replace`：面板行以
  `image_id` 为键绑定，换图得到新 id 与默认权重，不继承旧图名字和权重。
- `rfw_submit_snapshot`：提交瞬间深拷贝参数并生成内容哈希 id，进行中的任务
  只按快照运行，面板后续修改不渗透。
- `rfw_per_image`：每图一条以 `(image_id, weight, seed)` 播种的独立随机流，
  权重直接进入贡献值；相同图片不同权重得到不同效果。
- `rfw_reproducible` / `determinism_refweight` / `replay_refweight`：权重进入
  结果指纹，相同快照同进程/跨进程渲染结果逐字节一致。

## 目录

- `ai/__init__.py`
- `ai/refweight.py`：15 个入口函数 + 3 个面板辅助函数
- `tests/test_refweight.py`：15 个参数化契约用例
- `tests/test_scenarios.py`：覆盖六个故障场景的语义用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

当前状态：22 个用例全部通过。
