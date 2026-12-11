"""迁移验证专用的本地子进程与 HTTP 客户端（仅标准库）。"""

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[2]


def _isolated_env():
    # -S 禁止用户 site 包；PYTHONPATH 仍生效（-I 会连它一起忽略）。
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONNOUSERSITE"] = "1"
    return env


class Client:
    def __init__(self, origin):
        self.origin = origin

    def call(self, path, body=None, *, method=None, status=200):
        data = None if body is None else json.dumps(body).encode()
        req = Request(f"{self.origin}/gridshade/v1/{path}", data,
                      {"Content-Type": "application/json"}, method=method)
        try:
            response = urlopen(req, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            result = json.load(response)
        assert response.code == status, (path, status, response.code, result)
        return result


def spawn_v1(volume, port=0):
    cmd = [sys.executable, "-S", "-m", "gridshade", "--volume", str(volume),
           "--port", str(port), "--auto-rows", "0"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=_isolated_env())


def spawn_v2(volume, port=0, *, takeover=False):
    extra = ["--takeover"] if takeover else []
    cmd = [sys.executable, "-S", "-m", "gridshade2", "serve",
           "--volume", str(volume), "--port", str(port),
           "--auto-rows", "0", *extra]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=_isolated_env())


def run_cli(args, *, timeout=15):
    """运行一次性 CLI（switch-status / commit-switch），返回完成态进程。"""
    return subprocess.run([sys.executable, "-S", "-m", "gridshade2", *args],
                          capture_output=True, text=True, timeout=timeout,
                          env=_isolated_env())


@contextmanager
def service(spawner):
    process = spawner()
    try:
        line = process.stdout.readline()
        if not line:
            raise RuntimeError(f"服务未启动：{process.communicate(timeout=5)[1]}")
        yield Client(line.split()[-1]), process
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=5)


def hard_kill(process):
    """模拟值班场景的急停：SIGKILL，不给清理机会。"""
    process.kill()
    process.wait(timeout=5)
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            stream.close()
