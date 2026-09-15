# LIMS MCP 预约流程状态与复盘

**更新日期**：2026-09-15（Asia/Shanghai）
**项目**：`lims_mcp`
**目标**：通过原生 MCP / 网络协议预约，不使用 Computer Use、浏览器自动化或浏览器代提交。

**最新状态（2026-09-15）**：用户随后明确要求取消新增预约。已通过 MCP 成功取消组件 70890（RIE-10NR 15:30–16:00），并核验个人列表及原时段日历均无该组件。新进程复查确认其他三条预约保留。下文创建成功的记录是历史验证结果，该半小时目前已取消。取消功能已完成真实写入验证；修改功能仍只完成线上预检和本地写入测试。

## 当前结果：MCP 预约已成功

后续已新增个人预约管理：`lims_get_my_reservations`、`lims_update_reservation`、`lims_cancel_reservation`。个人页查询与编辑/取消预检已通过真实 MCP 入口验证，前后 4 条预约未变动；修改和删除提交使用本地测试验证，没有在线上取消或挪动已有机时。详见 `RESERVATION_MANAGEMENT_PLAN.md`。

本轮通过 `mcp_server.py` 的 stdio JSON-RPC `tools/call → lims_create_reservation` 创建了真实预约：

| 字段 | 已验证结果 |
| --- | --- |
| 仪器 | RIE-10NR，equipment_id=50 |
| 日历 | calendar_id=36 |
| 日期 / 时段 | 2026-09-15 15:30:00–16:00:00，中国标准时间 |
| 预约人 | 当前用户，user_id=1563 |
| 新建预约组件 ID | 70890 |
| 队列与排期 | 收到成功回执；组件 ID、用户 ID 和起止时间匹配 |
| 独立复查 | 新启 MCP 进程查询，仍能读到这条预约 |
| 执行方式 | Python HTTP + Node.js Socket.IO Polling，无浏览器 |

原始目标是 15:00–16:00。用户此前已在网页预约 15:00–15:30，本轮 MCP 补齐 15:30–16:00，所以目标一小时现已覆盖。14:00–15:00 也是此前的网页预约，不计作 MCP 成功。

本轮进行了两次最终队列提交：首次采用标准客户端和统一会话，但仍缺少正确日历上下文，被拒绝；发现并修复日历视图问题后，第二次成功。中间的表单诊断未发送预约事件。成功后没有再次提交。

## 关键定位：日历上下文没有真正对齐

此前复盘把“cal_week_rel 已补入”“协议和 Cookie 差异已排除”当作事实，结论过早。真实诊断发现：

1. `get_equipment_schedule()` 请求 `!calendars/calendar/36.list`。该平台会保存所选视图，后续裸日历地址可能渲染列表。
2. 创建预约仍按周视图组织表单。此前代码只在裸日历页面中碰巧找到周视图 ID 时才补字段，找不到也继续提交。
3. 实测“排期查询 → 获取预约上下文”后，`cal_week_rel` 缺失；因此不能用单独的周视图解析测试证明完整流程已对齐。
4. 周视图页面还同时包含 overlay 的 ID 与真正的周视图 table ID。旧正则只找任意 `id="calweek_..."`，也可能取到 overlay；新代码限定 `<table>`，测试覆盖两者并存。
5. 当前显式请求 `.week`。线上有时在切换请求后下一次渲染才反映所选视图，因此必要时再请求裸日历地址一次。仍无有效周表格则停止。
6. 从正确 table 取得当次 `cal_week_rel`，沿用同次设备页的 `browser_id`、`form_token`，用于表单与队列事件。

**证据边界**：同一标准 Socket.IO 客户端在修正日历上下文前拒绝、修正后成功，强烈支持日历上下文错误是最后一个关键阻塞。没有服务器内部日志，不能进一步声称已经知道哪一行线上授权代码判定失败；也没有回滚 Cookie/协议修复再做破坏性对照，因此不能断言此前其他修复完全没有作用。

## 本轮实际代码改动

