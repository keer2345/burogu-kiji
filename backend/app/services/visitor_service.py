"""访客记录与 IP 归属地解析。

设计要点：

- **落库与解析分离**：`record_visit` 只写一行（地理字段留空），IP 归属地由
  `enrich_visitor` 在后台补。第三方接口超时是 5s+3s 级别，放在请求路径里
  等于把每个新访客的页面加载拖慢数秒。
- **缓存有上限**：`_geo_cache` 是进程级 dict，无限增长就是内存泄漏。
- **UA / 路径先截断再入库**：列宽有限，超长直接 500。
"""

import logging
import re

import httpx
from fastapi import HTTPException
from sqlmodel import Session, col, func, select

from app.database import engine
from app.models.visitor import Visitor

logger = logging.getLogger(__name__)

# 内存缓存 IP 地理位置，避免重复请求。上限到顶就整体清空 ——
# 比维护 LRU 简单，且访客分布通常集中，清空后很快会重新填满。
_GEO_CACHE_MAX = 2000
_geo_cache: dict[str, dict] = {}

# 英文省份 → 中文 映射
_PROVINCE_MAP: dict[str, str] = {
    "beijing": "北京",
    "tianjin": "天津",
    "shanghai": "上海",
    "chongqing": "重庆",
    "hebei": "河北",
    "shanxi": "山西",
    "inner mongolia": "内蒙古",
    "liaoning": "辽宁",
    "jilin": "吉林",
    "heilongjiang": "黑龙江",
    "jiangsu": "江苏",
    "zhejiang": "浙江",
    "anhui": "安徽",
    "fujian": "福建",
    "jiangxi": "江西",
    "shandong": "山东",
    "henan": "河南",
    "hubei": "湖北",
    "hunan": "湖南",
    "guangdong": "广东",
    "guangxi": "广西",
    "hainan": "海南",
    "sichuan": "四川",
    "guizhou": "贵州",
    "yunnan": "云南",
    "tibet": "西藏",
    "shaanxi": "陕西",
    "gansu": "甘肃",
    "qinghai": "青海",
    "ningxia": "宁夏",
    "xinjiang": "新疆",
    "hong kong": "香港",
    "macau": "澳门",
    "taiwan": "台湾",
}

# 科技/云厂商 关键词映射
_VENDOR_MAP: dict[str, str] = {
    "alibaba": "阿里巴巴",
    "aliyun": "阿里云",
    "tencent": "腾讯",
    "tencent cloud": "腾讯云",
    "baidu": "百度",
    "baidu cloud": "百度云",
    "huawei": "华为",
    "huawei cloud": "华为云",
    "bytedance": "字节跳动",
    "volcengine": "火山引擎",
    "kuaishou": "快手",
    "meituan": "美团",
    "xiaomi": "小米",
    "jd.com": "京东",
    "netease": "网易",
    "kingsoft": "金山云",
    "qihoo 360": "奇虎360",
    "sina": "新浪",
    "sohu": "搜狐",
    "douban": "豆瓣",
    "amazon": "亚马逊",
    "aws": "亚马逊云",
    "microsoft": "微软",
    "azure": "微软云",
    "google": "谷歌",
    "google cloud": "谷歌云",
    "cloudflare": "Cloudflare",
    "oracle": "甲骨文",
    "ovh": "OVH",
    "digitalocean": "DigitalOcean",
    "hetzner": "Hetzner",
    "apple": "苹果",
}

# 长键优先，否则 "tencent cloud" 会先被 "tencent" 命中，只剩「腾讯」
_VENDOR_KEYS = sorted(_VENDOR_MAP, key=len, reverse=True)

