# CRM 线索：增删改查 + 外部渠道幂等入库

【S2-CRM-013】会员空间平台 · Stage ii 数据与权限底座 · 模块：CRM 核心对象。

本仓库只实现本单范围：`crm/api/leads.py` 的五个端点、`crm/services/lead_service.py` 的业务规则、
Pydantic schema、Alembic 迁移与 pytest + httpx 测试。演示数据全部虚构，不含任何真实个人信息或企业信息。

## 一、技术栈与目录

Python 3.11+（本机 3.14 实跑）· FastAPI · SQLAlchemy 2 · Alembic · PostgreSQL 16 · Redis · pytest。

```
crm/
  api/leads.py          5 个端点：手工 CRUD + /intake（只做鉴权、参数绑定、状态码）
  services/lead_service.py  业务规则：乐观锁、软删除状态门禁、幂等协议、org 隔离
  schemas.py            Pydantic v2：严格校验、未知字段拒绝、UTC+Z 序列化
  models.py             crm_lead（统一审计列；软删除；updated_at 即乐观锁令牌）
  errors.py             统一错误信封与全部错误码
  iam.py                S2-IAM 未就绪时的桩依赖（X-Org-Id / 权限码）
  redis_store.py        crm:idem:lead:{key} 幂等存储（claim → 建库 → finalize）
  config.py             只从环境变量读配置
  clock.py              可冻结的 UTC 时钟（CRM_NOW 仅测试/演示）
migrations/             Alembic 环境与 0001_crm_lead
tests/                  pytest（真 PostgreSQL + 真迁移；Redis 用 fakeredis 覆盖依赖）
scripts/                serve_demo / demo_http / concurrency_demo / migration_three_steps 等
evidence/               本机实跑原始输出
```

## 二、端点

前缀 `/api`（`CRM_API_PREFIX` 可改）。数据范围一律来自 `X-Org-Id`；缺失或空白 **401**，不默认放行全租户。

| 方法 | 路径 | 权限码 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/crm/leads` | `crm.lead.write` | 工作人员手工新建，`status=new` |
| GET | `/api/crm/leads/{id}` | `crm.lead.read` | 详情；不存在 / 已软删 / 别的 org 一律 404 |
| PATCH | `/api/crm/leads/{id}` | `crm.lead.write` | 修改；`updated_at` 乐观锁，冲突 409 |
| DELETE | `/api/crm/leads/{id}` | `crm.lead.delete` | 软删除；仅 `new / disqualified / recycled`，否则 409 |
| POST | `/api/crm/leads/intake` | `crm.lead.intake` | 内部渠道入库；`Idempotency-Key` 24h 幂等 |

`status / owner_user_id / assigned_at / follow_up_due_at` 不能经 PATCH 修改（由线索状态流转工单的
分配、跟进接口负责），传入（哪怕 `null`）返回 **422 `CRM_LEAD_FIELD_IMMUTABLE`**。

### 手工新建

```bash
curl -s -X POST http://127.0.0.1:8097/api/crm/leads \
  -H 'Content-Type: application/json' \
  -H 'X-Org-Id: 11111111-1111-4111-8111-111111111111' \
  -H 'X-Actor-Id: 33333333-3333-4333-8333-333333333333' \
  -H 'X-Actor-Permissions: crm.lead.write crm.lead.read crm.lead.delete crm.lead.intake' \
  -d '{"source":"walk_in","company_name":"示范一号科技有限公司","contact_name":"张示范","mobile":"13800000001","demand_summary":"需要 20 个工位","initial_score":60}'
```

响应（201，时间戳一律 UTC `Z`；id/org_id 为 UUID 字符串）：

```json
{"id":"93b54d26-...","org_id":"11111111-...","source":"walk_in","status":"new",
 "company_name":"示范一号科技有限公司","initial_score":60,
 "created_at":"2026-12-13T15:12:36.941460Z","updated_at":"2026-12-13T15:12:36.941460Z", "...":"..."}
