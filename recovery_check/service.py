"""通过原服务入口拉起隔离卷上的 HTTP 服务，并提供最小 JSON 客户端。"""
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen



class Client:
    def __init__(self, origin):
        self.origin = origin

    def call(self, path, body=None, *, method=None):
        data = None if body is None else json.dumps(body).encode()
        req = Request(f"{self.origin}/gridshade/v1/{path}", data,
                      {"Content-Type": "application/json"}, method=method)
        try:
            with urlopen(req, timeout=8) as response:
                return response.code, json.load(response)
        except HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)
        except (ConnectionError, URLError, OSError) as exc:
            # 服务在发布边界被 SIGKILL，在途请求只会观察到连接断开。
            return None, {"code": "connection_lost", "message": str(exc)}


def _python_env():
    """净化子进程环境：剥离调用方 PYTHONPATH，仅显式加入受信任的工作区根。

    卷目录从不进入模块搜索路径，卷内即使被植入 json.py 等也无法被导入。
    """
    root = _workspace_root()
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env["PYTHONPATH"] = str(root)
    env["PYTHONNOUSERSITE"] = "1"
    return env, root


def _base_cmd(volume):
    # -s 禁用用户 site-packages；PYTHONPATH 已在 _python_env 中剥离重写为
    # 受信任的工作区根，卷目录既不是 cwd 也不在搜索路径上。
    return [sys.executable, "-s", "-m", "gridshade", "--volume", str(volume),
            "--port", "0", "--auto-rows", "0"]


def spawn(volume, *, fault=None):
    """拉起原服务；fault 非空时经故障注入装配器在发布边界急停。"""
    env, root = _python_env()
    if fault:
        cmd = [sys.executable, "-s", "-m", "recovery_check.crash_launcher",
               "--volume", str(volume), "--port", "0", "--auto-rows", "0"]
        env["GRIDSHADE_FAULT"] = fault
        env["GRIDSHADE_FAULT_DIR"] = str(volume)
    else:
        cmd = _base_cmd(volume)
        env.pop("GRIDSHADE_FAULT", None)
        env.pop("GRIDSHADE_FAULT_DIR", None)
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env=env, cwd=root)


def _workspace_root():
    from pathlib import Path
    return Path(__file__).resolve().parents[1]


@contextmanager
def service(volume, *, fault=None):
    process = spawn(volume, fault=fault)
    try:
        line = process.stdout.readline()
        if not line:
            raise RuntimeError(process.communicate(timeout=5)[1])
        yield Client(line.split()[-1]), process
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=5)


def wait_exit(process, timeout=10):
    """等待故障进程自行急停，返回 (returncode, stdout, stderr)。"""
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate(timeout=5)
    return process.returncode, stdout, stderr


def expect_refused(volume):
    """卷应拒绝开启：进程退出码 2、无 HTTP 就绪行。"""
    process = spawn(volume)
    code, stdout, stderr = wait_exit(process)
    return {"returncode": code, "stdout": stdout, "stderr": stderr.strip()}

