"""Web ダッシュボードのアクセス元の判定。"""
import ipaddress


def is_loopback(ip: str | None) -> bool:
    """同じマシンからの接続なら True。解析できない値は False（拒否側に倒す）。"""
    try:
        addr = ipaddress.ip_address(ip or "")
    except ValueError:
        return False
    mapped = getattr(addr, "ipv4_mapped", None)   # ::ffff:127.0.0.1
    return (mapped or addr).is_loopback