```

字段全部可选（工单字面）；本实现不替调用方编造数据，只校验"给了就得像样"：未知字段 422、
超长 422、`initial_score` 超出 0–100 或超 BIGINT 422、手机号格式非法 422。没有格式约束的
文本字段，全空白字符串 strip 后按"未填"存 `null`（`mobile` 有格式约束，空白仍是 422）；
含 NUL（`\u0000`）或无法编码为 UTF-8 的文本 422（PostgreSQL text 存不了
NUL，放过去会在 INSERT 时变成 500）；`source` 会 strip + 小写归一，**归一化后**仍须 ≤32 字符
（`"İ".lower()` 会变成 2 个字符，不能只校验原始长度）。

### 修改（乐观锁）

```bash
curl -s -X PATCH http://127.0.0.1:8097/api/crm/leads/$LEAD_ID \
  -H 'Content-Type: application/json' -H "X-Org-Id: $ORG" -H "X-Actor-Permissions: $PERMS" \
  -d '{"updated_at":"2026-12-13T15:12:36.941460Z","company_name":"改名后的示范一号"}'
```

- `updated_at` 必填（客户端最后读到的版本），缺失/`null` → 422 `CRM_LEAD_UPDATED_AT_REQUIRED`，
  不带时区 / 不可解析 → 422 `CRM_VALIDATION_ERROR`。
- 与服务端不一致 → **409 `CRM_LEAD_VERSION_CONFLICT`**，`details` 同时给
  `expected_updated_at` 与 `current_updated_at`。
- 实现是 `SELECT ... FOR UPDATE` 行锁 + 事务内比较 + 提交，不是"先读后写"的裸比较；
  并发两个 PATCH 只有一个成功（`evidence/concurrency.txt` 8 并发：1×200 + 7×409）。
- 每次成功写入都会把 `updated_at` 严格推进（至少 +1µs），避免同一微秒内两次写让令牌失效。

### 删除

```bash
curl -s -X DELETE http://127.0.0.1:8097/api/crm/leads/$LEAD_ID \
  -H "X-Org-Id: $ORG" -H "X-Actor-Permissions: crm.lead.delete"
```

- 只做软删除：写 `deleted_at / deleted_by`，行仍在库里；之后 GET/PATCH/DELETE 都 404。
- 当前状态不在允许集合 → **409 `CRM_LEAD_NOT_DELETABLE`**，`details` 给 `status` 与
  `allowed_statuses`，且不留下任何删除痕迹。

### 内部渠道入库

```bash
curl -s -X POST http://127.0.0.1:8097/api/crm/leads/intake \
  -H 'Content-Type: application/json' \
  -H 'X-Org-Id: 11111111-1111-4111-8111-111111111111' \
  -H 'X-Actor-Permissions: crm.lead.intake' \
  -H 'X-Caller-Service: website' \
  -H 'Idempotency-Key: 7f1c0a2b-4d3e-4f5a-9b6c-0d1e2f3a4b5c' \
  -d '{"source":"website_form","source_detail":"官网表单","company_name":"示范二号机器人有限公司","contact_name":"李示范","mobile":"13800000002","demand_summary":"咨询会员权益","initial_score":30}'
```

```json
{"lead_id":"38031a28-...","duplicate":false,"duplicate_hint":null,
 "lead":{"id":"38031a28-...","status":"new","source":"website_form","...":"..."}}
