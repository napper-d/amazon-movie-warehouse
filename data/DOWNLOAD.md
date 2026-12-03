# 数据包下载与校验

本仓库不包含数据包。请先从小组云盘下载，校验通过后再开始装载。

## 1. 下载信息

| 项 | 值 |
| --- | --- |
| 数据版本 | `20261202` |
| 压缩包文件名 | `交付数据包_20261202.zip` |
| 压缩包大小 | `865,545,675` 字节（825.5 MiB / 865.5 MB） |
| 压缩包 SHA-256 | `938e3e533995003ce37eaf4c9375977563f5e0dd2579268b1d99c016fc06d31a` |
| 下载地址 | <https://pan.quark.cn/s/5af97b896e33>（夸克网盘） |
| 解压后文件 | `交付数据包_20261202/电影数据交付包.sqlite` |
| 解压后大小 | `2,400,796,672` 字节（2.29 GiB） |
| 解压后 SHA-256 | `9deb675a6f3d0bb60caf8b21e43f49e30ef87fae182e671b0ff38613e8f30414` |

> 压缩包内含顶层目录 `交付数据包_20261202/`。压缩包内的 `校验信息.json`
> 与本仓库 `data/manifest.json` 一致；压缩包内 SQLite 已核对为
> `9deb675a...`。解压后 SQLite 的大小与 SHA-256 已固定，不要随意改写。

## 2. 放置位置

压缩包解压后得到：

```text
交付数据包_20261202/
├─ 电影数据交付包.sqlite
├─ 校验信息.json
├─ 数据使用说明.md
└─ 建表参考.sql
```

把 SQLite 放在仓库外，例如：

```text
D:/data/电影数据交付包.sqlite
```

也可以直接把 `MOVIE_DATA_DB` 指向解压目录中的 SQLite。然后在仓库根目录的 `.env` 中配置：

```dotenv
MOVIE_DATA_DB=D:/data/电影数据交付包.sqlite
```

不要放进 `final/data/`：该目录只保留 manifest 和说明，数据包已被 `.gitignore` 忽略。

## 3. 校验 SQLite

```bash
python scripts/verify_package.py
```

预期输出包含：

```text
bytes=2400796672
sha256=9deb675a6f3d0bb60caf8b21e43f49e30ef87fae182e671b0ff38613e8f30414
quick_check=ok
  product: 253059
  review: 1916021
  entity: 109402
  entity_product: 160584
  genre_dim: 27
  product_genre: 235868
  entity_genre: 140479
  person: 226220
  person_alias: 231643
  entity_person: 583641

校验通过
```

## 4. 校验压缩包

PowerShell：

```powershell
Get-FileHash '交付数据包_20261202.zip' -Algorithm SHA256
```

Linux / macOS：

```bash
sha256sum 交付数据包_20261202.zip
```

结果应与上表“压缩包 SHA-256”一致。

## 5. 常见问题

**哈希不一致怎么办？**

先停止装载，确认三件事：

1. 下载的是不是 `20261202` 版本；
2. 压缩包是否完整解压；
3. 本地文件是否被 `ANALYZE`、`VACUUM`、`CREATE INDEX` 等操作改写过。

不要用“行数看起来对”代替哈希校验。

**为什么不能对交付包执行 `ANALYZE`？**

SQLite 的裸 `ANALYZE` 会分析所有已附加的数据库。抽样脚本必须只读挂载源库，
并且只对目标库执行 `ANALYZE main`。

**路径里有中文或空格怎么办？**

命令行参数用引号包起来；`.env` 中直接写完整路径即可。相对路径按仓库根目录解析。
