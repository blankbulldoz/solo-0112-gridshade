import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .encoding import decode, encode
from .errors import ServiceError
from .handover import handover_report
from .routes import route_request
from .static import asset


class Server(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, endpoint, engine, maintenance):
        self.engine = engine
        self.maintenance = maintenance
        super().__init__(endpoint, Handler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        return connection, address


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def respond(self, status, data, media="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Gridshade-Writer", self.server.engine.writer)
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        if self.headers.get_content_type() != "application/json":
            raise ServiceError(415, "content_type", "请求须使用 JSON")
        try:
            size = int(self.headers.get("Content-Length", ""))
            if not 0 < size <= 192 * 1024:
                raise ValueError
            body = decode(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError
            return body
        except (ValueError, RecursionError) as exc:
            raise ServiceError(400, "invalid_json", "请求对象无效或超出大小限制") from exc

    def handle_route(self):
        try:
            url = urlsplit(self.path)
            if self.command == "GET" and url.path == "/gridshade/v1/handover":
                status, data, media = 200, encode(handover_report(self.server.engine)), "application/json; charset=utf-8"
            elif self.command == "GET" and (resource := asset(url.path)) is not None:
                status, data, media = 200, *resource
            else:
                try:
                    values = parse_qs(url.query, keep_blank_values=True, max_num_fields=12)
                    if any(len(items) != 1 for items in values.values()):
                        raise ValueError("重复参数")
                except ValueError as exc:
                    raise ServiceError(400, "invalid_query", "查询参数无效") from exc
                query = {name: keys[0] for name, keys in values.items()}
                payload = self._body() if self.command == "POST" else {}
                status, response = route_request(self.server.engine, self.server.maintenance, self.command, url.path, query, payload)
                data, media = encode(response), "application/json; charset=utf-8"
        except ServiceError as exc:
            status, data, media = exc.status, encode({"code": exc.code, "message": str(exc)}), "application/json; charset=utf-8"
        except (TimeoutError, ConnectionError):
            return
        except Exception:
            logging.exception("请求未完成")
            status, data, media = 500, encode({"code": "internal_error", "message": "请求未完成"}), "application/json; charset=utf-8"
        try:
            self.respond(status, data, media)
        except (TimeoutError, ConnectionError):
            pass

    do_GET = do_POST = do_DELETE = handle_route
