#!/usr/bin/env python3
"""Tests for merging RASP point data (rasp_extract.py output) into the forecast."""

import sys

import pytest
from datetime import datetime, timezone

sys.path.insert(0, 'scripts')

from fetch_forecast import rasp_day_inputs, rasp_is_fresh, compute_day, rasp_page_data, add_rasp_climb  # noqa: E402
from soaring import estimate_climb_kt, rate_climb  # noqa: E402

DATE = '2026-12-09'
Z_SFC = 1531


def make_rasp_day(cycle='2026-12-09T06:00Z'):
    hours = []
    for hh, t in [(5, -6.0), (8, -3.0), (10, 0.0), (12, 4.0), (14, 5.0), (17, 1.0), (20, 0.0)]:
        hours.append({
            'time': f'{hh:02d}:00', 't_c': t, 'td_c': t - 7,
            'wind_850_kt': 5.0, 'wind_850_dir': 200, 'wind_700_kt': 20.0, 'wind_700_dir': 320,
            'bl_top_ft_agl': 1000, 'low_cloud_pct': None if hh in (5, 20) else 10,
            'high_cloud_pct': 0, 'cape': 0, 'wstar_fpm': 100,
        })
    profile = [
        [859.6, 1530, 3.3, -3.9],   # surface level: dropped (within 50 m of ground)
        [850, 1621, 2.3, -5.1],
        [800, 2100, -1.0, -7.0],
        [700, 3163, -5.4, -8.9],
        [600, 4400, -12.0, -20.0],
        [500, 5742, -19.0, -26.4],
    ]
    return {'gfs_cycle_utc': cycle, 'hours': hours, 'profile_noon': profile}


OM_HOURLY = {'time': [f'{DATE}T{h:02d}:00' for h in range(24)], 'visibility': [24000.0] * 24}
DAILY = {
    'time': [DATE], 'temperature_2m_min': [-9.0], 'temperature_2m_max': [2.0],
    'sunrise': [f'{DATE}T07:36'], 'sunset': [f'{DATE}T17:02'],
    'daylight_duration': [34000.0], 'precipitation_sum': [0.0],
}
SITE = {'id': 'nephi', 'elevation_m': Z_SFC, 'trigger_target_ft_agl': 3000}


def test_rasp_inputs_shape_and_ranges():
    hourly, profile, (t_min, t_max) = rasp_day_inputs(make_rasp_day(), DATE, OM_HOURLY, Z_SFC)
    assert hourly['time'][0] == f'{DATE}T05:00'
    assert hourly['temperature_2m'] == [-6.0, -3.0, 0.0, 4.0, 5.0, 1.0, 0.0]
    assert hourly['visibility'] == [24000.0] * 7  # visibility taken from Open-Meteo
    assert profile[0][0] == 850  # near-ground level removed
    assert (t_min, t_max) == (-6.0, 5.0)  # low from the morning, high from the day


def test_compute_day_uses_rasp_profile_and_temps():
    hourly, profile, t_range = rasp_day_inputs(make_rasp_day(), DATE, OM_HOURLY, Z_SFC)
    day = compute_day(SITE, DATE, DAILY, hourly, profile=profile, t_range=t_range)
    assert day is not None
    assert day['t_min_c'] == -6.0 and day['t_max_c'] == 5.0
    assert day['k_inputs']['t850'] == 2.3
    assert day['lapse_c_per_1000ft'] is not None
    assert day['visibility_km'] == 24.0


def test_freshness():
    now = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
    assert rasp_is_fresh(make_rasp_day('2026-12-09T06:00Z'), now)
    assert not rasp_is_fresh(make_rasp_day('2026-12-07T06:00Z'), now)
    assert not rasp_is_fresh({'hours': []}, now)


def test_page_data_keeps_timeline_and_soundings():
    day = make_rasp_day()
    day['soundings'] = {'12:00': [[1523, 4.0, -3.0, 3, 180], [2000, 1.0, -6.0, 10, 270]]}
    page = rasp_page_data(day)
    assert page['hours'][3] == {
        'time': '12:00', 't_c': 4.0, 'td_c': -3.0, 'bl_top_ft_agl': 1000, 'wstar_fpm': 100,
        'low_cloud_pct': 10, 'wind_850_kt': 5.0, 'wind_850_dir': 200,
        'wind_700_kt': 20.0, 'wind_700_dir': 320,
    }
    assert page['soundings']['12:00'][1] == [2000, 1.0, -6.0, 10, 270]


def test_climb_from_wstar():
    assert estimate_climb_kt(None) is None
    assert estimate_climb_kt(100) == 0.0  # weaker than circling sink
    assert estimate_climb_kt(608) == pytest.approx(4.0, abs=0.05)
    assert rate_climb(estimate_climb_kt(650)) == 'g'
    assert rate_climb(estimate_climb_kt(450)) == 'a'
    assert rate_climb(estimate_climb_kt(300)) == 'r'
    assert rate_climb(None) is None


def test_add_rasp_climb_sets_rating_and_verdict():
    hourly, profile, t_range = rasp_day_inputs(make_rasp_day(), DATE, OM_HOURLY, Z_SFC)
    day = compute_day(SITE, DATE, DAILY, hourly, profile=profile, t_range=t_range)
    rasp_day = make_rasp_day()
    rasp_day['hours'][3]['wstar_fpm'] = 700
    add_rasp_climb(day, rasp_day)
    assert day['ratings']['climb'] == 'g'
    assert day['wstar_max_fpm'] == 700 and day['climb_kt'] == pytest.approx(4.9, abs=0.1)


def test_no_wstar_leaves_climb_manual():
    hourly, profile, t_range = rasp_day_inputs(make_rasp_day(), DATE, OM_HOURLY, Z_SFC)
    day = compute_day(SITE, DATE, DAILY, hourly, profile=profile, t_range=t_range)
    rasp_day = make_rasp_day()
    for h in rasp_day['hours']:
        h['wstar_fpm'] = None
    add_rasp_climb(day, rasp_day)
    assert 'climb' not in day['ratings']