| 文件 / 部分 | 改动与目的 |
| --- | --- |
| `fudan_lims.py` HTTP | 移除只发送 Cookie、不接收 Set-Cookie 的 curl HTTP/2 分支；统一使用 cookie-aware urllib，会处理重定向、错误响应和删除 Cookie，并保存到本机。 |
| TLS | 恢复证书校验，线上连接已验证可用。 |
| 登录判断 | 网络错误和非成功 HTTP 状态不再被当作已登录。 |
| 日历上下文 | 显式选择周视图、必要时重新渲染、只取 table ID；无有效上下文就停止。 |
| Socket 参数解析 | 从返回脚本的 query 提取实际连接参数，不再用事件表单推导；只解析受限字符串字面量，不执行页面 JavaScript。 |
| `socket_bridge.cjs` | 使用 Socket.IO 客户端处理握手、默认命名空间、Engine.IO 3 心跳与 Polling；移除 Python 手写 WebSocket/Socket.IO 状态机。 |
| 会话共享 | Python 把 Cookie 属性通过 stdin 传给 Node；Node 按域、路径、有效期和 secure 属性处理，每次响应更新 jar，回传 Set-Cookie 更新供 Python 保存。 |
| 重复提交保护 | 单连接、禁用自动重连、预约事件最多发送一次；回执超时标记“结果待核实”，不自动重发。 |
| 回执核验 | 忽略明确属于其他 uuid 的回执；正式成功后核对预约人 ID、时间和回执提供的 component_id。 |
| `package.json` / lock | 固定 socket.io-client 2.5.0、tough-cookie 6.0.0；本地测试服务器使用 socket.io 2.5.1。 |
| `diag.py` | 默认只读；显式 --prepare-form 才执行两步表单准备，不发送最终 Socket 事件，输出脱敏的一致性结果。 |
| 测试与 README | 补充真实本机协议服务测试、视图持久化/重新渲染、Cookie 轮换/删除、身份与回执匹配测试；更新依赖说明。 |

Cookie 与 ticket 不放入 Node 命令行参数，不写入诊断日志。业务 IPC 中的 Cookie 更新仅供内部会话维护。Node 的 HTTP 请求会拒绝重定向，避免旧 XHR 库在跳转时丢失 Cookie agent。

部署需 Python 3.8+、Node.js 18+，在本目录执行：

```sh
npm ci --ignore-scripts
```

本机依赖已安装。Python 标准库负责 HTTP 与 MCP，预约不再是“只有 Python、无 Node 依赖”。

## 当前工作流程

1. MCP 接收仪器、开始时间、结束时间、备注。
2. 检查登录与排期冲突。
3. 打开设备页并建立明确的周视图上下文。
4. `insert_component` 打开预约表单，提取字段与项目选择。
5. `component_form.submit` 返回临时票据与队列脚本。
6. 从脚本中解析实际 query、ticket 和表单，交给标准 Socket.IO 客户端。
7. 单次发送 `yiqikong-reserv`，等待 `yiqikong-reserv-reback`。
8. 成功时调用 `refreshComponent`；业务拒绝时调用 `reservComponentFailed`。
9. 查询实际日历组件，核验 ID、预约人及起止时间后报告成功。

`dry_run=true` 到打开预约表单为止，不进行第 5–8 步。诊断的 `--prepare-form` 可走到第 5 步，但第 6 步之前停止；它不是严格的只读 HTTP 操作，可能产生服务器临时表单状态。

## 已执行验证

- Python：`python3 -m unittest discover -v`，18 项通过，不访问真实 LIMS。
- Node：`npm test`，2 项通过；连接本机真实 Socket.IO / Engine.IO 3 服务。
- Node 测试验证：Cookie 更新随后被发送、一个连接只发一次预约、客户端 ping/pong、过滤其他 uuid、超时不重连、不重复预约、脱敏 trace 不带测试凭证。
- Python 测试验证：Cookie 在重定向/403 中更新、删除后不恢复、文件权限 0600、Socket Cookie 导入、query 独立解析、未知 JS 表达式拒绝、列表到周视图切换、延迟重新渲染、缺少周视图停止、其他用户或其他组件不能被误认为成功。
- 线上表单诊断：query user 与 currentUserId 一致；query ticket 与事件 ticket 一致；ticketId、calendar_id、browser_id、form_token 与当次上下文一致。
- 线上写入：通过 MCP stdio 成功创建组件 70890。
- 线上独立读取：新启 MCP 进程读到该用户的 15:00–15:30 和 15:30–16:00 两段预约。

## 公开 GitHub 源码线索

公开仓库能帮助理解设计，但不能视作线上部署的确切版本。保留以下线索供后续维护。

### unpc/srms

