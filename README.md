# clawhunt-1868-entitlement

会籍权益门数规则与扣减流水表模型（学院 v1 · fee_mode=entitlement 报名扣减）。
两张表 + 一个余额视图 + 一份 Alembic 迁移，PostgreSQL 15/16 + SQLAlchemy 2 + Alembic。

## 1. 交付内容

| 文件 | 作用 |
| --- | --- |
| `models/acad_entitlement.py` | 规则表 `acad_entitlement_rule`、流水表 `acad_entitlement_entry`、余额视图声明 `acad_entitlement_balance_v` |
| `models/base.py` | 声明式基类 + 统一审计列（`created_at/created_by/updated_at/deleted_at`） |
| `models/crm_membership_stub.py` | S2-CRM 会籍接口桩（mock），见第 6 节对接点 |
| `models/ident.py` | schema 名校验：环境变量进来的标识符先过白名单正则再进 DDL / `search_path` |
| `migrations/versions/0001_acad_entitlement.py` | 两表 + 视图 + 索引；`downgrade` 先 `DROP VIEW` 再 `DROP TABLE` |
| `services/acad_entitlement_service.py` | 流水写入（`raise` / `ON CONFLICT DO NOTHING` 两种口径）与余额读取 |
| `tests/test_balance_view.py` | 验收 1：3 扣 1 退 → `remaining = quota - 2`；另含每次写入后的恒等式、空流水、quota=0 的写侧下限、多企业、软删除、写侧类别准入、会籍期锁定额度 |
| `tests/test_idempotency.py` | 验收 2：重复 `idempotency_key` 插入失败 |
| `tests/test_active_rule_unique.py` | 验收 3：同 org 同等级第二条 active 规则失败 |
| `tests/test_renewal_reset.py` | 续约：新会籍新算、旧会籍流水保留 |
| `tests/test_schema_name_guard.py` | schema 名只接受小写字母/数字/下划线，畸形取值一律 `ValueError` |
| `tests/test_quota_race.py` | 并发扣减：两个会话同时扣，只有一个落库（写前 `SELECT ... FOR UPDATE` 锁会籍行） |
| `scripts/run_checks.py` | 迁移 up/down/up 与 schema 自省，产出 `docs/checks/migration.log` |
| `scripts/run_tests.py` | 跑 pytest 并把原始输出与退出码写进 `docs/checks/pytest.log` |
| `scripts/negative_control.py` | 反向对照：把四处关键定义改错，证明三条验收真的会变红 |
| `scripts/verify.sh` | 一条命令串起迁移自省 + pytest + 反向对照，输出 `docs/checks/verify.log` |
| `docker-compose.yml` | 可选：一条命令起一个本地 PostgreSQL 16（数据放内存，`down` 之后不留痕） |
| `docs/checks/*` | 实测日志（pytest / 迁移 / 反向对照 / schema 自省） |

## 2. 依赖与运行环境

**需要**：Python 3.11+（实测 3.11.9）、PostgreSQL 15 或 16（本机实测 15.19；代码按 16 写但不使用 16 独有语法）、
`SQLAlchemy 2.0.49`、`alembic 1.18.4`、`psycopg[binary] 3.2.3`、`pytest 9.2.0`。

**可选**：Docker + Compose —— 只在「机器上没有现成 PostgreSQL」时用来一条命令起一个临时实例（见 2.0）；
已经有库就完全不需要 Docker，也不需要网络去 pull 镜像。

**不需要**：不需要起 FastAPI 进程，不需要 Redis 与 pgvector，不需要任何外部服务或第三方 SDK（没有任何组件会把数据发出去）。
`pip install` 这一步需要一个能访问 PyPI 的网络（或配置好的本地/内网镜像）；装完之后跑迁移与测试全程离线。
若目标环境不能连外网，请先把四个轮子下载到内网镜像，再用 `pip install --no-index --find-links <dir> -r requirements.txt`。
数据库连接串只从环境变量读取（`ACAD_DATABASE_URL` / `ACAD_TEST_DATABASE_URL`），仓库里只有 `<password>` 占位符。

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

预期输出：`Successfully installed alembic-1.18.4 psycopg-3.2.3 ... SQLAlchemy-2.0.49 ... pytest-9.2.0`。

### 2.0 最小可跑路径：两条命令

机器上有 Docker 的话，**不需要预先准备数据库、不需要设任何 DSN**：

```bash
pip install -r requirements.txt
bash scripts/verify.sh          # 最后一行是 VERIFY_OK，退出码 0
```

`verify.sh` 会自己检测环境：`ACAD_DATABASE_URL` 没设就用 `docker-compose.yml` 起一个
`postgres:16-alpine`（端口 5433，数据放 tmpfs），等它就绪，跑完 `docker compose down -v` 拆掉，
库里一个对象都不留。全程只在你指定的 schema 里建对象（默认随机名，以 `acad_` 开头）。

已经有 PostgreSQL 15/16 的话，跳过 Docker：

