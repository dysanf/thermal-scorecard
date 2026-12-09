#!/usr/bin/env python3
"""Extract point forecasts for each site in sites.json from RASP (WRF) output.

Runs on the RASP server after the daily run. For every day folder
(e.g. /tmp/results/latest_UTAH_0 .. _4) it reads the nearest grid cell to each
site from the wrfout_d02_* files and the RASP *.data grids, and writes one JSON
file that fetch_forecast.py merges with Open-Meteo.

Needs numpy and netCDF4 (see requirements-rasp.txt).

Usage:
  rasp_extract.py --results /tmp/results --glob 'latest_UTAH_*' \
      --sites sites.json --out docs/data/rasp_points.json
"""

import argparse
import glob
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import netCDF4

KT_PER_MS = 1.943844
FT_PER_M = 3.28084
LEVELS_HPA = (850, 700, 500)
TOP_HPA = 300  # ignore model levels above this
SOUNDING_TOP_M = 6500  # ~21,000 ft MSL: enough for the page's sounding chart
RASP_FIELDS = {  # RASP .data parameter -> output key
    'cfracl': 'low_cloud_pct',
    'cfrach': 'high_cloud_pct',
    'cape': 'cape',
    'wstar': 'wstar_fpm',
}


def dewpoint_c(q: np.ndarray, p_hpa: np.ndarray) -> np.ndarray:
    """Dew point (C) from water vapour mixing ratio (kg/kg) and pressure (hPa)."""
    e = np.maximum(q * p_hpa / (0.622 + q), 1e-6)
    ln = np.log(e / 6.112)
    return 243.5 * ln / (17.67 - ln)


def wind_kt_dir(u: float, v: float) -> tuple[float, float]:
    spd = math.hypot(u, v) * KT_PER_MS
    direction = (270.0 - math.degrees(math.atan2(v, u))) % 360.0
    return spd, direction


def nearest_cell(lat: np.ndarray, lon: np.ndarray, site_lat: float, site_lon: float) -> tuple[int, int]:
    d = (lat - site_lat) ** 2 + ((lon - site_lon) * math.cos(math.radians(site_lat))) ** 2
    j, i = np.unravel_index(np.argmin(d), d.shape)
    return int(j), int(i)


def read_column(ds, j: int, i: int) -> dict:
    """Vertical column and surface values at grid cell (j, i)."""
    v = ds.variables
    p = (v['P'][0, :, j, i] + v['PB'][0, :, j, i]) / 100.0  # hPa
    theta = v['T'][0, :, j, i] + 300.0
    t_c = theta * (p / 1000.0) ** 0.2857 - 273.15
    td_c = dewpoint_c(v['QVAPOR'][0, :, j, i], p)
    ph = (v['PH'][0, :, j, i] + v['PHB'][0, :, j, i]) / 9.81
    z = 0.5 * (ph[:-1] + ph[1:])  # destagger to mass levels, m MSL
    # Destagger winds to the mass point and rotate grid-relative -> earth-relative.
    u_g = 0.5 * (v['U'][0, :, j, i] + v['U'][0, :, j, i + 1])
    v_g = 0.5 * (v['V'][0, :, j, i] + v['V'][0, :, j + 1, i])
    cosa = float(v['COSALPHA'][0, j, i])
    sina = float(v['SINALPHA'][0, j, i])
    u = u_g * cosa - v_g * sina
    w = v_g * cosa + u_g * sina
    psfc = float(v['PSFC'][0, j, i]) / 100.0
    return {
        'p': np.asarray(p), 'z': np.asarray(z), 't': np.asarray(t_c), 'td': np.asarray(td_c),
        'u': np.asarray(u), 'v': np.asarray(w),
        'hgt': float(v['HGT'][0, j, i]),
        't2': float(v['T2'][0, j, i]) - 273.15,
        'td2': float(dewpoint_c(np.float64(v['Q2'][0, j, i]), np.float64(psfc))),
        'pblh': float(v['PBLH'][0, j, i]),
    }


def at_pressure(col: dict, key: str, p_hpa: float):
    """Interpolate a column variable to a pressure level (log-p). None if below ground."""
    p = col['p']
    if p_hpa > p[0] or p_hpa < p[-1]:
        return None
    lp = np.log(p[::-1])
    return float(np.interp(math.log(p_hpa), lp, col[key][::-1]))


