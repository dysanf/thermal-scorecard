#!/bin/bash
# Run on the RASP server after the daily run: extract site data from the RASP
# output and push docs/data/rasp_points.json. The push triggers the Forecast
# Update workflow, which merges it with Open-Meteo and rebuilds forecast.json.
#
# Env (optional): SCORECARD_DIR, SCORECARD_PY, RASP_RESULTS, RASP_GLOB
set -euo pipefail
cd "${SCORECARD_DIR:-/opt/thermal-scorecard}"
PY="${SCORECARD_PY:-/opt/rasp-point-venv/bin/python}"

# Pull first, then restart this script so the rest runs from the updated file
# (bash reads a script as it goes, so it must not change underneath a run).
if [ -z "${RASP_PUBLISH_PULLED:-}" ]; then
    git pull -q --rebase origin main
    RASP_PUBLISH_PULLED=1 exec "$(pwd)/scripts/rasp_publish.sh" "$@"
fi

# Map frames go to the rasp-map branch as a single force-pushed commit, so the
# repo does not grow by a few MB every day. The page reads them from
# raw.githubusercontent.com. A failure here does not stop the point data.
publish_map() {
    # Called with "||", so set -e does not apply here: chain every step explicitly.
    local map_dir="${RASP_MAP_DIR:-/var/tmp/rasp-map}"
    local remote
    remote="$(git remote get-url origin)" || return 1
    rm -rf "${map_dir}" &&
        "${PY}" scripts/rasp_map.py --results "${RASP_RESULTS:-/tmp/results}" \
            --glob "${RASP_GLOB:-latest_UTAH_*}" --out "${map_dir}" &&
        test -f "${map_dir}/index.json" || return 1
    (
        cd "${map_dir}" &&
            git init -q -b rasp-map &&
            git add -A &&
            git -c user.name="RASP server" -c user.email="rasp-server@users.noreply.github.com" \
                commit -q -m "RASP map frames - $(date -u +'%Y-%m-%d %H:%M UTC')" &&
            git push -q -f "${remote}" rasp-map
    ) || return 1
    echo "pushed rasp-map branch"
}
publish_map || echo "map publish failed" >&2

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
