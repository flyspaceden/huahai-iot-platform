"""仅使用服务器明确指定的私网CONNECT出口，通用代理环境不参与。"""

from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit
from urllib.request import ProxyHandler

_VARIABLE = "HUAI_CONTROLLED_HTTPS_PROXY_URL"
_VENDORS = frozenset({"apis.map.qq.com", "api.weixin.qq.com", "dashscope.aliyuncs.com"})
_PRIVATE_NETWORKS = tuple(ipaddress.ip_network(value) for value in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))


class _ControlledHTTPSProxyHandler(ProxyHandler):
    def __init__(self, authority):
        self._authority = authority
        super().__init__({"https": "http://" + authority})

    def http_open(self, request):
        raise ValueError("受控HTTPS出口不接受明文外部请求")

    def proxy_open(self, request, proxy, proxy_type):
        try:
            target = urlsplit(request.full_url)
            valid = (
                request.type == "https" and target.scheme == "https"
                and target.hostname in _VENDORS and target.port in (None, 443)
                and target.username is None and target.password is None and not target.fragment
            )
        except ValueError:
            valid = False
        if not valid or any(name.lower() == "proxy-authorization" for name, _ in request.header_items()):
            raise ValueError("外部服务不在受控HTTPS出口允许范围内") from None
        # 不采纳NO_PROXY；显式出口不能被通用环境悄悄绕过。
        if request._tunnel_host is None:
            request.set_proxy(self._authority, "http")
        elif request._tunnel_host != target.netloc or request.host != self._authority:
            raise ValueError("HTTPS出口连接状态不一致") from None
        return None


def controlled_https_proxy_handler():
    raw = os.getenv(_VARIABLE, "")
    if not raw:
        return ProxyHandler({})
    try:
        value = urlsplit(raw)
        address, port = ipaddress.ip_address(value.hostname or ""), value.port
        valid = (
            value.scheme == "http" and address.version == 4
            and any(address in network for network in _PRIVATE_NETWORKS)
            and port is not None and 1 <= port <= 65535
            and value.username is None and value.password is None
            and value.path in ("", "/") and "?" not in raw and "#" not in raw
            and all(33 <= ord(char) <= 126 for char in raw)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("受控HTTPS代理配置无效，请使用明确的私网地址和端口") from None
    return _ControlledHTTPSProxyHandler(f"{address}:{port}")
