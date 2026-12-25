"""按上海时间执行增量采集。--once 可由外部调度器调用，--install-logon 仅在明确要求时注册。"""
import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
ZONE = ZoneInfo("Asia/Shanghai")
HOURS = (8, 12, 18, 23)
TASK = "JobMatchDaily"


def latest_slot(now):
    """仅补最近一次到期的任务，不逐日重放。"""
    local = now.astimezone(ZONE)
    base = local.replace(minute=0, second=0, microsecond=0)
    for hour in reversed(HOURS):
        if hour <= local.hour:
            return base.replace(hour=hour)
    return base.replace(hour=23) - timedelta(days=1)


def dispatch(config, check_status):
    cmd = [sys.executable, "-m", "scripts.crawl_jobs", "--config", str(config)]
    if check_status:
        cmd.append("--check-status")
    # 不将抓取内容、请求头或外部服务错误原文写入调度日志。
    env = os.environ.copy()
    env.pop("JOBMATCH_ADMIN_TOKEN", None)
    try:
        return subprocess.run(cmd, cwd=ROOT, env=env, timeout=3600,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
    except subprocess.TimeoutExpired:
        return 124
    except OSError:
        return 126


def tick(config, now, run=dispatch, state_dir=None):
    cfg = json.loads(config.read_text(encoding="utf-8-sig"))
    if not any(s.get("enabled") is True for s in cfg["sources"]):
        return "disabled"
    slot = latest_slot(now)
    key = slot.isoformat()
    directory = state_dir or ROOT / "storage"
    directory.mkdir(parents=True, exist_ok=True)
    suffix = hashlib.sha256(os.path.normcase(str(config.resolve())).encode()).hexdigest()[:16]
    path = directory / f"schedule-{suffix}.db"
    # 独立数据库锁定检查和执行过程，进程异常退出自动释放，不占用岗位库写锁。
    with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS schedule(slot TEXT PRIMARY KEY, "
                   "attempts INTEGER, code INTEGER, attempted REAL)")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT slot, attempts, code, attempted FROM schedule "
                         "ORDER BY slot DESC LIMIT 1").fetchone()
        if row and row[0] > key:
            return "clock_skew"
        attempts = 0
        if row and row[0] == key:
            _, attempts, code, attempted = row
            if not code:
                return "done"
            if attempts >= 3:
                return "exhausted"
            if now.timestamp() < attempted + 900:
                return "backoff"
        code = run(config, slot.hour == 23)
        db.execute("INSERT OR REPLACE INTO schedule VALUES(?,?,?,?)",
                   (key, attempts + 1, code, now.timestamp()))
        db.execute("DELETE FROM schedule WHERE slot < ?", ((slot-timedelta(days=90)).isoformat(),))
        return "failed" if code else "updated"


def login_action(config):
    exe = Path(sys.executable).with_name("pythonw.exe")
    args = subprocess.list2cmdline(["-m","scripts.schedule_jobs","--config",str(config)])
    return {"JM_EXE": str(exe), "JM_ARGS": args, "JM_DIR": str(ROOT), "JM_TASK": TASK}


def install_logon(config):
    if sys.platform != "win32":
        raise SystemExit("登录任务仅适用于 Windows")
    values = login_action(config)
    if not Path(values["JM_EXE"]).exists():
        raise SystemExit("缺少 pythonw.exe，请使用 Windows Python 虚拟环境")
    # 路径经 Unicode 环境变量传递，既不拼接 PowerShell 代码也不传递凭据。
    command = """
    $ErrorActionPreference = 'Stop'
    $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $action = New-ScheduledTaskAction -Execute $env:JM_EXE -Argument $env:JM_ARGS -WorkingDirectory $env:JM_DIR
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $env:JM_TASK -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Confirm:$false
    """
    subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",command],
                   env=dict(os.environ, **values), check=True, creationflags=subprocess.CREATE_NO_WINDOW)


def main():
    parser = argparse.ArgumentParser(description="每日 08、12、18 时刷新，23 时刷新并核验状态")
    parser.add_argument("--config", type=Path, default=ROOT/"config"/"crawler.json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="只处理最近到期时段并退出")
    mode.add_argument("--install-logon", action="store_true", help="注册 Windows 当前用户登录任务")
    args = parser.parse_args()
    config = args.config.resolve(strict=True)
    if args.install_logon:
        try:
            install_logon(config)
        except (OSError,subprocess.CalledProcessError):
            print("Windows 注册失败；请检查任务计划服务和同名任务，或直接运行 python -m scripts.schedule_jobs",file=sys.stderr)
            return 2
        return 0
    return serve(config,once=args.once)


def serve(config,stop=None,once=False):
    last = None
    while stop is None or not stop.is_set():
        try:
            outcome = tick(config, datetime.now(ZONE))
        except (sqlite3.Error, OSError, KeyError, ValueError, TypeError, AttributeError):
            outcome = "config_or_ledger_error"
        if sys.stdout is not None and last != outcome:
            print(datetime.now(ZONE).isoformat(timespec="seconds"),outcome,flush=True)
        if once:
            return 0 if outcome in {"done","updated","disabled"} else 1
        last = outcome
        if stop is None:
            time.sleep(30)
        else:
            stop.wait(30)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
