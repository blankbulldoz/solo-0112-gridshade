"""栅影 v2 持久格式程序入口。

子命令：

* ``serve``          启动 HTTP 服务；首次接管纯 v1 卷需加 ``--takeover``；
* ``switch-status``  只读判定卷当前代次（legacy / takeover / committed）；
* ``commit-switch``  确认切换，``--crash-inject`` 复演中断现场。
"""

import argparse
import json
import signal
from contextlib import ExitStack, closing
from pathlib import Path

from gridshade.errors import ServiceError, VolumeError

from .engine import Engine2
from .errors import SwitchError
from .http import Server2
from .maintenance import Maintenance2
from .switching import INJECT_POINTS, InjectedCrash, commit_switch
from .switchmark import read_marker


def _serve(args):
    if not 0 <= args.port <= 65535 or args.auto_rows < 0:
        raise SystemExit("端口或刷段门槛无效")
    with ExitStack() as stack:
        engine = stack.enter_context(closing(Engine2(args.volume, takeover=args.takeover)))
        maintenance = stack.enter_context(closing(Maintenance2(engine, args.auto_rows)))
        server = stack.enter_context(Server2(("127.0.0.1", args.port), engine, maintenance))
        stopping = False

        def request_stop(_signal, _frame):
            nonlocal stopping
            stopping = True

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)
        server.timeout = 0.2
        print(f"栅影v2就绪[{engine.marker.state}] http://127.0.0.1:{server.server_port}", flush=True)
        while not stopping:
            server.handle_request()


def _switch_status(args):
    marker = read_marker(args.volume)
    if marker is None:
        result = {"switch_state": "legacy", "rollback_possible": True,
                  "openable_by": ["v1", "v2(--takeover)"]}
    elif marker.state == "takeover":
        result = {"switch_state": "takeover", "rollback_possible": True,
                  "openable_by": ["v1", "v2"], "marker": marker.wire()}
    else:
        result = {"switch_state": "committed", "rollback_possible": False,
                  "openable_by": ["v2"], "marker": marker.wire()}
    print(json.dumps(result, ensure_ascii=False))


def _commit_switch(args):
    if args.crash_inject is not None and args.crash_inject not in INJECT_POINTS:
        raise SystemExit(f"崩溃注入点须为 {INJECT_POINTS} 之一")
    with closing(Engine2(args.volume)) as engine:
        try:
            result = commit_switch(engine, crash_inject=args.crash_inject)
        except InjectedCrash as exc:
            print(f"注入崩溃已触发：{exc}", flush=True)
            raise SystemExit(3)
    print(json.dumps(result, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description="栅影遮点卷 v2 持久格式服务")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="启动 v2 HTTP 服务")
    serve.add_argument("--volume", type=Path, default=Path(".gridshade-volume"))
    serve.add_argument("--port", type=int, default=8744)
    serve.add_argument("--auto-rows", type=int, default=2_048)
    serve.add_argument("--takeover", action="store_true", help="首次接管纯 v1 卷")
    serve.set_defaults(handler=_serve)

    status = sub.add_parser("switch-status", help="只读判定卷格式代次")
    status.add_argument("--volume", type=Path, required=True)
    status.set_defaults(handler=_switch_status)

    commit = sub.add_parser("commit-switch", help="确认从 v1 切换到 v2")
    commit.add_argument("--volume", type=Path, required=True)
    commit.add_argument("--crash-inject", choices=INJECT_POINTS, default=None)
    commit.set_defaults(handler=_commit_switch)

    args = parser.parse_args()
    try:
        args.handler(args)
    except (VolumeError, ServiceError, SwitchError, OSError) as exc:
        parser.exit(2, f"卷没有开启：{exc}\n")


if __name__ == "__main__":
    main()
