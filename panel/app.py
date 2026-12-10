#!/usr/bin/env python3
"""上网管控 - 家长中文面板（200.5，标准库 only，无外部依赖）
底层：AdGuard Home（CT106 192.168.200.11）做域名屏蔽；
计时：adguard-time-limits（本机 127.0.0.1:8089）做按分钟断网。
本面板只做聚合操作，业务状态在 netguard（每设备一个档案）与 AdGuard。
v2.4：按设备限时（每台设备自己的每日上限，netguard 档案“小孩-<设备名>”），
可用时间段按周一到周日（全局一张周表）。
v2.5：每台设备自己的屏蔽清单（AdGuard 客户端也按设备拆，“小孩-<设备名>”，
新设备默认复制第一台设备的清单）；每周时间表按设备分；页面改成按设备一张卡。
v2.6：两层布局（上层每台设备一张薄卡只留常用操作，下层设备设置折叠收起清单
和周表）；POST 后重定向带锚点回到原设备/设置区，标签页状态随 query 参数恢复。
v2.7：布局收紧 —— 操作区固定三行网格、剩余时间做成指标块、周表每台设备一张小
表格（手机上单行不折行）、删 IP 移入设备设置、桌面端内容宽度放到 1120 双栏。
v2.8：管控清单扩到 4 组（视频/直播 12、游戏 26、应用市场 2、AI 助手 12，共 52 个 App），
新增自定义域名屏蔽（按设备填任意域名，不用改代码）；家长自己在 AdGuard 里写的规则
不再被面板覆盖。
v2.9：启动自检（依赖可达性 + 清单覆盖率打到 journal），并拿 AdGuard 的
/control/blocked_services/all 对账：当前版本不认识的 App 在面板上标出来、开关禁用，
“开启全部”跳过它们，点单个开关直接拒绝，免得家长以为已经管住了。
v2.9.1：修两个 bug —— 删自定义域名后 AdGuard 里的规则残留（面板规则改用标记块包起来，
并加了残留检测 + 一键清理）；快手/斗鱼/虎牙/4399 走自定义规则，不再被误判成
「AdGuard 不支持」而禁掉开关。
v2.10：客户端/计时档案名不再加「小孩-」前缀（= 设备名，任何设备都能管），老名字可在
页面上点一下迁移；新增「全局默认」清单（只当模板：新设备继承，可一键覆盖到全部设备）。
v2.10.1：修迁移 —— AdGuard 和 netguard 都不许两个客户端/档案共用同一 IP，
所以改名必须「先删旧的再建新的」，建失败按原样回滚；原实现是先加后删，必然 400。
v2.10.2：「最近记录」压成中文一行（时间 · 设备 · 事件 · 细节）、只显示最近 12 条，
并默认折叠，不再把 netguard 的整个 JSON 转储铺满页面。
v2.10.3：页脚只留「版本 · N 个 App」，拆分说明收进悬停提示；去掉常驻的
备用 DNS 警告（那是装好一次就解决的部署事项，写在 README 安全警告里）。
v2.10.4：页脚再瘦一档，只留「上网管控 vX.Y.Z」，数量与拆分全在悬停提示里。
v2.11：页头右侧从一个聚合徽章改成「每台设备一枚芯片」（颜色=能上网/已断网/未建档案，
点一下跳到那台设备的卡），设备多了也能一眼看出哪台被断、哪台还在上网。
仅限局域网访问，不对外暴露。
"""
import ipaddress
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "0.0.0.0"
VERSION = "2.11.0"
PORT = int(os.environ.get("PANEL_PORT", "8898"))
NETGUARD = os.environ.get("NETGUARD_URL", "http://127.0.0.1:8089")
ADGUARD = os.environ.get("ADGUARD_URL", "http://192.168.200.11:80")
# 客户端 / 计时档案名 = 设备名；不再默认加“小孩-”前缀（任何设备都能管）。
# 老部署想保持原样可设 KID_PROFILE=小孩；LEGACY_PREFIX 只用于把旧名字迁过来。
_PREFIX_ENV = (os.environ.get("KID_PROFILE") or "").strip()
PROFILE_PREFIX = (_PREFIX_ENV + "-") if _PREFIX_ENV else ""
LEGACY_PREFIX = "小孩-"
DEVICES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "devices.json")
WINDOW_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "window.json")
DOMAINS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "custom_domains.json")
DEFAULTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "defaults.json")
WINDOW_STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "window_state.json")

SHORT_VIDEO = ["tiktok", "bilibili", "youtube", "twitch", "xiaohongshu", "vimeo", "dailymotion",
               "iqiyi", "yy", "bigo_live", "weibo"]
GAMES = ["minecraft", "roblox", "steam", "epic_games", "origin", "battle_net", "playstation",
         "xboxlive", "nintendo", "activision_blizzard", "electronic_arts", "riot_games",
         "leagueoflegends", "valorant", "ubisoft", "rockstar_games", "gog", "discord",
         "blizzard_entertainment", "io_interactive", "shell_shockers", "wargaming",
         "warnerbrosgames"]
APPS = ["coolapk", "playstore"]
AIS = ["chatgpt", "deepseek", "qwen", "gemini", "claude", "copilot", "perplexity",
      "grok", "meta_ai", "manus", "dola", "questionai"]
GROUP_NAMES = {"video": "短视频/直播", "games": "游戏", "apps": "应用市场", "ai": "AI 助手"}
# 分组标签页上的短名字（手机上放得下 4 个）
GROUP_TABS = {"video": "视频/直播", "games": "游戏", "apps": "应用市场", "ai": "AI"}
GROUP_DESCS = {"video": "抖音、快手、B站、YouTube、爱奇艺、微博等",
               "games": "Minecraft、Roblox、Steam、暴雪、4399 等",
               "apps": "酷安、Google Play 等能装游戏的应用市场",
               "ai": "ChatGPT、DeepSeek、通义千问、Gemini 等"}
GROUP_IDS = {"video": SHORT_VIDEO + ["kuaishou"],
             "games": GAMES + ["douyu", "huya", "4399"],
             "apps": APPS,
             "ai": AIS}
GROUP_KEYS = ["video", "games", "apps", "ai"]
# 自定义规则类 App（AdGuard 没有对应服务，用 user_rules 实现），id -> 域名
CUSTOM_SERVICES = {
    "kuaishou": ["kuaishou.com", "kwai.com"],
    "douyu": ["douyu.com"],
    "huya": ["huya.com"],
    "4399": ["4399.com"],
}
# 面板自己写进 user_rules 的规则，用一对注释行圈起来。归属靠这对标记判断，
# 不靠“域名还在不在清单里”——否则删掉域名后，那条旧规则就会被当成家长手写的保留下来。
PANEL_RULES_BEGIN = "! kid-panel-managed begin"
PANEL_RULES_END = "! kid-panel-managed end"
# App id -> (中文名, 小字说明)，顺序即页面展示顺序
SERVICE_NAMES = {
    "tiktok": ("抖音 / TikTok", "tiktok"),
    "bilibili": ("哔哩哔哩", "bilibili"),
    "youtube": ("YouTube", "youtube"),
    "twitch": ("Twitch", "twitch"),
    "xiaohongshu": ("小红书", "xiaohongshu"),
    "vimeo": ("Vimeo", "vimeo"),
    "dailymotion": ("Dailymotion", "dailymotion"),
    "kuaishou": ("快手", "kuaishou.com · kwai.com（自定义规则）"),
    "minecraft": ("Minecraft", "minecraft"),
    "roblox": ("Roblox", "roblox"),
    "steam": ("Steam", "steam"),
    "epic_games": ("Epic Games", "epic_games"),
    "origin": ("Origin", "origin"),
    "battle_net": ("暴雪战网", "battle_net"),
    "playstation": ("PlayStation", "playstation"),
    "xboxlive": ("Xbox Live", "xboxlive"),
    "nintendo": ("任天堂", "nintendo"),
    "activision_blizzard": ("动视暴雪", "activision_blizzard"),
    "electronic_arts": ("EA", "electronic_arts"),
    "riot_games": ("拳头 Riot", "riot_games"),
    "leagueoflegends": ("英雄联盟", "leagueoflegends"),
    "valorant": ("无畏契约", "valorant"),
    "ubisoft": ("育碧", "ubisoft"),
    "rockstar_games": ("Rockstar", "rockstar_games"),
    "gog": ("GOG", "gog"),
    "discord": ("Discord", "discord"),
    "douyu": ("斗鱼", "douyu.com（自定义规则）"),
    "huya": ("虎牙", "huya.com（自定义规则）"),
    "4399": ("4399小游戏", "4399.com（自定义规则）"),
    "iqiyi": ("爱奇艺", "iqiyi.com"),
    "yy": ("YY 直播", "yy.com"),
    "bigo_live": ("BIGO LIVE", "bigo.tv"),
    "weibo": ("微博", "weibo.com"),
    "blizzard_entertainment": ("暴雪（国服）", "blizzard.cn"),
    "io_interactive": ("杀手 IOI", "hitman.com"),
    "shell_shockers": ("Shell Shockers", "网页射击小游戏"),
    "wargaming": ("坦克世界", "wargaming.net"),
    "warnerbrosgames": ("华纳游戏", "warnerbrosgames.com"),
    "coolapk": ("酷安", "coolapk.com"),
    "playstore": ("Google Play", "play.google.com"),
    "chatgpt": ("ChatGPT", "chatgpt.com"),
    "deepseek": ("DeepSeek", "deepseek.com"),
    "qwen": ("通义千问", "qwen.ai"),
    "gemini": ("Google Gemini", "gemini.google.com"),
    "claude": ("Claude", "claude.ai"),
    "copilot": ("Copilot", "copilot.microsoft.com"),
    "perplexity": ("Perplexity", "perplexity.ai"),
    "grok": ("Grok", "x.ai"),
    "meta_ai": ("Meta AI", "meta.ai"),
    "manus": ("Manus", "manus.im"),
    "dola": ("Cici（豆包海外版）", "cici.com"),
    "questionai": ("QuestionAI", "questionai.com"),
}
ALL_SERVICES = sum((GROUP_IDS[g] for g in GROUP_KEYS), [])

# netguard 的事件名 -> 中文；「最近记录」用它把日志压成一行，别满屏 key=value
EVENT_NAMES = {
    "grant": "加时间",
    "subtract": "扣时间",
    "paused": "断网（保留剩余）",
    "resumed": "恢复",
    "resume_clamped": "恢复（按剩余）",
    "manual_block": "手动断网",
    "unblock_unlimited": "恢复（不限时）",
    "time_expired": "时间用完",
    "daily_limit": "改每日上限",
    "profile_saved": "保存档案",
    "profile_deleted": "删除档案",
    "adguard_sync_ok": "同步 AdGuard",
    "service_start": "计时服务启动",
    "service_on": "服务开启",
    "scheduler_restart": "定时器重启",
    "blocked": "断网",
    "allowed": "放行",
}
# 页面上最多显示这么多条（更早的不显示，netguard 那边还留着全量日志）
EVENTS_SHOWN = 12


def fmt_event(e):
    """把一条 netguard 事件压成一行：时间 · 设备 · 事件 · 细节。"""
    if not isinstance(e, dict):
        return esc(e)
    when = ""
    try:
        when = time.strftime("%m-%d %H:%M", time.localtime(float(e.get("ts"))))
    except Exception:
        when = ""
    prof = str(e.get("profile") or "")
    for pre in (LEGACY_PREFIX, PROFILE_PREFIX):
        if pre and prof.startswith(pre):
            prof = prof[len(pre):]
            break
    kind = str(e.get("event") or "")
    kind = EVENT_NAMES.get(kind, kind)
    det = " ".join(str(e.get("detail") or "").split())
    if len(det) > 60:
        det = det[:60] + "…"
    bits = [b for b in (when, prof, kind, det) if b]
    return esc(" · ".join(bits)) if bits else esc("（空事件）")
# 局域网里已知的基础设施 IP，出现在发现列表时标注出来，免得家长误选
KNOWN_INFRA = {
    "192.168.200.1": "中兴路由",
    "192.168.200.2": "网关 VM105",
    "192.168.200.3": "200.3 服务器",
    "192.168.200.5": "200.5 本机",
    "192.168.200.7": "PVE 200.7",
    "192.168.200.10": "Home Assistant",
    "192.168.200.11": "AdGuard",
    "192.168.200.14": "Hermes",
    "192.168.200.6": "plMail",
}
try:
    _extra_infra = json.loads(os.environ.get("KID_KNOWN_INFRA", "{}") or "{}")
    if isinstance(_extra_infra, dict):
        KNOWN_INFRA.update({str(k): str(v) for k, v in _extra_infra.items()})
except Exception:
    pass
LAN_PREFIX = os.environ.get("LAN_PREFIX", "192.168.200.")

WEEK_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEK_NAMES = {"mon": "周一", "tue": "周二", "wed": "周三", "thu": "周四",
              "fri": "周五", "sat": "周六", "sun": "周日"}
DEFAULT_DAY = {"start": "07:00", "end": "21:30", "enabled": True}
DEFAULT_DAILY_LIMIT = 60


def _load_env():
    try:
        env = {}
        for line in open(os.environ.get("NETGUARD_ENV_PATH", "/etc/netguard/netguard.env")):
            if "=" in line:
                k, v = line.strip().split("=", 1)
                env[k] = v
        return env
    except Exception:
        return {}


