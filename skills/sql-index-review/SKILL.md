---
name: sql-index-review
description: SQL 与索引评审：从执行计划反推索引设计，识别隐式类型转换与索引失效。
triggers: [慢查询, 索引优化, explain, sql 优化, 全表扫描]
keywords: [index, explain, slow-query, n+1, covering-index]
priority: 70
provides: [sql_review]
---

# SQL 与索引评审

慢查询的排查顺序应该是「先看执行计划，再看 SQL 写法，最后才怀疑索引不够」。多数人反过来：一上来加索引，加完发现还是慢，因为真正的问题是隐式类型转换让索引根本没被用上。

## 前置条件

- 能执行 `EXPLAIN`（MySQL）或 `EXPLAIN ANALYZE`（PostgreSQL）
- 知道这张表的行数量级（10 万和 1 亿的策略完全不同）
- 知道这条查询的调用频次（每秒一次和每天一次，优化收益差 8000 倍）

## 读执行计划

### MySQL

```sql
EXPLAIN FORMAT=JSON SELECT * FROM orders WHERE user_id = '123' AND status = 1;
```

四个必须看的字段：

| 字段 | 危险信号 | 含义 |
| --- | --- | --- |
| `type` | `ALL` | 全表扫描 |
| `key` | `NULL` | 没用上索引 |
| `rows` | 接近表总行数 | 扫描面过大 |
| `Extra` | `Using filesort` / `Using temporary` | 需要额外排序或临时表 |

`type` 的等级从好到坏：`system > const > eq_ref > ref > range > index > ALL`。看到 `index` 也要警惕 —— 它扫的是整个索引，等价于全表。

### PostgreSQL

```sql
EXPLAIN (ANALYZE, BUFFERS) SELECT ...;
```

看 `Seq Scan`（全表）与 `Rows Removed by Filter`（过滤掉多少）。如果 `Seq Scan` 扫了 100 万行、`Rows Removed by Filter` 是 99.9 万，那索引能省 1000 倍。

## 索引失效的六个真实原因

按出现频率排序：

### 1. 隐式类型转换（最常见）

```sql
-- 假设 user_id 是 varchar
WHERE user_id = 123      -- 隐式转成数字，索引失效
WHERE user_id = '123'    -- 正常走索引
```

判据：把字面量写成列的同类型。`varchar` 列就加引号，`int` 列就别加。

### 2. 对索引列做函数运算

```sql
WHERE DATE(created_at) = '2026-12-11'      -- 索引失效
WHERE created_at >= '2026-12-11 00:00:00'
  AND created_at <  '2026-12-12 00:00:00'  -- 走索引
```

这条改动的收益通常是 2~3 个数量级，因为前者要逐行算函数。

### 3. 前导模糊匹配

```sql
WHERE name LIKE '%张'      -- 失效
WHERE name LIKE '张%'      -- 走索引
```

需要前导匹配时的替代：倒排索引（ES）、或额外存一列反转字符串。

### 4. 复合索引的最左前缀断裂

索引 `(a, b, c)` 能支持 `WHERE a=?`、`WHERE a=? AND b=?`、`WHERE a=? AND b=? AND c=?`，但不支持 `WHERE b=?`。

```sql
WHERE a = 1 AND c = 3     -- 只能用 a 部分，c 无法用索引
```

### 5. OR 连接不同列

```sql
WHERE a = 1 OR b = 2      -- 通常退化为全表
```

改成 `UNION ALL` 两个各自能走索引的查询。

### 6. 索引选择性太低

给 `status`（只有 0/1）单独建索引，优化器会算出来"走索引比全表还慢"，于是直接不用。

## 复合索引的列顺序

规则很硬：**等值条件在前，范围条件在后，排序列最后**。

```sql
-- 查询：WHERE tenant_id=? AND status=? AND created_at > ? ORDER BY created_at DESC
-- 正确顺序：
CREATE INDEX idx ON orders (tenant_id, status, created_at);
```

如果把 `created_at` 放前面，`status` 就用不上了（范围条件之后的列无法用索引）。

## 覆盖索引

如果查询只需要索引里已有的列，数据库可以只读索引不读表（`Using index`）：

```sql
-- 只需要 user_id 和 amount
CREATE INDEX idx ON orders (user_id, amount);   -- 覆盖
SELECT user_id, amount FROM orders WHERE user_id = 1;
```

收益：省掉回表。对宽表（几十个列）效果尤其明显，因为回表要读整行。

## 排查 N+1

应用层的 N+1 在 SQL 层面看不到，但特征是：单条 SQL 都很快，整体却很慢，且慢在"SQL 次数多"。

```python
# N+1：1 次查订单 + N 次查用户
orders = db.query("SELECT * FROM orders LIMIT 100")
for o in orders:
    u = db.query("SELECT * FROM users WHERE id = %s", o.user_id)
```

改成批量：

```python
orders = db.query("SELECT * FROM orders LIMIT 100")
uids = [o.user_id for o in orders]
users = db.query("SELECT * FROM users WHERE id IN (%s)" % placeholders(uids))
```

1 + 100 次查询变成 1 + 1 次。

## 排错检查单

- [ ] `EXPLAIN` 的 `type` 是否 ≤ `range`
- [ ] `key` 是否是你期望的那个索引
- [ ] 查询里的字面量类型和列类型是否一致
- [ ] 索引列上是否有函数调用
- [ ] 复合索引的列顺序是否符合"等值→范围→排序"
- [ ] 是否存在应用层 N+1
- [ ] 表行数量级与索引策略是否匹配（小表不需要索引）

## 示例

```sql
-- 优化前：type=ALL, rows=1200000, Extra=Using filesort
SELECT id, amount FROM orders
WHERE DATE(created_at) = CURRENT_DATE AND status = 1
ORDER BY created_at DESC;

-- 优化后：type=range, rows=3400, Extra=Using index
CREATE INDEX idx_orders_status_created ON orders (status, created_at);
SELECT id, amount FROM orders
WHERE status = 1
  AND created_at >= CURRENT_DATE
  AND created_at <  CURRENT_DATE + INTERVAL 1 DAY
ORDER BY created_at DESC;
```

## 常见问题

- **加了索引还是不生效**：先查隐式类型转换，再看统计信息是否过期（`ANALYZE TABLE`）
- **索引太多反而慢**：每次写入要维护全部索引。单表索引建议不超过 5 个
- **线上加索引锁表**：MySQL 用 `ALGORITHM=INPLACE, LOCK=NONE`，或走 pt-online-schema-change
