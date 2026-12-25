"""Run system Python (PyAV + Pillow) from repo root: python -B scripts/build_demo.py.
Business logic runs in .venv, offline, via two separate API test-client processes.
"""
from pathlib import Path
import sys, json, tempfile, subprocess, sqlite3, os

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "delivery" / "demo.mp4"
ASK = "熟悉 C++、Python，杭州 C++ 服务端实习，日薪至少500元"
CHANGE = "日薪至少200元"
AGAIN = "杭州 Python 开发实习，日薪至少180元"


def execute(db, task=None):
    sys.path.insert(0, str(ROOT))
    from app.job_api import create_api
    from app.jobs import Catalog, load
    from fastapi.testclient import TestClient
    if task is None:
        cat = Catalog(db)
        load(ROOT / "evaluation/sample_jobs.json", cat)
        cat.db.close()
    client = TestClient(create_api(db, "keyword"), headers={"X-Session": "demo-only"*5})
    def post(path, **data):
        return client.post(path, json=data).raise_for_status().json()
    def trace():
        with sqlite3.connect(db) as c:
            return [r[0] for r in c.execute("SELECT node FROM trace WHERE task=? ORDER BY version",(task,))]
    if task is None:
        failed = post("/recommendations",text=ASK)
        task = failed["id"]
        assert failed["status"] == "empty" and not failed["rows"]
        found = post(f"/recommendations/{task}/resume",version=failed["version"],action="change",feedback=CHANGE)
        assert found["status"] == "approval" and found["rows"][0]["job"]["job_id"] == "cpp"
        return {"failed":failed,"found":found,"trace":trace()}
    base = "/recommendations/"+task
    before = trace()
    recovered = post(base+"/recover")
    assert before == trace() and recovered["status"] == "approval"
    changed = post(base+"/resume",version=recovered["version"],action="change",feedback=AGAIN)
    assert changed["rows"][0]["job"]["job_id"]=="py"
    args = dict(version=changed["version"],action="approve",selected=["py"],export=True)
    stale = client.post(base+"/resume",json={**args,"version":recovered["version"]})
    assert stale.status_code == 400 and "approve" not in trace()
    saved = post(base+"/resume",**args)
    assert post(base+"/resume",**args)==saved and trace().count("approve")==1
    report = client.get("/job-lists/"+task+"/report").raise_for_status().content.decode()
    assert "Python" in report and "C++" not in report
    return dict(recovered=recovered,changed=changed,stale=stale.status_code,
                saved=saved,report=report,trace=trace(),before=before)


def capture():
    py = ROOT/".venv"/("Scripts/python.exe" if os.name=="nt" else "bin/python")
    with tempfile.TemporaryDirectory() as d:
        def run(*args):
            cmd = [str(py),"-B",str(Path(__file__).resolve()),"capture",str(Path(d)/"demo.db"),*args]
            env = dict(os.environ, HF_HUB_OFFLINE="1", PYTHONUTF8="1", LANGSMITH_TRACING="false")
            return json.loads(subprocess.check_output(cmd,cwd=ROOT,env=env))
        a = run()
        b = run(a["found"]["id"])
        assert a["trace"]==b["before"] and a["found"]==b["recovered"]
        return a,b


if __name__ == "__main__" and len(sys.argv)>1:
    if sys.argv[1]=="capture":
        print(json.dumps(execute(*sys.argv[2:])))
    else:
        a,b = capture()
        print(a["failed"]["plan"],a["found"]["plan"],a["found"]["profile"],
              b["changed"]["profile"],b["trace"],b["report"])
    sys.exit()

from functools import lru_cache
from PIL import Image, ImageDraw, ImageFont
import av

W,H,FPS = 1280,720,10
INK,TEAL,FADE = "#102E3A","#00796F","#566D76"
@lru_cache(None)
def font(size,bold):
    folder=Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"
    return ImageFont.truetype(str(folder/("msyhbd.ttc" if bold else "msyh.ttc")),size)


