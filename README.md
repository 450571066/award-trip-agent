# Award Trip Agent

无需 API Key 的多城市里程票规划器。它通过 Flightpoints MCP 搜索奖票，在本地应用
信用卡转点规则、综合成本排序和 stopover 提示，并把结果作为 Codex MCP 工具提供。

## 已支持

- 经济舱、豪华经济舱、商务舱和头等舱
- 多航段、日期浮动、人数和指定里程计划
- 同时比较最多 6 条直飞或停留路线
- Amex、Chase、Capital One、Citi、Bilt 航空转点伙伴筛选
- 已知非 1:1 转点比例和转点步长
- 信用卡积分余额约束及可支付状态
- 积分估值、税费、经停次数综合排序
- Aeroplan、Atmos、ANA stopover 规则提示
- 详情接口失败降级、路线故障隔离和网络重试
- 航空公司验票链接及缓存时间标记
- 每次 MCP 搜索自动生成可打开的响应式 HTML 报告，包含机场、机型、逐段舱等提醒、
  商务舱产品预估、积分税费、余额状态与验票链接
- 可选按机场或执飞航司代码排除结果
- 本地 HTML 报告（默认写入 Git 忽略的 `reports/`）

## 安装到 Codex

需要 Python 3.10+、`curl` 和 Codex CLI，不需要 API Key 或 Python 第三方依赖。

```bash
git clone https://github.com/YOUR_USERNAME/award-trip-agent.git
cd award-trip-agent
codex mcp add award-trip-agent -- python3 "$PWD/award_trip_agent.py" mcp
```

新开一个 Codex 对话后，可以直接说：

> 用 Amex 和 Chase 积分，比较从纽约经伦敦、阿姆斯特丹或都柏林停留
> 5 天再去巴黎的商务舱奖票，1 个人，日期前后浮动 3 天。

MCP 工具：

- `plan-award-trip`：精查一条直飞或多航段路线。
- `compare-award-routes`：横向比较最多 6 条路线，并保证结果中尽量保留每条路线的
  最佳方案。

如果本次对话是在安装或升级前开始的，请新开一个 Codex 对话，让客户端重新读取 MCP
工具 schema；命令行无需重启即可使用。

## 命令行使用

```bash
cd award-trip-agent

# 单条多城市路线
python3 award_trip_agent.py plan example-trip.json --output result.json

# 伦敦、阿姆斯特丹、都柏林三条路线比较
python3 award_trip_agent.py compare example-routes.json --output comparison.json

# 自动化测试
python3 -m unittest -v
```

主要配置：

- `segments`：每段的 `origin`、`destination`、`date`。
- `routes`：路线比较时使用，每条包含 `name` 和 `segments`。
- `cabin`：`economy`、`premium_economy`、`business` 或 `first`。
- `banks`：`amex`、`chase`、`capital_one`、`citi`、`bilt`。
- `bank_balances`：可选积分余额，例如 `{"amex": 100000, "chase": 50000}`；
  填写余额会自动启用对应体系。
- `programmes`：可选硬性白名单，例如 `["AC", "AF/KL"]`。
- `delta`：每段日期前后浮动天数。
- `point_value_cents`：每积分估值，默认 1.5 美分。
- `excluded_airports`：可选 IATA 机场代码排除列表。
- `excluded_airlines`：可选执飞航司代码排除列表。

MCP 每次调用都会在项目的 `reports/` 目录生成一份自包含
HTML，并在工具响应中返回可打开的 `resource_link`。商务舱产品评价是根据航司和机型
做出的保守预估，不代表具体航班座椅版本已确认。

## 可选的本机个人配置

个人默认值可以放在仓库外的 `~/.config/award-trip-agent/config.json`：

```bash
mkdir -p ~/.config/award-trip-agent
cp config.example.json ~/.config/award-trip-agent/config.json
```

```json
{
  "cabin": "business",
  "banks": ["amex"],
  "bank_balances": {"amex": 100000},
  "excluded_airports": ["LHR"],
  "excluded_airlines": ["BA"]
}
```

该文件不会进入仓库，也不会发送给 Flightpoints。每次工具调用中明确提供的参数优先于
个人配置；没有个人配置时，MCP 使用中性默认值，不排除任何机场或航司。
可选的 `agent_preferences` 对象可保存本地工作流设置，不会合并到航班查询。

仓库只跟踪空白的 `config.example.json`。不要把真实配置复制到该示例文件；根目录下的
`config.json` 和 `user-config.json` 也已加入 Git 忽略规则，作为额外防护。

## 数据边界

Flightpoints 免费结果是缓存发现数据，不是出票库存。搜索请求会发送机场、日期、人数、
舱位、日期浮动和最低座位数；详情请求还会发送航空计划和是否限定直飞。`banks`、
`bank_balances` 与本地转点规则不会发送给 Flightpoints。

余额检查会返回 `funded`、`insufficient`、`ratio_unconfirmed` 或
`manual_split_required`。最后一种表示同一个航空计划可能需要从多个银行体系拆分转入，
工具不会在没有通用线性求解器的情况下把它误报成不可行。

所有转点都不可逆。结果中的 stopover 总价仍按分段出票计算，只有在航空公司 multi-city
页面重新定价后才能确认是否可按单张 stopover 奖票出票。转点前必须复查日期、每个长航段
舱位、座位数、积分和税费。

信用卡规则最后核对于 2026-07-30，来源为
[American Express](https://global.americanexpress.com/rewards/transfer?request_type=authreg_mr)、
[Chase](https://www.chase.com/content/chase-ux/en/personal/credit-cards/education/basics/how-to-transfer-chase-ultimate-rewards-points)、
[Capital One](https://www.capitalone.com/learn-grow/money-management/venture-miles-transfer-partnerships/) 和
[Citi](https://www.citi.com/credit-cards/money-management/citi-thankyou-rewards-faqs)、
[Bilt](https://www.bilt.com/)。
超过 60 天未更新时，工具会自动标记规则过期。