# 用 asn 号判断运营商
_ASN_ORG_MAP: dict[str, str] = {
    "56041": "中国移动",
    "56042": "中国移动",
    "56043": "中国移动",
    "56044": "中国移动",
    "56045": "中国移动",
    "56046": "中国移动",
    "56047": "中国移动",
    "56048": "中国移动",
    "58453": "中国移动",
    "9808": "中国移动",
    "24400": "中国移动",
    "24444": "中国移动",
    "24445": "中国移动",
    "4808": "中国联通",
    "4837": "中国联通",
    "9929": "中国联通",
    "17816": "中国联通",
    "4134": "中国电信",
    "4809": "中国电信",
    "4812": "中国电信",
    "23724": "中国电信",
    "140061": "中国电信",
    "4538": "中国教育网",
    "45102": "阿里云",
    "37963": "阿里云",
    "45090": "阿里云",
    "45069": "腾讯云",
    "132203": "腾讯云",
    "136907": "华为云",
    "55967": "百度云",
    "137696": "火山引擎",
    "13335": "Cloudflare",
    "209242": "Cloudflare",
}

# 内网 / 回环：查了也没意义，直接跳过
_PRIVATE_PREFIXES = ("127.", "10.", "192.168.", "172.16.", "172.17.", "172.18.")


def _get_org_cn(org: str, asn: str) -> str:
    """智能识别运营商/组织名，返回中文"""
    if not org:
        return ""

    org_lower = org.lower().replace(",", "").replace(".", "").replace("&", "and")

    # ---- 提取省份 ----
    found_province = ""
    for eng, cn in _PROVINCE_MAP.items():
        if eng in org_lower:
            found_province = cn
            break

    # ---- 识别运营商大类 ----
    is_mobile = (
        "china mobile" in org_lower or "chinamobile" in org_lower or "cmcc" in org_lower
    )
    is_unicom = (
        "china unicom" in org_lower or "chinaunicom" in org_lower or "cucc" in org_lower
    )
    is_telecom = (
        "china telecom" in org_lower
        or "chinatelecom" in org_lower
        or "chinanet" in org_lower
        or "ctcc" in org_lower
    )
    is_cernet = (
        "cernet" in org_lower or "cernt" in org_lower or "china education" in org_lower
    )

    if is_mobile:
        return f"中国移动({found_province})" if found_province else "中国移动"
    if is_unicom:
        return f"中国联通({found_province})" if found_province else "中国联通"
    if is_telecom:
        return f"中国电信({found_province})" if found_province else "中国电信"
    if is_cernet:
        return "中国教育网"

    # ---- 通用模式识别 ----
    if "mobile" in org_lower or "移动" in org:
        return f"{found_province}移动" if found_province else "移动运营商"
    if "unicom" in org_lower or "united network" in org_lower or "uninet" in org_lower:
        return f"{found_province}联通" if found_province else "中国联通"
    if (
        "telecom" in org_lower
        or "chinanet" in org_lower
        or "telecommunications" in org_lower
    ):
        return f"{found_province}电信" if found_province else "中国电信"
    if "netcom" in org_lower or "cnc" in org_lower:
        return "中国网通"

    # ---- 有线电视 / 广电 ----
    if "cable" in org_lower:
        return f"{found_province}广电" if found_province else "有线电视网络"
    if "broadcast" in org_lower or "radio" in org_lower or "tv" in org_lower:
        return f"{found_province}广电" if found_province else "广电网络"

    # ---- 华数 ----
    if "huashu" in org_lower or "wasu" in org_lower:
        return "华数传媒"

    # ---- 互联交换 ----
    if "inter-exchange" in org_lower or "interexchange" in org_lower:
        return "互联交换网络"
    if "china networks" in org_lower:
        return "中国网络交换"

    # ---- 科技/云厂商（长键优先） ----
    for keyword in _VENDOR_KEYS:
        if keyword in org_lower:
            return _VENDOR_MAP[keyword]

    # ---- 从 asn 号反查 ----
    if asn:
        asn_num = re.sub(r"(?i)^as", "", asn.strip())
        if asn_num in _ASN_ORG_MAP:
            return _ASN_ORG_MAP[asn_num]

    # ---- 从 asn 文本匹配 ----
    if asn:
        asn_lower = asn.lower()
        if (
            "china mobile" in asn_lower
            or "chinamobile" in asn_lower
            or "cmcc" in asn_lower
        ):
            return "中国移动"
        if "china unicom" in asn_lower or "chinaunicom" in asn_lower:
            return "中国联通"
        if "china telecom" in asn_lower or "chinatelecom" in asn_lower:
            return "中国电信"

    return ""


