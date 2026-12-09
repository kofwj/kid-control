# 小孩上网管控（kid-control）

给家里小孩做的上网管控：**AdGuard Home 屏蔽域名 + netguard 按分钟计时 + 一个中文家长面板**。跑在家里局域网的 Linux 机器上，不依赖任何云服务，不用给小孩设备装 App。

- 屏蔽层：AdGuard Home 的 blocked services（短视频、游戏）+ 自定义规则（快手、斗鱼、虎牙、4399 这类 AdGuard 没有对应服务的，用 `||域名^$client=IP` 实现）。
- 计时层：上游开源项目 [kriskomp/adguard-time-limits](https://github.com/kriskomp/adguard-time-limits)（MIT），本仓库 `netguard/` 是打过补丁的版本（见 `netguard/README.md`）。
- 面板层：`panel/app.py`，Python 标准库 only，无外部依赖，中文界面。

## 功能

- **按 App 开关**：29 个 App 各一个开关（抖音、快手、B站、YouTube、TikTok、小红书、Minecraft、Roblox、Steam、Epic、斗鱼、虎牙、4399 等），另有短视频 / 游戏两组总开关。
- **给时间**：+15 / +30 / +60 快捷按钮，自定义 5–480 分钟，−15 扣时间，立即断网 / 按剩余时间恢复。
- **加设备能选 IP**：自动发现局域网里最近出现过的 IP（AdGuard 查询日志 + 本机邻居表），下拉选，支持手输；一台设备多个 IP（如有线 + Wi-Fi）可以都绑进来。
- **可用时间段**：每日一个可用窗口，默认 07:00–21:30，窗口外自动断网、回窗口自动恢复，面板上能改，支持跨夜。
- **只在有活动时扣时间**：设备没开机、没产生 DNS 查询时不扣时间（上游是只要放行就按墙上时间扣，关机也扣）。
- **恢复按剩余时间**：上游的“恢复上网”会把剩余时间写成 100 万分钟（等于不限时），本版改成暂停 / 恢复保留剩余时间。

## 快速开始

下面命令里的 IP 都是示例（`192.168.1.x`），按自己家里的改。

### 1. 装 AdGuard Home，当小孩设备的 DNS

把 AdGuard Home 装在局域网里（Docker 或 systemd 都行），并让小孩设备的 DNS 指向它（路由器 DHCP 下发 AdGuard 的 IP）。在 AdGuard 里建一个 persistent client，名字和下面 `KID_PROFILE` 一致，把小孩设备的 IP 加进去。

### 2. 装上游 adguard-time-limits，再打补丁

```bash
git clone https://github.com/kriskomp/adguard-time-limits.git /opt/netguard
cd /opt/netguard
python3 -m venv venv && venv/bin/pip install -r requirements.txt
cp .env.example /etc/netguard/netguard.env   # 填真实的 AdGuard 地址、用户名和密码，不要提交
```

打本仓库的补丁（在 `/opt/netguard` 里执行，改动见 `netguard/netguard-v23-patch.py`）：

```bash
python3 netguard-v23-patch.py
```

补丁只改 `app.py` / `db.py`，新增 `/pause`（断网但保留剩余时间）、`/resume`（恢复但不加时间）两个接口，并让 device 类档案只在最近 5 分钟内有 DNS 查询时才扣时间；原有 `/grant` / `/subtract` / `/block` / `/unblock` 接口原样保留。

装 systemd 服务（本仓库 `netguard/netguard.service`，注意端口：上游默认 8088，本仓库的示例 unit 用 8089，因为作者家里 8088 已被占用；按自己情况改）：

```bash
cp netguard/netguard.service /etc/systemd/system/netguard.service
systemctl daemon-reload && systemctl enable --now netguard
```

### 3. 装家长面板

```bash
mkdir -p /opt/kid-control && cp panel/app.py /opt/kid-control/app.py
cp panel/devices.example.json /opt/kid-control/devices.json   # 按实际设备改
cp panel/window.example.json /opt/kid-control/window.json     # 可用时间段
cp panel/kid-control.service /etc/systemd/system/kid-control.service
systemctl daemon-reload && systemctl enable --now kid-control
```

打开 `http://<装面板的机器 IP>:8898/`。

## 配置（环境变量）

面板（`panel/app.py`）全部走环境变量，带默认值，不改代码就能换地址：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ADGUARD_URL` | `http://192.168.200.11:80` | AdGuard Home 地址 |
| `NETGUARD_URL` | `http://127.0.0.1:8089` | netguard（计时）地址 |
| `KID_PROFILE` | `小孩` | AdGuard 客户端名与 netguard 档案名，须两边一致 |
| `PANEL_PORT` | `8898` | 面板端口 |
| `NETGUARD_ENV_PATH` | `/etc/netguard/netguard.env` | 存 AdGuard 账号的文件（600 权限，只放服务器上，不进仓库） |
| `LAN_PREFIX` | `192.168.200.` | 局域网前缀，IP 发现只认这个前缀；留空不过滤 |
| `KID_KNOWN_INFRA` | （空） | JSON，如 `{"192.168.1.1": "路由器"}`，发现列表里给基础设施 IP 加标注 |

netguard 本身的变量见 `上游 `.env.example`（随上游 clone 自带），另加 `ACTIVITY_WINDOW_MIN`（默认 5，扣时间判活跃的窗口）和 `TICK_SECONDS`（默认 30）。

## 安全警告

- **面板无登录**（和上游一致）。仅限局域网访问，**不要把 8898 / 8089 转发到公网**，也不要反代出去还不加认证。
- **DNS 层是软管控**：拦不住硬编码 IP、DoH / DoT、VPN、流量卡、已经建立的连接。只能防“正常用浏览器 / App 上网”的小孩。
- **备用 DNS 会绕过管控**：如果路由器 DHCP 还下发了第二个 DNS（如运营商 DNS），设备可能绕过 AdGuard。想彻底管住，DHCP 只下发 AdGuard 一个 DNS。
- 密码、令牌只放服务器上的 `/etc/netguard/netguard.env`（600），绝不进仓库；`.gitignore` 已覆盖 `*.env`、`devices.json`、`window.json`、`data/` 等。

## 已知局限

- 长时间看视频、5 分钟以上没产生新 DNS 查询时，时间不会扣（DNS 层看不到这种流量，只能按 DNS 活动代理判断）。
- 可用时间段目前是单窗口 v1（每天一个窗口），周末不同窗口、多时间段还没做。
- 面板与 netguard 都只认 IP，不认 MAC：设备 IP 变了要重新加（建议在路由器上给小孩设备绑固定 IP）。

## 上游致谢与 LICENSE

- 计时层上游：[kriskomp/adguard-time-limits](https://github.com/kriskomp/adguard-time-limits)，MIT License，Copyright (c) 2026 kriskomp。`netguard/app.py` / `db.py` 是上游代码 + 本仓库的 v2.3 补丁，上游 LICENSE 在 `netguard/` 的说明里引用，补丁脚本见 `netguard/netguard-v23-patch.py`。
- 本仓库其余部分（家长面板 `panel/`、文档）同样用 MIT License，见根目录 `LICENSE`。
- AdGuard Home 是 AdGuard 的产品，与本项目无关。

## 验证

见 `docs/VERIFICATION.md`（部署实测记录，里面的 IP 均为作者家里的示例）和 `docs/architecture.md`（三层结构）。
