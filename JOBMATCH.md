# JobMatch Agent

这是可离线运行的岗位推荐最小版本。基于 FastAPI、Streamlit、LangGraph 与 SQLite，支持简历文本提取、条件澄清、岗位召回、匹配解释、审批与 Markdown 清单下载。原问答入口仍为 `app.main:app` 和 `frontend/app.py`。

## 本机启动

在项目根目录使用 Python 3.13 虚拟环境。推荐服务不需要 API Key。演示数据为三条合成岗位，导入命令会替换目标库内的岗位快照，请给演示与真实资料使用不同数据库。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
New-Item -ItemType Directory -Force storage
python -m app.jobs evaluation/sample_jobs.json storage/demo.db
$env:JOBMATCH_DB="storage/demo.db"
$env:JOBMATCH_MODE="keyword"
python -m uvicorn app.job_api:local --factory --host 127.0.0.1 --port 8011
```

另开终端，在同一目录执行以下命令。

```powershell
.\.venv\Scripts\python.exe -m streamlit run frontend/jobmatch.py --server.address 127.0.0.1
```

试输入“熟悉 Linux，杭州 C++ 后端实习，日薪至少200元”。核对识别的条件与来源，勾选岗位和下载选项再批准。侧栏会话码是访问凭据，需与任务编号一同私下保存。重启后填回两项再点击恢复。切勿公开服务端口、日志或数据库。

## 混合检索与评估

本地需预先缓存 BAAI/bge-small-zh-v1.5 的 7999e1d3359715c523056ef9478215996d62a620 版本。将 JOBMATCH_MODE 设为 hybrid 后重启服务。Chroma 在进程内按候选快照缓存，首次请求较慢。

```powershell
python -m scripts.check_job_search
python -m evaluation.job_eval
python -m pytest -q
```

固定任务见 evaluation/job_cases.json。评估只比较关键词模式下 1 轮与最多 3 轮，输出 storage/job_eval.json。模型调用数为零，指标不代表真实求职成功率。测试原问答系统时建议使用无密钥、无私人数据的副本。

## 真实数据

准备与 evaluation/sample_jobs.json 格式相同的 JSON 数组，或使用本地采集脚本生成的 data/doc/collected.json。执行 `python -m app.jobs data/doc/collected.json storage/jobs.db` 后指定 JOBMATCH_DB 为 storage/jobs.db。原始公告按标题启发式拆分，缺失的岗位类型、日薪等须核实后补齐。未注明截止日不代表仍在招。

## 当前边界

- 三个 LangGraph 节点按规则执行，尚无大模型自主推理。支持单城市、实习或全职等类型、最低日薪和部分技能词。请使用单独的城市栏明确地点，复杂条件先核实。
- 匹配分为已配置技能、加分技能、方向和偏好的加权分。方向采用分词覆盖，只有方向信息时高分只表示方向吻合。暂未计算项目经验分。
- SQLite 记录节点状态与耗时。审批后按任务保存清单，重复审批复用结果。数据库含个人画像，应仅本机使用。