def _parse_ua(ua: str) -> dict:
    """简单的 User-Agent 解析。

    顺序有讲究：Edge / Chrome 的 UA 里都含 `Safari/`，必须放在 Safari 之前判；
    Android / iPhone 都含 `Linux` / `Mac OS X`，同理。
    """
    browser = "Unknown"
    if "Edg/" in ua or "Edge/" in ua:
        browser = "Edge"
    elif "Chrome/" in ua or "CriOS/" in ua:
        browser = "Chrome"
    elif "Firefox/" in ua or "FxiOS/" in ua:
        browser = "Firefox"
    elif "Safari/" in ua:
        browser = "Safari"

    os_name = "Unknown"
    if "Windows" in ua:
        os_name = "Windows"
    elif "Android" in ua:
        os_name = "Android"
    elif "iPhone" in ua or "iPad" in ua:
        os_name = "iOS"
    elif "Mac OS X" in ua:
        os_name = "macOS"
    elif "Linux" in ua:
        os_name = "Linux"

    device = "手机" if any(k in ua for k in ("Mobi", "Android", "iPhone")) else "电脑"

    return {"browser": browser, "os": os_name, "device_type": device}


def _is_private_ip(ip: str) -> bool:
    return not ip or ip in ("::1", "localhost") or ip.startswith(_PRIVATE_PREFIXES)


def lookup_geo(ip: str) -> dict:
    """查询 IP 归属地（带进程内缓存）。

    第三方接口不可用 / 超时一律返回空 dict，绝不让它影响调用方：
    归属地只是展示信息，缺了不该导致接口失败。
    """
    if _is_private_ip(ip):
        return {}

    cached = _geo_cache.get(ip)
    if cached is not None:
        return cached

    result: dict = {}

    # uapis.cn（国内 API，IPv4/IPv6 支持好，返回中文）
    try:
        resp = httpx.get(
            "https://uapis.cn/api/v1/network/ipinfo",
            params={"ip": ip},
            timeout=5,
        )
        data = resp.json()
        if data.get("ip"):
            # region 格式："国家 省份 城市" 或 "国家"
            parts = str(data.get("region", "")).split()
            result = {
                "country": parts[0] if len(parts) >= 1 else "",
                "region": parts[1] if len(parts) >= 2 else "",
                "city": parts[2] if len(parts) >= 3 else "",
                "district": "",
                "org": data.get("isp", ""),
                "asn": data.get("asn", "") or data.get("as", "") or "",
                "is_mobile": False,
                "is_proxy": False,
                "is_hosting": False,
            }
    except Exception as exc:  # noqa: BLE001 - 第三方接口任何异常都只能忽略
        logger.debug("uapis 查询 %s 失败：%s", ip, exc)

    # 回退：ip-api.com（仅 IPv4）
    if not result and ":" not in ip:
        try:
            resp = httpx.get(
                f"http://ip-api.com/json/{ip}?lang=zh-CN&fields=66846719",
                timeout=3,
            )
            data = resp.json()
            if data.get("status") == "success":
                result = {
                    "city": data.get("city", ""),
                    "region": data.get("regionName", ""),
                    "country": data.get("country", ""),
                    "district": data.get("district", ""),
                    "org": data.get("org", "") or data.get("isp", ""),
                    "asn": data.get("as", "") or "",
                    "is_mobile": bool(data.get("mobile", False)),
                    "is_proxy": bool(data.get("proxy", False)),
                    "is_hosting": bool(data.get("hosting", False)),
                }
        except Exception as exc:  # noqa: BLE001
            logger.debug("ip-api 查询 %s 失败：%s", ip, exc)

    if result:
        if len(_geo_cache) >= _GEO_CACHE_MAX:
            _geo_cache.clear()
        _geo_cache[ip] = result
    return result


