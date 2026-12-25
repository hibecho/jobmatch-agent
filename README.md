# JobMatch Agent

这是可离线运行的岗位推荐最小版本。基于 FastAPI、Streamlit、LangGraph 与 SQLite，支持简历文本提取、条件澄清、岗位召回、匹配解释、审批与 Markdown 清单下载。原问答入口仍为 `app.main:app` 和 `frontend/app.py`。

## 每日岗位更新

在项目根目录运行。以下第一条命令使用 config/crawler.json 的 storage/jobs.db，保持进程运行才会每天刷新。默认不传 --daily 时仍使用独立演示库。只想用关键词可去掉 --hybrid，同时将配置的 sync_vectors 设为 false，以免预热本地模型。

```powershell
.\.venv\Scripts\python.exe -m scripts.run_jobmatch --daily --hybrid
```

第二个终端开启推荐页面。

```powershell
.\.venv\Scripts\python.exe -m streamlit run frontend/jobmatch.py --server.address 127.0.0.1
```

如已在外部运行 API，可以独立运行 `python -m scripts.schedule_jobs`，不要重复启动。也可以运行 `python -m scripts.schedule_jobs --install-logon` 注册当前用户的 Windows 登录任务 JobMatchDaily。只有系统成功注册并触发后才会登录自启。当前开发环境未能注册系统任务。用户退出登录、电脑关机后不能持续刷新。用 Windows 任务计划程序检查、启动或移除 JobMatchDaily。

按上海时间 08:00、12:00、18:00 采集，23:00 采集并核验截止日。启动时补最近一次，失败后至少间隔 15 分钟，单时段最多 3 次。每天四个时段写入独立账本；手动命令不计入定时账本。

### 数据源配置

