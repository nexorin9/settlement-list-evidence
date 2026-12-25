# 病案修正申请写入接口规范（amendment-api）

> 结算清单填报取证系统 → 院内病案编码系统的写回通道。编码员在桌面工具里
> 逐条勾选差异结论后，工具把结论按**幂等键**提交成院内病案系统的**修正申请**，
> 回执号回流本地台账。本轮院内端点不可实连，本文档即正式协议约定；
> 测试用 `httpx.MockTransport` 本地协议替身（替身只进 `tests/`）。

## 1. 端点

| 项 | 值 |
|---|---|
| 方法 | `POST` |
| URL | `{CODING_BASE_URL}/api/v1/amendment-requests` |
| 凭据位 | 环境变量 `CODING_BASE_URL`（端点基址）、`CODING_API_TOKEN`（Bearer 令牌） |
| 超时 | 客户端默认 30s（可配）；超时按「状态未知」分档处理 |

凭据一律从环境变量 / 配置读取，不硬编码、不入库；缺凭据显式报缺哪一项。

## 2. 请求头

| 头 | 值 | 说明 |
|---|---|---|
| `Authorization` | `Bearer $CODING_API_TOKEN` | 身份令牌 |
| `Idempotency-Key` | `<sha256 hex>` | 幂等键，见 §4；**重试必须复用同一键** |
| `Content-Type` | `application/json` | 请求体编码 |

## 3. 请求体字段规范

```json
{
  "encounter_no": "病例号-住院流水号",
  "items": [
    {
      "field": "出院诊断.主要诊断",
      "current_value": "急性ST段抬高型心肌梗死 / 急性前壁心肌梗死",
      "suggested_value": "急性ST段抬高型心肌梗死",
      "basis_refs": [
        {
          "record_id": "REC-EXAMPLE-CASE-0001",
          "para_no": 4,
          "start_index": 128,
          "char_len": 22,
          "quote": "……原文片段……"
        }
      ],
      "rule_id": "R4"
    }
  ],
  "dict_version": "2026-11 版疾病编码字典"
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `encounter_no` | string | 是 | 权威键 = 病例号 + 住院流水号 |
| `items[].field` | string | 是 | 清单字段名（域.字段 口径） |
| `items[].current_value` | string | 是 | 清单侧当前值（= 本地 `list_value`） |
| `items[].suggested_value` | string | 是 | 建议改成的值（= 本地 `home_value`） |
| `items[].basis_refs[]` | object | 是 | 出处数组，字段见下；**出处为空的条目不得提交** |
| `items[].basis_refs[].record_id` | string | 是 | 原文记录 id |
| `items[].basis_refs[].para_no` | int | 是 | 段落号 |
| `items[].basis_refs[].start_index` | int | 是 | 起始字符偏移 |
| `items[].basis_refs[].char_len` | int | 是 | 覆盖字符数 |
| `items[].basis_refs[].quote` | string | 是 | 原文摘录 |
| `items[].rule_id` | string | 是 | 判定规则 id（规则表登记项） |
| `dict_version` | string | 是 | 字典版本快照（提交时刻冻结） |

## 4. 幂等键

单条修正项幂等键（字段顺序固定、连接符固定 `|`、UTF-8、sha256 hex digest）：

```
sha256(encounter_no | rule_id | field | current_value | dict_version)
```

请求级幂等键：各条目键**排序去重**后以 `|` 拼接，再整体 sha256。
排序保证与条目顺序无关；任一条目内容变更都会改变请求级键。

键与时间戳、重试次数、窗口会话**无关**——同一批结论在不同时间、不同进程、
不同窗口会话下算出同一个键。

存储层按「键 + 内容哈希」双重判重：内容（`suggested_value`、`basis_refs`
等不进键的字段）变了，不得复用旧回执。内容哈希 = sha256(规范化 JSON 请求体)。

## 5. 响应规范

成功（2xx）：

```json
{"receipt_no": "AM-2026-000123", "status": "accepted", "message": "已受理"}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `receipt_no` | string | 回执号，回流本地台账 |
| `status` | string | `accepted`（受理）/ `rejected`（院内驳回，终态结论） |
| `message` | string | 可读说明 |

## 6. 错误码表与重试策略

| HTTP | 语义 | 客户端行为 | 本地落库 |
|---|---|---|---|
| 2xx `accepted` | 受理成功 | 结束 | 回执回流台账，状态 → 已提交 |
| 2xx `rejected` | 院内驳回 | 结束（不重试） | 状态 → 已驳回（终态，原样记录） |
| 409 | 同幂等键申请已存在 | **复用既有回执**（响应体含原 `receipt_no`），不产生第二份申请 | 回执回流台账，状态 → 已提交 |
| 400 / 422 等其余 4xx | 请求被服务端拒绝 | **不重试**（尝试次数 = 1） | `submission_status = "失败"`，五态保持待确认，待人工核对 |
| 5xx | 服务端错误 | 指数退避重投 ≤2 次（最多 3 次尝试），**复用同一幂等键** | 耗尽后 `submission_status = "状态未知"`，五态不擅自改 |
| 超时 / 传输错误 | 网络不可达 | 同 5xx 档：退避重投 ≤2 次 | 耗尽后 `submission_status = "状态未知"`，待人工核对 |

退避时长：`0.5s × 2^(已试次数-1)`（0.5s、1.0s；测试可注入 0）。

## 7. 重投安全边界

`resubmit_case` 只允许在 `submission_status` 为「状态未知」或「失败」时发起，
且**复用同一幂等键**（请求级内容哈希与最近一次尝试一致时）；
内容已变更 → 拒绝重投（须重新走人工确认流程），不复用旧回执。

## 8. 本地实现落点

| 模块 | 职责 |
|---|---|
| `src/settle_evidence/adapters/amendment.py` | 协议客户端、幂等键组装、失败分档 |
| `src/settle_evidence/state/idempotency.py` | 幂等键与内容哈希纯函数 |
| `src/settle_evidence/state/store.py` | verdicts / ledger_entries / audit_events 落库 |
| `src/settle_evidence/state/submit.py` | 提交编排、人工确认门、重投边界 |
| `src/settle_evidence/state/ledger.py` | 台账查询与历史回填（纯查询，不预填不勾选） |
| `tests/test_amendment.py`、`tests/test_submit.py` | MockTransport 协议替身断言 |