```bash
export ACAD_DATABASE_URL='postgresql+psycopg://postgres:<password>@127.0.0.1:5432/example_db'
bash scripts/verify.sh
```

两种走法跑的是同一套脚本（迁移 → 自省 → pytest → 反向对照），区别只在数据库从哪来。
`verify.sh` 正常结束时最后一行是 `VERIFY_OK`、退出码 0；任何一步失败就是 `VERIFY_FAILED`、退出码 1。
日志落在 `docs/checks/verify.log`，最后一步会把本机绝对路径和连接串替换成占位符再写盘，
所以这份日志可以直接提交，不含任何环境信息。

真要手跑每一步，见 2.1 与第 3 节，与 `verify.sh` 完全等价。

**为什么没有 SQLite 模式**：三条验收里有两条依赖 PostgreSQL 专属能力——部分唯一索引
`... WHERE status = 'active'` 和 `text[]` 数组，视图还用到了 `LATERAL`。SQLite 上既建不出
部分唯一索引也建不出同样的视图，硬做一个「SQLite 模式」等于换一套语义去跑，测过了也不代表
交付物能跑。所以这里给的是一个**真 PostgreSQL**（Docker 一条命令或现成实例），而不是降级模拟。

### 2.1 迁移

```bash
export ACAD_DATABASE_URL='postgresql+psycopg://postgres:<password>@127.0.0.1:5432/example_db'
export ACAD_DB_SCHEMA=acad_1868        # 可选；不设则用默认 search_path（通常 public）
alembic upgrade head
alembic downgrade base
```

`upgrade head` 预期输出（节选）：

```text
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_acad_entitlement
```

`downgrade base` 之后再查，`acad_entitlement_rule`、`acad_entitlement_entry`、`crm_membership_stub`、
视图 `acad_entitlement_balance_v` 全部消失（只剩 Alembic 自己的 `alembic_version`）。

## 3. 测试怎么跑

```bash
export ACAD_TEST_DATABASE_URL='postgresql+psycopg://postgres:<password>@127.0.0.1:5432/example_db'
export ACAD_TEST_SCHEMA=acad_1868         # 可选；不设则每次随机 acad_test_xxxxxxxxxxxx
python scripts/run_tests.py               # 等价于 python -m pytest -v tests，并落 docs/checks/pytest.log
```

测试夹具（`tests/conftest.py`）自己建 schema、跑 `alembic upgrade head`、每个用例前 `TRUNCATE`，
整个会话结束时 `DROP SCHEMA ... CASCADE`。**只动自己建的那个 schema**；如果目标 schema 已存在会直接断言失败而不是覆盖。
没设 `ACAD_TEST_DATABASE_URL` 时全部用例 `skip`（不会假绿）。

实测输出：

```text
collected 43 items
... 43 passed in 24.49s
EXIT_CODE=0
```

## 4. 口径（七处最容易写错的地方）

1. `used = 扣减合计 − 退回合计 = -SUM(delta)`，**不是** `SUM(ABS(delta))`。写成绝对值时 3 扣 1 退会得到 `used=4`、`remaining=6`，
   正确值是 `used=2`、`remaining=8`（见 `docs/checks/negative_control.log`）。
2. active 唯一性用**部分唯一索引** `uq_acad_rule_active ON acad_entitlement_rule (org_id, membership_level) WHERE status = 'active'`，
   这样历史规则可以留多条 `inactive`；全列唯一会把历史规则挡死。
3. 续约只新增一条会籍（新 `membership_id`），**禁止 `UPDATE membership_id` 去搬历史流水**；视图按 `membership_id` 聚合，
   新会籍自然从 0 开始，旧会籍余额与流水原样不动。
4. schema 名来自环境变量（`ACAD_DB_SCHEMA` / `ACAD_TEST_SCHEMA` / ...），但配置不是可信输入：
   它会被拼进 `CREATE SCHEMA` 和 `-csearch_path=`，所以统一走 `models/ident.py` 的 `schema_name()`，
   只接受 `^[a-z_][a-z0-9_]{0,62}$`，其余直接 `ValueError`（不转义、不放过）。`verify.sh`、夹具、
   迁移脚本都用同一个函数，没有第二条路子。
5. `applies_to_categories` 是**抵扣范围**，判断点在**写流水之前**，不在视图里：
   `services/acad_entitlement_service.py` 的 `is_category_deductible()` 按会籍当前规则的类别列表判一次，
   范围外的报名**根本不写流水**（另行计费）。视图只按 `delta` 求和，不再按课程类别过滤——否则同一会籍
   插 3 扣 1 退、其中一条类别不在规则列表里时，`remaining` 就不等于 `quota - 2`，验收会挂。
   规则改类别只影响之后的写入，不改历史（有用例）。
6. 门数下限用**行锁**兜并发：`record_entry()` 在扣减前先 `SELECT 1 FROM crm_membership_stub ... FOR UPDATE`
   锁住该会籍，再读余额、再写。只做「读余额→判断→写」在并发下会双双通过（都读到 used=0），
   两个会话各扣一条就把门数扣穿了；加锁之后第二个写入方要等第一个提交，再读到的 already 是 1。
   用例 `tests/test_quota_race.py` 用两个线程复现：一个 `committed`，另一个 `QuotaExceededError`，余额停在 `1/1/0`。
