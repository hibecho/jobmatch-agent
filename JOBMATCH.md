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

## 模型与审计

默认不开启模型。完成虚拟环境安装后，可在项目根运行 `powershell -ExecutionPolicy RemoteSigned -File scripts/start_jobmatch.ps1` 启动本机 API，然后按上面的说明另开终端启动 Streamlit。默认仅在 storage/demo.db 不存在时导入演示岗位。使用 -Hybrid 需要 BGE 缓存，使用 -Database storage/jobs.db 可选择已存在的真实岗位库。

可选模型需要进程环境中的 DEEPSEEK_MODEL 及 DEEPSEEK_API_KEY。推荐服务不自动读取 .env。仅在允许外部处理时传入 -UseModel 并勾选任务授权。只向官方 API 发送请求，可能计费。先自行去除身份、联系方式、密钥和私有信息，程序的正则遮盖无法保证完全脱敏。模型出错会显示回退记录。审批和硬条件不由模型决定。

先准备单份允许外发的公开公告 JSON，字段为 company、source_url、body，可选 work_location 和 job_summary_fields。使用 `python -m app.job_extract ad.json review.json --allow-public-ad` 输出新文件，逐条核验后再导入。不要将简历放入此工具。输出文件存在时拒绝覆盖。

## 验证与边界

使用 `python -m evaluation.final_eval` 运行正式对照，需要 BGE 缓存。输出在 delivery/eval。可通过页面“查看执行轨迹”检查每步耗时、已知 Token 和写入次数。模拟 HTTP 测试覆盖了模型契约，真实 DeepSeek 尚未联调。

当前支持单城市，建议在独立城市栏填写。技能按显式证据匹配，项目词可用“项目：Linux、C++”标注。评分按技能、项目、方向、加分、偏好重新归一。只提供方向时，高分仅表示方向匹配。审批后的报告只包含选定岗位的基本信息。请在本机保存会话码，避免将含个人信息的数据库、截图或测试密钥提交到仓库。

原问答路径保持独立。附带演示为静音中文实测回放，重制需 Windows、系统 Python 的 Pillow 和 PyAV，以及项目 .venv。
