import argparse
import signal
import sys
from contextlib import ExitStack, closing
from pathlib import Path

from .engine import Engine
from .errors import VolumeContended, VolumeError
from .http import Server
from .maintenance import Maintenance

EXIT_REFUSED = 2
EXIT_CONTENDED = 75


def main():
    parser = argparse.ArgumentParser(description="栅影遮点卷 HTTP 服务")
    parser.add_argument("--volume", type=Path, default=Path(".gridshade-volume"))
    parser.add_argument("--port", type=int, default=8743)
    parser.add_argument("--auto-rows", type=int, default=2_048, help="自动刷段的行数门槛，0 表示手动")
    parser.add_argument("--handover-wait", type=float, default=0.0,
                        metavar="秒", help="接任者在旧进程仍占用时等待其退出的最长秒数")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535 or args.auto_rows < 0 or args.handover_wait < 0:
        parser.error("端口、刷段门槛或交接等待时长无效")
    try:
        with ExitStack() as stack:
            engine = stack.enter_context(closing(Engine(args.volume, wait=args.handover_wait)))
            maintenance = stack.enter_context(closing(Maintenance(engine, args.auto_rows)))
            server = stack.enter_context(Server(("127.0.0.1", args.port), engine, maintenance))
            stopping = False

            def request_stop(_signal, _frame):
                nonlocal stopping
                stopping = True

            signal.signal(signal.SIGTERM, request_stop)
            signal.signal(signal.SIGINT, request_stop)
            server.timeout = 0.2
            print(f"栅影就绪 http://127.0.0.1:{server.server_port} 写者 {engine.writer}", flush=True)
            while not stopping:
                server.handle_request()
    except VolumeContended as exc:
        print(f"卷仍由旧进程占用，接任者未就绪：{exc}", file=sys.stderr, flush=True)
        sys.exit(EXIT_CONTENDED)
    except (VolumeError, OSError) as exc:
        print(f"卷没有开启，也没有写入：{exc}", file=sys.stderr, flush=True)
        sys.exit(EXIT_REFUSED)


if __name__ == "__main__":
    main()