```

- `source` 必填，只接受 `website_form / mini_program / event / partner`；
  `walk_in` 等其它值 → **422 `CRM_INVALID_INTAKE_SOURCE`**（`details.allowed_sources` 给出白名单）。
- `Idempotency-Key` 必填、≤200 字符、不含控制字符（超长 422 `CRM_IDEMPOTENCY_KEY_INVALID`，
  不挡就会打到 VARCHAR(200) 变成 500）。
- 24 小时内同一 key 重复提交：返回 **200** + 首次创建的 `lead_id`（`duplicate=true`），库里只有一条。
- 同一 key 内容不同：**409 `CRM_IDEMPOTENCY_KEY_REUSED`**（不会把 A 的线索返回给 B 的请求）。
- `duplicate_hint` 本单固定 `null`；查重工单接入后在此填充。

## 三、幂等协议与 Redis 键

键名与工单一致：`crm:idem:lead:{key}`。值不是裸 lead_id，而是 **hash**：`field = org_id`，
`value = {"state","org_id","fingerprint","lead_id"}`（pending 时多一个 `pending_at` 时间戳，
用于判断占位是否已超时）。这样同一个 key 被两个 org 使用时互不串数据
（`tests/test_intake.py::test_intake_same_key_isolated_per_org`）。

协议：`HSETNX` 抢 pending → 建线索并 `commit` → `HSET` 终值并把 TTL 重置为 86400s；
没抢到的请求在 pending 上短暂轮询（`CRM_IDEM_WAIT_MS`，默认 2000ms），等到终值就返回同一条线索，
等不到返回 409 `CRM_INTAKE_IN_PROGRESS`。建库失败会 `HDEL` 释放占位。
Redis 不可用 → 503 `CRM_IDEMPOTENCY_UNAVAILABLE`（失败关闭，不降级成"不判重"）。

pending TTL 只在**键还没有 TTL**时设置为 60s：hash 里多个 org 的 field 共享 key TTL，
若每次 claim 都 `EXPIRE 60`，后一个 org 的占位会把前一个 org 已完成的 24h 记录压成 60s，
之后重放就会重复建线索。占位带 `pending_at`，超过 pending TTL 仍未 finalize（进程崩溃）时，
后来者可以接管该 field，不必等 key 的 24h TTL。

值本身损坏时同样按"未命中"处理并重建：非 JSON、合法 JSON 但不是对象、缺
`state` / `fingerprint` / `pending_at`，都不会变成 500，也不会把 key 永久卡成 409。

8 个并发请求同一 key 的实测：全部同一个 `lead_id`，库中 1 条（`evidence/concurrency.txt`）。
进程在"commit 之后、HSET 之前"崩溃时，占位超过 60s 后可被接管，下一次重试会新建一条——Redis 与
PostgreSQL 没有跨存储事务，这是本实现的已知窗口（见"边界"）。

## 四、错误码

统一信封：`{"error":{"code","message","details"}}`。`code` 是稳定契约：

| HTTP | code | 触发 |
| --- | --- | --- |
| 401 | `CRM_AUTH_CONTEXT_MISSING` | 缺 `X-Org-Id`（或为空） |
| 422 | `CRM_AUTH_CONTEXT_INVALID` | `X-Org-Id / X-Actor-Id / X-Site-Id` 不是 UUID |
| 422 | `CRM_HEADER_TOO_LONG` | 请求头超过约定长度（org/site/actor/caller ≤64、权限头 ≤4096） |
| 403 | `CRM_PERMISSION_DENIED` | 缺权限码（`details.required_permission`） |
| 422 | `CRM_VALIDATION_ERROR` | 请求体/路径参数不合法（`details.errors[]`） |
| 422 | `CRM_INVALID_LEAD_ID` | 路径 id 不是 UUID |
| 404 | `CRM_LEAD_NOT_FOUND` | 不存在 / 已软删 / 属于其他 org |
| 409 | `CRM_LEAD_VERSION_CONFLICT` | `updated_at` 不匹配 |
| 422 | `CRM_LEAD_FIELD_IMMUTABLE` | PATCH 传了 `status/owner_user_id/assigned_at/follow_up_due_at`（或审计列） |
| 422 | `CRM_LEAD_FIELD_UNKNOWN` | PATCH 传了不认识的字段 |
| 422 | `CRM_LEAD_UPDATED_AT_REQUIRED` | PATCH 缺 `updated_at` |
| 422 | `CRM_LEAD_PATCH_EMPTY` | PATCH 只有 `updated_at`，没有可改字段 |
| 409 | `CRM_LEAD_NOT_DELETABLE` | 删除时状态不允许（`details.status / allowed_statuses`） |
| 422 | `CRM_INVALID_INTAKE_SOURCE` | intake 来源不在白名单 |
| 422 | `CRM_IDEMPOTENCY_KEY_REQUIRED` | intake 缺 `Idempotency-Key` |
| 422 | `CRM_IDEMPOTENCY_KEY_INVALID` | 幂等键超长/含控制字符 |
| 409 | `CRM_IDEMPOTENCY_KEY_REUSED` | 同一 key 内容不同 |
| 409 | `CRM_INTAKE_IN_PROGRESS` | 同 key 首请求仍在处理（`Retry-After: 1`） |
| 503 | `CRM_IDEMPOTENCY_UNAVAILABLE` | Redis 不可用 |
| 404/405 | `CRM_ROUTE_NOT_FOUND` / `CRM_METHOD_NOT_ALLOWED` | 路由层 |
| 500 | `CRM_INTERNAL_ERROR` | 未预期异常（兜底 handler：JSON 信封、不回显堆栈） |

## 五、运行与测试

```bash
python -m pip install -r requirements-dev.txt

