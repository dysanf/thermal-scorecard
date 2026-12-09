#!/usr/bin/env python3
"""Export RASP map grids for the scorecard's map.

Runs on the RASP server after the daily run. For each day folder
(latest_UTAH_0 .. _4) and each on-the-hour plot time it reads a few RASP
*.data grids, reprojects them from the model's Lambert grid onto a Web
Mercator grid (so they line up with web map tiles), quantises each to 8 bits
and writes one greyscale PNG per frame plus an index.json:

  <out>/index.json
  <out>/<YYYY-MM-DD>/<param>_<HHMM>.png   (0 = no data, 1..255 = min..max)

Needs numpy, netCDF4, pyproj and pillow (see requirements-rasp.txt).
"""

import argparse
import glob
import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import netCDF4
import numpy as np
from PIL import Image
from pyproj import Transformer

# Parameter -> display info and the fixed range used for 8-bit quantisation.
# scale 'diverging': centred on zero (sink vs lift). daily: one map per day, not per hour.
PARAMS = {
    'hglider': {'name': 'Thermalling height', 'unit': 'ft MSL', 'min': 4000, 'max': 18000},
    'wstar': {'name': 'Thermal strength (W*)', 'unit': 'ft/min', 'min': 0, 'max': 1000},
    'hbl': {'name': 'Top of mixing (BL top)', 'unit': 'ft MSL', 'min': 4000, 'max': 18000},
    'zsfclclmask': {'name': 'Cumulus cloud base', 'unit': 'ft MSL', 'min': 4000, 'max': 20000},
    'wblmaxmin': {'name': 'Convergence and sink (strongest up/down motion)', 'unit': 'ft/min',
                  'min': -500, 'max': 500, 'scale': 'diverging'},
    'sfcsunpct': {'name': 'Sunshine at the ground', 'unit': '%', 'min': 0, 'max': 100},
    'cape': {'name': 'Storm energy (CAPE)', 'unit': 'J/kg', 'min': 0, 'max': 2500},
    'blwindspd': {'name': 'Wind in the mixed layer', 'unit': 'kt', 'min': 0, 'max': 40},
    'pfd_tot': {'name': 'Potential flight distance (Discus, whole day)', 'unit': 'mi',
                'min': 0, 'max': 500, 'daily': True},
}
MISSING = -999.0  # RASP's no-data value in some fields (e.g. sfcsunpct)
HOURS = [f'{h:02d}00' for h in range(8, 19)]  # 08:00-18:00 local
WIDTH = 288  # output pixels across; height follows from the Mercator extent
EARTH_R = 6370000.0  # WRF's spherical earth


def read_data_grid(path: str) -> tuple[np.ndarray, int, int, int]:
    """RASP .data file -> (grid with NaN for missing, year, month, day). Rows run south -> north."""
    with open(path) as f:
        lines = f.read().splitlines()
    m = re.search(r'Day= (\d+) (\d+) (\d+)', lines[3])
    rows = []
    for ln in lines[4:]:
        if ln.strip():
            rows.append([float(x) if re.match(r'^-?[\d.]+(e[-+]?\d+)?$', x) else math.nan for x in ln.split()])
    grid = np.array(rows, dtype=np.float32)
    grid[grid <= MISSING] = np.nan
    return grid, int(m.group(1)), int(m.group(2)), int(m.group(3))


def lambert_index(ds, out_lat: np.ndarray, out_lon: np.ndarray, shape: tuple) -> tuple[np.ndarray, np.ndarray]:
    """Nearest model grid (j, i) for each output lat/lon, -1 where outside the grid."""
    a = ds.__dict__
    lcc = (f"+proj=lcc +lat_1={a['TRUELAT1']} +lat_2={a['TRUELAT2']} +lat_0={a['MOAD_CEN_LAT']} "
           f"+lon_0={a['STAND_LON']} +a={EARTH_R} +b={EARTH_R} +units=m +no_defs")
    to_lcc = Transformer.from_crs('EPSG:4326', lcc, always_xy=True)
    lat0 = float(ds.variables['XLAT'][0, 0, 0])
    lon0 = float(ds.variables['XLONG'][0, 0, 0])
    x0, y0 = to_lcc.transform(lon0, lat0)
    x, y = to_lcc.transform(out_lon, out_lat)
    dx = float(a['DX'])
    i = np.rint((x - x0) / dx).astype(int)
    j = np.rint((y - y0) / dx).astype(int)
    outside = (i < 0) | (j < 0) | (i >= shape[1]) | (j >= shape[0])
    i[outside] = -1
    j[outside] = -1
    return j, i


