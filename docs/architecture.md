# 结构：三层，各管各的

```
小孩设备（按 IP 识别）
   │ DNS 查询
   ▼
AdGuard Home ── 屏蔽层：blocked services（48 个，四组）+
                 自定义规则（快手/斗鱼/虎牙/4399，以及家长在面板上加的任意域名）
   │ 查询日志（谁在活跃）
   ▼
netguard ── 计时层：档案（IP、每日上限、已用、剩余）+ 每 30 秒 tick；
│          只在档案 IP 最近 5 分钟内有 DNS 查询时才扣时间；
│          断网 = 写一条 AdGuard 托管规则 /.*/$client=<IP>，恢复 = 撤掉它
   │ REST（grant / subtract / pause / resume / profiles / events）
   ▼
panel/app.py ── 聚合层：中文家长面板，只做聚合操作，不存业务状态
               （设备名映射 devices.json 与可用窗口 window.json 除外）
```

- **AdGuard 是事实来源**（屏蔽清单、自定义规则、查询日志）。
- **netguard 是事实来源**（档案、已用、剩余、事件历史，SQLite）。
- 面板每次打开都从这两边实时回读，不用自己的缓存假装状态；两边都成功才算成功，AdGuard 失败会回滚 netguard 一侧。
- 面板无登录，仅限局域网；计时与屏蔽都不依赖面板——面板停了，AdGuard 的屏蔽和 netguard 的计时照常工作。
