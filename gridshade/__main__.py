import argparse
import signal
from contextlib import ExitStack, closing
from pathlib import Path

from .engine import Engine
from .errors import VolumeError
from .http import Server
from .maintenance import Maintenance


def main():
    parser = argparse.ArgumentParser(description="栅影遮点卷 HTTP 服务")
    parser.add_argument("--volume", type=Path, default=Path(".gridshade-volume"))
    parser.add_argument("--port", type=int, default=8743)
    parser.add_argument("--auto-rows", type=int, default=2_048, help="自动刷段的行数门槛，0 表示手动")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535 or args.auto_rows < 0:
        parser.error("端口或刷段门槛无效")
    try:
        with ExitStack() as stack:
            engine = stack.enter_context(closing(Engine(args.volume)))
            maintenance = stack.enter_context(closing(Maintenance(engine, args.auto_rows)))
            server = stack.enter_context(Server(("127.0.0.1", args.port), engine, maintenance))
            stopping = False

            def request_stop(_signal, _frame):
                nonlocal stopping
                stopping = True

            signal.signal(signal.SIGTERM, request_stop)
            signal.signal(signal.SIGINT, request_stop)
            server.timeout = 0.2
            print(f"栅影就绪 http://127.0.0.1:{server.server_port}", flush=True)
            while not stopping:
                server.handle_request()
    except (VolumeError, OSError) as exc:
        parser.exit(2, f"卷没有开启：{exc}\n")


if __name__ == "__main__":
    main()
