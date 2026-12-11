---
name: env-parity
description: 让本地、CI、预发三套环境的依赖版本与配置保持一致的检查与修复流程。
triggers: [环境不一致, 环境对齐, env parity, 版本漂移, 本地能跑]
keywords: [docker, python-version, lockfile, env]
priority: 75
provides: [env_parity]
---

# 环境对齐

本地能跑、CI 挂掉、预发又是第三种行为，多数人第一反应是"CI 环境问题"。实际九成是**版本漂移**：三套环境锁定的依赖版本不同，或者系统库版本差异被某条隐式依赖放大了。

## 前置条件

- 三套环境都能执行 `python -V` 与 `pip freeze`
- 有权限改 CI 配置与容器镜像
- 已知最近一次"三套都正常"的时间点（用于二分）

## 建立基线快照

先不要修，先把现状抓下来。没有基线你无法判断改动是让事情变好还是变坏。

```bash
# 三套环境各跑一次，输出到不同文件
python -V > env-$(hostname).txt
pip freeze >> env-$(hostname).txt
python -c "import platform,sys;print(platform.platform(),sys.version)" >> env-$(hostname).txt
```

拿到三份之后做集合比较，只关注三类差异：

1. **版本号不同但大版本相同** —— 多数是 patch 差异，风险低
2. **版本号大版本不同** —— 高风险，必然有行为差异
3. **只在一边存在的包** —— 最高风险，通常是隐式依赖被另一个包拉进来

## 用锁文件收敛，不用 requirements 手写

`requirements.txt` 里写 `requests>=2.28` 等于没锁。三套环境会各自装到当时的最新 patch，随时间必然漂移。

必须生成完全锁定的文件：

```bash
# 用 pip-tools 生成完全锁定的依赖树
pip-compile --generate-hashes --output-file=requirements.lock pyproject.toml
```

`--generate-hashes` 是关键：它不仅锁版本，还锁包的哈希。这样即使有人在私有源上传了同名同版本但内容不同的包，安装会直接失败，而不是悄悄装上。

## 把系统库也纳进来

只锁 Python 包是不够的。`libssl`、`glibc`、时区数据库的版本差异会以完全无法理解的方式冒出来（比如字符串比较结果不同、时间戳换算差一秒）。

容器镜像的 digest 就是最可靠的系统库锁：

```dockerfile
# 不要用 python:3.12-slim 这种浮动的 tag
FROM python:3.12.7-slim-bookworm@sha256:abc123...
```

CI 与预发用**同一个 digest**。本地如果不想跑容器，至少记录本机 `ldd --version` 并接受"本地与远端有差异"这个事实，不再把本地结果当权威。

## CI 里加漂移守卫

修完之后要防止再次漂移。方法是在 CI 里加一条"锁文件与声明必须一致"的检查：

```bash
pip-compile --output-file=/tmp/check.lock pyproject.toml
diff -q requirements.lock /tmp/check.lock
```

不一致就让 CI 失败。这条检查的价值在于：它把"漂移"从"几个月后才发现"变成"提交时就知道"。

## 二分定位

如果已经出现了行为差异，且基线快照证明版本一致，那就不是漂移问题。此时用二分：

1. 找到最近一次三套都正常的 commit
2. 在本地对该 commit 与 HEAD 之间做 `git bisect`
3. 每一步都在 CI 环境里跑（不是你本地），因为问题只在 CI 复现

二分的最常见错误是"在本地跑 bisect"。既然问题是环境相关的，就必须在出问题的那个环境里二分，否则永远定位不到。

## 排错检查单

- [ ] 三套环境的 `pip freeze` 是否逐行一致
- [ ] 容器镜像 digest 是否同一个
- [ ] 是否有人在 CI 里 `pip install xxx`（绕过锁文件）
- [ ] 时区/语言环境变量是否一致（`TZ`、`LANG`）
- [ ] 是否有测试依赖执行顺序（前一个测试留下的状态影响后一个）
- [ ] 文件系统大小写敏感性是否一致（macOS 默认不敏感，Linux 敏感）

最后一条最隐蔽：本地 `import Utils` 能跑，Linux 上因为文件叫 `utils.py` 直接 ImportError。

## 示例

```bash
# 抓三份快照并比较，只输出有差异的行
for h in local ci staging; do
  ssh $h 'pip freeze' | sort > /tmp/freeze-$h.txt
done
diff /tmp/freeze-local.txt /tmp/freeze-ci.txt | head -40
```

## 常见问题

- **锁文件冲突频繁**：说明多人同时改依赖。约定"依赖变更单独提交、当天合并"，避免锁文件冲突堆积
- **CI 缓存导致锁文件不生效**：清缓存后重跑验证一次，确认不是缓存假象
- **私有包没有 hash**：`--generate-hashes` 对私有源支持有限，此时退化为锁版本号 + 记录源地址
