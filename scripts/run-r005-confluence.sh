#!/usr/bin/env bash
# r005 工位合流：可重跑的端到端演练入口。
#
# 做三件事：
#   1. 跑内置的 confluence 生产演练（临时目录，自带全部不变量断言）；
#   2. 用内置素材在 <OUT> 下实际建出 west/east 两套离线工位目录，
#      各自保存同一对素材的第 1 稿（偏移/交叠不同）并封存环带；
#   3. 分阶段合流（先西、再双工位的“部分存在”第二次导入、再整体重跑），
#      独立核验全部环带，并经历史入口 HTTP 接口打开两份原结果。
#
# 用法： scripts/run-r005-confluence.sh [OUT_DIR]
# 该脚本不删除已有产物；confluence 命令本身按出处键幂等，可任意重跑。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE/.."

OUT="${1:-r005-confluence}"

echo '== 1/3 编译检查 =='
python3 -m compileall -q loopsill

echo '== 2/3 内置合流演练（临时目录 + 不变量断言）=='
if ! python3 -m loopsill walkthrough confluence >/tmp/r005-walkthrough.log 2>/tmp/r005-walkthrough.err; then
  echo 'walkthrough confluence 失败：' >&2
  tail -40 /tmp/r005-walkthrough.err >&2
  exit 1
fi
python3 -I -c 'import json; d=json.load(open("/tmp/r005-walkthrough.log")); r=d["result"]; print("walkthrough confluence OK:", r["difference"], "| merged:", r["merged_revisions"], "| verify bundles:", len(r["verify_bundles"]))'

echo "== 3/3 实际建两套目录并合流：$OUT =="
mkdir -p "$OUT/reports"
if ! python3 -m loopsill confluence scenario --out "$OUT" \
      >"$OUT/reports/scenario-stdout.json" 2>"$OUT/reports/scenario-stderr.log"; then
  echo "scenario 失败，见 $OUT/reports/scenario-stderr.log" >&2
  cat "$OUT/reports/scenario-stderr.log" >&2
  exit 1
fi

python3 scripts/summarize_confluence.py "$OUT/reports/confluence-report.json"

cat <<EOF

产物目录: $OUT
  两套工位: $OUT/stations/west , $OUT/stations/east
  合流会议: $OUT/meeting  (python3 -m loopsill serve --data $OUT/meeting --port 8787)
  报告:     $OUT/reports/confluence-report.json
            $OUT/reports/history-open.json
  说明:     $OUT/README.md

重跑合流: python3 -m loopsill confluence merge --root $OUT
核验环带: python3 -m loopsill confluence verify-all --root $OUT
历史打开: python3 -m loopsill confluence history --root $OUT
EOF
