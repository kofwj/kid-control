# 部署验证记录（2026-12-09，作者家里实测）

> 以下 IP、域名结果均为作者家里的**示例**（局域网 `192.168.200.0/24`，AdGuard `192.168.200.11`，面板装在 `192.168.200.5`），按自己家里的改。密码、令牌不在任何记录里，只存服务器上的 `/etc/netguard/netguard.env`（600）。

## 1. AdGuard 小孩客户端

- persistent client `小孩`，ids = 两台设备 IP（示例：`192.168.200.201`、`192.168.200.52`，同一台华为笔记本的有线 + Wi-Fi），tag `user_child`。
- `filtering_enabled` / `parental_enabled` / `safebrowsing_enabled` 全开，SafeSearch 全开。
- blocked services 25 个（事先对照 AdGuard 官方 `services.json` 逐个核对过都存在）：短视频 7 个（tiktok、bilibili、youtube、twitch、xiaohongshu、vimeo、dailymotion），游戏 18 个（minecraft、roblox、steam、epic_games、origin、battle_net、playstation、xboxlive、nintendo、activision_blizzard、electronic_arts、riot_games、leagueoflegends、valorant、ubisoft、rockstar_games、gog、discord）。
- 自定义规则 5 条（只对小孩的 IP 生效）：`||kuaishou.com^`、`||kwai.com^`、`||douyu.com^`、`||huya.com^`、`||4399.com^`。快手没有对应的 AdGuard 服务，只能走自定义规则。
- 注意：首次加客户端时 `safesearch_enabled` 字段没生效（回读 false），改用 `clients/update` 按 `safe_search` 对象补开后才为 true。

## 2. 真实 DNS 验证

从服务器以小孩设备的源 IP 发查询，查 AdGuard querylog 回放：

| 域名 | 结果 |
|---|---|
| douyin.com / bilibili.com / roblox.com / youtube.com | `0.0.0.0`，FilteredBlockedService |
| kuaishou.com / 4399.com | `0.0.0.0`，FilteredBlackList（自定义规则） |
| scratch.mit.edu / google.com | 放行，返回真实 IP |
| 对照设备查 douyin.com | 拿到真实 IP（只对小孩生效，大人不受影响） |

## 3. 计时（netguard，:8089）

- 上游 clone 自 `kriskomp/adguard-time-limits`，端口从默认 8088 改到 8089（作者家里 8088 已被占用）。
- `/healthz` 200；`/diagnostics` 的 `in_sync: true`。
- grant / subtract / pause / resume 实测：给 6 分钟再扣 6 分钟，剩余分毫不差地回来；pause 后 blocked、剩余不变；resume 后 allowed、剩余不变（上游 `/block` 会清零剩余，`/unblock` 会写成 100 万分钟，见补丁说明）。

## 4. 三个 v2.3 根因验证

- **恢复不限时**：根因是上游 `/unblock` = `grant_minutes(name, 10**6)`；改前实测剩余 999997.5 分钟。改后断网→恢复走一圈，剩余保持 60.0 不变。
- **没开机扣时间**：根因是上游 `scheduler_tick` 每 30 秒无条件扣。证据：AdGuard 查询日志翻 3 万条回溯到前一天 23:45，小孩设备当天只有 8 条查询，全在 15:11 的 2 秒内（安装时的 DNS 探测），另一 IP 当天零查询；5 分钟空扣观测，已用 29.5→34.5。补丁后 10 分钟观测（设备保持关机），已用 0.0、剩余 60.0 一动不动；当天空扣的 35 分钟已清零。
- **可用时间段**：窗口临时改 00:00–00:01 立刻变 blocked，窗口外给时间被拒；改回 07:00–21:30 恢复 allowed；另把结束时间设到 16:02、全程不碰面板，16:03 再查已是 blocked，证明是后台线程在工作。

## 5. 面板（:8898）

- `GET /` 200；加设备（加测 192.168.200.99 再删）时 netguard ips、AdGuard client ids、user_rules `$client` 列表三处同步；改每日上限 90→60；给时间 +15/−15；分组开关关游戏组时 blocked 25→7、自定义规则只剩快手 2 条，再开全回。
- 每日上限、单 App 开关（Steam 关再开，blocked 25→24→25）、自定义给时间往返均用 curl 走真实接口测过，不是静态页。
- 面板无登录（与上游一致），仅限局域网。

## 6. 已知问题 / 未堵口子

- 路由器 DHCP 如还下发备用 DNS（如运营商 DNS），设备可能绕过 AdGuard，须只下发 AdGuard 一个 DNS 才彻底。
- 上游只官方测过 AdGuard v0.107.x，作者在 v1.0.2 上实测 API 全通。
- DNS 层是软管控：拦不住硬编码 IP、DoH/VPN、流量卡、已建立的连接。
- 长时间看视频、5 分钟以上没产生新 DNS 查询时不扣时间；真实 21:30 边界、设备真正在用时扣不扣时间，待设备开机后复核。