- eclipse 默认使用 [Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html) 获取 [Eclipse Trading 招聘板](https://job-boards.greenhouse.io/eclipsetrading)。需要本机能联网。职位未写明类型时不能进入严格的实习或全职推荐。
- university 默认读取本机 data/doc/collected.json，文件不存在则跳过。它只重放已有数据，不能发现新网页。legacy 只用于兼容原库，其他源不要开启。
- boss、nowcoder、shixiseng、zhaopin、51job、liepin 默认关闭。没有内置这些网站的私有接口。准备有权使用的 JSON 导出文件或 HTTPS 数据源，再设置 enabled 为 true。本地文件由上游提供新版本后，下一轮才会读到新岗位。不要把登录凭据或带令牌的 URL 写入公开配置。
- 可以将本机配置复制至 storage/local.json，使用 --config storage/local.json 指定。授权 HTTPS 数据源替换原来的 path，配置如 `{"name":"boss","type":"export","enabled":true,"url":"https://example.org/jobs.json","allowed_hosts":["example.org"]}`。示例域名需要替换，响应格式同本地文件。不做登录、跳转、验证码处理。
- 企业站可用 type=lever 配 board 和 company，或用 type=jsonld 配 url、allowed_hosts、link_pattern 与 max_pages。高校 zju 需要允许访问的列表页和匹配的公告详情链接。仅访问允许自动读取的页面。HTML 要包含实际内容，不执行网页脚本。
- 标准文件为 UTF-8 数组，也接受包含 jobs 数组的对象。下面是合成示例。保存至 storage/imports/nowcoder.json 后，启用配置的 nowcoder 即可测试。不要混入真实库。

```json
[{"source_job_id":"sample-01","source_url":"https://example.org/jobs/1","company":"示例企业","title":"C++ 后端开发实习生","city":"上海","kind":"实习","daily":220,"deadline":"2027-06-30","skills":["C++","Linux"],"description":"开发网络服务","status":"ACTIVE"}]
```

每条记录都应保留稳定编号、企业、标题和链接，状态为 ACTIVE、CLOSED 或 UNKNOWN。日薪为人民币整数，未知时留空。相同来源及编号更新原记录，多个平台的严格相同描述仅在推荐时去重。只有能保证返回完整列表的来源才启用 complete_snapshot，连续两次非空、未筛选的完整返回都未包含某职位置为 UNKNOWN。失败、空列表均不批量下架。已有审批会在写入前校验最新岗位，已保存清单保持历史快照。

### 运维

```powershell
.\.venv\Scripts\python.exe -m scripts.crawl_jobs --incremental --check-status
.\.venv\Scripts\python.exe -m scripts.crawl_jobs --source eclipse --keyword "C++" --city 上海
.\.venv\Scripts\python.exe -m scripts.rebuild_job_index --database storage/jobs.db
```

过滤发生在来源数据读取后。返回码 0 表示成功，1 表示至少一个来源或索引失败，2 表示配置或更新锁错误。索引失败不会回滚成功入库的数据。BM25 查询按最新候选实时计算。向量以模型版本和文本摘要存入 SQLite，Chroma 仅在当前候选摘要范围检索。--skip-index 可跳过本次向量预热。全量替换命令 app.jobs 会删除未在快照中的岗位，日更请使用 scripts.crawl_jobs。

管理页面需在当前终端设置至少 16 字符的本地管理口令 JOBMATCH_ADMIN_TOKEN。可选 JOBMATCH_CRAWLER_CONFIG 指定独立配置。不要把口令提交到 Git。运行 `.\.venv\Scripts\python.exe -m streamlit run frontend/job_admin.py --server.address 127.0.0.1 --server.port 8502` 后访问 http://127.0.0.1:8502。页面支持刷新、重试、重建、来源统计和最近日志。

### Hugging Face 模型切换

默认 small 为原有 512 维模型。建议先试 [base](https://huggingface.co/BAAI/bge-base-zh-v1.5)（768 维），对较长或多语岗位可试 [m3](https://huggingface.co/BAAI/bge-m3)（1024 维，当前只用稠密向量）。固定快照列在 app/job_encoder.py。下载命令不传 Hugging Face 私人令牌。六条样例用于校验加载和基本检索，不构成真实质量结论。推荐模型切换不影响原知识库。

```powershell
.\.venv\Scripts\python.exe -m scripts.prepare_job_model --model base
if ($LASTEXITCODE -eq 0) {
    .\.venv\Scripts\python.exe -m scripts.run_jobmatch --daily --hybrid --embedding base
}
```

先停止原 API，下载成功后再切换。单独运行调度器或管理页时使用同一 JOBMATCH_MODEL 环境变量。回退使用 --embedding small。没有缓存时可先联网准备 small，或暂用关键词模式。

## 本机演示启动

在项目根目录使用 Python 3.13 虚拟环境。推荐服务不需要 API Key。演示数据为三条合成岗位，导入命令会替换目标库内的岗位快照，请给演示与真实资料使用不同数据库。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m scripts.run_jobmatch
```

另开终端，在同一目录执行以下命令。

```powershell
.\.venv\Scripts\python.exe -m streamlit run frontend/jobmatch.py --server.address 127.0.0.1
```

试输入“熟悉 Linux，杭州 C++ 后端实习，日薪至少200元”。核对识别的条件与来源，勾选岗位和下载选项再批准。侧栏会话码是访问凭据，需与任务编号一同私下保存。重启后填回两项再点击恢复。切勿公开服务端口、日志或数据库。

## 混合检索与评估

本地需预先缓存 BAAI/bge-small-zh-v1.5 的 7999e1d3359715c523056ef9478215996d62a620 版本。给 scripts.run_jobmatch 加上 --hybrid 后重启服务。Chroma 在进程内按候选快照缓存，首次请求较慢。

```powershell
python -m scripts.check_job_search
python -m evaluation.job_eval
python -m pytest -q
```

固定任务见 evaluation/job_cases.json。评估只比较关键词模式下 1 轮与最多 3 轮，输出 storage/job_eval.json。模型调用数为零，指标不代表真实求职成功率。测试原问答系统时建议使用无密钥、无私人数据的副本。

## 真实数据

准备与 evaluation/sample_jobs.json 格式相同的 JSON 数组，或使用本地采集脚本生成的 data/doc/collected.json。执行 `python -m app.jobs data/doc/collected.json storage/jobs.db` 后指定 JOBMATCH_DB 为 storage/jobs.db。原始公告按标题启发式拆分，缺失的岗位类型、日薪等须核实后补齐。未注明截止日不代表仍在招。

## 模型与审计

默认不开启模型。完成虚拟环境安装后，可在项目根运行 `python -m scripts.run_jobmatch` 启动本机 API，然后按上面的说明另开终端启动 Streamlit。默认仅在 storage/demo.db 不存在时导入演示岗位。使用 --hybrid 需要 BGE 缓存，使用 --database storage/jobs.db 可选择已存在的真实岗位库。

可选模型需要进程环境中的 DEEPSEEK_MODEL 及 DEEPSEEK_API_KEY。推荐服务不自动读取 .env。仅在允许外部处理时传入 --model 并勾选任务授权。只向官方 API 发送请求，可能计费。先自行去除身份、联系方式、密钥和私有信息，程序的正则遮盖无法保证完全脱敏。模型出错会显示回退记录。审批和硬条件不由模型决定。

先准备单份允许外发的公开公告 JSON，字段为 company、source_url、body，可选 work_location 和 job_summary_fields。使用 `python -m app.job_extract ad.json review.json --allow-public-ad` 输出新文件，逐条核验后再导入。不要将简历放入此工具。输出文件存在时拒绝覆盖。

## 验证与边界

使用 `python -m evaluation.final_eval` 运行正式对照，需要 BGE 缓存。输出在 delivery/eval。可通过页面“查看执行轨迹”检查每步耗时、已知 Token 和写入次数。模拟 HTTP 测试覆盖了模型契约，真实 DeepSeek 尚未联调。

当前支持单城市，建议在独立城市栏填写。技能按显式证据匹配，项目词可用“项目：Linux、C++”标注。评分按技能、项目、方向、加分、偏好重新归一。只提供方向时，高分仅表示方向匹配。审批后的报告只包含选定岗位的基本信息。请在本机保存会话码，避免将含个人信息的数据库、截图或测试密钥提交到仓库。

原问答路径保持独立。附带演示为静音中文实测回放，重制需 Windows、系统 Python 的 Pillow 和 PyAV，以及项目 .venv。

