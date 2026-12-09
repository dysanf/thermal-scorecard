#!/bin/bash
# Run on the RASP server after the daily run: extract site data from the RASP
# output and push docs/data/rasp_points.json. The push triggers the Forecast
# Update workflow, which merges it with Open-Meteo and rebuilds forecast.json.
#
# Env (optional): SCORECARD_DIR, SCORECARD_PY, RASP_RESULTS, RASP_GLOB
set -euo pipefail
cd "${SCORECARD_DIR:-/opt/thermal-scorecard}"
PY="${SCORECARD_PY:-/opt/rasp-point-venv/bin/python}"

git pull -q --rebase origin main
"${PY}" scripts/rasp_extract.py --results "${RASP_RESULTS:-/tmp/results}" --glob "${RASP_GLOB:-latest_UTAH_*}"
git add docs/data/rasp_points.json
if git diff --cached --quiet; then
    echo "rasp_points.json unchanged"
    exit 0
fi
git -c user.name="RASP server" -c user.email="rasp-server@users.noreply.github.com" \
    commit -q -m "Update RASP point data - $(date -u +'%Y-%m-%d %H:%M UTC')"
for attempt in 1 2 3; do
    if git push -q origin main; then
        echo "pushed rasp_points.json"
        exit 0
    fi
    sleep $((attempt * 10))
    git pull -q --rebase origin main
done
echo "push failed" >&2
exit 1
