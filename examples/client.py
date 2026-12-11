"""Local HTTP client used by the published workflow examples."""
import json
import subprocess
import sys
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class Client:
    def __init__(self, origin):
        self.origin = origin

    def call(self, path, body=None, *, method=None, status=200):
        data = None if body is None else json.dumps(body).encode()
        req = Request(f"{self.origin}/gridshade/v1/{path}", data,
                      {"Content-Type": "application/json"}, method=method)
        try:
            response = urlopen(req, timeout=8)
        except HTTPError as exc:
            response = exc
        with response:
            result = json.load(response)
            assert response.code == status, (path, status, response.code, result)
            return result

    def raw(self, path, body=None, *, method=None):
        """Return (status, body) without asserting, for races and retries."""
        data = None if body is None else json.dumps(body).encode()
        req = Request(f"{self.origin}/gridshade/v1/{path}", data,
                      {"Content-Type": "application/json"}, method=method)
        try:
            response = urlopen(req, timeout=8)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, json.load(response)


def spawn(volume):
    return subprocess.Popen([sys.executable, "-m", "gridshade", "--volume", str(volume), "--port", "0", "--auto-rows", "0"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


@contextmanager
def service(volume):
    process = spawn(volume)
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