def wind_at(col: dict, p_hpa: float) -> tuple:
    """Wind at a pressure level; for a level below ground use the lowest model level."""
    u = at_pressure(col, 'u', p_hpa)
    v = at_pressure(col, 'v', p_hpa)
    if u is None or v is None:
        u, v = float(col['u'][0]), float(col['v'][0])
    return wind_kt_dir(u, v)


def build_profile(col: dict) -> list:
    """(p_hPa, z_m_msl, T_c, Td_c) for model levels above ground up to TOP_HPA,
    plus exact 850/700/500 hPa levels (used by the K index and lapse rate)."""
    rows = {}
    for p, z, t, td in zip(col['p'], col['z'], col['t'], col['td']):
        if p >= TOP_HPA:
            rows[round(float(p), 1)] = (round(float(z)), round(float(t), 1), round(float(td), 1))
    for lev in LEVELS_HPA:
        z = at_pressure(col, 'z', lev)
        if z is not None and z > col['hgt']:
            rows[float(lev)] = (round(z), round(at_pressure(col, 't', lev), 1), round(at_pressure(col, 'td', lev), 1))
    prof = [[int(p) if p in LEVELS_HPA else p, *vals] for p, vals in rows.items()]
    prof.sort(key=lambda r: r[1])
    return prof


def build_sounding(col: dict) -> list:
    """Compact sounding for the page: [z_m_msl, T_c, Td_c, wind_kt, wind_dir] from the
    surface (2 m values) up to SOUNDING_TOP_M."""
    spd0, dir0 = wind_kt_dir(float(col['u'][0]), float(col['v'][0]))
    rows = [[round(col['hgt']), round(col['t2'], 1), round(col['td2'], 1), round(spd0), round(dir0)]]
    for z, t, td, u, v in zip(col['z'], col['t'], col['td'], col['u'], col['v']):
        if z <= col['hgt'] + 10:
            continue
        if z > SOUNDING_TOP_M:
            break
        spd, direction = wind_kt_dir(float(u), float(v))
        rows.append([round(float(z)), round(float(t), 1), round(float(td), 1), round(spd), round(direction)])
    return rows


def read_rasp_data(day_dir: str) -> dict:
    """Map (param, valid UTC 'YYYY-MM-DDTHH:MM') -> 2-D grid from RASP *.data files."""
    out = {}
    for param in RASP_FIELDS:
        for path in glob.glob(os.path.join(day_dir, f'{param}.curr.*.d2.data')):
            with open(path) as f:
                lines = f.read().splitlines()
            hdr = lines[3]
            m = re.search(r'Day= (\d+) (\d+) (\d+) \w+ ValidLST= \d+ \w+ ValidZ= (\d+)', hdr)
            if not m:
                continue
            y, mo, d, hhmm = m.groups()
            # ValidZ is the UTC time; the LST date can lag the UTC date after 00Z.
            key_time = f'{int(hhmm):04d}'
            grid = [[float(x) if re.match(r'^-?[\d.]+(e[-+]?\d+)?$', x) else math.nan for x in ln.split()]
                    for ln in lines[4:] if ln.strip()]
            out.setdefault(param, {})[(int(y), int(mo), int(d), key_time)] = grid
    return out


def rasp_value(rasp: dict, param: str, local_dt: datetime, utc_dt: datetime, j: int, i: int):
    grids = rasp.get(param, {})
    key_time = utc_dt.strftime('%H%M')
    # RASP labels each file with the local (LST) date and the UTC valid time.
    grid = grids.get((local_dt.year, local_dt.month, local_dt.day, key_time))
    if grid is None or j >= len(grid) or i >= len(grid[j]):
        return None
    val = grid[j][i]  # .data rows run south -> north, same as the WRF grid
    return None if math.isnan(val) else round(val)


def gfs_cycle(day_dir: str):
    """GFS cycle (UTC) the run was initialised from: valid time minus forecast hours."""
    for path in sorted(glob.glob(os.path.join(day_dir, '*.title.json'))):
        try:
            t = json.load(open(path))
            valid = datetime(int(t['year']), int(t['month']), int(t['day']),
                             int(t['validZulu'][:2]), tzinfo=timezone.utc)
            if int(t['validZulu'][:2]) < 12:  # after 00Z the UTC date is the next day
                valid += timedelta(days=1)
            return (valid - timedelta(hours=float(t['fcstTime']))).strftime('%Y-%m-%dT%H:%MZ')
        except (OSError, ValueError, KeyError):
            continue
    return None


