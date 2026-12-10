# 上网管控（kid-control）

给家里小孩做的上网管控：**AdGuard Home 屏蔽域名 + netguard 按分钟计时 + 一个中文家长面板**。跑在家里局域网的 Linux 机器上，不依赖任何云服务，不用给小孩设备装 App。

- 屏蔽层：AdGuard Home 的 blocked services（短视频、游戏）+ 自定义规则（快手、斗鱼、虎牙、4399 这类 AdGuard 没有对应服务的，用 `||域名^$client=IP` 实现）。
- 计时层：上游开源项目 [kriskomp/adguard-time-limits](https://github.com/kriskomp/adguard-time-limits)（MIT），本仓库 `netguard/` 是打过补丁的版本（见 `netguard/README.md`）。
- 面板层：`panel/app.py`，Python 标准库 only，无外部依赖，中文界面。

## 功能

- **按 App 开关**：52 个 App 各一个开关，分四组——视频/直播（抖音、快手、B站、YouTube、小红书、爱奇艺、YY、BIGO LIVE、微博等 12 个）、游戏（Minecraft、Roblox、Steam、Epic、斗鱼、虎牙、4399、暴雪、坦克世界等 26 个）、应用市场（酷安、Google Play）、AI 助手（ChatGPT、DeepSeek、通义千问、Gemini、Claude 等 12 个），每组还有总开关。
- **给时间**：+15 / +30 / +60 快捷按钮，自定义 5–480 分钟，−15 扣时间，立即断网 / 按剩余时间恢复。
- **加设备能选 IP**：自动发现局域网里最近出现过的 IP（AdGuard 查询日志 + 本机邻居表），下拉选，支持手输；一台设备多个 IP（如有线 + Wi-Fi）可以都绑进来。
- **按设备限时（v2.4）**：每台设备（按名字，一台可含多个 IP）有自己的每日上限和剩余时间，netguard 里每台设备一个档案（`小孩-<设备名>`），给时间、断网、恢复都按设备来。
- **按设备屏蔽清单（v2.5）**：AdGuard 里每台设备一个客户端（`小孩-<设备名>`，新设备默认复制第一台设备的清单），52 个 App 开关和快手/斗鱼/虎牙/4399 自定义规则都按设备分，互不干扰。
- **按设备周表（v2.5）**：每周时间表按设备分，每台设备周一到周日每天可不一样，默认 07:00–21:30，某天可设全天不开放，窗口外自动断网、回窗口自动恢复，面板上能改，支持跨夜。
- **两层布局（v2.6）**：上层每台设备一张薄卡，只留状态、剩余进度条、给时间、断网/恢复、每日上限；下层“设备设置”默认折叠，标题一行显示摘要（已禁几/52、今天窗口状态），点开才看到屏蔽清单和周表。点开关、给时间后页面回到刚才那台设备/设置区，标签页状态也保留，不再回顶部。
- **页头设备芯片（v2.11）**：页头右边不再是"一个总状态徽章"，而是**每台设备一枚小芯片**——绿色=能上网、红色=已断网、灰色=还没建计时档案，鼠标悬停看详情（如"能上网（还剩 42 分钟）"），点一下直接跳到那台设备的卡。设备多了也只是多几枚芯片、自动换行，不会像聚合徽章那样"一台还在上网就整体显示能上网"而看不出谁被断了。
- **布局收紧（v2.7）**：卡片操作区改成固定网格（第一行 +15/+30/+60，第二行自定义分钟，第三行 −15/立即断网/恢复上网），各种宽度下都不再挤成两行；剩余时间做成大字号指标块；周表改成每台设备一张小表格、每天一行，手机上也不折行；删 IP 从常用卡移到“设备设置”里，避免手滑；桌面端内容宽度从 860 放到 1120，设备卡自动双栏。
- **自定义域名屏蔽（v2.8）**：面板上按设备填任意域名（`||域名^$client=<设备 IP>`，整站拦含子域名），遇到清单里没有的新 App 不用改代码、不用重启；一台设备最多 50 个；家长自己在 AdGuard 里手写的规则不再被面板覆盖。面板写的规则用一对 `! kid-panel-managed begin/end` 注释圈起来（v2.9.1），删域名时整块重建、规则同步消失；历史上留下的残留会被自动检测出来，页面顶部提示并可一键清理。
- **自定义规则的 4 个 App（v2.9.1）**：快手、斗鱼、虎牙、4399 走的是 user_rules，不在 AdGuard 的服务列表里，所以不参与"当前版本是否支持"的对账，不会被误标。
- **版本号**：页脚只留一行 `上网管控 v2.11.0`（一行 19px，只用来确认版本），可管控数量与拆分明细都在这一行的悬停提示里；数字按代码里的清单实时算。连不上 AdGuard 的出错页也显示版本号。页脚不再挂"备用 DNS"这类一次性部署提醒——那类注意事项见下面「安全警告」。
- **最近记录（v2.10.2）**：netguard 的事件日志压成一行中文（时间 · 设备 · 事件 · 细节），只显示最近 12 条，卡片默认折叠、点开才有列表，列表最高 320px 内部滚动 —— 不会再随着用久了把页面拉长。
- **启动自检（v2.9）**：面板启动时向 AdGuard 要 `/control/blocked_services/all`，把"设备台数 / 计时服务 / AdGuard / 清单覆盖率"四行打到 journal（`journalctl -u kid-control -n 20`）。当前 AdGuard 版本不认识的 App 会在页面上标出来（虚线瓦片 + `此版本不支持`，开关禁用），顶部再挂一条黄色提示；"开启全部"会跳过它们并在提示里说明跳过了几个，单个开关点了直接报错——不会让人以为已经管住了。
- **全局默认（v2.10）**：面板上多一块「全局默认（新设备继承）」。它只是一份模板——新加的设备继承里面的 App 开关和自定义域名；已有设备不受影响，需要时点「把这份默认覆盖到全部设备」一次性覆盖。
- **名字不再带"小孩"（v2.10）**：AdGuard 客户端和 netguard 档案名就是设备名（原来默认加 `小孩-` 前缀，现在任何设备都能管）。老部署页面上会提示「发现 N 个设备还用旧命名」，点一下就把客户端和档案改名过来（剩余时间带过来，今日已用重算）。改名之所以不能"直接改"，是因为 AdGuard 和 netguard 都不允许两个客户端/档案共用同一 IP（AdGuard 报 `another client ... uses the same IP`，netguard 报 409），所以实现是「先删旧的、再建新的」，建失败按原样回滚（v2.10.1 修）。
- **只在有活动时扣时间**：设备没开机、没产生 DNS 查询时不扣时间（上游是只要放行就按墙上时间扣，关机也扣）。
- **恢复按剩余时间**：上游的“恢复上网”会把剩余时间写成 100 万分钟（等于不限时），本版改成暂停 / 恢复保留剩余时间。

## 快速开始

下面命令里的 IP 都是示例（`192.168.1.x`），按自己家里的改。

### 1. 装 AdGuard Home，当小孩设备的 DNS

把 AdGuard Home 装在局域网里（Docker 或 systemd 都行），并让小孩设备的 DNS 指向它（路由器 DHCP 下发 AdGuard 的 IP）。在 AdGuard 里按设备建 persistent client，名字是 `小孩-<设备名>`（如 `小孩-华为本`），把该设备的 IP 加进去；屏蔽清单在面板上按设备改，不用进 AdGuard。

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

### 4. 更新到新版本

`/opt/kid-control` 只是部署目录，**不是 git 仓库**，别在里面 `git pull`（会报
"not a git repository"）。更新方式是从源码克隆里拷文件：

```bash
cd ~/kid-control && git pull                    # 换成你自己的克隆目录
cp panel/app.py /opt/kid-control/app.py
systemctl restart kid-control
journalctl -u kid-control -n 20 --no-pager      # 先看启动自检
```

`.service` 有改动时才需要另外 `cp` 一份再 `systemctl daemon-reload`。面板是标准库
only，不用重装依赖；`devices.json` / `window.json` / `custom_domains.json` /
`defaults.json` 都是 `/opt/kid-control` 里的数据文件，覆盖 `app.py` 不会碰它们。

## 配置（环境变量）

面板（`panel/app.py`）全部走环境变量，带默认值，不改代码就能换地址：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ADGUARD_URL` | `http://192.168.200.11:80` | AdGuard Home 地址 |
| `NETGUARD_URL` | `http://127.0.0.1:8089` | netguard（计时）地址 |
| `KID_PROFILE` | （空） | 档案/客户端名前缀。留空时名字就是设备名（v2.10 起默认，任何设备都能管）；老部署想保持 `小孩-<设备名>` 就设成 `小孩`，或用页面上的迁移按钮改名 |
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
