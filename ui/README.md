# 查询工作台（前端演示）

电影数据仓库项目的查询页 Demo。当前只包含前端界面与静态演示数据，不连接任何后端、数据库或适配器。

## 启动

```bash
cd ui
npm install
npm run dev
```

构建与检查：

```bash
npm run build
npm run lint
```

## 页面内容

- 左侧查询目录：B01–B14、S01–S03，支持按 ID、名称、类别搜索。
- 查询头部：当前查询、类别、复杂度、结果行数与最快引擎。
- 参数区：数字、文本、下拉、开关四类控件；运行按钮带模拟延迟。
- 三库耗时：关系型、分布式、图三张卡片与条形图；点击卡片切换结果视图。
- 结果表：按查询定义渲染列、数字格式与空值。
- 查询定义：展示参考 SQL / Cypher，支持展开与复制。
- 最近运行：当前会话的模拟运行记录，可点击查询 ID 跳转。

## 目录

```text
ui/
├─ public/
├─ src/
│  ├─ components/
│  │  ├─ Sidebar.tsx
│  │  ├─ ParamForm.tsx
│  │  ├─ TimingPanel.tsx
│  │  └─ ResultTable.tsx
│  ├─ data/queries.ts      # 17 条查询的演示定义与样例结果
│  ├─ types.ts
│  ├─ App.tsx
│  ├─ App.css
│  └─ index.css
├─ index.html
└─ package.json
```

## 演示数据说明

`src/data/queries.ts` 中的参数、SQL 与结果均为演示用途，数值不是交付包的真实查询结果。后续接入后端时，保留 `QueryDef` 的字段与输出列，把 `App.tsx` 里的模拟运行替换为真实请求即可。
