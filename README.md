# O2 商品审核工作台

面向审核人员的本地工作台。打开即可浏览已完成的教学示例，也可以导入包含审核任务清单和图片的 ZIP。结果按通过、驳回和待核对筛选，每项展示商品信息、判定原因和原图证据。

![审核结果界面](docs/workbench.png)

## Windows 快速使用

在仓库的 Releases 下载 Windows 运行包。解压后双击 **打开审核工作台.cmd**，保持终端窗口打开。运行包包含 Python、模型和依赖。

1. 选择公开教学材料，或导入审核资料包。
2. 点击 **开始审核**。
3. 在审核结果中查看原因与定位框。规则、构建、版本和插件可从 **管理设置** 进入。

## 从源码启动

使用 Windows x64 Python 3.13。在仓库根目录打开 PowerShell。

```powershell
python -m pip install --target o2_agent/.vendor --no-deps --ignore-requires-python -r o2_agent/requirements-vision.lock.txt
powershell -NoProfile -ExecutionPolicy Bypass -File .\o2_agent\run.ps1 workbench
```

终端显示启动地址后，在浏览器打开 [本地工作台](http://127.0.0.1:8765/)。源码与随包审核产物包含 B001 两个版本和 60 条进阶规则。模型从任务所附材料中取证，规则判定和工作台状态均在本机处理。教学示例来自赛题提供的虚构输入和本项目实际审核输出。

## 交付内容

- `o2_agent/workbench.html`、`o2_agent/operator.js` 和 `o2_agent/workbench.py` 提供审核界面及本地服务。
- `o2_agent/engine.py` 提供 build、infer、annotate、iterate 和 evaluate。
- `01_规则包` 与 `02_协议与评分` 提供公开规则原文、协议和校验工具。
- `o2_agent/runs/release` 提供已构建规则、执行配置及示例审核记录。
