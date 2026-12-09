#!/usr/bin/env python3
"""小孩上网管控 - 家长中文面板（Python 标准库 only，无外部依赖）
底层：AdGuard Home 做域名屏蔽；
计时：adguard-time-limits（netguard，见 ../netguard/）做按分钟断网。
本面板只做聚合操作，不存业务状态（设备名映射除外），
AdGuard 与 netguard 是事实来源。仅限局域网访问，不对外暴露。

配置全部走环境变量（见 README.md 的配置表），不改代码就能换地址：
ADGUARD_URL / NETGUARD_URL / KID_PROFILE / PANEL_PORT / NETGUARD_ENV_PATH
/ LAN_PREFIX / KID_KNOWN_INFRA（JSON，如 {"192.168.1.1": "路由器"}）。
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
PORT = int(os.environ.get("PANEL_PORT", "8898"))
NETGUARD = os.environ.get("NETGUARD_URL", "http://127.0.0.1:8089")
ADGUARD = os.environ.get("ADGUARD_URL", "http://192.168.200.11:80")
PROFILE = os.environ.get("KID_PROFILE", "小孩")
# 局域网前缀：发现 IP、下拉候选只认这个前缀；留空表示不过滤
LAN_PREFIX = os.environ.get("LAN_PREFIX", "192.168.200.")
NETGUARD_ENV_PATH = os.environ.get("NETGUARD_ENV_PATH", "/etc/netguard/netguard.env")
DEVICES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "devices.json")
PROFILE_Q = urllib.parse.quote(PROFILE)

SHORT_VIDEO = ["tiktok", "bilibili", "youtube", "twitch", "xiaohongshu", "vimeo", "dailymotion"]
GAMES = ["minecraft", "roblox", "steam", "epic_games", "origin", "battle_net", "playstation",
         "xboxlive", "nintendo", "activision_blizzard", "electronic_arts", "riot_games",
         "leagueoflegends", "valorant", "ubisoft", "rockstar_games", "gog", "discord"]
CUSTOM_RULES = {
    "video": ["kuaishou.com", "kwai.com"],
    "games": ["douyu.com", "huya.com", "4399.com"],
}
GROUP_NAMES = {"video": "短视频/直播", "games": "游戏"}
GROUP_IDS = {"video": SHORT_VIDEO + ["kuaishou"],
             "games": GAMES + ["douyu", "huya", "4399"]}
# 自定义规则类 App（AdGuard 没有对应服务，用 user_rules 实现），id -> 域名
CUSTOM_SERVICES = {
    "kuaishou": ["kuaishou.com", "kwai.com"],
    "douyu": ["douyu.com"],
    "huya": ["huya.com"],
    "4399": ["4399.com"],
}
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
}
ALL_SERVICES = GROUP_IDS["video"] + GROUP_IDS["games"]
# 局域网里已知的基础设施 IP，出现在发现列表时标注出来，免得家长误选。
# 默认空；用环境变量 KID_KNOWN_INFRA 传 JSON，例如：
# KID_KNOWN_INFRA='{"192.168.1.1": "路由器", "192.168.1.2": "AdGuard"}'
def _load_known_infra():
    raw = os.environ.get("KID_KNOWN_INFRA", "")
    if not raw.strip():
        return {}
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


KNOWN_INFRA = _load_known_infra()


def _load_env():
    """读 netguard 的 env 文件（AdGuard 账号）。文件不存在时返回空 dict，
    调用 AdGuard 会 401，面板会报“读取状态失败”，不要在启动时直接崩掉。"""
    env = {}
    try:
        f = open(NETGUARD_ENV_PATH)
    except OSError:
        return env
    with f:
        for line in f:
            if "=" in line:
                k, v = line.strip().split("=", 1)
                env[k] = v
    return env


ENV = _load_env()
if ENV.get("ADGUARD_USER") and ENV.get("ADGUARD_PASS"):
    AGH_AUTH = "Basic " + __import__("base64").b64encode(
        (ENV["ADGUARD_USER"] + ":" + ENV["ADGUARD_PASS"]).encode()).decode()
else:
    AGH_AUTH = ""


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


def load_devices():
    try:
        with open(DEVICES_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_devices(d):
    with open(DEVICES_FILE, "w") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


WINDOW_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "window.json")
WINDOW_STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "window_state.json")
DEFAULT_WINDOW = {"start": "07:00", "end": "21:30"}


def _valid_hhmm(v, default):
    if isinstance(v, str) and re.match(r"^([01]\d|2[0-3]):[0-5]\d$", v):
        return v
    return default


def load_window():
    try:
        with open(WINDOW_FILE) as f:
            w = json.load(f)
        return {"start": _valid_hhmm(w.get("start"), "07:00"),
                "end": _valid_hhmm(w.get("end"), "21:30")}
    except Exception:
        return dict(DEFAULT_WINDOW)


def save_window(start, end):
    with open(WINDOW_FILE, "w") as f:
        json.dump({"start": start, "end": end}, f, ensure_ascii=False)


def _hhmm_to_min(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def in_window(win, now_min=None):
    """start==end 表示全天开放；start>end 表示跨夜窗口。"""
    s, e = _hhmm_to_min(win["start"]), _hhmm_to_min(win["end"])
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
            return json.load(f)
    except Exception:
        return {"window_blocked": False}


def save_window_state(st):
    try:
        with open(WINDOW_STATE_FILE, "w") as f:
            json.dump(st, f)
    except Exception:
        pass


def window_check_once():
    """每分钟跑一次：窗口外暂停（保留剩余时间），回窗口内只恢复我们暂停的。"""
    win = load_window()
    st = load_window_state()
    try:
        p = get_profile()
    except Exception:
        return
    status = p.get("status")
    if not in_window(win):
        if status == "allowed":
            code, _ = ng("POST", "/profiles/" + PROFILE_Q + "/pause")
            if code == 200:
                st["window_blocked"] = True
                save_window_state(st)
    elif st.get("window_blocked"):
        if status == "blocked":
            code, _ = ng("POST", "/profiles/" + PROFILE_Q + "/resume")
            if code == 200:
                st["window_blocked"] = False
                save_window_state(st)
        elif status == "allowed":
            st["window_blocked"] = False
            save_window_state(st)


def window_check_loop():
    while True:
        try:
            window_check_once()
        except Exception:
            pass
        time.sleep(60)


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def get_profile():
    st, d = ng("GET", "/profiles")
    if st != 200:
        raise RuntimeError("读计时档案失败: %s %s" % (st, d))
    for p in d:
        if p.get("name") == PROFILE:
            return p
    raise RuntimeError("计时档案“小孩”不存在")


def get_client():
    st, d = agh("GET", "/control/clients")
    if st != 200:
        raise RuntimeError("读 AdGuard 客户端失败: %s %s" % (st, d))
    for c in d.get("clients") or []:
        if c.get("name") == PROFILE:
            return c
    raise RuntimeError("AdGuard 客户端“小孩”不存在")


def get_user_rules():
    st, d = agh("GET", "/control/filtering/status")
    if st != 200:
        raise RuntimeError("读自定义规则失败: %s %s" % (st, d))
    return d.get("user_rules") or []


def split_rules(rules):
    """把 netguard 托管的两行（注释 + /.*/$client=...）拆出来原样保留，其余是面板管的规则。"""
    kept, ours = [], []
    i = 0
    while i < len(rules):
        r = rules[i]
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
        ours.append(r)
        i += 1
    return kept, ours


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


def build_panel_rules(ips, enabled_groups):
    rules = []
    for g in ("video", "games"):
        if g in enabled_groups:
            for dom in CUSTOM_RULES[g]:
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


def update_client_and_rules(new_ips, new_blocked, new_custom=None):
    """同时更新 AdGuard 客户端 ids/blocked_services 与自定义规则。失败抛错。
    new_custom 为 None 时沿用现有自定义规则里的屏蔽状态（加/删设备时不改变屏蔽）。"""
    client = get_client()
    old_blocked = list(client.get("blocked_services") or [])
    old_ids = list(client.get("ids") or [])
    if new_custom is None:
        try:
            new_custom = parse_custom_enabled(get_user_rules())
        except Exception:
            new_custom = set()
    client["ids"] = list(new_ips)
    client["blocked_services"] = list(new_blocked)
    st, d = agh("POST", "/control/clients/update", {"name": PROFILE, "data": client})
    if st != 200:
        raise RuntimeError("更新 AdGuard 客户端失败: %s %s" % (st, d))
    try:
        rules = get_user_rules()
        kept, _ours = split_rules(rules)
        new_rules = build_custom_rules(new_ips, new_custom) + kept
        st, d = agh("POST", "/control/filtering/set_rules", {"rules": new_rules})
        if st != 200:
            raise RuntimeError("更新自定义规则失败: %s %s" % (st, d))
    except Exception:
        client["ids"] = old_ids
        client["blocked_services"] = old_blocked
        agh("POST", "/control/clients/update", {"name": PROFILE, "data": client})
        raise


def update_netguard_profile(ips, daily_limit):
    st, d = ng("POST", "/profiles", {"name": PROFILE, "kind": "device",
                                     "ips": list(ips), "daily_limit_min": daily_limit})
    if st != 200:
        raise RuntimeError("更新计时档案失败: %s %s" % (st, d))
    return d


CSS = """
*{box-sizing:border-box}
:root{--bg:#eef1f6;--card:#ffffff;--ink:#111827;--muted:#6b7280;--line:#e5e7eb;
--accent:#2563eb;--accent-dark:#1d4ed8;--green:#16a34a;--green-bg:#dcfce7;
--red:#dc2626;--red-bg:#fee2e2;--amber-bg:#fef3c7;--amber-ink:#92400e;
--blue-bg:#dbeafe;--blue-ink:#1e40af;--radius:20px;
--shadow:0 1px 3px rgba(16,24,40,.06),0 8px 24px rgba(16,24,40,.06)}
body{margin:0;background:var(--bg);color:var(--ink);
font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;-webkit-text-size-adjust:100%}
.wrap{max-width:860px;margin:0 auto;padding:20px 16px 40px}
header.top{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;margin:4px 2px 16px}
h1{font-size:24px;margin:0;letter-spacing:.5px}
.sub{color:var(--muted);font-size:13px;margin:6px 0 0;line-height:1.6}
.badge{display:inline-flex;align-items:center;gap:7px;padding:8px 14px;border-radius:999px;
font-size:14px;font-weight:700;white-space:nowrap;flex:none}
.badge .dot{width:8px;height:8px;border-radius:50%;background:currentColor}
.badge.ok{background:var(--green-bg);color:#15803d}
.badge.bad{background:var(--red-bg);color:#b91c1c}
.hero{background:#111827;color:#fff;border-radius:24px;padding:24px;box-shadow:var(--shadow)}
.hero-main{display:flex;align-items:center;gap:20px}
.ring{position:relative;width:118px;height:118px;flex:none}
.ring svg{transform:rotate(-90deg)}
.ring .ring-num{position:absolute;inset:0;display:flex;flex-direction:column;
align-items:center;justify-content:center}
.ring-num b{font-size:34px;line-height:1}
.ring-num span{font-size:12px;color:#d1d5db;margin-top:4px}
.hero-text{flex:1;min-width:0}
.hero-text .label{font-size:13px;color:#d1d5db}
.hero-text .status-line{font-size:18px;font-weight:700;margin-top:4px}
.hero-text .hint{font-size:13px;color:#d1d5db;margin-top:6px;line-height:1.6}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:20px}
.stat{background:rgba(255,255,255,.08);border-radius:14px;padding:12px 14px}
.stat b{display:block;font-size:20px}
.stat span{font-size:12px;color:#d1d5db}
.grid{display:grid;grid-template-columns:1fr;gap:16px;margin-top:16px}
@media(min-width:720px){.grid{grid-template-columns:1fr 1fr}.span2{grid-column:span 2}}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:20px;box-shadow:var(--shadow)}
.card h2{font-size:17px;margin:0 0 4px}
.card .desc{color:var(--muted);font-size:13px;margin:0 0 16px;line-height:1.6}
.grant-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.grant-grid form{display:contents}
button{font-family:inherit;cursor:pointer}
.btn{min-height:54px;border-radius:14px;border:1px solid #d1d5db;background:#fff;
font-size:17px;font-weight:700;color:var(--ink);padding:10px 8px}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.danger{background:var(--red);border-color:var(--red);color:#fff}
.btn.ghost{background:#fff}
.btn-row{display:flex;gap:10px;margin-top:10px}
.btn-row form{flex:1;display:flex}
.btn-row .btn{flex:1}
.limit-row{display:flex;align-items:center;gap:8px;margin-top:16px;padding-top:16px;
border-top:1px solid var(--line);font-size:15px;flex-wrap:wrap}
.limit-row input{width:84px}
.grant-row{display:flex;align-items:center;gap:8px;margin-top:10px;flex-wrap:wrap}
.grant-row form{display:contents}
.grant-row .btn{min-height:48px;flex:1}
.grant-row .btn.custom{flex:0 0 auto;min-width:64px}
.grant-custom{display:flex;align-items:center;gap:6px;flex:1;min-width:170px}
.grant-custom input{width:76px;flex:none}
.grant-custom span{font-size:14px;color:var(--muted);white-space:nowrap}
.stepper{display:inline-flex;align-items:center;gap:2px}
.stepper button{width:38px;min-height:44px;border:1px solid #d1d5db;background:#fff;
border-radius:10px;font-size:18px;font-weight:700;cursor:pointer}
.stepper input{width:76px;text-align:center}
.unblock-note{font-size:12px;color:var(--muted);white-space:nowrap}
.act-line{font-size:13px;color:var(--muted);margin-top:10px}
.win-state{font-size:13px;color:var(--muted);white-space:nowrap}
input[type=time]{min-height:44px}
.dev-add{display:flex;gap:8px;margin-top:14px;flex-wrap:wrap}
.dev-add input[name="name"]{flex:1 1 110px;min-width:110px}
.dev-add input[list]{flex:2 1 170px;min-width:170px}
.dev-add .btn{flex:0 0 auto;min-height:48px;padding:10px 20px}
@media(max-width:520px){.dev-add{flex-direction:column}.dev-add .btn{width:100%}}
input{font-size:16px;padding:12px;border:1px solid #cbd5e1;border-radius:12px;
font-family:inherit;color:var(--ink);background:#fff}
input:focus{outline:2px solid var(--accent);outline-offset:1px}
.dev-row{display:flex;align-items:center;justify-content:space-between;gap:10px;
padding:13px 2px;border-bottom:1px solid var(--line)}
.dev-row:last-of-type{border-bottom:none}
.dev-name{font-weight:700;font-size:15px}
.dev-ip{font-size:13px;color:var(--muted);font-family:ui-monospace,Menlo,monospace;margin-top:2px}
.btn-sm{min-height:38px;padding:6px 14px;border-radius:10px;border:1px solid #d1d5db;
background:#fff;font-size:14px;color:#374151}
.add-form{display:grid;grid-template-columns:1fr;gap:10px;margin-top:14px}
@media(min-width:720px){.add-form{grid-template-columns:1fr 1fr}}
.add-form .btn{min-height:48px;padding:10px 18px}
.add-form select{width:100%}
select{font-size:16px;padding:12px;border:1px solid #cbd5e1;border-radius:12px;
font-family:inherit;color:var(--ink);background:#fff}
.svc-group-h{font-size:14px;font-weight:700;margin:18px 0 2px;color:#374151}
.seg-tabs{display:flex;gap:4px;background:#e5e7eb;border-radius:12px;padding:4px;margin:16px 0 12px}
.seg-btn{flex:1;min-height:44px;border:none;border-radius:9px;background:transparent;
font-size:15px;font-weight:700;color:#6b7280;padding:10px 6px;font-family:inherit;cursor:pointer}
.seg-btn.active{background:#fff;color:var(--ink);box-shadow:0 1px 3px rgba(16,24,40,.15)}
.seg-count{font-size:12px;font-weight:600;color:var(--muted);margin-left:2px}
.seg-btn.active .seg-count{color:var(--accent)}
.svc-panel{display:none}
.svc-panel.active{display:block}
.svc-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}
@media(min-width:720px){.svc-grid{grid-template-columns:repeat(3,1fr)}}
.svc-tile{background:#f9fafb;border:1px solid var(--line);border-radius:16px;
padding:12px 12px 10px;min-height:96px;display:flex;flex-direction:column;justify-content:space-between;gap:8px}
.svc-tile .tile-top{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
.svc-tile .t-title{font-size:15px;font-weight:700;line-height:1.3}
.svc-tile .t-desc{font-size:11px;color:var(--muted);line-height:1.4;word-break:break-all}
.svc-tile .tile-foot{display:flex;align-items:center;justify-content:space-between;gap:8px}
.svc-tile .pill{margin-top:0}
.svc-tile .switch.sm{width:46px;height:26px}
.svc-tile .switch.sm .knob{width:20px;height:20px}
.svc-tile .switch.sm.on .knob{left:23px}
.svc-row{display:flex;align-items:center;justify-content:space-between;gap:14px;
padding:11px 0;border-bottom:1px solid var(--line)}
.svc-row:last-of-type{border-bottom:none}
.svc-row .t-title{font-weight:700;font-size:15px}
.svc-row .t-desc{font-size:12px;color:var(--muted);margin-top:2px}
.pill.part{background:var(--amber-bg);color:var(--amber-ink)}
.switch.sm{width:52px;height:30px}
.switch.sm .knob{width:24px;height:24px}
.switch.sm.on .knob{left:25px}
.small{color:var(--muted);font-size:13px;line-height:1.7}
.toggle-row{display:flex;align-items:center;justify-content:space-between;gap:14px;
padding:16px 0;border-bottom:1px solid var(--line)}
.toggle-row:last-of-type{border-bottom:none}
.toggle-row .t-title{font-weight:700;font-size:15px}
.toggle-row .t-desc{font-size:13px;color:var(--muted);margin-top:3px;line-height:1.6}
.pill{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:700;margin-top:6px}
.pill.on{background:var(--green-bg);color:#15803d}
.pill.off{background:#f3f4f6;color:var(--muted)}
.switch{width:58px;height:32px;border-radius:999px;background:#d1d5db;border:none;
position:relative;padding:0;flex:none;transition:background .2s}
.switch .knob{position:absolute;left:3px;top:3px;width:26px;height:26px;border-radius:50%;
background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.3);transition:left .2s}
.switch.on{background:var(--green)}
.switch.on .knob{left:29px}
.switch .sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
ul.records{list-style:none;margin:0;padding:0}
ul.records li{padding:11px 2px;border-bottom:1px solid var(--line);font-size:13px;
line-height:1.6;color:#374151;word-break:break-word}
ul.records li:last-child{border-bottom:none}
.msg{padding:13px 16px;border-radius:14px;margin:0 0 16px;font-size:14px;line-height:1.6}
.msg.ok{background:var(--green-bg);color:#14532d}
.msg.err{background:var(--red-bg);color:#7f1d1d}
.note{border-radius:14px;padding:14px 16px;font-size:13px;line-height:1.7;margin-top:12px}
.note.warn{background:var(--amber-bg);color:var(--amber-ink)}
.note.info{background:var(--blue-bg);color:var(--blue-ink)}
footer{margin-top:16px}
"""



def render(msg=None, ok=True):
    try:
        p = get_profile()
        client = get_client()
        blocked = set(client.get("blocked_services") or [])
        rules = get_user_rules()
        enabled = set(blocked) | parse_custom_enabled(rules)
        groups = enabled_groups(blocked)
        names = load_devices()
        try:
            discovered = discover_ips()
        except Exception:
            discovered = []
        st, ev = ng("GET", "/events")
        events = ev if isinstance(ev, list) else []
    except Exception as e:
        err = esc(e)
        agh = esc(ADGUARD)
        return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
                "<title>小孩上网管控</title><style>" + CSS + "</style></head><body><div class=\"wrap\">"
                "<h1>小孩上网管控</h1><div class='msg err'>读取状态失败：" + err + "</div>"
                "<p class='small'>请检查 AdGuard（" + agh + "）与计时服务是否在运行。</p>"
                "</div></body></html>")
    ips = p.get("ips") or []
    win = load_window()
    win_now = in_window(win)
    last_act = ""
    try:
        _st2, dg = ng("GET", "/diagnostics")
        lq = (dg or {}).get("last_queries") or {}
        ts_list = [lq[ip]["time"] for ip in ips if lq.get(ip) and lq[ip].get("time")]
        if ts_list:
            last_act = max(ts_list)
    except Exception:
        last_act = ""
    remaining = p.get("remaining_grant_min", 0)
    used = p.get("used_today_min", 0)
    daily = p.get("daily_limit_min", 0) or 0
    status = p.get("status", "?")
    is_allowed = status == "allowed"
    status_html = ("<span class='badge ok'><span class='dot'></span>能上网</span>" if is_allowed
                   else "<span class='badge bad'><span class='dot'></span>已断网</span>")
    pct = 0.0
    if daily and daily > 0:
        pct = max(0.0, min(1.0, float(remaining) / float(daily)))
    circ = 2 * 3.1415926535 * 52
    dash = circ * (1.0 - pct)
    ring_color = "#22c55e" if is_allowed else "#ef4444"
    rows = ""
    for ip in ips:
        nm = names.get(ip, "")
        rows += ("<div class='dev-row'><div><div class='dev-name'>%s</div>"
                 "<div class='dev-ip'>%s</div></div>"
                 "<form method='post' action='/remove_device'>"
                 "<input type='hidden' name='ip' value='%s'>"
                 "<button class='btn-sm' type='submit' aria-label='删除 %s'>×</button></form></div>"
                 % (esc(nm or "—"), esc(ip), esc(ip), esc(ip)))
    ev_html = ""
    for e in list(reversed(events))[-20:]:
        if isinstance(e, dict):
            ev_html += "<li>%s</li>" % esc(" | ".join("%s=%s" % (k, v) for k, v in e.items()))
        else:
            ev_html += "<li>%s</li>" % esc(e)
    msg_html = ""
    if msg:
        msg_html = "<div class='msg %s'>%s</div>" % ("ok" if ok else "err", esc(msg))

    def toggle_row(group, title, desc):
        ids = GROUP_IDS[group]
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
                "<input type='hidden' name='group' value='%s'>"
                "<input type='hidden' name='on' value='%s'>"
                "<button class='switch %s' type='submit' aria-label='%s%s'>"
                "<span class='knob'></span><span class='sr'>%s</span></button></form></div>"
                % (title, desc, pill, group, val, cls, title, label, label))

    def service_row(sid):
        name, sub = SERVICE_NAMES[sid]
        on = sid in enabled
        pill = ("<span class='pill on'>已屏蔽</span>" if on
                else "<span class='pill off'>已放行</span>")
        val = "0" if on else "1"
        label = "放行" if on else "屏蔽"
        return ("<div class='svc-tile'><div class='tile-top'><div>"
                "<div class='t-title'>%s</div>"
                "<div class='t-desc'>%s</div></div>"
                "<form method='post' action='/toggle_service'>"
                "<input type='hidden' name='service' value='%s'>"
                "<input type='hidden' name='on' value='%s'>"
                "<button class='switch sm %s' type='submit' aria-label='%s%s'>"
                "<span class='knob'></span><span class='sr'>%s</span></button></form></div>"
                "<div class='tile-foot'>%s</div></div>"
                % (esc(name), esc(sub), sid, val, "on" if on else "", name, label, label, pill))

    def service_list(group):
        return ("<div class='svc-grid'>" + "".join(service_row(sid) for sid in GROUP_IDS[group]) + "</div>")

    ips_set = set(ips)
    opt_html = ""
    shown = 0
    for d in discovered:
        ip = d["ip"]
        if ip in ips_set or ip in KNOWN_INFRA or shown >= 12:
            continue
        nm = names.get(ip)
        if nm:
            label = "%s · %s" % (ip, nm)
        elif d.get("mac"):
            label = "%s · …%s" % (ip, d["mac"].replace(":", "")[-4:])
        else:
            label = "%s · 未知设备" % ip
        opt_html += "<option value='%s'>%s</option>" % (esc(ip), esc(label))
        shown += 1

    n_video = sum(1 for s in GROUP_IDS["video"] if s in enabled)
    n_games = sum(1 for s in GROUP_IDS["games"] if s in enabled)
    if last_act:
        _day, _t = last_act[:10], last_act[11:16]
        _label = "今天" if _day == time.strftime("%Y-%m-%d") else _day
        act_html = "<div class='act-line'>最后活动：%s %s</div>" % (_label, _t)
    else:
        act_html = "<div class='act-line'>最近半小时无活动</div>"
    win_state = "在时间段内" if win_now else "在时间段外，已暂停"
    window_form_html = ("<form class='grant-row' method='post' action='/window'><span>可用时间段</span>"
        "<input type='time' name='start' value='%s' required><span>–</span>"
        "<input type='time' name='end' value='%s' required>"
        "<button class='btn-sm' type='submit'>保存</button>"
        "<span class='win-state'>%s</span></form>" % (esc(win["start"]), esc(win["end"]), win_state))

    html = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>小孩上网管控</title><style>""" + CSS + """</style></head><body>
<div class="wrap">
<header class="top"><div><h1>小孩上网管控</h1></div>""" + status_html + """</header>
""" + msg_html + """
<section class="hero">
<div class="hero-main">
<div class="ring">
<svg width="118" height="118" viewBox="0 0 118 118">
<circle cx="59" cy="59" r="52" fill="none" stroke="rgba(255,255,255,.15)" stroke-width="10"/>
<circle cx="59" cy="59" r="52" fill="none" stroke=\"""" + ring_color + """\" stroke-width="10" stroke-linecap="round"
stroke-dasharray="%.1f" stroke-dashoffset="%.1f"/>
</svg>
<div class="ring-num"><b>""" % (circ, dash) + esc(round(remaining, 1)) + """</b><span>分钟剩余</span></div>
</div>
<div class="hero-text">
<div class="label">剩余时间</div>
<div class="status-line">""" + ("能上网" if is_allowed else "已断网") + """</div>
<div class="hint">今日已用 """ + esc(round(used, 1)) + """ 分钟 · 每日上限 """ + esc(daily) + """ 分钟</div>
</div>
</div>
<div class="stats">
<div class="stat"><b>""" + esc(round(used, 1)) + """</b><span>今日已用（分钟）</span></div>
<div class="stat"><b>""" + esc(round(remaining, 1)) + """</b><span>剩余（分钟）</span></div>
<div class="stat"><b>""" + esc(daily) + """</b><span>每日上限（分钟）</span></div>
</div>
</section>

<div class="grid">
<section class="card">
<h2>给时间</h2>
<div class="grant-row">
<form method="post" action="/grant"><input type="hidden" name="minutes" value="15"><button class="btn" type="submit">+15</button></form>
<form method="post" action="/grant"><input type="hidden" name="minutes" value="30"><button class="btn primary" type="submit">+30</button></form>
<form method="post" action="/grant"><input type="hidden" name="minutes" value="60"><button class="btn" type="submit">+60</button></form>
<form method="post" action="/grant" class="grant-custom"><input type="number" name="minutes" value="45" min="5" max="480" aria-label="自定义分钟"><span>分钟</span><button class="btn custom" type="submit">给</button></form>
</div>
<div class="grant-row">
<form method="post" action="/subtract"><input type="hidden" name="minutes" value="15"><button class="btn" type="submit">−15</button></form>
<form method="post" action="/block"><button class="btn danger" type="submit">立即断网</button></form>
<form method="post" action="/unblock"><button class="btn ghost" type="submit">恢复上网</button></form>
<span class="unblock-note">按剩余时间恢复</span>
</div>
<form class="grant-row" method="post" action="/daily_limit"><span>每日上限</span><span class="stepper"><button type="button" onclick="stepLimit(-15)">−</button><input id="daily_input" type="number" name="minutes" value=\"""" + esc(daily) + """\" min="0" max="1440" aria-label="每日上限分钟"><button type="button" onclick="stepLimit(15)">+</button></span><span>分钟</span><button class="btn-sm" type="submit">保存</button></form>
""" + window_form_html + """
</section>

<section class="card">
<h2>设备（""" + str(len(ips)) + """ 台）</h2>
""" + rows + act_html + """
<form class="dev-add" method="post" action="/add_device">
<input name="name" placeholder="名字，如：平板" required>
<input list="ip_list" id="ip_input" name="ip" placeholder="选 IP 或手输，如 """ + esc(LAN_PREFIX + "60") + """\" required>
<datalist id="ip_list">""" + opt_html + """</datalist>
<button class="btn primary" type="submit">添加</button></form>
</section>

<section class="card span2">
<h2>禁用清单</h2>
""" + toggle_row("video", "短视频/直播", "抖音、快手、B站、YouTube、TikTok、小红书等") + """
""" + toggle_row("games", "游戏", "Minecraft、Roblox、Steam、Epic、暴雪、拳头等") + """
<div class="seg-tabs" role="tablist">
<button type="button" class="seg-btn active" data-group="video" onclick="showSvcGroup('video')">短视频/直播 <span class="seg-count">""" + str(n_video) + """/8</span></button>
<button type="button" class="seg-btn" data-group="games" onclick="showSvcGroup('games')">游戏 <span class="seg-count">""" + str(n_games) + """/21</span></button>
</div>
<div class="svc-panel active" id="panel-video">
""" + service_list("video") + """
</div>
<div class="svc-panel" id="panel-games">
""" + service_list("games") + """
</div>
</section>

<section class="card span2">
<h2>最近记录</h2>
<ul class="records">""" + (ev_html or "<li>暂无记录</li>") + """</ul>
</section>
</div>

<footer>
<div class="note warn">备用 DNS 未去掉时可能绕过管控</div>
</footer>
</div>
<script>
function stepLimit(d){
  var el=document.getElementById('daily_input');
  var v=parseInt(el.value||'0',10)+d;
  if(v<0)v=0; if(v>1440)v=1440;
  el.value=v;
}
function showSvcGroup(g){
  var btns=document.querySelectorAll('.seg-btn');
  for(var i=0;i<btns.length;i++){btns[i].classList.toggle('active',btns[i].getAttribute('data-group')===g);}
  var panels=document.querySelectorAll('.svc-panel');
  for(var j=0;j<panels.length;j++){panels[j].classList.toggle('active',panels[j].id==='panel-'+g);}
}
</script>
</body></html>"""
    return html

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _redirect(self, msg, ok=True):
        q = urllib.parse.urlencode({"msg": msg, "ok": "1" if ok else "0"})
        self.send_response(303)
        self.send_header("Location", "/?" + q)
        self.end_headers()

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/?"):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            msg = qs.get("msg", [None])[0]
            ok = qs.get("ok", ["1"])[0] == "1"
            body = render(msg, ok).encode()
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

    def do_POST(self):
        f = self._form()
        try:
            if self.path == "/grant":
                mins = int(f.get("minutes", "0"))
                if not 5 <= mins <= 480:
                    raise RuntimeError("给时间须在 5–480 分钟之间")
                win = load_window()
                if not in_window(win):
                    raise RuntimeError("不在可用时间段（%s–%s）内，给时间等窗口开了才生效" % (win["start"], win["end"]))
                st, d = ng("POST", "/profiles/" + PROFILE_Q + "/grant", {"minutes": mins})
                if st != 200:
                    raise RuntimeError("给时间失败: %s %s" % (st, d))
                self._redirect("已加 %d 分钟，剩余约 %.1f 分钟" % (mins, d.get("remaining_grant_min", 0)))
            elif self.path == "/subtract":
                mins = int(f.get("minutes", "0"))
                st, d = ng("POST", "/profiles/" + PROFILE_Q + "/subtract", {"minutes": mins})
                if st != 200:
                    raise RuntimeError("扣时间失败: %s %s" % (st, d))
                self._redirect("已扣 %d 分钟，剩余约 %.1f 分钟" % (mins, d.get("remaining_grant_min", 0)))
            elif self.path == "/block":
                st, d = ng("POST", "/profiles/" + PROFILE_Q + "/pause")
                if st != 200:
                    raise RuntimeError("断网失败: %s %s" % (st, d))
                self._redirect("已断网，剩余时间已保留")
            elif self.path == "/unblock":
                st, d = ng("POST", "/profiles/" + PROFILE_Q + "/resume")
                if st != 200:
                    raise RuntimeError("恢复失败: %s %s" % (st, d))
                self._redirect("已恢复上网，剩余约 %.1f 分钟（按剩余时间）" % d.get("remaining_grant_min", 0))
            elif self.path == "/daily_limit":
                mins = int(f.get("minutes", "0"))
                if not 0 <= mins <= 1440:
                    raise RuntimeError("每日上限须在 0–1440 分钟之间")
                p = get_profile()
                update_netguard_profile(p.get("ips") or [], mins)
                self._redirect("每日上限已改为 %d 分钟" % mins)
            elif self.path == "/window":
                start = _valid_hhmm(f.get("start") or "", "")
                end = _valid_hhmm(f.get("end") or "", "")
                if not start or not end:
                    raise RuntimeError("时间格式不对，用 HH:MM，例如 07:00")
                save_window(start, end)
                window_check_once()
                self._redirect("可用时间段已改为 %s–%s" % (start, end))
            elif self.path == "/add_device":
                name = (f.get("name") or "").strip()
                ip = (f.get("ip") or "").strip() or (f.get("ip_pick") or "").strip()
                try:
                    ipaddress.IPv4Address(ip)
                except Exception:
                    raise RuntimeError("IP 格式不对：%s" % ip)
                p = get_profile()
                ips = list(p.get("ips") or [])
                if ip in ips:
                    raise RuntimeError("这个 IP 已经在管控里了")
                client = get_client()
                blocked = list(client.get("blocked_services") or [])
                new_ips = ips + [ip]
                update_netguard_profile(new_ips, p.get("daily_limit_min", 60))
                try:
                    update_client_and_rules(new_ips, blocked)
                except Exception:
                    update_netguard_profile(ips, p.get("daily_limit_min", 60))
                    raise
                names = load_devices()
                names[ip] = name
                save_devices(names)
                self._redirect("已添加设备 %s（%s）" % (name, ip))
            elif self.path == "/remove_device":
                ip = (f.get("ip") or "").strip()
                p = get_profile()
                ips = list(p.get("ips") or [])
                if ip not in ips:
                    raise RuntimeError("这个 IP 不在管控里")
                if len(ips) <= 1:
                    raise RuntimeError("至少要留 1 台设备，不能全删")
                client = get_client()
                blocked = list(client.get("blocked_services") or [])
                new_ips = [x for x in ips if x != ip]
                update_netguard_profile(new_ips, p.get("daily_limit_min", 60))
                try:
                    update_client_and_rules(new_ips, blocked)
                except Exception:
                    update_netguard_profile(ips, p.get("daily_limit_min", 60))
                    raise
                names = load_devices()
                names.pop(ip, None)
                save_devices(names)
                self._redirect("已删除设备 %s" % ip)
            elif self.path == "/toggle_group":
                group = f.get("group")
                on = f.get("on") == "1"
                if group not in GROUP_IDS:
                    raise RuntimeError("未知的分组")
                p = get_profile()
                ips = list(p.get("ips") or [])
                client = get_client()
                blocked = set(client.get("blocked_services") or [])
                custom = parse_custom_enabled(get_user_rules())
                g_adguard = [s for s in GROUP_IDS[group] if s not in CUSTOM_SERVICES]
                g_custom = [s for s in GROUP_IDS[group] if s in CUSTOM_SERVICES]
                if on:
                    blocked |= set(g_adguard)
                    custom |= set(g_custom)
                else:
                    blocked -= set(g_adguard)
                    custom -= set(g_custom)
                update_client_and_rules(ips, sorted(blocked), custom)
                self._redirect("“%s”已%s" % (GROUP_NAMES[group], "开启" if on else "关闭"))
            elif self.path == "/toggle_service":
                svc = f.get("service")
                on = f.get("on") == "1"
                if svc not in ALL_SERVICES:
                    raise RuntimeError("未知的 App")
                p = get_profile()
                ips = list(p.get("ips") or [])
                client = get_client()
                blocked = set(client.get("blocked_services") or [])
                custom = parse_custom_enabled(get_user_rules())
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
                update_client_and_rules(ips, sorted(blocked), custom)
                self._redirect("“%s”已%s" % (SERVICE_NAMES[svc][0], "屏蔽" if on else "放行"))
            else:
                self.send_response(404)
                self.end_headers()
                return
        except Exception as e:
            self._redirect("操作失败：%s" % e, ok=False)


if __name__ == "__main__":
    threading.Thread(target=window_check_loop, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