def sequence(a,b):
    failed,found,changed = a["failed"],a["found"],b["changed"]
    p = failed["profile"]
    ref = failed["id"][:8]
    row = found["rows"][0]
    j = row["job"]
    j2 = changed["rows"][0]["job"]
    md = [line.strip("# ") for line in b["report"].splitlines() if line]
    return [
    (0,"从求职条件到一份清单","杭州实习岗位匹配","本次运行",
     [("岗位库","3 条合成数据"),("执行方式","本地关键词检索"),("编排","LangGraph + SQLite")],
     "跟踪同一个任务，观察失败重试、人工改选和服务重启后的恢复过程。"),
    (0,"用户提出求职条件",ASK,"POST  /recommendations",
     [("识别技能","、".join(p["skills"])),("求职方向",p["target"]),("硬性条件",f"{p['city']}  /  {p['kind']}  /  ≥ {p['daily']} 元每天")],
     "系统将已掌握的技能与目标岗位分开记录。方向可以扩展，硬性条件由用户决定。"),
    (1,"第一次检索没有合格岗位","系统保留了 500 元的日薪下限","按原始条件查找",
     [("第 1 轮",failed["plan"][0]),("第 2 轮",failed["plan"][1]),("第 3 轮",failed["plan"][2])],
     "系统尝试了三个岗位名称。没有符合条件的岗位，任务停在空结果状态，未保存清单。"),
    (1,"用户主动修改日薪要求",CHANGE,"POST  /recommendations/{id}/resume",
     [("原任务",ref),("用户修改",f"{p['daily']} 元  →  {found['profile']['daily']} 元"),("继续保留","杭州  /  实习  /  C++ 服务端")],
     "只有收到用户的修改意见，系统才更新最低日薪。原有技能和城市仍然有效。"),
    (1,"调整查询词后命中岗位","第二轮找到符合条件的 C++ 岗位","检索节点的真实输出",
     [("第 1 轮",found["plan"][0]+"  /  未匹配"),("第 2 轮",found["plan"][1]+"  /  命中"),("岗位条件",f"{j['city']}  /  {j['kind']}  /  {j['daily']} 元每天")],
     "第二轮将“服务端”改查“后端”。候选岗位满足城市、岗位类型和最低日薪。"),
    (2,"系统暂停，等待人工确认",j["company"]+"    /    "+j["title"],"评分与任务状态",
     [("匹配依据","、".join(row["evidence"])),("规则评分",f"{row['score']} / 100"),("当前状态",found["status"]+"  ·  等待批准")],
     "评分衡量已知条件的匹配程度，不代表录用概率。审批前，系统不会写入求职清单。"),
    (2,"退出第一个进程","服务中断时，审批还没有完成","SQLite 检查点",
     [("任务编号",ref),("状态版本",str(found["version"])),("已记录节点",str(len(a["trace"]))+" 次")],
     "第一个 Python 进程已退出。接下来启动独立进程，重新打开同一份数据库。"),
    (2,"在新进程中恢复任务","恢复到了原来的审批位置","POST  /recommendations/{id}/recover",
     [("任务编号",b["recovered"]["id"][:8]),("恢复的岗位",b["recovered"]["rows"][0]["job"]["title"]),("重复检索","0 次  /  恢复前后轨迹一致")],
     "对比恢复前后的任务版本、推荐内容和节点记录，确认系统没有重新检索。"),
    (3,"驳回原方案，改选 Python",AGAIN,"用户提交修改请求",
     [("新岗位",j2["company"]+"  /  "+j2["title"]),("岗位日薪",str(j2["daily"])+" 元"),("状态版本",f"{found['version']}  →  {changed['version']}")],
     "用户改变了求职方向和日薪条件。系统重新匹配，仅保留当前审批版本的推荐结果。"),
    (3,"拦截过期的审批请求","尝试用旧版本批准新岗位","异常路径验证",
     [("提交的版本",str(found["version"])),("服务器版本",str(changed["version"])),("响应",f"HTTP {b['stale']}  /  已拒绝")],
     "审批必须指向用户刚刚核对的结果。旧请求没有产生清单，用户可以刷新后再次确认。"),
    (3,"重复确认只保存一次","批准 Python 岗位并允许导出","同一请求连续提交两次",
     [("已选岗位编号","、".join(b["saved"]["ids"])),("审批请求","2 次"),("实际保存",str(b["trace"].count("approve"))+" 次  /  返回同一清单")],
     "系统对重复审批进行幂等处理，避免重复创建求职清单。"),
    (4,"下载已批准的岗位报告",md[0],"GET  /job-lists/{id}/report",
     [("岗位",md[1]),("推荐记录",md[2]),("来源",md[3].replace("来源 ",""))],
     "已读取下载接口返回的 Markdown。报告只包含用户批准的 Python 岗位。")]


