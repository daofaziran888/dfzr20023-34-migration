# 海洋牧场监测管理平台

养殖企业登记养殖区、记录水质检测与投喂数据，追踪鱼苗投放到收获的全周期。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 养殖区登记 | `aquafarm` | 养殖区 | 海域编号、养殖品种、投放密度 |
| 水质检测 | `water_test` | 水质记录 | 监测点位、pH值、溶解氧 |
| 投喂记录 | `feed_log` | 投喂批次 | 饲料类型、投喂量、投喂时间 |
| 鱼苗投放 | `fry_batch` | 鱼苗批次 | 鱼苗品种、投放数量、来源苗场 |
| 收获批次 | `harvest` | 收获批次 | 收获日期、养殖区、出塘规格 |
| 设备维护 | `equip_maint` | 养殖设备 | 设备名称、安装位置、型号 |
| 疫病防治 | `disease_ctrl` | 防治记录 | 养殖区、病症描述、用药名称 |
| 环境观测 | `env_observe` | 环境数据 | 观测日期、气温、海风等级 |
| 人员排班 | `schedule` | 值班记录 | 值班日期、值班人员、负责区域 |
| 销售合同 | `sale_contract` | 销售合同 | 合同编号、收购商、品种 |
| 船只调度 | `ship_schedule` | 作业船只 | 船名、船号、作业类型 |
| 环境评估 | `env_assess` | 评估报告 | 评估日期、评估区域、评估指标 |
| 溯源链 | `trace_link` | 溯源码 | 产品批次、溯源码、养殖区 |
| 巡塘记录 | `patrol` | 巡塘日志 | 巡塘日期、巡塘区域、异常现象 |
| 饲料采购 | `feed_purchase` | 采购记录 | 采购日期、供应商、饲料类型 |
| 质量检测 | `quality` | 质检报告 | 检测日期、检测批次、检测项目 |
| 证照管理 | `certificate` | 资质证照 | 证照名称、发证机关、有效期 |
| 亲本管理 | `parent_fish` | 亲本档案 | 亲本编号、品种、来源 |
| 成本核算 | `cost_calc` | 成本科目 | 科目名称、费用类型、金额 |
| 合规检查 | `audit_check` | 检查记录 | 检查日期、检查部门、检查内容 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 饲料重量计量协议与迁移对账

饲料采购（`feed_purchase.数量`）与投喂记录（`feed_log.投喂量`）从随表保存的
文本（`0.8t`、`120kg`）过渡到带原值的公斤计量，规则在 `app/measurement.py`：

- 原字段保留原输入不动，旧工作台与历史导出读到的仍是原来的文本；
- 同时写入 `<字段>_kg`（公斤数值）、`<字段>_unit`（识别单位）、
  `<字段>_source`（`legacy_text` 旧文本解析 / `kg_entry` 新计量页录入）；
- 纯数字按公斤入库；无单位的存量文本不猜单位，挂 `pending_review` 待人工核查。

相关接口（路由见 `app/routers/measurement.py`）：

| 接口 | 作用 |
| --- | --- |
| `POST /api/measurement/migration/run` | 执行/重跑存量回填，已回填按台账跳过 |
| `GET  /api/measurement/ledger` | 计量迁移台账（原值、单位、公斤值、来源、状态、批次） |
| `GET  /api/measurement/reconciliation` | 计量迁移对账单（切换当日余量、原值/来源双查、交班差额路由） |
| `GET  /api/measurement/reconciliation/export` | 对账单 CSV，表头注明口径 |
| `GET  /api/{module}/export` | 旧导出，列与数字保持原义不变 |
| `GET  /api/{module}/export/metric` | 计量版导出，原列与公斤列并列 |

并发与幂等约定：

- 迁移按模块持应用锁 + 单事务，与旧页面领用/登记互斥，互不覆盖；
- 登记支持 `X-Idempotency-Key`（或请求体 `request_key`），重放只回首次回执、
  不重复扣减；投喂另按「饲料类型+时间+区域+操作员+公斤值」做业务指纹去重，
  同一班同一笔在新旧页面各交一次只算一笔；
- 重跑只认 `migration_ledger` 首次结论，`0.8t` 不会被二次换算成 `800000kg`；
- 对账单的交班路由区分「旧账补核」（回旧工作台核对原始单据）与「新账待办」
  （如 A9 单位缺失，在计量迁移对账页核查后补录）。
