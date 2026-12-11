"""v2 HTTP 服务，复用 v1 的服务器外壳，仅替换路由表。"""

from gridshade.http import Server

from .routes import route_request


class Server2(Server):
    def __init__(self, endpoint, engine, maintenance):
        super().__init__(endpoint, engine, maintenance, router=route_request)
