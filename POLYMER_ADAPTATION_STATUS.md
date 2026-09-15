# 高分子 LIMS 适配记录

更新时间：2026-09-15。此文件不包含密码、Cookie 或登录令牌。

## 范围与现状

站点：http://www.polymerpicc.fudan.edu.cn/lims ，Genee LIMS 页面版本 2.24.1。新增 `polymer` 站点配置，原 `nanofab` 默认行为保留。全程为 Python HTTP / Node 加密及协议客户端，不使用 Computer Use。

已使用用户提供的本站账号成功登录，Cookie 独立存放于 `lims_polymer_cookie.txt`，并由 Git 忽略。密码未写入代码或配置。后续优先复用已保存会话。

## 登录流程与证据

1. 读取 `/lims/login` 中的 `/uno/oauth/authorize` 入口，保留 client_id 与 redirect_uri，规范编码嵌套查询参数。
2. 请求该入口，建立 UNO 前置会话。
3. 获取 `/uno/rsa.pub`，用 Node 内置 crypto 的 RSA PKCS#1 v1.5 加密密码；明文只通过子进程标准输入传递。
4. POST JSON 至 `/uno/api/v1/gapper/token/account`，包含 username、加密后的 password、`key=database`。
5. 检查 accessToken；若要求改密码或补资料则停止，不自行处理。
6. 请求 `/uno/oauth/sign`，携带 access_token、client_id、redirect_uri，跟随本站回调建立 LIMS 会话。
7. 从 LIMS 页面验证登录成功，而不是仅以取得 UNO token 判断成功。

公开前端证据（构建文件名可能随部署变化）：

- `/uno/config.json`：UNO 服务 baseUrl。
- `/uno/assets/index.6bf88fe3.js`：token/account 接口。
- `/uno/assets/Login.615fd604.js`：OAuth sign 流程。
- `/uno/assets/index.97a4ad10.js`：database 登录参数。
- `/uno/assets/RSA.6a511bdb.js`：公钥路径及 JSEncrypt 加密方式。

实现文件：`lims_sites.py`、`uno_auth.py`、`uno_crypto.cjs`。Cookie 名及域按站点隔离；当前用户 ID 从页面解析，不硬编码。

## 网络与请求节奏

环境代理访问该站点多次超时，直连可用；HTTPS 探测返回 TLS unrecognized name，故使用用户提供的 HTTP 地址，没有关闭证书验证。

密集请求会收到 HTTP 429。为 polymer 设置 0.4 秒请求间隔；首次 MCP 连续验证发现每次热重载客户端会重置实例计时，导致个人预约查询偶发失败。现将计时移至不参与客户端热重载的站点模块，同一进程内跨客户端、跨工具共享节奏。修复后连续读取、切换微纳再切回高分子，个人预约均成功。多进程和外部浏览器请求仍可能触发站点限流，不保证永不出现 429。

仪器搜索改用原生 `!equipments/index` 表单的 name/search 字段，后续分页 GET；空关键词先清空服务器保存的筛选条件。避免关键词搜索遍历所有设备。

## 真实验证结果

通过 MCP stdio JSON-RPC 子进程完成：

- initialize、站点列表调用成功。
- polymer 登录状态有效。
- 搜索“激光直写”返回设备 88：激光直写光刻机 Direct Write Optical Lithography System。
- 个人预约读取返回 1 条；页面显示 2026-09-15 11:05–11:58，设备 88。该卡片没有编辑入口，返回 component_id=null、can_edit=false、can_cancel=false。
- 设备 88 对应日历 101；2026-09-17 至 09-18 的排期读取返回 3 条记录。
- 在上述范围依据已读排期选空闲时段，创建预约 dry_run 成功，完成认证、冲突检查和预约表单加载；未提交预约表单或 Socket 事件。
- nanofab 登录状态及个人预约读取仍成功；切回 polymer 个人预约读取仍成功。

此前 Python 直接调用也已读到 2026-09-15 的 8 条排期。2026-09-16 09:00–10:00 预检被 09:15–12:15 占用正确拦截，不能把冲突拦截当作提交故障。

## 实测边界及后续

高分子平台新增预约的真实提交、修改保存、取消删除均未执行。复用了微纳平台已验证的通用表单/队列和管理实现，但这不等于本站所有写入已验证。现有个人预约没有编辑入口，因此也不能用它完成修改/取消预检。

下一次用户明确要求真实预约时，应先查询目标设备及排期，再提交一次并读回核验；遇到结果不明不自动重发。修改/取消须使用本站个人页实际返回的可编辑 component_id。设备与组件 ID 不跨站点使用。

原微纳测试预约 70890 已在先前用户要求下取消，本次适配没有重建或更改任何预约。微纳历史调试和基理相关调查保留在 `MCP_RESERVATION_STATUS.md`，本次不重复推断历史结论。

离线测试覆盖：站点 Cookie/域隔离、请求路由、个人编辑链接归属、不可编辑卡片的日期解析、MCP 站点参数、未知站点拒绝、UNO 加密/回调/强制修改流程，以及跨工具请求节奏。使用 `python3 -m unittest discover -q` 运行。
# 2026-09-15 验证码流程补充

一次真实 MCP 新增预约尝试被平台以“验证码错误！”拒绝，没有成功预约。
目标为设备 88（激光直写光刻机），2026-09-16 20:42–21:00。
表单含空 captcha 字段；同会话 POST `!eq_reserv/index`，携带
`_ajax=1&_object=get_captcha&_event=click`，实测返回 JSON data 内的 SVG。

新增人工验证码两阶段流程：create 返回 captcha_required，保留原客户端和表单；
submit_reservation_captcha 接收用户输入后提交并沿用精确排期核验。
会话内存保存五分钟，单次消费，不自动识别验证码，不自动重试写入。
等待期间阻止本 MCP 对同站点的其他调用以保护日历上下文；重启需重新准备。
新增测试覆盖不提前提交、原表单延续、过期/会话变化、单次消费及站点隔离。
人工输入后的真实提交已验证：同一 MCP stdio 进程调用
`lims_submit_reservation_captcha` 后成功，并在排期中精确匹配当前用户和起止时间。
预约组件 ID 为 `523331`，设备 `88`，2026-09-16 20:42–21:00，状态“已预约”，
`confirmed_in_schedule=true`。验证码内容不记录。48 项 Python 测试通过。
这是用户要求保留的真实预约，勿为测试而取消或重复创建。修改/取消写入仍未在高分子站实测。