def record_visit(
    session: Session,
    ip: str,
    path: str = "",
    user_agent: str = "",
) -> Visitor:
    """记录一次访问（只落库，不做归属地解析）。

    归属地由 `enrich_visitor` 在后台补 —— 这里同步调外部接口会让每个新 IP
    的首屏都卡上几秒。字段先截断到列宽，超长会直接 500。
    """
    ua_info = _parse_ua(user_agent)
    visitor = Visitor(
        ip=(ip or "unknown")[:45],
        path=path[:500],
        # UA 是 TEXT 列，理论无上限；不截断等于允许一条请求塞进几 KB
        user_agent=user_agent[:512],
        city="",
        region="",
        country="",
        district="",
        org="",
        asn="",
        browser=ua_info["browser"],
        os=ua_info["os"],
        device_type=ua_info["device_type"],
    )
    session.add(visitor)
    session.commit()
    session.refresh(visitor)
    return visitor


def enrich_visitor(visitor_id: int) -> None:
    """后台补全归属地。

    用独立 session：请求级 session 在响应返回后就关闭了，后台任务不能复用。
    任何异常都吞掉并记 debug —— 这是一条锦上添花的补数据任务。
    """
    try:
        with Session(engine) as session:
            visitor = session.get(Visitor, visitor_id)
            if visitor is None:
                return
            geo = lookup_geo(visitor.ip)
            if not geo:
                return
            visitor.city = str(geo.get("city", ""))[:100]
            visitor.region = str(geo.get("region", ""))[:100]
            visitor.country = str(geo.get("country", ""))[:100]
            visitor.district = str(geo.get("district", ""))[:100]
            visitor.org = str(geo.get("org", ""))[:200]
            visitor.asn = str(geo.get("asn", ""))[:50]
            visitor.is_mobile = bool(geo.get("is_mobile", False))
            visitor.is_proxy = bool(geo.get("is_proxy", False))
            visitor.is_hosting = bool(geo.get("is_hosting", False))
            session.add(visitor)
            session.commit()
    except Exception as exc:  # noqa: BLE001
        logger.debug("补全访客 %s 归属地失败：%s", visitor_id, exc)


def get_recent_visitors(
    session: Session,
    page: int = 1,
    size: int = 20,
) -> list[dict]:
    """获取最近访客列表（含 IP，仅供管理端）"""
    q = (
        select(Visitor)
        .order_by(col(Visitor.created_at).desc(), col(Visitor.id).desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    rows = list(session.exec(q).all())
    return [
        {
            "id": v.id,
            "ip": v.ip,
            "path": v.path,
            "city": v.city,
            "region": v.region,
            "country": v.country,
            "district": v.district,
            "org": v.org,
            "org_cn": _get_org_cn(v.org, v.asn),
            "asn": v.asn,
            "is_mobile": v.is_mobile,
            "is_proxy": v.is_proxy,
            "is_hosting": v.is_hosting,
            "browser": v.browser,
            "os": v.os,
            "device_type": v.device_type,
            "created_at": v.created_at.isoformat() if v.created_at else "",
        }
        for v in rows
    ]


def get_visitor_count(session: Session) -> int:
    """总访客数。

    用 count(*) 而不是把全部行拉回 Python 再 len() —— 访客表是只增的，
    行数上万以后前者是毫秒级、后者是几十 MB 的内存。
    """
    return session.exec(select(func.count()).select_from(Visitor)).one()


def delete_visitor(session: Session, visitor_id: int) -> None:
    """删除单条访客记录"""
    visitor = session.get(Visitor, visitor_id)
    if visitor is None:
        raise HTTPException(status_code=404, detail="访客记录不存在")
    session.delete(visitor)
    session.commit()


def clear_visitors(session: Session) -> None:
    """清空所有访客记录"""
    from sqlmodel import delete

    session.exec(delete(Visitor))
    session.commit()
