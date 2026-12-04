# Parallax · Ganymede

Parallax 是一个面向 CTF 与安全分析的 Python 多 Agent 运行时。它用 SQLite 保存对话和运行事件。WebUI 可以检索以前的讨论、回看长对话。CLI 支持按状态和事件类型查日志，也可以把一次运行的完整记录导出为 JSONL。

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

## AI 对话与模型设置

在「设置与扩展 → 模型连接」填写接口地址，再输入该地址使用的 API key。可以手填模型 ID，也可以点「检测模型」查看列表。检测会保留已填写的 ID。密钥与完整接口地址（包括路径）绑定，保存在当前标签页会话。升级前保存过无地址标记的旧版密钥，需要重新填写一次。

对话顶部会显示「正在发送」「等待 AI 回复」或「上次回复失败」。看到「读取中断」时，点「重新读取」即可更新当前对话，草稿会保留，也不会重复提交消息。回复中的标题、编号清单和代码块在手机和桌面都可直接阅读。

## 按条件查日志

下面三条命令使用同一份笔记。第一条将示例保存在新目录 `notes-demo`，第二条读取前两条成功事件，第三条接着读。

```bash
python examples/audit_demo.py --keep notes-demo
parallax logs query notes-audit --database notes-demo/events.sqlite3 --status ok --limit 2
parallax logs query notes-audit --database notes-demo/events.sqlite3 --status ok --limit 2 --after 2 --through 3
```

第一页返回 `document.read`、`lines.counted`，以及 `next_after=2`、`through=3`。续页时保持筛选条件，把这两个值分别传给 `--after` 和 `--through`。这样即使期间又写入了事件，第二页也只返回原范围内的 `digest.computed`。`next_after` 为 `null` 表示已读完。要只看行数统计，可以用 `--event lines.counted`。

`--after` 排除起始序号，`--through` 包含结束序号。每页默认 50 条，可设为 1 至 1000 条。状态和事件类型按完整值匹配。旧归档可直接只读查询。数据库新建或下次以写入模式打开时，会为状态和事件类型分别建立包含运行 ID 和序号的索引。

## 两个工程问题

**运行尚在写入时，导出的记录属于哪个时刻？** `parallax logs export` 以只读模式打开已有数据库，在同一个读取事务中取得运行头和事件。写入方在快照建立后提交的事件进入下一次导出。导出器按序号逐条写入，Python 工作内存主要由运行头、最大单条事件和文本缓冲决定。JSONL 第一行是运行信息，后续每行是一个事件。输出路径采用独占创建，解析或写入异常时清理本次未完成的文件。[事件存储与导出](src/parallax/tracing/sqlite.py)

**同一时间更新的对话如何翻到下一页？** 标题搜索使用更新时间与对话 ID 组成的游标。即使整页都是同名、同更新时间的记录，也能确定下一页的起点。对话内的消息按插入顺序分页，逐页向前加载时保留阅读位置。切换关键词或对话后，迟到的请求结果会被丢弃。[SQLite 查询](src/parallax/web/store.py) · [WebUI 请求处理](src/parallax/web/static/app.js)

## 复现日志导出基准

下面的数据来自 Linux、CPython 3.12.14 和 SQLite 3.53.1。每条合成事件含 512 字节文本，两种实现读取同一数据库，交替执行三轮。表中是 `tracemalloc` 记录的导出阶段 Python 分配峰值中位数，建库和启动开销在测量区间之外。每轮结束后逐字节比对输出。

| 事件数 | 原版 Python 分配峰值 | 流式导出峰值 | JSONL 字节数 |
| ---: | ---: | ---: | ---: |
| 2,000 | 4.25 MiB | 33.29 KiB | 1,636,016 |
| 20,000 | 42.59 MiB | 33.06 KiB | 16,398,018 |

以上是提交 `9806049` 的测量结果。在包含提交 `95c8fde` 的 Git 克隆中运行以下命令，脚本从该提交读取原版导出器，并输出环境版本、原始字节数和文件 SHA-256。[导出基准](benchmarks/trace_export.py)

```bash
python benchmarks/trace_export.py --events 2000 20000 --payload-bytes 512 --repeats 3
```

## 复现日志查询基准

在 50,000 条合成事件中，每条含 512 字节文本，每 1000 条有一条错误。目标是找出序号 25,000 之后的前 10 条错误。两种方式从同一数据库读出相同的事件、顺序和翻页边界。[查询基准](benchmarks/trace_query.py)

| 读取方式 | CLI 标准输出 | 端到端耗时中位数 |
| --- | ---: | ---: |
| `logs show` 全量输出后由客户端筛选 | 44,278,199 字节 | 800 ms |
| `logs query` 在 SQLite 中筛选并分页 | 8,979 字节 | 113 ms |

本次测量使用 Linux、CPython 3.12.16、SQLite 3.53.1。先预热一轮，再交替执行五轮。每次从启动新 CLI 进程计时，直到调用方读完标准输出、解析 JSON 并取得目标页。

```bash
python benchmarks/trace_query.py --events 50000 --repeats 5
```

## 运行回归测试

```bash
python -m unittest discover -s tests -v
```

回归测试覆盖筛选和续页、翻页间追加事件、旧库只读查询、导出快照与失败清理，以及通过本地 HTTP 接口读取 405 条同名对话和 405 条历史消息。[日志查询测试](tests/test_trace_query.py) · [导出测试](tests/test_trace_export.py) · [历史检索测试](tests/test_web_archive.py)

浏览器回归使用临时 SQLite 工作区和模拟模型响应，覆盖模型设置、回复状态、草稿保留和手机排版。[浏览器测试](tests/browser/model_ui.py)

```bash
python -m pip install ".[browser-test]"
python -m playwright install chromium
python tests/browser/model_ui.py -v
```

项目采用 GPL-3.0-only 许可证。[许可证](LICENSE) · [安全问题反馈](SECURITY.md)
