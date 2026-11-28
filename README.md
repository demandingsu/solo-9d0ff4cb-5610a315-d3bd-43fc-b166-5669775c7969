# 冲线判定与名次核算

裁判在现场照片里逐条登记两人谁先冲线或判为并列；名次由全部判定推算，可撤回任意一条。
已判并列的选手共用名次，其后名次按人数顺延（1、1、3…）；最好名次与最差名次相同才定名次。

## 启动（Docker Compose）

```bash
docker compose up --build
# 打开 http://localhost:8000
```

数据保存在命名卷 `finish-data` 里的 SQLite 文件（容器内 `/data/finish.sqlite3`），
`docker compose down` 不会丢数据；`docker compose down -v` 才会连卷一起清掉。

## 本地运行（无 Docker）

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
FINISH_DB=./finish.sqlite3 .venv/bin/python app.py   # 或 gunicorn "app:create_app()"
```

## 用法

1. **登记参赛号码**：号码去空格、统一转大写；重复号码不会重复登记。
2. **登记判定**：填甲、乙两个号码，选「甲先冲线 / 乙先冲线 / 判为并列」。号码必须是已登记的。
3. **榜单**：每位选手显示最好名次、最差名次；两者相同显示「已定第 N 名」，否则「待定」。
4. **冲突**：新判定与已有记录矛盾时，本次判定不落库、原榜不变，页面列出造成矛盾的每条判定
   （含推导链），并可就地撤回其中任意一条。
5. **撤回**：榜单下方的判定列表可逐条撤回；撤回后名次立即按剩余判定重排。

## 名次怎么算

- 判定构成偏序：并列是共享冲线时刻，因此具有传递性，并成「并列组」。
- 每人的名次区间来自所有与该偏序相容的完整名次排序：
  - 最好名次 = 1 + 一定排在其前的选手数；
  - 最差名次 = 1 + 可能排在其前的选手数（= 总人数 − 自己 − 一定排在其后的选手数）。
- 采用竞赛排名：并列组共用一个名次，下一名按组大小顺延。区间算法在
  `tests/test_bruteforce.py` 里用穷举全部线性扩展独立交叉验证。

## 冲突判定规则

| 新判定 | 判为冲突的条件 |
| --- | --- |
| 甲先于乙 | 已有记录已能推出 乙 ≤ 甲（直接、传递或经由并列组） |
| 判为并列 | 已有记录已能推出 甲 < 乙 或 乙 < 甲（任一方严格在前） |

同义重复（方向相反但含义相同、或已通过传递并列）不算新判定，会提示已存在。
若存储的判定本身自相矛盾，榜单页会报错并提示撤回，不会给出错误名次。

## 测试

```bash
python -m pytest            # 42 个用例
```

- `tests/test_ranking.py`：偏序区间、并列顺延、冲突见证链、撤回重算。
- `tests/test_bruteforce.py`：穷举线性扩展交叉验证区间算法。
- `tests/test_app.py`：登记、并列、冲突不落库、从冲突页撤回后再登记、参数校验、并发写入串行化。

端到端 HTTP 自测（需先启动空库的服务）：

```bash
FINISH_DB=/tmp/selftest/finish.sqlite3 gunicorn -b 127.0.0.1:8791 "app:create_app()"
python tests/selftest_http.py     # 11 项：登记 / 1,1,3 并列 / 撤回重排 / 冲突 409 / 冲突页撤回后再登记
```

## 目录

```
app.py                Flask 路由、SQLite 持久化
ranking.py            偏序/并列组/名次区间/冲突检测（纯函数，不依赖 Flask）
templates/            index（榜首与判定列表）、conflict（冲突）、error
static/style.css
Dockerfile            非 root 运行，entrypoint 先修卷权限再 gosu 降权
docker-entrypoint.sh
docker-compose.yml    8000 端口 + finish-data 命名卷 + healthcheck
tests/                pytest 用例 + HTTP 端到端自测
```

## 已知限制

- 撤回是全量删除对应行，`records` 表用自增 id；撤回后新判定会继续用更大的 id，`#` 编号不连续。
- 参赛号码可更新姓名，但没有删除参赛号码的入口（避免误删仍带判定的选手）。
- 一条判定只涉及两人；多人并列需两两登记，传递并列会自动合并成一个并列组。
- 本机没有 Docker 守护进程，`docker compose up` 未能在本环境实机验证；容器侧已做静态核对（见交付说明）。