def mercator_grid(lat_min, lat_max, lon_min, lon_max):
    """Pixel-centre lat/lon of a Web Mercator raster covering the bounds (north-up)."""
    to_merc = Transformer.from_crs('EPSG:4326', 'EPSG:3857', always_xy=True)
    to_geo = Transformer.from_crs('EPSG:3857', 'EPSG:4326', always_xy=True)
    xw, ys = to_merc.transform(lon_min, lat_min)
    xe, yn = to_merc.transform(lon_max, lat_max)
    px = (xe - xw) / WIDTH
    height = int(round((yn - ys) / px))
    xs = xw + (np.arange(WIDTH) + 0.5) * px
    ysv = yn - (np.arange(height) + 0.5) * px
    gx, gy = np.meshgrid(xs, ysv)
    lon, lat = to_geo.transform(gx, gy)
    return lat, lon, height


def quantise(values: np.ndarray, lo: float, hi: float) -> np.ndarray:
    q = np.full(values.shape, 0, dtype=np.uint8)
    ok = np.isfinite(values)
    q[ok] = (1 + np.clip((values[ok] - lo) / (hi - lo), 0, 1) * 254).round().astype(np.uint8)
    return q


def read_points(region_data: str, region: str) -> list:
    """Sounding locations for a region from RASP's rasp.region_data.ncl, if available."""
    try:
        lines = Path(region_data).read_text().splitlines()
    except OSError:
        return []
    try:
        k = lines.index(f'==={region}') + 2
    except ValueError:
        return []
    pts = []
    while k + 3 < len(lines) and lines[k].startswith('sounding'):
        name = re.sub(r'~F\d+~[^~]*~F\d+~', '', lines[k + 1]).strip()  # drop NCL symbol codes
        pts.append({'name': name, 'lat': float(lines[k + 2]), 'lon': float(lines[k + 3])})
        k += 4
    return pts


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--results', default='/tmp/results')
    ap.add_argument('--glob', default='latest_UTAH_*')
    ap.add_argument('--out', required=True)
    ap.add_argument('--region-data', default='/opt/blipmaps.nl/rasp/UTAH/rasp.region_data.ncl')
    ap.add_argument('--region', default='UTAH')
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    index = {'generated_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
             'params': PARAMS, 'days': {}, 'points': read_points(args.region_data, args.region)}
    mapping = None
    for day_dir in sorted(glob.glob(os.path.join(args.results, args.glob))):
        day_dir = os.path.realpath(day_dir)
        wrf = sorted(glob.glob(os.path.join(day_dir, 'wrfout_d02_*')))
        if not wrf:
            continue
        if mapping is None:
            with netCDF4.Dataset(wrf[0]) as ds:
                lat = ds.variables['XLAT'][0]
                lon = ds.variables['XLONG'][0]
                bounds = [[float(lat.min()), float(lon.min())], [float(lat.max()), float(lon.max())]]
                olat, olon, height = mercator_grid(bounds[0][0], bounds[1][0], bounds[0][1], bounds[1][1])
                jj, ii = lambert_index(ds, olat, olon, lat.shape)
            mapping = (jj, ii)
            index.update({'bounds': bounds, 'width': WIDTH, 'height': height})
        jj, ii = mapping
        inside = ii >= 0

        def write_frame(path, info, name):
            grid, y, mo, d = read_data_grid(path)
            date = f'{y:04d}-{mo:02d}-{d:02d}'
            vals = np.full(jj.shape, np.nan, dtype=np.float32)
            vals[inside] = grid[jj[inside], ii[inside]]
            (out / date).mkdir(exist_ok=True)
            Image.fromarray(quantise(vals, info['min'], info['max']), mode='L').save(
                out / date / name, optimize=True)
            return date

        date_str, hours, daily = None, [], []
        for hhmm in HOURS:
            frame_ok = False
            for param, info in PARAMS.items():
                path = os.path.join(day_dir, f'{param}.curr.{hhmm}lst.d2.data')
                if info.get('daily') or not os.path.exists(path):
                    continue
                date_str = write_frame(path, info, f'{param}_{hhmm}.png')
                frame_ok = True
            if frame_ok:
                hours.append(f'{hhmm[:2]}:{hhmm[2:]}')
        for param, info in PARAMS.items():
            path = os.path.join(day_dir, f'{param}.data')
            if info.get('daily') and os.path.exists(path):
                date_str = write_frame(path, info, f'{param}.png')
                daily.append(param)
        if date_str and (hours or daily):
            index['days'][date_str] = {'hours': hours, 'daily': daily}
    (out / 'index.json').write_text(json.dumps(index, separators=(',', ':')))
    n = sum(1 for _ in out.rglob('*.png'))
    print(f'Wrote {out}: {len(index["days"])} day(s), {n} frame(s)')


if __name__ == '__main__':
    main()