ENV = _load_env()
AGH_AUTH = "Basic " + __import__("base64").b64encode(
    ((ENV.get("ADGUARD_USER") or "") + ":" + (ENV.get("ADGUARD_PASS") or "")).encode()).decode()


def http_json(method, base, path, body=None, auth=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = auth
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read().decode()
            return r.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode()[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def ng(method, path, body=None):
    return http_json(method, NETGUARD, path, body)


def agh(method, path, body=None):
    return http_json(method, ADGUARD, path, body, auth=AGH_AUTH)


# ---------------------------------------------------------------------------
# 自检：AdGuard 当前版本到底支持哪些 blocked_services。清单里的 App 若它不认识，
# 点开关不会生效，所以启动日志和页面上都要标出来。读不到就当作“未知”，不误标。
# ---------------------------------------------------------------------------
SVC_TTL = 600
SVC_CACHE = {"ids": None, "ts": 0.0, "note": ""}


def supported_services(force=False):
    """返回 AdGuard 支持的 service id 集合；接口不可用或返回空时返回 None。"""
    now = time.time()
    if not force and SVC_CACHE["ts"] and now - SVC_CACHE["ts"] < SVC_TTL:
        return SVC_CACHE["ids"]
    st, d = agh("GET", "/control/blocked_services/all")
    ids, note = None, "HTTP %s" % st
    if st == 200 and isinstance(d, dict):
        lst = d.get("blocked_services")
        if isinstance(lst, list):
            got = set()
            for x in lst:
                if isinstance(x, dict) and x.get("id"):
                    got.add(str(x["id"]))
            if got:
                ids, note = got, ""
    SVC_CACHE.update({"ids": ids, "ts": now, "note": note})
    return ids


def unsupported_services(sup=None):
    """清单里当前 AdGuard 不认识的 App；未知（拿不到列表）时返回空列表。
    快手/斗鱼/虎牙/4399 走自定义 user_rules，本来就不在 AdGuard 的服务列表里，不算缺。"""
    if sup is None:
        sup = supported_services()
    if sup is None:
        return []
    return [sid for sid in ALL_SERVICES if sid not in CUSTOM_SERVICES and sid not in sup]


# ---------------------------------------------------------------------------
# 设备：按名字算一台设备，一台设备可含多个 IP（如华为本有线+Wi-Fi 双 IP）。
# devices.json 新格式：[{"name": ..., "ips": [...], "daily_limit_min": 60}]
# 旧格式 {ip: name} 读到时自动按名字合并。
# ---------------------------------------------------------------------------
def load_devices():
    try:
        with open(DEVICES_FILE) as f:
            raw = json.load(f)
    except Exception:
        return []
    if isinstance(raw, dict):
        grouped = {}
        for ip, name in raw.items():
            name = str(name or "").strip() or "未命名"
            d = grouped.setdefault(name, {"name": name, "ips": [], "daily_limit_min": DEFAULT_DAILY_LIMIT})
            if ip not in d["ips"]:
                d["ips"].append(ip)
        return list(grouped.values())
    if isinstance(raw, list):
        out = []
        for d in raw:
            if not isinstance(d, dict) or not str(d.get("name") or "").strip():
                continue
            try:
                limit = int(d.get("daily_limit_min", DEFAULT_DAILY_LIMIT) or 0)
            except Exception:
                limit = DEFAULT_DAILY_LIMIT
            out.append({"name": str(d["name"]).strip(),
                        "ips": [str(x) for x in (d.get("ips") or [])],
                        "daily_limit_min": max(0, min(1440, limit))})
        return out
    return []


def save_devices(devices):
    with open(DEVICES_FILE, "w") as f:
        json.dump(devices, f, ensure_ascii=False, indent=2)


def all_device_ips(devices):
    seen = []
    for d in devices:
        for ip in d.get("ips") or []:
            if ip not in seen:
                seen.append(ip)
    return sorted(seen)


def find_device(devices, name):
    for d in devices:
        if d["name"] == name:
            return d
    return None


def find_device_by_ip(devices, ip):
    for d in devices:
        if ip in (d.get("ips") or []):
            return d
    return None


# ---------------------------------------------------------------------------
# 可用时间段：全局一张周表，7 天每天可不一样。
# window.json 新格式：{"mon": {"start","end","enabled"}, ..., "sun": {...}}
# 旧格式 {"start","end"} 读到时平铺到 7 天。
# enabled=false 表示当天全天不开放；start==end 表示全天开放；start>end 跨夜。
# ---------------------------------------------------------------------------
def _valid_hhmm(v, default):
    if isinstance(v, str) and re.match(r"^([01]\d|2[0-3]):[0-5]\d$", v):
        return v
    return default


def _norm_week(w):
    """把一周 7 天的 dict 规范化（缺的天补默认 07:00–21:30）。"""
    out = {}
    for k in WEEK_KEYS:
        d = w.get(k) if isinstance(w, dict) else None
        d = d if isinstance(d, dict) else {}
        out[k] = {"start": _valid_hhmm(d.get("start"), "07:00"),
                  "end": _valid_hhmm(d.get("end"), "21:30"),
                  "enabled": bool(d.get("enabled", True))}
    return out


def load_window():
    """每周时间表，按设备分：{"<设备名>": {"mon": {...}, ..., "sun": {...}}}。
    旧格式兼容：全局周表 {"mon": ...} 或 {"start","end"} 读到时平铺给每台设备。"""
    try:
        with open(WINDOW_FILE) as f:
            w = json.load(f)
    except Exception:
        return {}
    if not isinstance(w, dict):
        return {}
    if "mon" in w and isinstance(w.get("mon"), dict):
        return {"__global__": _norm_week(w)}
    if "start" in w:
        d = {"start": _valid_hhmm(w.get("start"), "07:00"),
             "end": _valid_hhmm(w.get("end"), "21:30"), "enabled": True}
        return {"__global__": {k: dict(d) for k in WEEK_KEYS}}
    out = {}
    for name, week in w.items():
        if isinstance(week, dict):
            out[str(name)] = _norm_week(week)
    return out


def save_window(all_weeks):
    with open(WINDOW_FILE, "w") as f:
        json.dump(all_weeks, f, ensure_ascii=False)


def week_for(all_weeks, dev_name, devices=None):
    """取一台设备的周表：按设备分的优先；只有全局旧格式时平铺给所有设备；都没有用默认。"""
    if isinstance(all_weeks, dict):
        if dev_name in all_weeks and isinstance(all_weeks[dev_name], dict):
            return _norm_week(all_weeks[dev_name])
        if "__global__" in all_weeks and isinstance(all_weeks["__global__"], dict):
            return _norm_week(all_weeks["__global__"])
    return {k: dict(DEFAULT_DAY) for k in WEEK_KEYS}


def _hhmm_to_min(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def today_key():
    return WEEK_KEYS[time.localtime().tm_wday]


def in_window(win, now_min=None, wday=None):
    if wday is None:
        wday = time.localtime().tm_wday
    day = win.get(WEEK_KEYS[wday]) or dict(DEFAULT_DAY)
    if not day.get("enabled", True):
        return False
    s, e = _hhmm_to_min(day["start"]), _hhmm_to_min(day["end"])
    if s == e:
        return True
    if now_min is None:
        lt = time.localtime()
        now_min = lt.tm_hour * 60 + lt.tm_min
    if s < e:
        return s <= now_min < e
    return now_min >= s or now_min < e


def load_window_state():
    try:
        with open(WINDOW_STATE_FILE) as f:
            st = json.load(f)
    except Exception:
        return {"window_blocked": {}}
    wb = st.get("window_blocked")
    if isinstance(wb, bool):
        # 旧格式：单个布尔值，迁移为空（下一轮检查会按实际状态重建）
        return {"window_blocked": {}}
    if not isinstance(wb, dict):
        return {"window_blocked": {}}
    return {"window_blocked": {str(k): bool(v) for k, v in wb.items()}}


def save_window_state(st):
    try:
        with open(WINDOW_STATE_FILE, "w") as f:
            json.dump(st, f)
    except Exception:
        pass


def set_window_blocked(profile_name, blocked):
    st = load_window_state()
    st["window_blocked"][profile_name] = bool(blocked)
    save_window_state(st)


def window_check_once():
    """每分钟跑一次：按每台设备自己的周表，窗口外逐台暂停（保留剩余时间），
    回窗口内只恢复我们暂停的。家长手动点的断网会清掉该台的 window_blocked 标记，
    不会被线程自动恢复。"""
    try:
        devices = load_devices()
        all_weeks = load_window()
    except Exception:
        return
    st = load_window_state()
    wb = st.get("window_blocked") or {}
    try:
        profiles = get_device_profiles()
    except Exception:
        return
    pmap = {p["name"]: p for p in profiles}
    changed = False
    for d in devices:
        pname = profile_name(d["name"])
        p = pmap.get(pname)
        if p is None:
            continue
        now_ok = in_window(week_for(all_weeks, d["name"]))
        status = p.get("status")
        if not now_ok:
            if status == "allowed":
                code, _ = ng("POST", "/profiles/" + urllib.parse.quote(pname) + "/pause")
                if code == 200:
                    wb[pname] = True
                    changed = True
        elif wb.get(pname):
            if status == "blocked":
                code, _ = ng("POST", "/profiles/" + urllib.parse.quote(pname) + "/resume")
                if code == 200:
                    wb[pname] = False
                    changed = True
            elif status == "allowed":
                wb[pname] = False
                changed = True
    if changed:
        st["window_blocked"] = wb
        save_window_state(st)


def window_check_loop():
    while True:
        try:
            window_check_once()
        except Exception:
            pass
        time.sleep(60)


def esc(s):
    """转义 HTML 文本与属性值（页面里属性用单引号，所以单引号也要转）。"""
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def fmt_min(v):
    """分钟数显示：整数不带小数点，其余留 1 位（12.0 → 12，23.5 → 23.5）。"""
    try:
        f = float(v)
    except Exception:
        return esc(v)
    if abs(f - round(f)) < 0.05:
        return "%d" % round(f)
    return "%.1f" % f


# ---------------------------------------------------------------------------
# netguard 档案：每台设备一个，档案名 = "小孩-" + 设备名。
# ---------------------------------------------------------------------------
def profile_name(dev_name):
    return PROFILE_PREFIX + dev_name


def get_profiles():
    st, d = ng("GET", "/profiles")
    if st != 200:
        raise RuntimeError("读计时档案失败: %s %s" % (st, d))
    return d if isinstance(d, list) else []


def get_device_profiles():
    return [p for p in get_profiles()
            if p.get("kind") == "device" and (p.get("name") or "").startswith(PROFILE_PREFIX)]


def get_device_profile(dev_name):
    for p in get_device_profiles():
        if p.get("name") == profile_name(dev_name):
            return p
    return None

def get_clients():
    st, d = agh("GET", "/control/clients")
    if st != 200:
        raise RuntimeError("读 AdGuard 客户端失败: %s %s" % (st, d))
    return d.get("clients") or []


def client_name(dev_name):
    """AdGuard 客户端名与 netguard 档案名一致：小孩-<设备名>。"""
    return PROFILE_PREFIX + dev_name


def get_device_client(dev_name, clients=None):
    """取一台设备的 AdGuard 客户端；没有按设备拆的旧数据时回退到全局“小孩”客户端。"""
    if clients is None:
        clients = get_clients()
    for c in clients:
        if c.get("name") == client_name(dev_name):
            return c
    for c in clients:
        if c.get("name") == "小孩":
            return c
    return None


def get_device_blocked(dev_name, clients=None):
    """一台设备的屏蔽服务列表（AdGuard 服务类），回读自其实时客户端。"""
    c = get_device_client(dev_name, clients)
    if c is None:
        raise RuntimeError("AdGuard 客户端“%s”不存在" % client_name(dev_name))
    return set(c.get("blocked_services") or [])


def parse_custom_enabled_by_device(rules, devices):
    """从 user_rules 里按设备读出已屏蔽的自定义类 App。
    返回 {设备名: set(...)}；$client 里的 IP 属于哪台设备就归哪台。"""
    out = {d["name"]: set() for d in devices}
    ip_owner = {}
    for d in devices:
        for ip in d.get("ips") or []:
            ip_owner[ip] = d["name"]
    for r in rules or []:
        m = re.match(r"\|\|([a-z0-9.-]+)\^\$client=(.+)$", r)
        if not m:
            continue
        owner = None
        for ip in m.group(2).split("|"):
            if ip in ip_owner:
                owner = ip_owner[ip]
                break
        if owner is None:
            continue
        for sid, doms in CUSTOM_SERVICES.items():
            if m.group(1) in doms:
                out[owner].add(sid)
    return out


def build_all_custom_rules(devices, custom_map, domains_map=None):
    """按设备生成全部自定义 user_rules（不含 netguard 托管行），设备顺序即列表顺序。
    App 规则（快手/斗鱼等）在前，家长自己加的自定义域名在后；整体套一对标记注释，
    下次重建时按标记整块替换，删掉的域名不会留下孤儿规则。"""
    if domains_map is None:
        domains_map = load_custom_domains()
    rules = []
    for d in devices:
        ips = d.get("ips") or []
        rules += build_custom_rules(ips, custom_map.get(d["name"], set()))
        rules += build_domain_rules(ips, domains_map.get(d["name"], []))
    if not rules:
        return []
    return [PANEL_RULES_BEGIN] + rules + [PANEL_RULES_END]


def _new_client_from(template, dev_name, ips, blocked):
    """按模板（旧全局“小孩”客户端）建一台设备的客户端对象：照搬 SafeSearch、
    家长控制、安全浏览、标签等设置，只改名字、IP 和屏蔽服务。"""
    c = dict(template or {})
    c["name"] = client_name(dev_name)
    c["ids"] = list(ips)
    c["blocked_services"] = sorted(blocked)
    c.setdefault("tags", ["user_child"])
    c.setdefault("filtering_enabled", True)
    c.setdefault("parental_enabled", True)
    c.setdefault("safebrowsing_enabled", True)
    c.setdefault("use_global_settings", False)
    c.setdefault("use_global_blocked_services", False)
    c.setdefault("upstreams", [])
    ss = c.get("safe_search")
    if not isinstance(ss, dict) or not ss.get("enabled"):
        c["safe_search"] = {"enabled": True, "bing": True, "duckduckgo": True,
                            "ecosia": True, "google": True, "pixabay": True,
                            "yandex": True, "youtube": True}
    return c


def create_device_client(dev, blocked, template=None):
    """新建一台设备的 AdGuard 客户端（add 接口）。已存在时返回现有客户端。"""
    clients = get_clients()
    for c in clients:
        if c.get("name") == client_name(dev["name"]):
            return c
    if template is None:
        for c in clients:
            if c.get("name") == "小孩":
                template = c
                break
    data = _new_client_from(template, dev["name"], dev.get("ips") or [], blocked)
    st, d = agh("POST", "/control/clients/add", data)
    if st != 200:
        raise RuntimeError("新建 AdGuard 客户端失败: %s %s" % (st, d))
    return data


def delete_device_client(dev_name):
    st, d = agh("POST", "/control/clients/delete", {"name": client_name(dev_name)})
    if st not in (200, 404):
        raise RuntimeError("删除 AdGuard 客户端失败: %s %s" % (st, d))
    return d


def apply_device_blocklist(devices, dev_name, blocked, custom, clients=None, rules=None):
    """同时更新一台设备的 AdGuard 客户端 blocked_services 与全量自定义规则。
    自定义规则是全量重写的（各设备的 $client 列表都在里面），所以要带上其他设备
    的现有自定义状态；客户端更新失败不写规则，规则更新失败回滚客户端。"""
    if clients is None:
        clients = get_clients()
    if rules is None:
        rules = get_user_rules()
    custom_map = parse_custom_enabled_by_device(rules, devices)
    custom_map[dev_name] = set(custom)
    target = None
    for c in clients:
        if c.get("name") == client_name(dev_name):
            target = c
            break
    if target is None:
        raise RuntimeError("AdGuard 客户端“%s”不存在" % client_name(dev_name))
    old_blocked = list(target.get("blocked_services") or [])
    target["blocked_services"] = sorted(blocked)
    st, d = agh("POST", "/control/clients/update", {"name": client_name(dev_name), "data": target})
    if st != 200:
        raise RuntimeError("更新 AdGuard 客户端失败: %s %s" % (st, d))
    try:
        kept, _ours = split_rules(rules)
        new_rules = build_all_custom_rules(devices, custom_map) + kept
        st, d = agh("POST", "/control/filtering/set_rules", {"rules": new_rules})
        if st != 200:
            raise RuntimeError("更新自定义规则失败: %s %s" % (st, d))
    except Exception:
        target["blocked_services"] = old_blocked
        agh("POST", "/control/clients/update", {"name": client_name(dev_name), "data": target})
        raise


def sync_device_client_ips(dev, clients=None):
    """一台设备加/删 IP 后，同步它的 AdGuard 客户端 ids 与自定义规则里的 $client 列表。"""
    if clients is None:
        clients = get_clients()
    target = None
    for c in clients:
        if c.get("name") == client_name(dev["name"]):
            target = c
            break
    if target is None:
        raise RuntimeError("AdGuard 客户端“%s”不存在" % client_name(dev["name"]))
    devices = load_devices()
    rules = get_user_rules()
    custom_map = parse_custom_enabled_by_device(rules, devices)
    old_ids = list(target.get("ids") or [])
    target["ids"] = list(dev.get("ips") or [])
    st, d = agh("POST", "/control/clients/update", {"name": client_name(dev["name"]), "data": target})
    if st != 200:
        raise RuntimeError("更新 AdGuard 客户端失败: %s %s" % (st, d))
    try:
        kept, _ours = split_rules(rules)
        new_rules = build_all_custom_rules(devices, custom_map) + kept
        st, d = agh("POST", "/control/filtering/set_rules", {"rules": new_rules})
        if st != 200:
            raise RuntimeError("更新自定义规则失败: %s %s" % (st, d))
    except Exception:
        target["ids"] = old_ids
        agh("POST", "/control/clients/update", {"name": client_name(dev["name"]), "data": target})
        raise


def get_user_rules():
    st, d = agh("GET", "/control/filtering/status")
    if st != 200:
        raise RuntimeError("读自定义规则失败: %s %s" % (st, d))
    return d.get("user_rules") or []


def load_custom_domains():
    """家长自己加的自定义域名：{设备名: [域名, ...]}。"""
    try:
        with open(DOMAINS_FILE) as f:
            raw = json.load(f)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for name, doms in raw.items():
        if not isinstance(doms, list):
            continue
        keep = []
        for x in doms:
            v = _valid_domain(str(x))
            if v and v not in keep:
                keep.append(v)
        if keep:
            out[str(name)] = keep
    return out


def save_custom_domains(m):
    with open(DOMAINS_FILE, "w") as f:
        json.dump(m, f, ensure_ascii=False, indent=2)



# ---------------------------------------------------------------------------
# 全局默认清单：只决定「新设备继承什么」和「一键覆盖到全部设备」，不影响现有设备。
# {"services": [AdGuard 服务 id], "apps": [自定义规则 App id], "domains": [域名]}
# ---------------------------------------------------------------------------
DEFAULT_KEY = "__default__"


def load_defaults():
    try:
        with open(DEFAULTS_FILE) as f:
            raw = json.load(f)
    except Exception:
        raw = {}
    out = {"services": [], "apps": [], "domains": []}
    if not isinstance(raw, dict):
        return out
    for k in ("services", "apps"):
        for x in raw.get(k) or []:
            x = str(x)
            if x in ALL_SERVICES and x not in out[k]:
                out[k].append(x)
    for x in raw.get("domains") or []:
        v = _valid_domain(str(x))
        if v and v not in out["domains"]:
            out["domains"].append(v)
    return out


def save_defaults(st):
    with open(DEFAULTS_FILE, "w") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)


def defaults_enabled():
    st = load_defaults()
    return set(st["services"]) | set(st["apps"])


def defaults_summary(st=None):
    if st is None:
        st = load_defaults()
    n = len(set(st["services"]) | set(st["apps"]))
    return ("已禁 %d/%d" % (n, len(ALL_SERVICES))
            + (" · 域名 %d" % len(st["domains"]) if st["domains"] else ""))

def _valid_domain(raw):
    """把家长输入的网址 / 域名规范成纯域名；不合法返回 None。"""
    d = (raw or "").strip().lower()
    d = re.sub(r"^[a-z][a-z0-9+.-]*://", "", d)
    d = d.split("/")[0].split("?")[0].split(":")[0].strip(".")
    if d.startswith("*."):
        d = d[2:]
    if not 4 <= len(d) <= 100:
        return None
    if not re.match(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$", d):
        return None
    return d


def build_domain_rules(ips, domains):
    """按自定义域名生成 user_rules（整站拦，含子域名）。"""
    return ["||%s^$client=%s" % (d, "|".join(ips)) for d in domains or []]


def _our_domain_set(domains_map=None):
    s = set()
    for doms in CUSTOM_SERVICES.values():
        s.update(doms)
    if domains_map is None:
        domains_map = load_custom_domains()
    for doms in domains_map.values():
        s.update(doms)
    return s


def split_rules(rules, domains_map=None):
    """拆成 kept（原样保留）与 ours（面板生成、每次重建）。
    归属判断：优先看标记块（当前版本写出的规则）；没有标记的旧规则退回“域名在清单里”
    的判据，兼容升级前写下的规则。netguard 托管的两行和家长自己写的规则都留在 kept 里。"""
    our_domains = _our_domain_set(domains_map)
    kept, ours = [], []
    i = 0
    while i < len(rules):
        r = rules[i]
        # 面板标记块：整块都算我们的，下次重建时整体替换
        if r == PANEL_RULES_BEGIN:
            ours.append(r)
            i += 1
            while i < len(rules) and rules[i] != PANEL_RULES_END:
                ours.append(rules[i])
                i += 1
            if i < len(rules):
                ours.append(rules[i])
                i += 1
            continue
        if r.startswith("! netguard-managed"):
            kept.append(r)
            if i + 1 < len(rules):
                kept.append(rules[i + 1])
                i += 2
                continue
            i += 1
            continue
        if r.startswith("/.*/$client="):
            kept.append(r)
            i += 1
            continue
        m = re.match(r"^\|\|([a-z0-9.-]+)\^\$client=", r)
        if m and m.group(1) in our_domains:
            ours.append(r)
            i += 1
            continue
        kept.append(r)
        i += 1
    return kept, ours


def find_orphan_rules(devices, domains_map=None, rules=None):
    """找残留：面板写过、但域名已经从清单里删掉的自定义规则。
    判据（三条同时成立才算）：域名不在自定义 App 的域名里、不在当前域名清单里、
    $client 恰好等于某台设备的完整 IP 列表——这种形状只有面板会写。"""
    if domains_map is None:
        domains_map = load_custom_domains()
    if rules is None:
        rules = get_user_rules()
    known = _our_domain_set(domains_map)
    ip_sets = set()
    for d in devices:
        ips = sorted(str(x) for x in (d.get("ips") or []))
        if ips:
            ip_sets.add(tuple(ips))
    out = []
    for r in rules or []:
        m = re.match(r"^\|\|([a-z0-9.-]+)\^\$client=([0-9.|]+)$", r)
        if not m:
            continue
        if m.group(1) in known:
            continue
        if tuple(sorted(m.group(2).split("|"))) in ip_sets:
            out.append(r)
    return out


def drop_rules(targets):
    """从 AdGuard 的 user_rules 里精确删掉这些规则字符串，其余原样保留。返回删掉的条数。"""
    targets = set(targets or ())
    if not targets:
        return 0
    rules = get_user_rules()
    new_rules = [r for r in rules if r not in targets]
    if len(new_rules) == len(rules):
        return 0
    st, d = agh("POST", "/control/filtering/set_rules", {"rules": new_rules})
    if st != 200:
        raise RuntimeError("更新自定义规则失败: %s %s" % (st, d))
    return len(rules) - len(new_rules)


def parse_custom_enabled(rules):
    """从 user_rules 里读出当前已屏蔽的自定义类 App（kuaishou/douyu/huya/4399）。"""
    out = set()
    for r in rules or []:
        m = re.match(r"\|\|([a-z0-9.-]+)\^", r)
        if not m:
            continue
        for sid, doms in CUSTOM_SERVICES.items():
            if m.group(1) in doms:
                out.add(sid)
    return out


def build_custom_rules(ips, enabled_custom):
    """按单个自定义 App 生成 user_rules（不含 netguard 托管行）。"""
    rules = []
    for sid in ("kuaishou", "douyu", "huya", "4399"):
        if sid in enabled_custom:
            for dom in CUSTOM_SERVICES[sid]:
                rules.append("||%s^$client=%s" % (dom, "|".join(ips)))
    return rules


def enabled_groups(blocked_services):
    s = set(blocked_services or [])
    out = set()
    for g, ids in GROUP_IDS.items():
        if any(i in s for i in ids):
            out.add(g)
    return out


def discover_ips():
    """发现局域网 IP 候选，按最近出现顺序返回（AdGuard 查询日志最新在前，其次邻居表）。
    返回 [{ip, mac}]，任一来源失败都只返回另一来源，不抛错。"""
    found = {}

    def add(ip, mac=""):
        if LAN_PREFIX and not ip.startswith(LAN_PREFIX):
            return
        try:
            ipaddress.IPv4Address(ip)
        except Exception:
            return
        cur = found.setdefault(ip, {"ip": ip, "mac": ""})
        if mac and not cur["mac"]:
            cur["mac"] = mac

    try:
        st, d = agh("GET", "/control/querylog?limit=500")
        if st == 200:
            for e in d.get("data") or []:
                if e.get("client"):
                    add(str(e["client"]))
    except Exception:
        pass
    try:
        out = subprocess.run(["ip", "neigh", "show"], capture_output=True,
                             text=True, timeout=10).stdout
        for line in out.splitlines():
            m = re.match(r"(\d+\.\d+\.\d+\.\d+)\s+dev\s+\S+\s+lladdr\s+([0-9a-f:]+)\s+(\S+)", line)
            if m and m.group(3).upper() != "FAILED":
                add(m.group(1), m.group(2))
    except Exception:
        pass
    try:
        st, d = agh("GET", "/control/clients")
        if st == 200:
            for c in d.get("clients") or []:
                for ip in c.get("ids") or []:
                    add(str(ip))
    except Exception:
        pass
    return list(found.values())


def update_netguard_profile(device):
    """新建或更新一台设备的计时档案；已有档案的时间状态（剩余/已用）原样保留。"""
    st, d = ng("POST", "/profiles", {"name": profile_name(device["name"]), "kind": "device",
                                     "ips": list(device.get("ips") or []),
                                     "daily_limit_min": device.get("daily_limit_min", DEFAULT_DAILY_LIMIT)})
    if st != 200:
        raise RuntimeError("更新计时档案失败: %s %s" % (st, d))
    return d


def delete_netguard_profile(dev_name):
    st, d = ng("DELETE", "/profiles/" + urllib.parse.quote(profile_name(dev_name)))
    if st not in (200, 404):
        raise RuntimeError("删除计时档案失败: %s %s" % (st, d))
    return d


# ---------------------------------------------------------------------------
# 旧命名迁移：v2.10 起前缀默认是空的（客户端/档案名 = 设备名），
# 老部署里还叫「小孩-<设备>」的客户端和档案可以一键改名过来。
# ---------------------------------------------------------------------------
def legacy_entries(devices, clients, profiles):
    """还没迁移的设备名列表（老前缀的客户端或档案仍在）。"""
    cn = {c.get("name") for c in clients or []}
    pn = {p.get("name") for p in profiles or []}
    out = []
    for d in devices:
        old = LEGACY_PREFIX + d["name"]
        if old in (client_name(d["name"]), profile_name(d["name"])):
            continue
        if old in cn or old in pn:
            out.append(d["name"])
    return out


def migrate_legacy_names(devices):
    """把 小孩-xxx 的 AdGuard 客户端、netguard 档案改名成 xxx；返回做了哪些事。

    AdGuard 和 netguard 都不允许两个客户端/档案用同一组 IP（AdGuard 报
    "another client ... uses the same IP"，netguard 报 409 IpInUseError），
    所以只能「先删旧的、再建新的」；建失败就把旧的按原样加回去，保证要么全成、
    要么什么都没变。"""
    moved = []
    clients = get_clients()
    profiles = get_device_profiles()
    cn = {c.get("name") for c in clients}
    pn = {p.get("name") for p in profiles}

    for d in devices:
        old_c, new_c = LEGACY_PREFIX + d["name"], client_name(d["name"])
        if old_c != new_c and old_c in cn and new_c not in cn:
            src = next(c for c in clients if c.get("name") == old_c)
            backup = json.loads(json.dumps(src))
            data = dict(backup)
            data["name"] = new_c
            st, r = agh("POST", "/control/clients/delete", {"name": old_c})
            if st not in (200, 404):
                raise RuntimeError("删除旧客户端 %s 失败，未做改动: %s %s" % (old_c, st, r))
            st, r = agh("POST", "/control/clients/add", data)
            if st != 200:
                agh("POST", "/control/clients/add", backup)
                raise RuntimeError("新名字 %s 建客户端失败，已把旧客户端加回去: %s %s"
                                   % (new_c, st, r))
            moved.append("客户端 " + d["name"])

        old_p, new_p = LEGACY_PREFIX + d["name"], profile_name(d["name"])
        if old_p == new_p or old_p not in pn or new_p in pn:
            continue
        src = next(p for p in profiles if p.get("name") == old_p)
        rem = float(src.get("remaining_grant_min") or 0)
        limit = src.get("daily_limit_min", d.get("daily_limit_min", DEFAULT_DAILY_LIMIT))
        ips = list(d.get("ips") or [])
        st, r = ng("DELETE", "/profiles/" + urllib.parse.quote(old_p))
        if st not in (200, 404):
            raise RuntimeError("删除旧计时档案 %s 失败，未做改动: %s %s" % (old_p, st, r))
        try:
            update_netguard_profile({"name": d["name"], "ips": ips, "daily_limit_min": limit})
            if rem > 0:
                ng("POST", "/profiles/" + urllib.parse.quote(new_p) + "/grant",
                   {"minutes": int(round(rem))})
        except Exception as e:
            try:
                ng("DELETE", "/profiles/" + urllib.parse.quote(new_p))
            except Exception:
                pass
            try:
                update_netguard_profile({"name": old_p, "ips": ips, "daily_limit_min": limit})
                if rem > 0:
                    ng("POST", "/profiles/" + urllib.parse.quote(old_p) + "/grant",
                       {"minutes": int(round(rem))})
            except Exception:
                pass
            raise RuntimeError("新建计时档案 %s 失败，已尽量退回旧档案: %s" % (new_p, e))
        moved.append("计时档案 " + d["name"] + "（剩余 %g 分钟已带过来）" % rem)
    return moved


CSS = """
*,*::before,*::after{box-sizing:border-box}
:root{--bg:#eef1f6;--card:#ffffff;--ink:#111827;--ink-2:#374151;--muted:#6b7280;--line:#e5e7eb;
--accent:#2563eb;--green:#16a34a;--green-bg:#dcfce7;--red:#dc2626;--red-bg:#fee2e2;
--amber-bg:#fef3c7;--amber-ink:#92400e;
--radius:18px;--radius-sm:12px;--btn:46px;
--shadow:0 1px 3px rgba(16,24,40,.06),0 8px 24px rgba(16,24,40,.06)}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.5 -apple-system,'PingFang SC','Microsoft YaHei',sans-serif}
.wrap{max-width:1120px;margin:0 auto;padding:18px 16px 40px}
header.top{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;
flex-wrap:wrap;margin:2px 2px 16px}
header.top>.hd-main{flex:1 1 auto;min-width:0}
h1{font-size:23px;margin:0;letter-spacing:.4px}
.sub{color:var(--muted);font-size:13px;margin:5px 0 0;line-height:1.55}
/* 页头设备芯片（v2.11）：一台设备一枚，颜色=状态，点一下跳到它的薄卡 */
.dev-chips{display:flex;flex-wrap:wrap;gap:6px;justify-content:flex-end;
flex:0 1 auto;max-width:100%}
@media(min-width:640px){.dev-chips{max-width:62%}}
@media(max-width:639px){.dev-chips{justify-content:flex-start}}
.chip{display:inline-flex;align-items:center;gap:6px;max-width:11em;padding:6px 11px;
border-radius:999px;font-size:13px;font-weight:700;text-decoration:none;
white-space:nowrap;transition:filter .15s}
.chip>span:last-child{overflow:hidden;text-overflow:ellipsis;min-width:0;flex:0 1 auto}
.chip .cd{width:7px;height:7px;border-radius:50%;background:currentColor;flex:none}
.chip.ok{background:var(--green-bg);color:#15803d}
.chip.bad{background:var(--red-bg);color:#b91c1c}
.chip.none{background:#f3f4f6;color:#4b5563}
.chip:hover{filter:brightness(.95)}
.chip:focus-visible{outline:2px solid var(--accent);outline-offset:2px}

/* 网格：手机单列，宽屏按内容分栏 */
.grid{display:grid;grid-template-columns:1fr;gap:16px;margin-top:16px}
@media(min-width:760px){.grid{grid-template-columns:1fr 1fr}}
.dev-grid{margin-top:4px}
@media(min-width:1000px){.dev-grid{grid-template-columns:1fr 1fr}}

.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:18px;box-shadow:var(--shadow);min-width:0}
.card h2{font-size:17px;margin:0 0 2px}
.small{color:var(--muted);font-size:13px;line-height:1.7;margin-top:10px}

/* 设备薄卡：状态 + 剩余 + 操作 */
.dev-card{padding:16px 18px 14px}
.dev-top{display:flex;align-items:flex-start;justify-content:space-between;gap:10px}
.dev-main{min-width:0}
.dev-title{font-size:18px;font-weight:800;line-height:1.3;word-break:break-word}
.dev-ips{font-size:12px;color:var(--muted);margin-top:3px;
font-family:ui-monospace,SFMono-Regular,Menlo,monospace;word-break:break-all}
.hd-badge{font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;
white-space:nowrap;flex:none;margin-top:2px}
.hd-badge.ok{background:var(--green-bg);color:#15803d}
.hd-badge.bad{background:var(--red-bg);color:#b91c1c}
.hd-badge.none{background:#f3f4f6;color:#4b5563}
.metric{background:#f8fafc;border:1px solid var(--line);border-radius:var(--radius-sm);
padding:12px 14px;margin-top:12px}
.metric-line{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.m-label{font-size:13px;color:var(--muted)}
.m-big{font-size:26px;font-weight:800;line-height:1;letter-spacing:-.5px;
font-variant-numeric:tabular-nums}
.m-sub{font-size:13px;color:var(--muted)}
.prog{height:9px;border-radius:999px;background:#e5e7eb;margin-top:10px;overflow:hidden}
.prog>i{display:block;height:100%;border-radius:999px;background:var(--green);
transition:width .3s ease}
.prog.bad>i{background:var(--red)}
.metric-foot{font-size:12px;color:var(--muted);margin-top:9px;line-height:1.5}

/* 操作区：12 栏网格 —— 第一行 3 个加时、第二行自定义、第三行 3 个控制 */
.acts{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:8px;margin-top:12px}
.acts form{display:flex;grid-column:span 4;min-width:0}
.acts form.custom{grid-column:span 12;align-items:center;gap:8px;
background:#f8fafc;border:1px solid var(--line);border-radius:var(--radius-sm);padding:4px}
.acts .btn{flex:1;min-width:0}
.acts .custom input{width:78px;flex:none;min-height:38px;padding:6px 8px;text-align:center}
.acts .custom span{font-size:13px;color:var(--muted);white-space:nowrap}
.acts .custom .btn{flex:0 0 112px}

.btn{min-height:var(--btn);border-radius:var(--radius-sm);border:1px solid #d1d5db;background:#fff;
font-size:16px;font-weight:700;color:var(--ink);padding:8px 6px;white-space:nowrap;
font-family:inherit;cursor:pointer;transition:background .15s,border-color .15s}
.btn:hover{border-color:#9ca3af}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.primary:hover{background:#1d4ed8;border-color:#1d4ed8}
.btn.danger{background:var(--red);border-color:var(--red);color:#fff}
.btn.danger:hover{background:#b91c1c;border-color:#b91c1c}
.btn.ghost{background:#fff;color:#15803d;border-color:#86efac}
.btn.ghost:hover{background:#f0fdf4;border-color:#4ade80}
.btn-sm{min-height:34px;padding:6px 12px;border-radius:10px;border:1px solid #d1d5db;
background:#fff;font-size:14px;color:var(--ink-2);font-family:inherit;cursor:pointer}
.btn-sm:hover{border-color:#9ca3af}

.limit-row{display:flex;align-items:center;justify-content:space-between;gap:10px;
margin-top:12px;padding-top:12px;border-top:1px solid var(--line);font-size:14px;color:var(--ink-2)}
.limit-row form{display:flex;align-items:center;gap:6px}
.limit-row input{width:64px;min-height:34px;padding:6px;font-size:15px;text-align:center}
.limit-row span{white-space:nowrap}

input,select{font-size:16px;padding:11px 12px;border:1px solid #cbd5e1;border-radius:var(--radius-sm);
font-family:inherit;color:var(--ink);background:#fff;min-width:0}
input:focus,select:focus,button:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
input[type=time]{min-height:44px}

/* 添加设备 */
.dev-add{display:grid;grid-template-columns:1fr;gap:10px;margin-top:14px}
@media(min-width:560px){
.dev-add{grid-template-columns:minmax(0,1fr) minmax(0,1.5fr) 84px auto;align-items:center}
}
.dev-add .btn{min-height:var(--btn);padding:10px 20px}

/* 设备设置 */
.sec-h{font-size:16px;font-weight:800;color:var(--ink-2);margin:26px 4px 0;letter-spacing:.3px}
.set-det{margin-top:10px;background:var(--card);border:1px solid var(--line);
border-radius:var(--radius);padding:0 18px 4px;box-shadow:var(--shadow)}
.set-det[open]{padding-bottom:16px}
.set-det summary{cursor:pointer;padding:15px 0;list-style:none;
display:flex;align-items:center;justify-content:space-between;gap:10px}
.set-det summary::-webkit-details-marker{display:none}
.set-det summary::after{content:"▾";color:var(--muted);font-size:13px;flex:none;transition:transform .2s}
.set-det[open] summary::after{transform:rotate(180deg)}
.set-head{display:flex;flex-direction:column;gap:2px;min-width:0}
.set-title{font-size:16px;font-weight:800;word-break:break-word}
.set-sum{font-size:13px;color:var(--muted);font-weight:400;line-height:1.5}
.svc-group-h{font-size:13px;font-weight:800;color:var(--muted);letter-spacing:.08em;
margin:18px 0 2px;padding-top:12px;border-top:1px solid var(--line)}
.set-det .svc-group-h:first-of-type{margin-top:4px;border-top:none;padding-top:0}

.toggle-row{display:flex;align-items:center;justify-content:space-between;gap:14px;
padding:13px 0;border-bottom:1px solid var(--line)}
.toggle-row:last-of-type{border-bottom:none}
.t-title{font-weight:700;font-size:15px;line-height:1.35}
.t-desc{font-size:12px;color:var(--muted);margin-top:2px;line-height:1.5}
.pill{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:700;margin-top:6px}
.pill.on{background:var(--green-bg);color:#15803d}
.pill.off{background:#f3f4f6;color:var(--muted)}
.pill.part{background:var(--amber-bg);color:var(--amber-ink)}
.switch{width:54px;height:30px;border-radius:999px;background:#d1d5db;border:none;
position:relative;padding:0;flex:none;cursor:pointer;transition:background .2s}
.switch .knob{position:absolute;left:3px;top:3px;width:24px;height:24px;border-radius:50%;
background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.3);transition:left .2s}
.switch.on{background:var(--green)}
.switch.on .knob{left:27px}
.switch.sm{width:48px;height:28px}
.switch.sm .knob{width:22px;height:22px}
.switch.sm.on .knob{left:23px}
.switch .sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}

.seg-tabs{display:flex;gap:4px;background:#e5e7eb;border-radius:var(--radius-sm);padding:4px;margin:14px 0 10px}
.seg-btn{flex:1;min-height:46px;border:none;border-radius:9px;background:transparent;
font-size:13px;font-weight:700;color:var(--muted);padding:6px 4px;font-family:inherit;cursor:pointer;
display:flex;flex-direction:column;align-items:center;justify-content:center;gap:1px;line-height:1.2}
.seg-btn.active{background:#fff;color:var(--ink);box-shadow:0 1px 3px rgba(16,24,40,.15)}
.seg-count{font-size:11.5px;font-weight:600;color:var(--muted);margin-left:0}
.seg-btn.active .seg-count{color:var(--accent)}
.svc-panel{display:none}
.svc-panel.active{display:block}
.svc-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
@media(min-width:640px){.svc-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(min-width:1040px){.svc-grid{grid-template-columns:repeat(4,minmax(0,1fr))}}
.svc-tile{background:#f9fafb;border:1px solid var(--line);border-radius:var(--radius-sm);
padding:10px 12px;min-height:84px;display:flex;flex-direction:column;justify-content:space-between;
gap:8px;min-width:0}
.svc-tile .tile-top{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
.svc-tile .t-title{font-size:14px;font-weight:700;line-height:1.3}
.svc-tile .t-desc{font-size:11px;color:var(--muted);line-height:1.4;word-break:break-all}
.svc-tile .tile-foot{display:flex;align-items:center;justify-content:space-between;gap:8px}
.svc-tile .pill{margin-top:0}
.svc-tile.na{background:#f8fafc;border-style:dashed}
.svc-tile.na .t-title{color:var(--muted)}
.svc-tile.na .t-desc{opacity:.7}
.switch:disabled{opacity:.4;cursor:not-allowed}

/* 周表：固定 3 栏，时间输入不再挤到换行 */
.week{border:1px solid var(--line);border-radius:var(--radius-sm);overflow:hidden;margin-top:8px}
.week-row{display:grid;grid-template-columns:44px minmax(0,1fr) auto;align-items:center;
gap:8px;padding:8px 10px;border-bottom:1px solid var(--line)}
.week-row:last-child{border-bottom:none}
.week-row.today{background:#f0f6ff}
.wk-name{font-weight:700;font-size:14px;color:var(--ink-2)}
.week-row.today .wk-name{color:var(--accent)}
.wk-times{display:flex;align-items:center;gap:6px;min-width:0;max-width:340px}
.wk-times input[type=time]{flex:1;min-width:0;width:100%;padding:8px 4px;font-size:15px;min-height:40px}
.wk-times i{font-style:normal;color:var(--muted);flex:none}
.wk-off{display:flex;align-items:center;gap:4px;font-size:13px;color:var(--muted);
white-space:nowrap;cursor:pointer;margin-left:auto}
.wk-off input{width:18px;height:18px;min-height:0;padding:0;accent-color:var(--accent)}
.week-row.off .wk-times{opacity:.4}
.week-row.off .wk-name{color:var(--muted)}
.save-row{margin-top:12px}
.dom-add{display:flex;gap:8px;margin-top:10px}
.dom-add input{flex:1;min-width:0}
.dom-add .btn{flex:0 0 auto;min-height:var(--btn);padding:8px 16px}

.ip-list{border:1px solid var(--line);border-radius:var(--radius-sm);overflow:hidden;margin-top:8px}
.dev-row{display:flex;align-items:center;justify-content:space-between;gap:10px;
padding:8px 12px;border-bottom:1px solid var(--line)}
.dev-row:last-child{border-bottom:none}
.dev-ip{font-size:13px;color:var(--ink-2);font-family:ui-monospace,SFMono-Regular,Menlo,monospace}

ul.records{list-style:none;margin:6px 0 0;padding:0}
ul.records li{padding:10px 2px;border-bottom:1px solid var(--line);font-size:13px;
line-height:1.6;color:var(--ink-2);word-break:break-word}
ul.records li:last-child{border-bottom:none}
.card .fold>summary{cursor:pointer;list-style:none;display:flex;align-items:baseline;
justify-content:space-between;gap:8px;flex-wrap:wrap}
.card .fold>summary::-webkit-details-marker{display:none}
.card .fold>summary::after{content:"▾";color:var(--muted);font-size:13px;flex:none;margin-left:auto}
.card .fold[open]>summary::after{transform:rotate(180deg)}
.fold-title{font-size:17px;font-weight:700;line-height:1.2}
.fold-sub{font-size:12.5px;color:var(--muted);font-weight:400}
.card .fold ul.records{max-height:320px;overflow:auto}
.msg{padding:12px 16px;border-radius:var(--radius-sm);margin:0 0 14px;font-size:14px;line-height:1.6}
.msg.ok{background:var(--green-bg);color:#14532d}
.msg.err{background:var(--red-bg);color:#7f1d1d}
.note{border-radius:var(--radius-sm);padding:12px 16px;font-size:13px;line-height:1.7;margin-top:12px}
.note.warn{background:var(--amber-bg);color:var(--amber-ink)}
.btn-inline{margin-top:10px}
.note .btn-sm{background:#fff}
footer{margin-top:16px}
.foot-ver{font-size:12px;color:var(--muted);text-align:center;margin-top:10px;line-height:1.6}
[id^="dev-"],[id^="settings-"]{scroll-margin-top:12px}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
"""


def render(msg=None, ok=True, open_idx=None, tab="video"):
    try:
        devices = load_devices()
        profiles = get_device_profiles()
        pmap = {p["name"][len(PROFILE_PREFIX):]: p for p in profiles}
        clients = get_clients()
        rules = get_user_rules()
        custom_map = parse_custom_enabled_by_device(rules, devices)
        all_weeks = load_window()
        custom_domains = load_custom_domains()
        try:
            discovered = discover_ips()
        except Exception:
            discovered = []
        st, ev = ng("GET", "/events")
        events = ev if isinstance(ev, list) else []
        sup = supported_services()
        miss = unsupported_services(sup)
        orphans = find_orphan_rules(devices, custom_domains, rules)
        legacy = legacy_entries(devices, clients, profiles)
    except Exception as e:
        return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
                "<title>上网管控</title><style>" + CSS + "</style></head><body><div class=\"wrap\">"
                "<h1>上网管控</h1><div class='msg err'>读取状态失败：%s</div>"
                "<p class='small'>请检查 AdGuard（192.168.200.11）与计时服务是否在运行。</p>"
                "<div class='foot-ver'>上网管控 v%s</div>"
                "</div></body></html>" % (esc(e), VERSION))
    tk = today_key()
    n_dev = len(devices)
    # v2.11：页头右侧从「一个聚合徽章」改成「每台设备一枚芯片」——颜色 = 状态
    # （绿=能上网 / 红=已断网 / 灰=未建计时档案），点一下滚到那台设备的薄卡。
    # 一台设备时它等价于原来的状态徽章；设备多了也不会压成一句会误导人的话。
    _chips = []
    for _i, _d in enumerate(devices):
        _dn = esc(_d["name"])
        _p = pmap.get(_d["name"])
        if _p is None:
            _chips.append("<a class='chip none' href='#dev-%d' title='%s · 未建计时档案，"
                          "点一下看设置'><span class='cd'></span><span>%s</span></a>"
                          % (_i, _dn, _dn))
        elif _p.get("status") == "allowed":
            _chips.append("<a class='chip ok' href='#dev-%d' title='%s · 能上网（还剩 %s 分钟）'>"
                          "<span class='cd'></span><span>%s</span></a>"
                          % (_i, _dn, fmt_min(round(_p.get("remaining_grant_min", 0), 1)), _dn))
        else:
            _chips.append("<a class='chip bad' href='#dev-%d' title='%s · 已断网，"
                          "点一下看设置'><span class='cd'></span><span>%s</span></a>"
                          % (_i, _dn, _dn))
    chips_html = ("<div class='dev-chips' role='group' aria-label='每台设备的上网状态'>"
                  + "".join(_chips) + "</div>") if _chips else ""
    # 最近活动：每台设备最近一次 DNS 查询
    last_by_dev = {}
    try:
        _st2, dg = ng("GET", "/diagnostics")
        lq = (dg or {}).get("last_queries") or {}
        for d in devices:
            ts_list = [lq[ip]["time"] for ip in (d.get("ips") or [])
                       if lq.get(ip) and lq[ip].get("time")]
            if ts_list:
                last_by_dev[d["name"]] = max(ts_list)
    except Exception:
        pass

    _evs = list(reversed(events))[-EVENTS_SHOWN:]
    ev_html = "".join("<li>%s</li>" % fmt_event(e) for e in _evs)
    ev_sub = ("共 %d 条，这里只显示最近 %d 条 · 点开看" % (len(events), len(_evs))
              if events else "暂无记录")
    msg_html = ""
    if msg:
        msg_html = "<div class='msg %s'>%s</div>" % ("ok" if ok else "err", esc(msg))
    miss_html = ""
    if miss:
        miss_html = ("<div class='note warn'>当前 AdGuard 版本不认识这 %d 个 App，点开关不会生效：%s。"
                     "升级 AdGuard，或从代码清单里删掉它们。</div>"
                     % (len(miss), "、".join(SERVICE_NAMES[s][0] for s in miss)))
    orphan_html = ""
    if orphans:
        _odom = sorted({re.match(r"^\|\|([a-z0-9.-]+)\^", x).group(1) for x in orphans
                        if re.match(r"^\|\|([a-z0-9.-]+)\^", x)})
        orphan_html = ("<div class='note warn'>发现 %d 条残留屏蔽规则（域名已从面板删掉，"
                       "AdGuard 里还留着）：%s<div class='btn-inline'>"
                       "<form method='post' action='/cleanup_rules'>"
                       "<button class='btn-sm' type='submit'>清理这些规则</button></form>"
                       "</div></div>" % (len(orphans), "、".join(esc(d) for d in _odom)))
    legacy_html = ""
    if legacy:
        legacy_html = ("<div class='note warn'>发现 %d 个设备还用旧命名（%s）：%s"
                       "<div class='btn-inline'><form method='post' action='/migrate_names'>"
                       "<button class='btn-sm' type='submit'>改名为新的命名</button></form>"
                       "<span class='small'>会把 AdGuard 客户端和计时档案一起改名，剩余时间带过来；"
                       "今日已用会重新计算。</span></div></div>"
                       % (len(legacy), esc(LEGACY_PREFIX) + "设备名",
                          "、".join(esc(n) for n in legacy)))

    def toggle_row(dev, group, title, desc, enabled):
        # 只统计当前 AdGuard 版本认识的 App（自定义规则的 App 永远算在内），
        # 否则这一组永远凑不满、一直显示“开启全部”
        ids = [s for s in GROUP_IDS[group]
               if s in CUSTOM_SERVICES or sup is None or s in sup] or GROUP_IDS[group]
        n = sum(1 for s in ids if s in enabled)
        if n == len(ids):
            pill = "<span class='pill on'>已禁 %d/%d</span>" % (n, len(ids))
            val, label, cls = "0", "关闭", "on"
        elif n == 0:
            pill = "<span class='pill off'>已禁 %d/%d</span>" % (n, len(ids))
            val, label, cls = "1", "开启", ""
        else:
            pill = "<span class='pill part'>已禁 %d/%d</span>" % (n, len(ids))
            val, label, cls = "1", "开启全部", ""
        return ("<div class='toggle-row'><div><div class='t-title'>%s</div>"
                "<div class='t-desc'>%s</div>%s</div>"
                "<form method='post' action='/toggle_group'>"
                "<input type='hidden' name='device' value='%s'>"
                "<input type='hidden' name='group' value='%s'>"
                "<input type='hidden' name='on' value='%s'>"
                "<button class='switch %s' type='submit' aria-label='%s%s'>"
                "<span class='knob'></span><span class='sr'>%s</span></button></form></div>"
                % (title, desc, pill, esc(dev["name"]), group, val, cls, title, label, label))

    def service_row(dev, sid, enabled):
        name, sub = SERVICE_NAMES[sid]
        if sup is not None and sid not in sup and sid not in CUSTOM_SERVICES:
            return ("<div class='svc-tile na'><div class='tile-top'><div>"
                    "<div class='t-title'>%s</div><div class='t-desc'>%s</div></div>"
                    "<button class='switch sm' type='button' disabled"
                    " aria-label='%s：当前 AdGuard 版本不支持'><span class='knob'></span></button>"
                    "</div><div class='tile-foot'><span class='pill part'>此版本不支持</span>"
                    "</div></div>" % (esc(name), esc(sub), esc(name)))
        on = sid in enabled
        pill = ("<span class='pill on'>已屏蔽</span>" if on
                else "<span class='pill off'>已放行</span>")
        val = "0" if on else "1"
        label = "放行" if on else "屏蔽"
        return ("<div class='svc-tile'><div class='tile-top'><div>"
                "<div class='t-title'>%s</div>"
                "<div class='t-desc'>%s</div></div>"
                "<form method='post' action='/toggle_service'>"
                "<input type='hidden' name='device' value='%s'>"
                "<input type='hidden' name='service' value='%s'>"
                "<input type='hidden' name='on' value='%s'>"
                "<button class='switch sm %s' type='submit' aria-label='%s%s'>"
                "<span class='knob'></span><span class='sr'>%s</span></button></form></div>"
                "<div class='tile-foot'>%s</div></div>"
                % (esc(name), esc(sub), esc(dev["name"]), sid, val,
                   "on" if on else "", name, label, label, pill))

    def service_list(dev, group, enabled):
        return ("<div class='svc-grid'>"
                + "".join(service_row(dev, sid, enabled) for sid in GROUP_IDS[group])
                + "</div>")

    def defaults_block():
        st = load_defaults()
        enabled = set(st["services"]) | set(st["apps"])
        dev = {"name": DEFAULT_KEY}
        toggles = "".join(toggle_row(dev, g, GROUP_NAMES[g], GROUP_DESCS[g], enabled)
                          for g in GROUP_KEYS)
        tabs = ""
        for g in GROUP_KEYS:
            _on = (g == "video")
            tabs += ("<button type='button' class='seg-btn" + (" active" if _on else "")
                     + "' data-group='" + g + "' aria-pressed='" + ("true" if _on else "false")
                     + "' onclick=\"showSvcGroup('" + g + "','d')\">" + GROUP_TABS[g] + "</button>")
        panels = "".join(
            "<div class='svc-panel" + (" active" if g == "video" else "") + "' id='panel-d-"
            + g + "'>" + service_list(dev, g, enabled) + "</div>" for g in GROUP_KEYS)
        dom_rows = ""
        for dom in st["domains"]:
            dom_rows += ("<div class='dev-row'><span class='dev-ip'>%s</span>"
                         "<form method='post' action='/remove_domain'>"
                         "<input type='hidden' name='device' value='%s'>"
                         "<input type='hidden' name='domain' value='%s'>"
                         "<button class='btn-sm' type='submit' aria-label='删除域名 %s'>移除</button>"
                         "</form></div>" % (esc(dom), DEFAULT_KEY, esc(dom), esc(dom)))
        return ("<details class='set-det' id='defaults'>"
                "<summary><span class='set-head'><span class='set-title'>全局默认（新设备继承）</span>"
                "<span class='set-sum'>" + defaults_summary(st) + "</span></span></summary>"
                "<div class='small'>改这里不影响现有设备；要覆盖现有设备，点最下面的按钮。</div>"
                "<div class='svc-group-h'>App 屏蔽</div>" + toggles
                + "<div class='seg-tabs'>" + tabs + "</div>" + panels
                + "<div class='svc-group-h'>自定义域名</div>"
                + ("<div class='ip-list'>" + dom_rows + "</div>" if dom_rows else "")
                + "<form class='dom-add' method='post' action='/add_domain'>"
                "<input type='hidden' name='device' value='" + DEFAULT_KEY + "'>"
                "<input name='domain' placeholder='例如 game.example.com' required aria-label='要屏蔽的域名'>"
                "<button class='btn' type='submit'>添加屏蔽</button></form>"
                + "<div class='save-row'><form method='post' action='/apply_defaults'>"
                "<button class='btn primary' type='submit'>把这份默认覆盖到全部设备</button>"
                "</form></div></details>")

    def week_form(dev, week):
        rows = ""
        for k in WEEK_KEYS:
            day = week[k]
            is_today = (k == tk)
            rows += ("<div class='week-row%s'>"
                     "<span class='wk-name%s'>%s</span>"
                     "<span class='wk-times'>"
                     "<input type='time' name='start_%s' value='%s' required aria-label='%s开始时间'>"
                     "<i>–</i>"
                     "<input type='time' name='end_%s' value='%s' required aria-label='%s结束时间'>"
                     "</span>"
                     "<label class='wk-off'><input type='checkbox' name='off_%s' value='1'%s>"
                     "<span>不开</span></label>"
                     "</div>"
                     % (" today" if is_today else " off" if not day["enabled"] else "",
                        " today" if is_today else "",
                        WEEK_NAMES[k],
                        k, esc(day["start"]), WEEK_NAMES[k],
                        k, esc(day["end"]), WEEK_NAMES[k],
                        k, " checked" if not day["enabled"] else ""))
        return ("<div class='svc-group-h'>本周时间表</div>"
                "<form method='post' action='/window'>"
                "<input type='hidden' name='device' value='%s'>"
                "<div class='week'>%s</div>"
                "<div class='save-row'><button class='btn primary' type='submit'>保存周表</button></div>"
                "</form>"
                % (esc(dev["name"]), rows))

    def device_card(dev, idx):
        p = pmap.get(dev["name"])
        if p is None:
            return (("<section class='card dev-card' id='dev-" + str(idx) + "'><div class='dev-top'>"
                     "<div><div class='dev-title'>%s</div>"
                     "<div class='dev-ips'>%s</div></div>"
                     "<span class='hd-badge none'>未建计时档案</span></div></section>"
                     % (esc(dev["name"]), esc(" · ".join(dev.get("ips") or [])))), "")
        blocked = get_device_blocked(dev["name"], clients)
        custom = custom_map.get(dev["name"], set())
        enabled = set(blocked) | set(custom)
        week = week_for(all_weeks, dev["name"])
        used = round(p.get("used_today_min", 0), 1)
        remaining = round(p.get("remaining_grant_min", 0), 1)
        daily = p.get("daily_limit_min", dev["daily_limit_min"])
        allowed = p.get("status") == "allowed"
        badge = ("<span class='hd-badge ok'>能上网</span>" if allowed
                 else "<span class='hd-badge bad'>已断网</span>")
        pct = max(0.0, min(1.0, float(remaining) / float(daily))) if daily else 0.0
        bar_cls = "ok" if allowed else "bad"
        n_on = {g: sum(1 for s in GROUP_IDS[g] if s in enabled) for g in GROUP_KEYS}
        last = last_by_dev.get(dev["name"])
        if last:
            _day, _t = last[:10], last[11:16]
            _label = "今天" if _day == time.strftime("%Y-%m-%d") else _day
            act_txt = "最后活动 " + _label + " " + _t
        else:
            act_txt = "最近半小时无活动"
        _ips = dev.get("ips") or []
        ip_rows = ""
        for ip in _ips:
            _del = "移除" if len(_ips) > 1 else "删除设备"
            ip_rows += ("<div class='dev-row'><span class='dev-ip'>%s</span>"
                        "<form method='post' action='/remove_device'>"
                        "<input type='hidden' name='ip' value='%s'>"
                        "<button class='btn-sm' type='submit' aria-label='%s %s'>%s</button></form></div>"
                        % (esc(ip), esc(ip), _del, esc(ip), _del))
        dn = esc(dev["name"])
        n_blocked = len(enabled)
        _today = week[tk]
        if not _today["enabled"]:
            today_txt = "今天全天不开放"
        elif in_window(week):
            today_txt = "今天 %s–%s 开放中" % (_today["start"], _today["end"])
        else:
            today_txt = "今天 %s–%s 窗口外" % (_today["start"], _today["end"])
        set_open = " open" if (open_idx == idx) else ""
        active_group = tab if (open_idx == idx and tab in ("video", "games")) else "video"
        n_all = len(ALL_SERVICES)
        thin = (
            "<section class='card dev-card' id='dev-" + str(idx) + "'>"
            "<div class='dev-top'><div class='dev-main'><div class='dev-title'>" + dn + "</div>"
            "<div class='dev-ips'>" + esc(" · ".join(_ips)) + "</div></div>"
            + badge + "</div>"
            "<div class='metric'>"
            "<div class='metric-line'><span class='m-label'>剩余</span><b class='m-big'>"
            + fmt_min(remaining) + "</b><span class='m-sub'>/ " + fmt_min(daily) + " 分钟</span></div>"
            "<div class='prog " + bar_cls + "'><i style='width:" + str(int(pct * 100)) + "%'></i></div>"
            "<div class='metric-foot'>已用 " + fmt_min(used) + " 分钟 · " + esc(act_txt) + "</div>"
            "</div>"
            "<div class='acts'>"
            "<form method='post' action='/grant'><input type='hidden' name='device' value='" + dn
            + "'><input type='hidden' name='minutes' value='15'><button class='btn' type='submit'>+15</button></form>"
            "<form method='post' action='/grant'><input type='hidden' name='device' value='" + dn
            + "'><input type='hidden' name='minutes' value='30'><button class='btn primary' type='submit'>+30</button></form>"
            "<form method='post' action='/grant'><input type='hidden' name='device' value='" + dn
            + "'><input type='hidden' name='minutes' value='60'><button class='btn' type='submit'>+60</button></form>"
            "<form method='post' action='/grant' class='custom'><input type='hidden' name='device' value='" + dn
            + "'><input type='number' name='minutes' value='45' min='5' max='480' aria-label='" + dn
            + "自定义分钟'><span>分钟</span><button class='btn' type='submit'>给时间</button></form>"
            "<form method='post' action='/subtract'><input type='hidden' name='device' value='" + dn
            + "'><input type='hidden' name='minutes' value='15'><button class='btn' type='submit'>−15</button></form>"
            "<form method='post' action='/block'><input type='hidden' name='device' value='" + dn
            + "'><button class='btn danger' type='submit'>立即断网</button></form>"
            "<form method='post' action='/unblock'><input type='hidden' name='device' value='" + dn
            + "'><button class='btn ghost' type='submit'>恢复上网</button></form>"
            "</div>"
            "<div class='limit-row'><span>每日上限</span>"
            "<form method='post' action='/device_limit'><input type='hidden' name='name' value='" + dn
            + "'><input type='number' name='minutes' value='" + fmt_min(daily) + "' min='0' max='1440' aria-label='"
            + dn + "的每日上限'><span>分钟</span><button class='btn-sm' type='submit'>保存</button></form></div>"
            "</section>"
        )
        toggles_html = "".join(
            toggle_row(dev, g, GROUP_NAMES[g], GROUP_DESCS[g], enabled) for g in GROUP_KEYS)
        tabs_html = ""
        for g in GROUP_KEYS:
            _on = (active_group == g)
            tabs_html += ("<button type='button' class='seg-btn" + (" active" if _on else "")
                          + "' data-group='" + g + "' aria-pressed='" + ("true" if _on else "false")
                          + "' onclick=\"showSvcGroup('" + g + "'," + str(idx) + ")\">" + GROUP_TABS[g]
                          + " <span class='seg-count'>" + str(n_on[g]) + "/" + str(len(GROUP_IDS[g]))
                          + "</span></button>")
        panels_html = "".join(
            "<div class='svc-panel" + (" active" if active_group == g else "") + "' id='panel-"
            + str(idx) + "-" + g + "'>" + service_list(dev, g, enabled) + "</div>" for g in GROUP_KEYS)
        dom_rows = ""
        for dom in custom_domains.get(dev["name"], []):
            dom_rows += ("<div class='dev-row'><span class='dev-ip'>%s</span>"
                         "<form method='post' action='/remove_domain'>"
                         "<input type='hidden' name='device' value='%s'>"
                         "<input type='hidden' name='domain' value='%s'>"
                         "<button class='btn-sm' type='submit' aria-label='删除域名 %s'>移除</button>"
                         "</form></div>" % (esc(dom), dn, esc(dom), esc(dom)))
        settings = (
            "<details class='set-det' id='settings-" + str(idx) + "'" + set_open + ">"
            "<summary><span class='set-head'><span class='set-title'>" + dn + " · 设备设置</span>"
            "<span class='set-sum'>已禁 " + str(n_blocked) + "/" + str(n_all)
            + (" · 域名 " + str(len(custom_domains.get(dev["name"], [])))
               if custom_domains.get(dev["name"]) else "")
            + " · " + esc(today_txt) + "</span></span></summary>"
            "<div class='svc-group-h'>App 屏蔽</div>"
            + toggles_html
            + "<div class='seg-tabs'>" + tabs_html + "</div>"
            + panels_html
            + week_form(dev, week)
            + "<div class='svc-group-h'>自定义域名</div>"
            + ("<div class='ip-list'>" + dom_rows + "</div>" if dom_rows else "")
            + "<form class='dom-add' method='post' action='/add_domain'>"
            "<input type='hidden' name='device' value='" + dn + "'>"
            "<input name='domain' placeholder='例如 game.example.com' required aria-label='要屏蔽的域名'>"
            "<button class='btn' type='submit'>添加屏蔽</button></form>"
            + "<div class='small'>只对这台设备生效，整站拦（含子域名）。遇到新 App 不用改代码。</div>"
            + "<div class='svc-group-h'>IP 地址</div><div class='ip-list'>" + ip_rows + "</div>"
            + "<div class='small'>一台设备可包含多个 IP（如有线 + Wi-Fi）。删掉最后一个 IP 等于删除这台设备。</div>"
            "</details>"
        )
        return (thin, settings)

    ips_set = set(all_device_ips(devices))
    names_by_ip = {}
    for d in devices:
        for ip in d.get("ips") or []:
            names_by_ip[ip] = d["name"]
    opt_html = ""
    shown = 0
    for d in discovered:
        ip = d["ip"]
        if ip in ips_set or ip in KNOWN_INFRA or shown >= 12:
            continue
        nm = names_by_ip.get(ip)
        if nm:
            label = "%s · %s" % (ip, nm)
        elif d.get("mac"):
            label = "%s · …%s" % (ip, d["mac"].replace(":", "")[-4:])
        else:
            label = "%s · 未知设备" % ip
        opt_html += "<option value='%s'>%s</option>" % (esc(ip), esc(label))
        shown += 1

    _parts = [device_card(d, i) for i, d in enumerate(devices)]
    cards = "".join(p[0] for p in _parts)
    settings_html = "".join(p[1] for p in _parts)
    if not devices:
        cards = "<section class='card dev-card'><div class='dev-title'>暂无设备</div></section>"
        settings_html = ""

    sub_txt = "今天" + WEEK_NAMES[tk] + " · " + str(n_dev) + " 台设备在管"
    if pmap:
        n_ok = sum(1 for d in devices if (pmap.get(d["name"]) or {}).get("status") == "allowed")
        sub_txt += " · " + str(n_ok) + " 台能上网"
    sec_h = "<h2 class='sec-h'>设备设置</h2>\n" if settings_html else ""
    n_svc = len(ALL_SERVICES)
    _n_agh = n_svc - len(CUSTOM_SERVICES)
    _n_dom = sum(len(v) for v in CUSTOM_SERVICES.values())
    foot_ver = "上网管控 v" + VERSION
    foot_title = ("可管控 %d 个 App：AdGuard 服务 %d 个 + 自定义 App %d 个（共 %d 条域名规则）"
                  % (n_svc, _n_agh, len(CUSTOM_SERVICES), _n_dom))
    foot_html = ('<div class="foot-ver" title="%s">%s</div>' % (esc(foot_title), foot_ver))
    html = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#eef1f6">
<title>上网管控</title><style>""" + CSS + """</style></head><body>
<div class="wrap">
<header class="top"><div class="hd-main"><h1>上网管控</h1>
<div class="sub">""" + sub_txt + """</div></div>""" + chips_html + """</header>
""" + msg_html + miss_html + orphan_html + legacy_html + """<div class="grid dev-grid">
""" + cards + """</div>
""" + defaults_block() + sec_h + settings_html + """
<div class="grid">
<section class="card">
<h2>添加设备</h2>
<form class="dev-add" method="post" action="/add_device">
<input name="name" placeholder="名字，如：平板" required aria-label="设备名字">
<input list="ip_list" id="ip_input" name="ip" placeholder="选 IP 或手输，如 192.168.200.60" required aria-label="设备 IP">
<datalist id="ip_list">""" + opt_html + """</datalist>
<input type="number" name="daily_limit" value="60" min="0" max="1440" aria-label="每日上限分钟" placeholder="上限">
<button class="btn primary" type="submit">添加</button></form>
<div class="small">新设备默认复制第一台设备的屏蔽清单和周表。</div>
</section>

<section class="card">
<details class="fold">
<summary><span class="fold-title">最近记录</span><span class="fold-sub">""" + ev_sub + """</span></summary>
<ul class="records">""" + (ev_html or "<li>暂无记录</li>") + """</ul>
</details>
</section>
</div>

<footer>
""" + foot_html + """
</footer>
</div>
<script>
function showSvcGroup(g, idx){
  var scope = document.getElementById('panel-' + idx + '-video').parentNode;
  var btns = scope.querySelectorAll('.seg-btn');
  for(var i=0;i<btns.length;i++){
    var on = btns[i].getAttribute('data-group')===g;
    btns[i].classList.toggle('active',on);
    btns[i].setAttribute('aria-pressed',on?'true':'false');
  }
  var panels = scope.querySelectorAll('.svc-panel');
  for(var j=0;j<panels.length;j++){panels[j].classList.toggle('active',panels[j].id==='panel-'+idx+'-'+g);}
}
</script>
</body></html>"""
    return html
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _redirect(self, msg, ok=True, frag="", tab=None, open_idx=None):
        q = {"msg": msg, "ok": "1" if ok else "0"}
        if tab:
            q["tab"] = tab
        if open_idx is not None:
            q["open"] = str(open_idx)
        loc = "/?" + urllib.parse.urlencode(q)
        if frag:
            loc += "#" + frag
        self.send_response(303)
        self.send_header("Location", loc)
        self.end_headers()

    def _dev_idx(self, devices, d):
        for i, x in enumerate(devices):
            if x is d:
                return i
        return 0

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/?"):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            msg = qs.get("msg", [None])[0]
            ok = qs.get("ok", ["1"])[0] == "1"
            tab = qs.get("tab", ["video"])[0]
            if tab not in GROUP_IDS:
                tab = "video"
            try:
                open_idx = int(qs.get("open", [""])[0])
            except Exception:
                open_idx = None
            body = render(msg, ok, open_idx=open_idx, tab=tab).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/healthz":
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def _form(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode() if n else ""
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}

    def _device(self, f, devices):
        """表单选的设备名；缺失或不存在时默认第一台。"""
        name = (f.get("device") or "").strip()
        d = find_device(devices, name) if name else None
        if d is None:
            d = devices[0] if devices else None
        if d is None:
            raise RuntimeError("还没有设备，先添加一台设备")
        return d

    def _profile_q(self, dev_name):
        return urllib.parse.quote(profile_name(dev_name))

    def _defaults_post(self, path, f):
        """全局默认块的 4 个动作：只改 defaults.json，不碰设备、不碰 AdGuard 客户端。"""
        if path not in ("/toggle_group", "/toggle_service", "/add_domain", "/remove_domain"):
            return False
        if (f.get("device") or "").strip() != DEFAULT_KEY:
            return False
        st = load_defaults()
        cur = set(st["services"]) | set(st["apps"])
        if path == "/toggle_group":
            group, on = f.get("group"), f.get("on") == "1"
            if group not in GROUP_IDS:
                raise RuntimeError("未知的分组")
            sup = supported_services()
            ids = [s for s in GROUP_IDS[group]
                   if s in CUSTOM_SERVICES or sup is None or s in sup]
            if on:
                cur |= set(ids)
            else:
                cur -= set(GROUP_IDS[group])
            msg = "全局默认的“%s”已%s（新设备会继承）" % (GROUP_NAMES[group], "开启" if on else "关闭")
        elif path == "/toggle_service":
            svc, on = f.get("service"), f.get("on") == "1"
            if svc not in ALL_SERVICES:
                raise RuntimeError("未知的 App")
            if on:
                cur.add(svc)
            else:
                cur.discard(svc)
            msg = "全局默认的“%s”已%s（新设备会继承）" % (SERVICE_NAMES[svc][0],
                                                   "屏蔽" if on else "放行")
        elif path == "/add_domain":
            raw = f.get("domain") or ""
            dom = _valid_domain(raw)
            if not dom:
                raise RuntimeError("域名不对：%s（填 example.com 这样就行）" % raw)
            if dom in st["domains"]:
                raise RuntimeError("%s 已经在默认清单里了" % dom)
            if len(st["domains"]) >= 50:
                raise RuntimeError("最多 50 个自定义域名")
            st["domains"].append(dom)
            save_defaults(st)
            self._redirect("全局默认已加入 %s（新设备会继承）" % dom, frag="defaults")
            return True
        else:
            dom = _valid_domain(f.get("domain") or "")
            if not dom or dom not in st["domains"]:
                raise RuntimeError("这个域名不在默认清单里")
            st["domains"] = [x for x in st["domains"] if x != dom]
            save_defaults(st)
            self._redirect("全局默认已移除 %s" % dom, frag="defaults")
            return True
        st["services"] = sorted(x for x in cur if x not in CUSTOM_SERVICES)
        st["apps"] = sorted(x for x in cur if x in CUSTOM_SERVICES)
        save_defaults(st)
        self._redirect(msg, frag="defaults")
        return True

    def do_POST(self):
        f = self._form()
        try:
            if self._defaults_post(self.path, f):
                return
            if self.path == "/grant":
                devices = load_devices()
                d = self._device(f, devices)
                mins = int(f.get("minutes", "0"))
                if not 5 <= mins <= 480:
                    raise RuntimeError("给时间须在 5–480 分钟之间")
                week = week_for(load_window(), d["name"])
                if not in_window(week):
                    day = week[today_key()]
                    raise RuntimeError("不在今天的可用时间段（%s–%s）内，给时间等窗口开了才生效"
                                       % (day["start"], day["end"]))
                st, r = ng("POST", "/profiles/" + self._profile_q(d["name"]) + "/grant", {"minutes": mins})
                if st != 200:
                    raise RuntimeError("给时间失败: %s %s" % (st, r))
                self._redirect("已给 %s 加 %d 分钟，剩余约 %.1f 分钟"
                               % (d["name"], mins, r.get("remaining_grant_min", 0)),
                               frag="dev-%d" % self._dev_idx(devices, d))
            elif self.path == "/subtract":
                devices = load_devices()
                d = self._device(f, devices)
                mins = int(f.get("minutes", "0"))
                st, r = ng("POST", "/profiles/" + self._profile_q(d["name"]) + "/subtract", {"minutes": mins})
                if st != 200:
                    raise RuntimeError("扣时间失败: %s %s" % (st, r))
                self._redirect("已给 %s 扣 %d 分钟，剩余约 %.1f 分钟"
                               % (d["name"], mins, r.get("remaining_grant_min", 0)),
                               frag="dev-%d" % self._dev_idx(devices, d))
            elif self.path == "/block":
                devices = load_devices()
                d = self._device(f, devices)
                st, r = ng("POST", "/profiles/" + self._profile_q(d["name"]) + "/pause")
                if st != 200:
                    raise RuntimeError("断网失败: %s %s" % (st, r))
                set_window_blocked(profile_name(d["name"]), False)
                self._redirect("已断开 %s，剩余时间已保留" % d["name"],
                               frag="dev-%d" % self._dev_idx(devices, d))
            elif self.path == "/unblock":
                devices = load_devices()
                d = self._device(f, devices)
                st, r = ng("POST", "/profiles/" + self._profile_q(d["name"]) + "/resume")
                if st != 200:
                    raise RuntimeError("恢复失败: %s %s" % (st, r))
                self._redirect("已恢复 %s，剩余约 %.1f 分钟（按剩余时间）"
                               % (d["name"], r.get("remaining_grant_min", 0)),
                               frag="dev-%d" % self._dev_idx(devices, d))
            elif self.path == "/device_limit":
                name = (f.get("name") or "").strip()
                mins = int(f.get("minutes", "0"))
                if not 0 <= mins <= 1440:
                    raise RuntimeError("每日上限须在 0–1440 分钟之间")
                devices = load_devices()
                d = find_device(devices, name)
                if d is None:
                    raise RuntimeError("没有这个设备：%s" % name)
                d["daily_limit_min"] = mins
                update_netguard_profile(d)
                save_devices(devices)
                self._redirect("%s 的每日上限已改为 %d 分钟" % (name, mins),
                               frag="dev-%d" % self._dev_idx(devices, d))
            elif self.path == "/window":
                devices = load_devices()
                d = self._device(f, devices)
                week = {}
                for k in WEEK_KEYS:
                    start = _valid_hhmm(f.get("start_" + k) or "", "")
                    end = _valid_hhmm(f.get("end_" + k) or "", "")
                    if not start or not end:
                        raise RuntimeError("%s的时间格式不对，用 HH:MM，例如 07:00" % WEEK_NAMES[k])
                    week[k] = {"start": start, "end": end,
                               "enabled": f.get("off_" + k) != "1"}
                all_weeks = load_window()
                all_weeks[d["name"]] = week
                save_window(all_weeks)
                window_check_once()
                day = week[today_key()]
                today_txt = ("%s–%s" % (day["start"], day["end"])) if day["enabled"] else "全天不开放"
                self._redirect("%s 的周表已保存，今天%s %s" % (d["name"], WEEK_NAMES[today_key()], today_txt),
                               frag="settings-%d" % self._dev_idx(devices, d),
                               open_idx=self._dev_idx(devices, d))
            elif self.path == "/add_device":
                name = (f.get("name") or "").strip()
                ip = (f.get("ip") or "").strip() or (f.get("ip_pick") or "").strip()
                try:
                    limit = int(f.get("daily_limit", str(DEFAULT_DAILY_LIMIT)) or DEFAULT_DAILY_LIMIT)
                except Exception:
                    limit = DEFAULT_DAILY_LIMIT
                if not 0 <= limit <= 1440:
                    raise RuntimeError("每日上限须在 0–1440 分钟之间")
                if not name:
                    raise RuntimeError("先填设备名字")
                if name == DEFAULT_KEY:
                    raise RuntimeError("这个名字被面板内部占用了，换一个")
                try:
                    ipaddress.IPv4Address(ip)
                except Exception:
                    raise RuntimeError("IP 格式不对：%s" % ip)
                devices = load_devices()
                owner = find_device_by_ip(devices, ip)
                if owner is not None:
                    raise RuntimeError("这个 IP 已在“%s”里了" % owner["name"])
                existing = find_device(devices, name)
                if existing is not None:
                    # 同名设备加一个 IP（华为本双 IP 就是这么来的）
                    old_ips = list(existing.get("ips") or [])
                    existing["ips"] = old_ips + [ip]
                    try:
                        update_netguard_profile(existing)
                        sync_device_client_ips(existing)
                    except Exception:
                        existing["ips"] = old_ips
                        update_netguard_profile(existing)
                        raise
                    save_devices(devices)
                    self._redirect("已给 %s 加 IP %s" % (name, ip),
                                   frag="dev-%d" % self._dev_idx(devices, existing))
                else:
                    dev = {"name": name, "ips": [ip], "daily_limit_min": limit}
                    # 新设备：有“全局默认”就继承它，没有才复制第一台设备
                    template_blocked, template_custom, template_week = set(), set(), None
                    template_domains = []
                    _def = load_defaults()
                    _use_def = bool(_def["services"] or _def["apps"] or _def["domains"])
                    if _use_def:
                        template_blocked = set(_def["services"])
                        template_custom = set(_def["apps"])
                        template_domains = list(_def["domains"])
                    if devices:
                        first = devices[0]
                        template_week = week_for(load_window(), first["name"])
                        if not _use_def:
                            clients = get_clients()
                            template_blocked = get_device_blocked(first["name"], clients)
                            template_custom = parse_custom_enabled_by_device(
                                get_user_rules(), devices).get(first["name"], set())
                            template_domains = load_custom_domains().get(first["name"], [])
                    try:
                        update_netguard_profile(dev)
                        create_device_client(dev, template_blocked)
                        devices.append(dev)
                        if template_domains:
                            _dmap = load_custom_domains()
                            _dmap[name] = list(template_domains)
                            save_custom_domains(_dmap)
                        apply_device_blocklist(devices, name, template_blocked, template_custom)
                        if template_week is not None:
                            all_weeks = load_window()
                            all_weeks[name] = template_week
                            save_window(all_weeks)
                    except Exception:
                        try:
                            _dmap = load_custom_domains()
                            _dmap.pop(name, None)
                            save_custom_domains(_dmap)
                        except Exception:
                            pass
                        try:
                            delete_netguard_profile(name)
                        except Exception:
                            pass
                        try:
                            delete_device_client(name)
                        except Exception:
                            pass
                        raise
                    save_devices(devices)
                    self._redirect("已添加设备 %s（%s），每日上限 %d 分钟" % (name, ip, limit),
                                   frag="dev-%d" % (len(devices) - 1))
            elif self.path == "/remove_device":
                ip = (f.get("ip") or "").strip()
                devices = load_devices()
                owner = find_device_by_ip(devices, ip)
                if owner is None:
                    raise RuntimeError("这个 IP 不在管控里")
                if len(devices) <= 1 and len(owner.get("ips") or []) <= 1:
                    raise RuntimeError("至少要留 1 台设备，不能全删")
                old_ips = list(owner.get("ips") or [])
                owner["ips"] = [x for x in old_ips if x != ip]
                try:
                    if owner["ips"]:
                        update_netguard_profile(owner)
                        sync_device_client_ips(owner)
                    else:
                        delete_netguard_profile(owner["name"])
                        delete_device_client(owner["name"])
                        devices = [d for d in devices if d is not owner]
                        # 重写自定义规则（去掉这台设备的规则）和周表
                        rules = get_user_rules()
                        kept, _ours = split_rules(rules)
                        custom_map = parse_custom_enabled_by_device(rules, devices)
                        new_rules = build_all_custom_rules(devices, custom_map) + kept
                        st, r = agh("POST", "/control/filtering/set_rules", {"rules": new_rules})
                        if st != 200:
                            raise RuntimeError("更新自定义规则失败: %s %s" % (st, r))
                        all_weeks = load_window()
                        all_weeks.pop(owner["name"], None)
                        save_window(all_weeks)
                        _dmap = load_custom_domains()
                        if _dmap.pop(owner["name"], None) is not None:
                            save_custom_domains(_dmap)
                        st2 = load_window_state()
                        st2.get("window_blocked", {}).pop(profile_name(owner["name"]), None)
                        save_window_state(st2)
                except Exception:
                    owner["ips"] = old_ips
                    update_netguard_profile(owner)
                    raise
                save_devices(devices)
                _ri = next((i for i, x in enumerate(devices) if x is owner), None)
                self._redirect("已删除设备 %s" % ip,
                               frag=("dev-%d" % _ri) if _ri is not None else "")
            elif self.path == "/toggle_group":
                group = f.get("group")
                on = f.get("on") == "1"
                if group not in GROUP_IDS:
                    raise RuntimeError("未知的分组")
                devices = load_devices()
                d = self._device(f, devices)
                blocked = get_device_blocked(d["name"])
                custom = parse_custom_enabled_by_device(get_user_rules(), devices).get(d["name"], set())
                sup = supported_services()
                g_adguard = [s for s in GROUP_IDS[group] if s not in CUSTOM_SERVICES]
                g_custom = [s for s in GROUP_IDS[group] if s in CUSTOM_SERVICES]
                skip = []
                if on and sup is not None:
                    skip = [s for s in g_adguard if s not in sup]
                    g_adguard = [s for s in g_adguard if s in sup]
                if on:
                    blocked |= set(g_adguard)
                    custom |= set(g_custom)
                else:
                    blocked -= set(g_adguard)
                    custom -= set(g_custom)
                apply_device_blocklist(devices, d["name"], sorted(blocked), custom)
                _m = "%s 的“%s”已%s" % (d["name"], GROUP_NAMES[group], "开启" if on else "关闭")
                if skip:
                    _m += "（跳过 %d 个当前 AdGuard 版本不支持的 App）" % len(skip)
                self._redirect(_m, frag="settings-%d" % self._dev_idx(devices, d),
                               open_idx=self._dev_idx(devices, d), tab=group)
            elif self.path == "/toggle_service":
                svc = f.get("service")
                on = f.get("on") == "1"
                if svc not in ALL_SERVICES:
                    raise RuntimeError("未知的 App")
                devices = load_devices()
                sup = supported_services()
                if sup is not None and svc not in sup and svc not in CUSTOM_SERVICES:
                    raise RuntimeError("当前 AdGuard 版本不支持「%s」，点了也不会生效；先升级 AdGuard，"
                                       "或从代码清单里删掉它" % SERVICE_NAMES[svc][0])
                d = self._device(f, devices)
                blocked = get_device_blocked(d["name"])
                custom = parse_custom_enabled_by_device(get_user_rules(), devices).get(d["name"], set())
                if svc in CUSTOM_SERVICES:
                    if on:
                        custom.add(svc)
                    else:
                        custom.discard(svc)
                else:
                    if on:
                        blocked.add(svc)
                    else:
                        blocked.discard(svc)
                apply_device_blocklist(devices, d["name"], sorted(blocked), custom)
                self._redirect("%s 的“%s”已%s" % (d["name"], SERVICE_NAMES[svc][0], "屏蔽" if on else "放行"),
                               frag="settings-%d" % self._dev_idx(devices, d),
                               open_idx=self._dev_idx(devices, d),
                               tab=next(g for g in GROUP_KEYS if svc in GROUP_IDS[g]))
            elif self.path == "/add_domain":
                devices = load_devices()
                d = self._device(f, devices)
                raw = f.get("domain") or ""
                dom = _valid_domain(raw)
                if not dom:
                    raise RuntimeError("域名不对：%s（填 example.com 这样就行）" % raw)
                dmap = load_custom_domains()
                cur = dmap.get(d["name"], [])
                if dom in cur:
                    raise RuntimeError("%s 已经在 %s 的清单里了" % (dom, d["name"]))
                if len(cur) >= 50:
                    raise RuntimeError("一台设备最多 50 个自定义域名")
                dmap[d["name"]] = cur + [dom]
                save_custom_domains(dmap)
                try:
                    blocked = get_device_blocked(d["name"])
                    custom = parse_custom_enabled_by_device(get_user_rules(), devices).get(d["name"], set())
                    apply_device_blocklist(devices, d["name"], sorted(blocked), custom)
                except Exception:
                    dmap[d["name"]] = cur
                    save_custom_domains(dmap)
                    raise
                self._redirect("已给 %s 屏蔽 %s" % (d["name"], dom),
                               frag="settings-%d" % self._dev_idx(devices, d),
                               open_idx=self._dev_idx(devices, d))
            elif self.path == "/remove_domain":
                devices = load_devices()
                d = self._device(f, devices)
                dom = _valid_domain(f.get("domain") or "")
                dmap = load_custom_domains()
                cur = dmap.get(d["name"], [])
                if not dom or dom not in cur:
                    raise RuntimeError("这个域名不在 %s 的清单里" % d["name"])
                dmap[d["name"]] = [x for x in cur if x != dom]
                save_custom_domains(dmap)
                try:
                    blocked = get_device_blocked(d["name"])
                    custom = parse_custom_enabled_by_device(get_user_rules(), devices).get(d["name"], set())
                    apply_device_blocklist(devices, d["name"], sorted(blocked), custom)
                    # 保险：万一旧规则不在面板标记块里（升级前写的），按“域名 + 本机 IP”精确删一次
                    drop_rules({"||%s^$client=%s" % (dom, "|".join(d.get("ips") or []))})
                except Exception:
                    dmap[d["name"]] = cur
                    save_custom_domains(dmap)
                    raise
                self._redirect("已取消 %s 对 %s 的屏蔽" % (d["name"], dom),
                               frag="settings-%d" % self._dev_idx(devices, d),
                               open_idx=self._dev_idx(devices, d))
            elif self.path == "/cleanup_rules":
                devices = load_devices()
                n = drop_rules(find_orphan_rules(devices))
                if not n:
                    raise RuntimeError("没有发现残留规则（可能已经清掉了）")
                self._redirect("已清理 %d 条残留屏蔽规则" % n)
            elif self.path == "/apply_defaults":
                devices = load_devices()
                if not devices:
                    raise RuntimeError("还没有设备，先添加一台")
                st = load_defaults()
                dmap = load_custom_domains()
                for d in devices:
                    dmap[d["name"]] = list(st["domains"])
                save_custom_domains(dmap)
                svc, apps = sorted(st["services"]), set(st["apps"])
                for d in devices:
                    apply_device_blocklist(devices, d["name"], svc, apps)
                self._redirect("已把全局默认（%d 个 App、%d 个域名）覆盖到 %d 台设备"
                               % (len(set(st["services"]) | set(st["apps"])),
                                  len(st["domains"]), len(devices)))
            elif self.path == "/migrate_names":
                devices = load_devices()
                moved = migrate_legacy_names(devices)
                if not moved:
                    raise RuntimeError("没有发现旧命名，无需迁移")
                self._redirect("已迁移 %d 项：%s" % (len(moved), "、".join(moved)))
            else:
                self.send_response(404)
                self.end_headers()
                return
        except Exception as e:
            self._redirect("操作失败：%s" % e, ok=False)


def startup_self_check():
    """启动自检：依赖可达性 + 管控清单覆盖率，打到 journal（systemd 日志）。"""
    out = ["=== 上网管控 v%s 启动自检 ===" % VERSION]
    try:
        devices = load_devices()
        names = "、".join(d["name"] for d in devices) or "（无）"
        out.append("设备：%d 台 → %s" % (len(devices), names))
    except Exception as e:
        out.append("设备：读 devices.json 失败（%s）" % e)
    st, _ = ng("GET", "/profiles")
    out.append("计时服务 %s：%s" % (NETGUARD, "正常" if st == 200 else "不可用，HTTP %s" % st))
    st, _ = agh("GET", "/control/status")
    out.append("AdGuard %s：%s" % (ADGUARD, "正常" if st == 200 else "不可用，HTTP %s" % st))
    sup = supported_services(force=True)
    if sup is None:
        out.append("管控清单：拿不到 AdGuard 支持的 App 列表（%s），跳过覆盖率检查"
                   % (SVC_CACHE["note"] or "未知原因"))
    else:
        miss = unsupported_services(sup)
        detail = ("；不支持 %d 个：%s" % (len(miss), "、".join(
            "%s(%s)" % (SERVICE_NAMES[s][0], s) for s in miss))) if miss else "，全部支持"
        out.append("管控清单：%d 个 App，AdGuard 支持 %d 个%s"
                   % (len(ALL_SERVICES), len(ALL_SERVICES) - len(miss), detail))
    try:
        _orphans = find_orphan_rules(load_devices())
        out.append("残留规则：%d 条%s" % (len(_orphans), "（面板删过的域名还留在 AdGuard 里，可在页面上点“清理这些规则”）"
                                          if _orphans else ""))
    except Exception as e:
        out.append("残留规则：检查失败（%s）" % e)
    print("\n".join(out), flush=True)
    return out


if __name__ == "__main__":
    startup_self_check()
    threading.Thread(target=window_check_loop, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