7. `quota` 取**该会籍期开始时已生效的那一版规则**（`term_start` 之前 effective 的最新一条），不是永远取现在 active 的那条：
   规则改门数或换版不会改已开始会籍期的额度；会籍没有 `term_start` 时退回取当前 active 规则。

`remaining` 不会小于 0：写流水前 `record_entry()` 先读一次余额，扣到负数就直接抛
`QuotaExceededError` 且一行都不写（有用例 `test_quota_floor_refuses_a_debit_beyond_the_quota`）。
只有显式传 `enforce_quota=False` 的导入/数据修复路径才允许记一笔历史超额，视图本身照实算，
不做静默截断——把业务规则藏在 SQL 里等于把「为什么这里少了 1」变成不可查。

## 5. 证据文件

| 文件 | 内容 |
| --- | --- |
| `docs/checks/pytest.log` | pytest `-v` 全量输出、Python/平台版本、`EXIT_CODE=0` |
| `docs/checks/migration.log` | `upgrade head` → `downgrade base` → `upgrade head`，含建出的表/视图/索引与视图定义 |
| `docs/checks/schema.json` | 同一轮的机器可读自省结果（表、视图、索引、视图列类型） |
| `docs/checks/negative_control.log` | 四处关键定义改错后的对照结果，证明验收不是空跑 |
| `docs/checks/clean-clone-verify.log` | 从 GitHub 干净克隆后 `pip install` → `alembic upgrade/downgrade/upgrade` → `pytest` → 反向对照 的整段原始输出 |
| `docs/checks/verify.log` | `scripts/verify.sh` 一条命令跑完全套的原始输出 |

`migration.log` 里能看到：

```text
index uq_acad_rule_active: CREATE UNIQUE INDEX uq_acad_rule_active ... USING btree (org_id, membership_level) WHERE ((status)::text = 'active'::text)
index acad_entitlement_entry_idempotency_key_key: CREATE UNIQUE INDEX ... USING btree (idempotency_key)
domain tables left after downgrade: []
rollback_clean=True
```

## 6. S2-CRM 对接点（本单用 mock 顶住）

会籍主体属于 S2-CRM（CRM 核心对象），本单只需要「会籍 id → 等级 / 企业」这一层关系，
所以先用 `crm_membership_stub` 表当接口桩，字段最小化：

```text
crm_membership_stub(id, org_id, site_id, company_id, membership_level,
                   term_start, term_end, status, renewed_from_membership_id,
                   created_at, created_by, updated_at, deleted_at)
```

**S2-CRM 合入后要做的事只有一件**：把视图 `acad_entitlement_balance_v` 里 `crm_membership_stub` 的引用
换成 CRM 的会籍表，或干脆在库里建一个同名视图做列映射（`id / org_id / company_id / membership_level / deleted_at` 五列）；
其余 SQL、模型、迁移与测试都不用改。触发点集中在 `migrations/versions/0001_acad_entitlement.py` 的 `BALANCE_VIEW_SQL` 常量。

会籍续约在 CRM 侧产生新的一行（新 `id`，`renewed_from_membership_id` 指向旧行），本单不写这张表，只读它。

## 7. 表结构要点

`acad_entitlement_rule`

- `membership_level`：会员等级字典值（字符串，字典由 CRM 维护）
- `courses_per_term`：每个会籍期可用门数，`CHECK 0..50`
- `applies_to_categories`：`text[]`，默认 `ARRAY['founder_core','master_class']`
- `effective_from`、`status`（`active` / `inactive`，`CHECK` 约束）
- 部分唯一索引 `uq_acad_rule_active (org_id, membership_level) WHERE status='active'`

`acad_entitlement_entry`

- `membership_id`、`company_id`、`enrollment_id`、`operator_id`
- `delta`：`CHECK delta IN (-1, 1)`（-1 扣减 / +1 退回）
- `reason`：`CHECK reason IN ('enroll','cancel','session_cancelled','manual_adjust')`
- `note`：`CHECK char_length(note) <= 200`
- `idempotency_key`：`UNIQUE`，`CHECK char_length(...) <= 128` 且非空串（上限 128）

`acad_entitlement_balance_v`（视图，不落表）

```text
org_id, membership_id, company_id, membership_level, rule_id, quota, used, remaining
quota     = 该会籍期开始时已生效的那一版规则的 courses_per_term
used      = -SUM(delta)   （只算 deleted_at IS NULL 的流水，不按类别过滤）
remaining = quota - used
```

视图以会籍为左表，没有流水的会籍也会出行（`used=0`）；会籍软删除后，其历史流水仍留在表里可审计。

## 8. 测试数据

全部为虚构数据（固定 UUID `1111...1111` 当 org、随机 UUID 当企业/会籍），不含任何真实企业、个人信息或客户名称。

