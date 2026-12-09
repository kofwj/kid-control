# netguard（计时层，打过补丁的上游版）

上游：[kriskomp/adguard-time-limits](https://github.com/kriskomp/adguard-time-limits)（MIT，Copyright (c) 2026 kriskomp），按设备 IP 做上网时间限制：给 N 分钟，用完就通过一条 AdGuard 自定义规则拒掉该 IP 的全部 DNS 查询。

## 本仓库改了什么（v2.3 补丁）

上游有两个行为在小孩管控这个场景下是错的，补丁只改这两处，其余原样：

1. **关机也扣时间**。上游 `scheduler_tick` 每 30 秒对所有 `allowed` 的档案无条件扣时间，设备没开机也扣。补丁改成：device 类档案每 tick 先查 AdGuard 查询日志，只有档案里任一 IP 在最近 `ACTIVITY_WINDOW_MIN` 分钟（默认 5）内有查询才扣；查询日志取不到时按老行为扣（fail-open，并记 warning），不让监控故障悄悄停表。
2. **“恢复上网”等于不限时**。上游 `/unblock` 是 `grant_minutes(name, 10**6)`，剩余直接变 100 万分钟。补丁新增两个接口，原有接口不动：
   - `POST /profiles/{name}/pause`：断网，但**保留**剩余时间（上游 `/block` 会把剩余清零）。
   - `POST /profiles/{name}/resume`：恢复，不加时间；如果剩余是之前误加的 100 万分钟，会把它收敛到 `每日上限 − 今日已用`。

## 文件

- `app.py` / `db.py`：补丁后的完整文件（可直接部署）。
- `netguard-v23-patch.py`：补丁脚本。在一份干净的上游 clone 里执行，它用精确字符串替换改 `app.py` / `db.py`，每处替换都校验出现次数，改完打印确认。建议优先用这个脚本打补丁，而不是直接拷这两个文件，这样上游版本变了也能看到哪处对不上。
- `netguard.service`：作者家里的 systemd unit（端口 8089；上游默认 8088，作者家里 8088 已被占用）。按自己情况改端口和路径。
- 上游 `.env.example`：示例文件，AdGuard 密码填好后存到 `/etc/netguard/netguard.env`（600），不要提交。

## 部署

见根目录 `README.md` 的“快速开始”第 2 步。只依赖上游的 `requirements.txt`（FastAPI + uvicorn 等），另需一个 AdGuard 专用 API 账号（不要用主管理员账号）。
