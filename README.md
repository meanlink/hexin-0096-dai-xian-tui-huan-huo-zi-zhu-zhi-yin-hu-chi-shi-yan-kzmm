# 袋线

袋线向门店退换货自助机下发指引卡，并记录实际显示回执。区域负责人可以在互斥的访客桶内比较两种装袋指引。样本量达标且试验卡渲染失败率过线时，正在排队的终端自动转用常规卡。

## 门店流程

海湾零售在西门店和东门店设有不同固件的退货机。旧流程靠打印值班单轮换指引，试验范围容易叠加，终端重复上报会放大失败率，远程停止也无法解释已经发出的卡。袋线接收门店能力、排期、指引卡和渲染回执，输出带版本与短期签名的指引。

- 值班员用 `viewer / viewer-demo` 取得可投放卡片。
- 店内运营用 `operator / operator-demo` 校验渲染许可、登记显示结果和对账。
- 区域负责人用 `admin / admin-demo` 发布卡和流量切片、停止层或实验、复核熔断恢复。

开发账号和签名密钥用于本地环境。正式投放需提供实例独有的密钥和身份配置。

## 启动

使用 Python 3.11.2 直接运行。

```sh
python3 -m app seed
python3 -m app demo
python3 -m app commands --role operator
python3 -m app call choose-instruction --body '{"kiosk":"STATION-WEST","attempt":"TRY-WEST-01","reason":"change-of-mind","consent":true,"visit":"VISITOR1079"}'
python3 -m app call breaker-readiness --role operator --body '{"experiment":"QUICK-BAG","revision":1}'
python3 -m app call reset-breaker --role admin --body '{"experiment":"QUICK-BAG","revision":1,"previous_generation":1,"verification":"REPAIR-0001"}'
python3 -m unittest -v
```

`demo` 在临时数据库完整复现正常曝光、上报脏访问、熔断与兜底。直接启动 API 使用 `python3 -m app api`。使用 `docker compose up --build --wait` 可同时启动 API、网关、后台巡检、SQLite 备份和审计进程。

熔断冷却后，`reset-breaker` 凭唯一的维修验收单 `verification` 复位：它从能放试验卡的候选机里挑一台做本代次唯一的试放，回执里的 `selection.unverified` 说明两个挑选目标（低白屏率、复测白屏最多的固件）漏验了哪一个。试放只有在许可期内回报成功才恢复分流，失败、超时或迟到的回执都维持常规卡。同一代次被两张单同时提交时只认先到的那次，其余照发常规卡。

HTTP 使用 `POST /session` 登录，并向 `POST /commands/<命令>` 提交 JSON。终端离线恢复后可用 `submit-reconnect-spool` 合并补交回执，服务按行隔离错单并保留出处。终端先调用 `choose-instruction`，显示前把收到的签名交给 `confirm-render-grant` 验证，随后用 `report-render` 签收结果。见 [接口说明](docs/http.md) 和 [门店值班脚本](docs/return-shift.md)。

## 数据与约束

SQLite WAL 保存终端、不可变卡版、互斥层排期、短期投放记录、终态曝光回执、实验熔断与维修单试放。入口分桶和实验分臂使用独立盐；未同意测量或无法解析访客令牌时发常规卡。不同尝试可记录各自的实际表现，同一访客在一个样本窗口内只投一票。停发和实验换版后保留迟到的回执，指标单独标记。同一个维修单只能锚定一次复位，试放回执归原单。使用同一个部署密钥才能在多个服务实例间保持分桶和签名一致。

`domain` 按设备与指引、互斥排期、分流、曝光、熔断归档。事务测试覆盖排期冲突、固件差异、错单隔离和熔断代次。许可证见 [LICENSE](LICENSE)。
