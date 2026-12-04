# 工位合流演练（r005）

本目录由 `python3 -m loopsill confluence scenario` 用内置素材实际生成，可整段重跑。

## 两套离线工位目录

- 西工位：`stations/west/`（西工位，第 1 稿 offset=0，overlap=5）
  - 工位库 `stations/west/projection.sqlite3`，原环带 `r005-confluence/stations/west/handoffs/462df600a41d.zip`
- 东工位：`stations/east/`（东工位，第 1 稿 offset=1200，overlap=2）
  - 工位库 `stations/east/projection.sqlite3`，原环带 `r005-confluence/stations/east/handoffs/5911eb409916.zip`

碰面比对：两工位第 1 稿的交叠格数、拾音偏移不同。

## 合流会议目录

- `meeting/projection.sqlite3`：共同来源按同一内容编号只登记一份；两稿带出处映射，
  分配稳定合流稿号 1（西）与 2（东），原选区与原 ZIP 字节不变。
- `meeting/sources/<capture-id>/`：共同来源字节的唯一物化副本。
- `meeting/bundles/`：两份原环带的合流副本（文件名带工位与原稿号）。
- `reports/confluence-report.json`：分阶段合流、防覆盖指纹、核验与历史打开证据。
- `reports/history-open.json`：经历史入口 HTTP 接口打开两份原结果的记录。
- `merge-runs.jsonl`：每次合流的追加运行台账。

## 重跑与打开

```sh
python3 -m loopsill confluence merge --root r005-confluence
python3 -m loopsill confluence verify-all --root r005-confluence
python3 -m loopsill confluence history --root r005-confluence
python3 -m loopsill serve --data r005-confluence/meeting --port 8787
```

浏览器打开 `http://127.0.0.1:8787`，在「接缝稿与交付」历史区可看到带出处徽标
（西工位·原第 1 稿 / 东工位·原第 1 稿）的两份稿，「打开」载入原选区，
「下载环带」取得与工位封存字节一致的 ZIP；也可用
`python3 -m loopsill verify <zip>` 独立核验任一原环带。

防覆盖结论：通过；历史入口打开结论：通过。