def frame(page,i,visible):
    chapter,title,sub,route,items,caption = page
    im = Image.new("RGB",(W,H),"#F0F5F5")
    d = ImageDraw.Draw(im)
    def label(x,y,value,size=24,col=INK,b=False,width=1100):
        while d.textlength(value,font=font(size,b)) > width:
            size-=1
            assert size>=15,value
        d.text((x,y),value,font=font(size,b),fill=col,anchor="lm")
    d.rectangle((0,0,W,86),fill=INK)
    label(54,42,"JobMatch",31,"#85F0CF",True)
    label(253,43,"智能岗位推荐系统",24,"white",True)
    label(818,43,"合成样本   /   关键词模式   /   接口实测回放",19,"#C8DCDD",False,424)
    for k,t in enumerate(["求职画像","检索与重试","中断与恢复","人工审批","报告下载"]):
        x=54+k*238
        active=k==chapter
        label(x,126,f"0{k+1}   {t}",20,TEAL if active else FADE,active)
        d.rectangle((x,152,x+220,156),fill=TEAL if active else "#D7E4E4")
    label(54,213,title,40,INK,True)
    label(55,272,sub,28,TEAL,True,1160)
    d.rounded_rectangle((54,315,1226,589),radius=16,fill="white")
    label(87,351,route,21,FADE,True)
    label(1095,351,f"{i+1:02d} / 12",21,FADE,True)
    for k,(key,item) in enumerate(items):
        y=418+k*67
        d.line((86,y-34,1192,y-34),fill="#DBE7E8",width=1)
        if k>=visible:
            continue
        label(88,y,key,23,FADE)
        label(343,y,item,26,"#A44018" if i in (2,9) and k==2 else INK,True,825)
    label(54,646,caption,24,INK,False,1164)
    return im


def main():
    a,b=capture()
    pages=sequence(a,b)
    OUT.parent.mkdir(parents=True,exist_ok=True)
    with av.open(str(OUT),"w",options={"movflags":"+faststart"}) as out:
        stream=out.add_stream("libx264", rate=FPS)
        stream.width,stream.height,stream.pix_fmt=W,H,"yuv420p"
        stream.options={"crf":"16","preset":"veryfast","threads":"3"}
        for i,page in enumerate(pages):
            layers=[frame(page,i,k) for k in (1,2,3)]
            for f in range(10*FPS):
                img=layers[min(2,f//(2*FPS))].copy()
                d=ImageDraw.Draw(img)
                d.rectangle((0,H-9,int(W*(i*100+f+1)/1200),H),fill=TEAL)
                for packet in stream.encode(av.VideoFrame.from_image(img)):
                    out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)
    with av.open(str(OUT)) as video:
        assert video.duration == 120*av.time_base
        assert len(video.streams.audio)==0
        assert sum(1 for _ in video.decode(video=0))==120*FPS
        print("verified",video.duration/av.time_base,"s",OUT.stat().st_size,"bytes")


if __name__=="__main__":
    main()