def extract_day(day_dir: str, sites: list, tz: ZoneInfo) -> dict:
    files = sorted(glob.glob(os.path.join(day_dir, 'wrfout_d02_*')))
    if not files:
        return {}
    rasp = read_rasp_data(day_dir)
    init = gfs_cycle(day_dir)
    cells = {}
    result = {}
    for path in files:
        m = re.search(r'wrfout_d02_(\d{4}-\d{2}-\d{2})_(\d{2}):(\d{2})', path)
        if not m or m.group(3) != '00':
            continue  # on-the-hour only
        utc_dt = datetime.strptime(f'{m.group(1)} {m.group(2)}', '%Y-%m-%d %H').replace(tzinfo=timezone.utc)
        local_dt = utc_dt.astimezone(tz)
        with netCDF4.Dataset(path) as ds:
            if not cells:
                lat, lon = ds.variables['XLAT'][0], ds.variables['XLONG'][0]
                for s in sites:
                    cells[s['id']] = nearest_cell(lat, lon, s['lat'], s['lon'])
            for s in sites:
                j, i = cells[s['id']]
                col = read_column(ds, j, i)
                site_out = result.setdefault(s['id'], {
                    'grid': {'j': j, 'i': i, 'lat': round(float(ds.variables['XLAT'][0, j, i]), 4),
                             'lon': round(float(ds.variables['XLONG'][0, j, i]), 4), 'hgt_m': round(col['hgt'])},
                    'gfs_cycle_utc': init,
                    'by_date': {},
                })
                date_str = local_dt.strftime('%Y-%m-%d')
                day = site_out['by_date'].setdefault(date_str, {'hours': []})
                w850, d850 = wind_at(col, 850)
                w700, d700 = wind_at(col, 700)
                hour = {
                    'time': local_dt.strftime('%H:%M'),
                    't_c': round(col['t2'], 1),
                    'td_c': round(col['td2'], 1),
                    'wind_850_kt': round(w850, 1), 'wind_850_dir': round(d850),
                    'wind_700_kt': round(w700, 1), 'wind_700_dir': round(d700),
                    'bl_top_ft_agl': round(col['pblh'] * FT_PER_M),
                }
                for param, key in RASP_FIELDS.items():
                    hour[key] = rasp_value(rasp, param, local_dt, utc_dt, j, i)
                day['hours'].append(hour)
                day.setdefault('soundings', {})[hour['time']] = build_sounding(col)
                if local_dt.hour == 12:
                    day['profile_noon'] = build_profile(col)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--results', default='/tmp/results')
    ap.add_argument('--glob', default='latest_UTAH_*')
    ap.add_argument('--sites', default=str(Path(__file__).parent.parent / 'sites.json'))
    ap.add_argument('--out', default=str(Path(__file__).parent.parent / 'docs' / 'data' / 'rasp_points.json'))
    ap.add_argument('--tz', default='America/Denver')
    ap.add_argument('--model', default='RASP UTAH 4 km (WRF/GFS)')
    args = ap.parse_args()

    sites = json.load(open(args.sites))
    tz = ZoneInfo(args.tz)
    merged = {}
    for day_dir in sorted(glob.glob(os.path.join(args.results, args.glob))):
        day_dir = os.path.realpath(day_dir)
        for site_id, data in extract_day(day_dir, sites, tz).items():
            site = merged.setdefault(site_id, {'grid': data['grid'], 'days': {}})
            for date_str, day in data['by_date'].items():
                if 'profile_noon' not in day:
                    continue  # partial day (e.g. the evening hours spilling past midnight)
                site['days'][date_str] = {'gfs_cycle_utc': data['gfs_cycle_utc'], **day}

    out = {
        'generated_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'model': args.model,
        'timezone': args.tz,
        'sites': merged,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, 'w') as f:
        json.dump(out, f, separators=(',', ':'))
    n = sum(len(s['days']) for s in merged.values())
    print(f'Wrote {args.out}: {len(merged)} site(s), {n} site-day(s)')


if __name__ == '__main__':
    main()
