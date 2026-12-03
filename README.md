# Parallax · Ganymede

Parallax 是一个面向 CTF 与安全分析的 Python 多 Agent 运行时。它用 SQLite 保存对话和运行事件。WebUI 可以检索以前的讨论、回看长对话，CLI 可以把一次运行的状态和事件导出为 JSONL，供离线核对。

![本地示例的实际 WebUI，展示课程笔记的行数、摘要及参考记录](assets/archive-demo.png)

## 跑一个离线示例

在仓库根目录和 Python 3.11+ 虚拟环境中执行以下命令。安装完成后，演示只使用一份内置文本和临时 SQLite 数据库。

```bash
python -m pip install .
python examples/audit_demo.py
```

示例读取一份三行的 UTF-8 笔记，统计行数，计算 SHA-256，再从实际导出的 JSONL 读回结果。输出应包含这三个有序事件。

```text
notes-audit / completed
01  document.read     {"bytes": 73}
02  lines.counted     {"lines": 3}
03  digest.computed   {"sha256": "708748eea8bf25d0773c0cfd2cbceaae11b3a11df1fd077a756c4ee3b6fa024e"}
```

运行 `python examples/audit_demo.py --web`，在侧栏打开「课程笔记归档」即可看到上图。要保留可检查的导出文件，运行 `python examples/audit_demo.py --output notes.jsonl` 并使用一个新文件名。

## 两个工程问题

**运行尚在写入时，导出的记录属于哪个时刻？** `parallax logs export` 以只读模式打开已有数据库，在同一个读取事务中取得运行头和事件。写入方在快照建立后提交的事件进入下一次导出。导出器按序号逐条写入，Python 工作内存主要由运行头、最大单条事件和文本缓冲决定。JSONL 第一行是运行信息，后续每行是一个事件。输出路径采用独占创建，解析或写入异常时清理本次未完成的文件。[事件存储与导出](src/parallax/tracing/sqlite.py)

**同一时间更新的对话如何翻到下一页？** 标题搜索使用更新时间与对话 ID 组成的游标。即使整页都是同名、同更新时间的记录，也能确定下一页的起点。对话内的消息按插入顺序分页，逐页向前加载时保留阅读位置。切换关键词或对话后，迟到的请求结果会被丢弃。[SQLite 查询](src/parallax/web/store.py) · [WebUI 请求处理](src/parallax/web/static/app.js)

## 复现日志导出基准

下面的数据来自 Linux、CPython 3.12.14 和 SQLite 3.53.1。每条合成事件含 512 字节文本，两种实现读取同一数据库，交替执行三轮。表中是 `tracemalloc` 记录的导出阶段 Python 分配峰值中位数，建库和启动开销在测量区间之外。每轮结束后逐字节比对输出。

| 事件数 | 原版 Python 分配峰值 | 流式导出峰值 | JSONL 字节数 |
| ---: | ---: | ---: | ---: |
| 2,000 | 4.25 MiB | 33.29 KiB | 1,636,016 |
| 20,000 | 42.59 MiB | 33.06 KiB | 16,398,018 |

在包含提交 `95c8fde` 的 Git 克隆中运行。脚本从该提交读取原版导出器，并输出环境版本、原始字节数和文件 SHA-256。[基准脚本](benchmarks/trace_export.py)

```bash
python benchmarks/trace_export.py --events 2000 20000 --payload-bytes 512 --repeats 3
```

## 运行回归测试

```bash
python -m unittest discover -s tests -v
```

回归测试覆盖 CLI 与 JSONL 格式、导出期间并发提交、同路径竞争写入、坏记录清理，以及通过本地 HTTP 接口读取 405 条同名对话和 405 条历史消息。[导出测试](tests/test_trace_export.py) · [历史检索测试](tests/test_web_archive.py)

项目采用 GPL-3.0-only 许可证。[许可证](LICENSE) · [安全问题反馈](SECURITY.md)
