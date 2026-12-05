# pairwise-refimage-weight

## 领域

应用开发

## 主题

参考图权重与生成

## 说明

权重按归一化参与、面板按图绑定、计算按每图独立。

## 目录

- `ai/__init__.py`
- `ai/refweight.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_refweight.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