# 1) 准备库（本机示例：127.0.0.1:55440 的超级用户 postgres，无口令）
export CRM_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:55440/crm2797_demo'
python -m alembic -c alembic.ini upgrade head

# 2) 起服务（真 PostgreSQL；Redis 用 CRM_REDIS_URL 指真 Redis）
export CRM_REDIS_URL='redis://127.0.0.1:6379/0'
uvicorn crm.main:app --host 127.0.0.1 --port 8097

# 本机没有 redis-server 时用演示启动器（fakeredis 覆盖 get_redis，其余链路与生产一致）
python scripts/serve_demo.py --port 8097

# 3) 测试（会自动建/删一次性库，跑真 Alembic 迁移；默认连 127.0.0.1:55440）
export CRM_TEST_ADMIN_DSN='postgresql://postgres@127.0.0.1:55440/postgres'
python -m pytest
python -m pytest --cov=crm --cov-report=term-missing

# 4) 迁移三步（一次性库，真 Alembic CLI；打印每步 exit code 与表清单）
python scripts/migration_three_steps.py

# 5) HTTP 演示与并发（先起服务）
python scripts/demo_http.py
python scripts/concurrency_demo.py
```

Windows 下把 `export A=B` 换成 `$env:A="B"`。测试会 DROP/CREATE 一次性库，不要指向生产库。

## 六、依赖与对接点

- **S2-IAM（桩）**：`crm/iam.py` 读 `X-Org-Id / X-Actor-Id / X-Site-Id / X-Actor-Permissions /
  X-Caller-Service`，不校验 token；`CRM_IAM_MODE` 只允许 `stub`，其它值启动即失败。
  接真 IAM 只换 `resolve_principal` 与 `require`，路由调用点不动。
- **线索状态流转工单（未合入）**：`status / owner_user_id / assigned_at / follow_up_due_at` 的写入
  归它负责；本单只保证"经 PATCH 改不了"。分配/跟进接口就绪后，删除门禁按它写入的 status 生效。
- **查重工单（未合入）**：`duplicate_hint` 字段已占位，本单固定 `null`。
- **Redis**：生产用真 Redis（`CRM_REDIS_URL`）；测试与演示用 fakeredis 覆盖依赖，协议一致。

## 七、边界（如实）

- **IAM 是桩**：权限头由调用方自报，不能当真实鉴权；真 IAM 接入前不要暴露到公网。
- **Redis 与 PostgreSQL 无跨存储事务**：commit 后、finalize 前崩溃会留 60s pending 窗口，
  之后重试会新建第二条；需要强一致时应把幂等记录与线索放进同一 PostgreSQL 事务（本单按工单要求用 Redis）。
- **幂等键作用域是 `(key, org_id)`**：同 key 不同 org 各建各的，不做跨租户去重。
- **手工新建不做来源枚举**：工单只限定 intake 的 source，手工来源（walk_in / referral / 展会等）
  按非空字符串落库，只做小写归一与长度限制。
- **无 CI / Docker / 前端**：迁移与 pytest 在本机真库跑；OpenAPI 由 FastAPI 自动生成，未额外维护。
- **测试用 fakeredis**：本机没有 redis-server，Redis 分支用同协议内存实现验证；真 Redis 的连接池、
  网络超时与多实例竞争未在本机复现。
