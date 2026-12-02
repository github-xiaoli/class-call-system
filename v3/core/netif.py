"""网络小工具：本机 IP、回环判断、端口占用检查。

刻意不引入 zeroconf / mDNS：需求明确只走「IP 直连 + P2P 直连」。
"""
from __future__ import annotations

import socket


def lan_ips() -> list[str]:
    """返回本机可给其他设备用的 IPv4 地址（按「越像内网越前」排序）。"""
    ips: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    # 用一个 UDP「连接」问操作系统出口地址（不会真的发包）
    for probe in ("10.255.255.255", "192.168.255.255", "8.8.8.8"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((probe, 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.insert(0, ip)
        except OSError:
            continue
        finally:
            s.close()

    def score(ip: str) -> tuple:
        a, b = ip.split(".")[0], ip.split(".")[1]
        if ip.startswith("192.168."):
            return (0, ip)
        if ip.startswith("10."):
            return (1, ip)
        if a == "172" and 16 <= int(b) <= 31:
            return (2, ip)
        if ip.startswith("169.254."):
            return (9, ip)
        return (5, ip)

    return sorted(ips, key=score)


def is_loopback(addr: str | None) -> bool:
    if not addr:
        return False
    addr = addr.split("%")[0]
    return addr in ("127.0.0.1", "::1", "localhost") or addr.startswith("127.")


def is_lan(addr: str | None) -> bool:
    if not addr:
        return False
    addr = addr.split("%")[0]
    if is_loopback(addr):
        return True
    if addr.startswith(("10.", "192.168.", "169.254.")):
        return True
    if addr.startswith("172."):
        try:
            return 16 <= int(addr.split(".")[1]) <= 31
        except (IndexError, ValueError):
            return False
    return False


def port_free(port: int, host: str = "0.0.0.0") -> tuple[bool, str]:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, int(port)))
        return True, ""
    except OSError as e:
        return False, str(e)
    finally:
        s.close()