仓库：[unpc/srms](https://github.com/unpc/srms)

- [component_form_submit.phtml](https://github.com/unpc/srms/blob/main/modules/calendars/views/calendar/component_form_submit.phtml)：页面生成连接 query，发送 yiqikong-reserv，按业务回执调用 refreshComponent / reservComponentFailed。此前错误地把两步 AJAX 成功等同预约完成，后来已纠正。
- [tube.php](https://github.com/unpc/srms/blob/main/modules/calendars/libraries/cli/tube.php)：worker 取得任务，注入服务间凭证，调用 API_YiQiKong::actionAddComponent，再回传 yiqikong-reserv-reback。
- [api/calendar.php](https://github.com/unpc/srms/blob/main/modules/calendars/libraries/api/calendar.php)：postCommitComponent 从 agent_id 建立当前用户，以 user_id / 当前用户确定 organizer，执行日历组件授权和保存；成功回执含 component_id，也支持相邻预约合并。
- [api/yiqikong.php](https://github.com/unpc/srms/blob/main/modules/yiqikong/libraries/api/yiqikong.php)：非 ctrl-reserve 请求进入日历 API。公开版本的 _checkAuth 失败使用 1001“请求非法”；_checkValid 可返回 1002“您没有权限进行该操作”。不能仅凭报错文本就判定为 ticket 校验失败。
- [calendar.bak.php](https://github.com/unpc/srms/blob/main/modules/calendars/controllers/calendar.bak.php)：另一版表单实现显式生成 agent_id/user_id、cal_week_rel、ticketId，并将用户 ID、email、ctime 等加密成 ticket。它与线上观测到的字段存在明显差别，更说明不能照搬公共版本中的身份字段。
- [application/private/js/socket.io.js](https://github.com/unpc/srms/blob/main/application/private/js/socket.io.js)：公开版本头部标注 Socket.IO v2.2.0。线上 bundle 已确认是旧版 Socket.IO 协议族；本地固定 2.5.0 为兼容实现，没有证明线上 bundle 与它逐字节相同。线上 bundle 内出现的“2.1.2”是内部编解码库版本，不能当作 Socket.IO 版本。

### genee-projects/yiqikong-deploy

仓库：[genee-projects/yiqikong-deploy](https://github.com/genee-projects/yiqikong-deploy)

- [Nginx 预约服务配置](https://github.com/genee-projects/yiqikong-deploy/blob/a1ffb4d9b0da156c6e5ae17b6f9ac1b6e8412320/etc/nginx/sites-enabled/yiqikong-reserve)
- [DNS / 服务名配置](https://github.com/genee-projects/yiqikong-deploy/blob/a1ffb4d9b0da156c6e5ae17b6f9ac1b6e8412320/etc/dnsmasq.d/yiqikong)

这些说明预约队列可以是独立服务，但不能据此推断“只能通过浏览器隐藏状态预约”。此次纯 MCP 成功已经证明浏览器自动化并非必要条件。

## 历史尝试与纠正

- 设备检索已修复分页及文本链接，RIE-10NR 对应 50。
- 已将不存在的直接新增接口改为真实两步表单 + 异步队列流程。
- 用户选的关联项目是“--”，对应 project=0，网页成功事件也如此；无需强制项目。
- 曾尝试补 agent_id/user_id/organizer，未解决；当前不强加这些字段。
- 曾模仿 Chrome UA、Referer、Fetch headers、io Cookie、字段顺序、WebSocket Upgrade 和 HTTP/2，仍失败。这些失败不能单独证明每个因素均已排除。
- 旧手写 EIO3 心跳方向不正确，并会额外主动发送默认命名空间连接包；本轮已由标准客户端替代。
- 旧 HTTP/2 分支没有接收 Cookie，不能宣称会话完整一致；本轮移除。
- 最重要的纠正：不能以存在“补 cal_week_rel”的代码来认定真实请求一定带对了该字段；必须覆盖前置排期查询对视图状态的影响及 overlay/table 区别。
- “用户没有仪器权限”与“隐藏队列鉴权是唯一剩余原因”都不是已证实结论，不能继续作为当前状态。

## 后续维护边界

- 此次实测证明该仪器、账号和时段的原生 MCP 预约成功，不等于所有仪器的额外表单、审批、跨日预约均已验证。
- 当前成功核验要求精确时段。平台如把相邻预约自动合并为更大区间，可能保守返回“结果待核实”；应先按 component_id 查询，不自动重试。
- 超时、成功回执后的确认失败，也要先查排期，不能因客户端报错就认定服务器没写入。
- 调试优先使用默认只读 diag；需要表单上下文时使用 --prepare-form。不要为调试重复运行 book_rie.py，它会尝试真实写入。
- 本轮没有再次请求更换密码、没有使用 Computer Use、没有重写 Git 历史或提交代码。

## 凭证与版本库

`lims_cookie.txt` 在本机保存为 Cookie jar，权限 0600，已被忽略且已从 Git 索引移除。这不会清除已有历史提交中的凭证；本轮未重写历史。本文件不记录 Cookie 值、Socket ticket 或可复用会话 ID。
