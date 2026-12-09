#!/usr/bin/env python3
"""Fetch forecast data from Open-Meteo and generate docs/data/forecast.json."""

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import requests

sys.path.insert(0, str(Path(__file__).parent))
from soaring import (
    compute_k_index, compute_ti, compute_dry_top, compute_cloud_base,
    compute_trigger, find_trigger_time, find_window_end, compute_lapse_rate,
    compute_inversion, rate_k, rate_ti, rate_tops, rate_spread, rate_lapse,
    rate_trigger_time, rate_window, rate_margin, rate_range, rate_inv,
    rate_cu, rate_ci, rate_wind, rate_visibility, rate_ground, mean_visibility_km,
    compute_verdict, estimate_climb_kt, rate_climb, M_PER_FT, FT_PER_M
)

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
MAX_RETRIES = 3
RASP_MAX_AGE_H = 36  # ignore RASP days from a GFS cycle older than this
RETRY_DELAY = 2


def fetch_open_meteo(lat: float, lon: float) -> dict:
    """Fetch forecast data from Open-Meteo API."""
    params = {
        'latitude': lat,
        'longitude': lon,
        'timezone': 'auto',
        'forecast_days': 7,
        'past_days': 2,
        'wind_speed_unit': 'kn',
        'daily': 'temperature_2m_max,temperature_2m_min,sunrise,sunset,daylight_duration,precipitation_sum',
        'hourly': ','.join([
            'temperature_2m', 'dew_point_2m', 'precipitation',
            'cloud_cover_low', 'cloud_cover_mid', 'cloud_cover_high',
            'visibility', 'cape',
            'temperature_850hPa', 'dew_point_850hPa', 'geopotential_height_850hPa',
            'wind_speed_850hPa', 'wind_direction_850hPa',
            'temperature_700hPa', 'dew_point_700hPa', 'geopotential_height_700hPa',
            'wind_speed_700hPa', 'wind_direction_700hPa',
            'temperature_500hPa', 'dew_point_500hPa', 'geopotential_height_500hPa',
            'wind_speed_500hPa', 'wind_direction_500hPa',
        ])
    }
    
    for attempt in range(MAX_RETRIES):
        try:
            response = requests.get(OPEN_METEO_URL, params=params, timeout=30)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            print(f"Fetch attempt {attempt + 1} failed: {e}", file=sys.stderr)
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY * (attempt + 1))
            else:
                raise


def get_hourly_for_date(hourly: dict, date_str: str) -> dict:
    """Extract hourly data for a specific date (YYYY-MM-DD)."""
    result = {}
    times = hourly.get('time', [])
    
    for i, t in enumerate(times):
        if t.startswith(date_str):
            for key, values in hourly.items():
                if key == 'time':
                    result.setdefault('time', []).append(t)
                elif i < len(values):
                    result.setdefault(key, []).append(values[i])
    
    return result


def build_profile(hourly: dict, z_sfc: float, elevation_m: float) -> list:
    """
    Build pressure level profile from hourly data.
    Returns list of (pressure_hPa, z_m_msl, T_c, Td_c) for levels above ground.
    Uses noon (12:00) values for stability calculations.
    """
    profile = []
    pressures = [850, 700, 500]
    times = hourly.get('time', [])
    
    # Find noon index
    noon_idx = None
    for i, t in enumerate(times):
        if 'T12:00' in t:
            noon_idx = i
            break
    
    if noon_idx is None:
        # Fallback: use first valid entry
        for i in range(len(times)):
            if hourly.get('temperature_850hPa', [None]*len(times))[i] is not None:
                noon_idx = i
                break
    
    if noon_idx is None:
        return profile
    
    for p in pressures:
        z_key = f'geopotential_height_{p}hPa'
        t_key = f'temperature_{p}hPa'
        td_key = f'dew_point_{p}hPa'
        
        z_vals = hourly.get(z_key, [])
        t_vals = hourly.get(t_key, [])
        td_vals = hourly.get(td_key, [])
        
        if noon_idx >= len(z_vals) or noon_idx >= len(t_vals) or noon_idx >= len(td_vals):
            continue
        
        z = z_vals[noon_idx]
        t = t_vals[noon_idx]
        td = td_vals[noon_idx]
        
        # Skip if below ground (elevation + 50m buffer)
        if z is None or t is None or td is None or z < elevation_m + 50:
            continue
        
        profile.append((p, z, t, td))
    
    # Sort by height
    profile.sort(key=lambda x: x[1])
    return profile


def compute_day(site: dict, date_str: str, daily: dict, hourly: dict,
                profile: Optional[list] = None, t_range: Optional[tuple] = None) -> Optional[dict]:
    """Compute all metrics for a single day.

    profile: (p, z, T, Td) levels to use instead of Open-Meteo's 850/700/500 hPa.
    t_range: (t_min, t_max) to use instead of Open-Meteo's daily low/high.
    """
    z_sfc = site['elevation_m']
    target_ft = site.get('trigger_target_ft_agl', 3000)
    
    # Get daily values
    dates = daily.get('time', [])
    if date_str not in dates:
        return None
    
    idx = dates.index(date_str)
    t_min = daily['temperature_2m_min'][idx]
    t_max = daily['temperature_2m_max'][idx]
    sunrise_str = daily['sunrise'][idx]
    sunset_str = daily['sunset'][idx]
    daylight_s = daily['daylight_duration'][idx]
    precip_sum = daily['precipitation_sum'][idx] or 0
    if t_range is not None:
        t_min, t_max = t_range
    
    if t_min is None or t_max is None:
        return None
    
    # Parse sunrise/sunset to decimal hours
    def parse_time_to_h(t_str: str) -> float:
        if 'T' in t_str:
            t_str = t_str.split('T')[1]
        parts = t_str.split(':')
        return int(parts[0]) + int(parts[1]) / 60.0
    
    sunrise_h = parse_time_to_h(sunrise_str)
    sunset_h = parse_time_to_h(sunset_str)
    daylight_h = daylight_s / 3600.0 if daylight_s else 0
    
    # Build profile for stability calculations
    if profile is None:
        profile = build_profile(hourly, z_sfc, z_sfc)
    if not profile:
        return None
    
    # Get peak hour (max temp between 10:00-18:00)
    times = hourly.get('time', [])
    temps_2m = hourly.get('temperature_2m', [])
    td_2m = hourly.get('dew_point_2m', [])
    
    t_peak = t_max
    td_peak = t_max - 5
    peak_idx = None
    
    for i, t in enumerate(times):
        hour = int(t.split('T')[1].split(':')[0]) if 'T' in t else int(t.split(':')[0])
        if 10 <= hour <= 18 and temps_2m[i] is not None:
            if temps_2m[i] >= t_peak:
                t_peak = temps_2m[i]
                td_peak = td_2m[i] if td_2m[i] is not None else t_peak - 5
                peak_idx = i
    
    # K index
    k = compute_k_index(profile, z_sfc)
    
    # Thermal index
    ti = compute_ti(profile, t_max, z_sfc)
    
    # Dry thermal top
    dry_top_m = compute_dry_top(profile, t_max, z_sfc)
    dry_top_ft = dry_top_m * FT_PER_M
    
    # Cloud base
    cloud_base_m = compute_cloud_base(t_peak, td_peak)
    cloud_base_ft = cloud_base_m * FT_PER_M
    
    # Usable top
    usable_ft = min(dry_top_ft, cloud_base_ft)
    
    # Trigger temperature
    trigger = compute_trigger(profile, z_sfc, target_ft)
    
    # Hourly temps for window calculation
    hourly_times = [t.split('T')[1] if 'T' in t else t for t in times]
    hourly_temps = [t for t in temps_2m if t is not None]
    
    # Trigger time and window
    trigger_time_h = find_trigger_time(hourly_times, hourly_temps, trigger, sunrise_h, sunset_h)
    window_end_h = find_window_end(hourly_times, hourly_temps, trigger, sunset_h)
    window_h = (window_end_h - trigger_time_h) if (trigger_time_h and window_end_h) else 0
    
    # Margin and range
    margin = t_max - trigger
    range_c = t_max - t_min
    
    # Lapse rate
    profile_zt = [(z, t) for p, z, t, td in profile]
    lapse = compute_lapse_rate([(p, z, t, td) for p, z, t, td in profile], z_sfc)
    
    # Inversion
    inv = compute_inversion(profile, z_sfc)
    
    # Ground condition (use precipitation_sum for the day as approximation)
    # For 48h before 09:00, we'd need to look at past_days data
    
    # Cloud cover and wind averages over daylight hours
    def get_daylight_avg(values: list) -> float:
        """Average values during daylight hours."""
        daylight_vals = []
        for i, t in enumerate(times):
            hour = int(t.split('T')[1].split(':')[0]) if 'T' in t else int(t.split(':')[0])
            if sunrise_h <= hour <= sunset_h and i < len(values) and values[i] is not None:
                daylight_vals.append(values[i])
        return sum(daylight_vals) / len(daylight_vals) if daylight_vals else 0
    
    high_cloud_pct = get_daylight_avg(hourly.get('cloud_cover_high', []))
    low_cloud_pct = get_daylight_avg(hourly.get('cloud_cover_low', []))
    cape_max = max([v for v in hourly.get('cape', []) if v is not None], default=0)
    
    # Wind at 850 and 700 during window
    wind_850_vals = []
    wind_700_vals = []
    for i, t in enumerate(times):
        hour = int(t.split('T')[1].split(':')[0]) if 'T' in t else int(t.split(':')[0])
        if trigger_time_h and window_end_h:
            in_window = trigger_time_h <= hour <= window_end_h
        else:
            in_window = sunrise_h <= hour <= sunset_h
        
        if in_window:
            w850 = hourly.get('wind_speed_850hPa', [])[i] if i < len(hourly.get('wind_speed_850hPa', [])) else None
            w700 = hourly.get('wind_speed_700hPa', [])[i] if i < len(hourly.get('wind_speed_700hPa', [])) else None
            if w850 is not None:
                wind_850_vals.append(w850)
            if w700 is not None:
                wind_700_vals.append(w700)
    
    wind_850_avg = sum(wind_850_vals) / len(wind_850_vals) if wind_850_vals else 0
    wind_700_avg = sum(wind_700_vals) / len(wind_700_vals) if wind_700_vals else 0
    wind_kt = max(wind_850_avg, wind_700_avg)
    shear_kt = abs(wind_700_avg - wind_850_avg)
    
    # Visibility
    vis_km = mean_visibility_km(hourly.get('visibility', []))
    
    # Ratings
    ratings = {
        'lapse': rate_lapse(lapse),
        'inv': rate_inv(inv),
        'ti': rate_ti(ti),
        'k': rate_k(k),
        'range': rate_range(range_c),
        'margin': rate_margin(margin),
        'trig': rate_trigger_time(trigger_time_h),
        'ground': rate_ground(precip_sum),
        'tops': rate_tops(usable_ft),
        'spread': rate_spread(cloud_base_ft),
        'cu': rate_cu(dry_top_m > cloud_base_m, low_cloud_pct, cape_max, k),
        'ci': rate_ci(high_cloud_pct),
        'wind': rate_wind(wind_kt, shear_kt),
        'win': rate_window(window_h),
        'vis': rate_visibility(vis_km),
    }
    
    # Verdict
    verdict, reason = compute_verdict(ratings)
    
    # K inputs for display
    k_inputs = {}
    for p, z, t, td in profile:
        if p == 850:
            k_inputs['t850'] = round(t, 1)
            k_inputs['td850'] = round(td, 1)
        elif p == 700:
            k_inputs['t700'] = round(t, 1)
            k_inputs['td700'] = round(td, 1)
        elif p == 500:
            k_inputs['t500'] = round(t, 1)
    
    # Hourly strip for 08:00-20:00
    hourly_strip = []
    for i, t in enumerate(times):
        hour_str = t.split('T')[1] if 'T' in t else t
        hour = int(hour_str.split(':')[0])
        
        if 8 <= hour <= 20:
            t_c = temps_2m[i] if i < len(temps_2m) else None
            td_c = td_2m[i] if i < len(td_2m) else None
            
            usable_top_hour = 0
            cloud_base_hour = None
            
            if t_c is not None and t_c >= trigger:
                # Compute for this hour's temperature
                profile_for_hour = profile  # Use same profile
                dry_top_hour_m = compute_dry_top(profile_for_hour, t_c, z_sfc)
                if td_c is not None:
                    cloud_base_hour_m = compute_cloud_base(t_c, td_c)
                    cloud_base_hour = round(cloud_base_hour_m * FT_PER_M)
                    dry_top_hour_ft = dry_top_hour_m * FT_PER_M
                    usable_top_hour = round(min(dry_top_hour_ft, cloud_base_hour))
                else:
                    usable_top_hour = round(dry_top_hour_m * FT_PER_M)
            
            w850 = hourly.get('wind_speed_850hPa', [])[i] if i < len(hourly.get('wind_speed_850hPa', [])) else None
            w850_dir = hourly.get('wind_direction_850hPa', [])[i] if i < len(hourly.get('wind_direction_850hPa', [])) else None
            hc = hourly.get('cloud_cover_high', [])[i] if i < len(hourly.get('cloud_cover_high', [])) else None
            
            hourly_strip.append({
                'time': hour_str,
                't_c': round(t_c, 1) if t_c is not None else None,
                'usable_top_ft_agl': usable_top_hour,
                'cloud_base_ft_agl': cloud_base_hour,
                'wind_850_kt': round(w850) if w850 is not None else None,
                'wind_850_dir': round(w850_dir) if w850_dir is not None else None,
                'high_cloud_pct': round(hc) if hc is not None else None,
            })
    
    return {
        'date': date_str,
        'sunrise': sunrise_str.split('T')[1] if 'T' in sunrise_str else sunrise_str,
        'sunset': sunset_str.split('T')[1] if 'T' in sunset_str else sunset_str,
        'daylight_h': round(daylight_h, 2),
        't_min_c': round(t_min, 1),
        't_max_c': round(t_max, 1),
        'trigger_c': round(trigger, 1),
        'trigger_time': f"{int(trigger_time_h):02d}:{int((trigger_time_h % 1) * 60):02d}" if trigger_time_h else None,
        'window_end': f"{int(window_end_h):02d}:{int((window_end_h % 1) * 60):02d}" if window_end_h else None,
        'window_h': round(window_h, 2),
        'k_index': round(k, 1) if k is not None else None,
        'ti_850': round(ti, 1),
        'lapse_c_per_1000ft': round(lapse, 2) if lapse is not None else None,
        'inversion': inv,
        'dry_top_ft_agl': round(dry_top_ft),
        'cloud_base_ft_agl': round(cloud_base_ft),
        'usable_top_ft_agl': round(usable_ft),
        'cu_expected': dry_top_m > cloud_base_m,
        'low_cloud_pct': round(low_cloud_pct),
        'high_cloud_pct': round(high_cloud_pct),
        'cape_max': round(cape_max),
        'wind_kt': round(wind_kt),
        'shear_kt': round(shear_kt),
        'precip_48h_mm': round(precip_sum, 1),
        'visibility_km': round(vis_km, 1),
        'k_inputs': k_inputs,
        'ratings': ratings,
        'verdict': verdict,
        'verdict_reason': reason,
        'hourly': hourly_strip,
    }


def load_rasp(path: Path) -> dict:
    """Load RASP point data written by rasp_extract.py; empty if missing or unreadable."""
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        print(f"No RASP data used ({path.name}: {e})", file=sys.stderr)
        return {}


def rasp_day_inputs(rasp_day: dict, date_str: str, om_hourly: dict, z_sfc: float):
    """Turn one RASP day into compute_day inputs: an Open-Meteo-shaped hourly dict,
    the noon profile, and (t_min, t_max). Visibility still comes from Open-Meteo."""
    hours = rasp_day['hours']
    times = [f"{date_str}T{h['time']}" for h in hours]
    om_vis = dict(zip(om_hourly.get('time', []), om_hourly.get('visibility', [])))
    hourly = {
        'time': times,
        'temperature_2m': [h['t_c'] for h in hours],
        'dew_point_2m': [h['td_c'] for h in hours],
        'cloud_cover_low': [h.get('low_cloud_pct') for h in hours],
        'cloud_cover_high': [h.get('high_cloud_pct') for h in hours],
        'cape': [h.get('cape') for h in hours],
        'wind_speed_850hPa': [h['wind_850_kt'] for h in hours],
        'wind_direction_850hPa': [h['wind_850_dir'] for h in hours],
        'wind_speed_700hPa': [h['wind_700_kt'] for h in hours],
        'wind_direction_700hPa': [h['wind_700_dir'] for h in hours],
        'visibility': [om_vis.get(t) for t in times],
    }
    profile = [tuple(level) for level in rasp_day['profile_noon'] if level[1] > z_sfc + 50]
    temps = [h['t_c'] for h in hours]
    morning = [h['t_c'] for h in hours if h['time'] <= '10:00'] or temps
    return hourly, profile, (min(morning), max(temps))


RASP_HOUR_KEYS = ('time', 't_c', 'td_c', 'bl_top_ft_agl', 'wstar_fpm',
                  'low_cloud_pct', 'wind_850_kt', 'wind_850_dir', 'wind_700_kt', 'wind_700_dir')


def rasp_page_data(rasp_day: dict) -> dict:
    """RASP values the page charts directly: the hourly thermal timeline and the
    hourly soundings ([z_m_msl, T_c, Td_c, wind_kt, wind_dir] rows)."""
    return {
        'hours': [{k: h.get(k) for k in RASP_HOUR_KEYS} for h in rasp_day['hours']],
        'soundings': rasp_day.get('soundings', {}),
    }


def add_rasp_climb(day_data: dict, rasp_day: dict) -> None:
    """Rate the climb row from the day's peak RASP W* and refresh the verdict."""
    wstars = [h.get('wstar_fpm') for h in rasp_day['hours'] if h.get('wstar_fpm') is not None]
    climb_kt = estimate_climb_kt(max(wstars)) if wstars else None
    rating = rate_climb(climb_kt)
    if rating is None:
        return
    day_data['wstar_max_fpm'] = max(wstars)
    day_data['climb_kt'] = round(climb_kt, 1)
    day_data['ratings']['climb'] = rating
    day_data['verdict'], day_data['verdict_reason'] = compute_verdict(day_data['ratings'])


def rasp_is_fresh(rasp_day: dict, now: datetime) -> bool:
    """Use a RASP day only if its GFS cycle is recent (the run is daily)."""
    try:
        cycle = datetime.strptime(rasp_day['gfs_cycle_utc'], '%Y-%m-%dT%H:%MZ').replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return False
    return now - cycle <= timedelta(hours=RASP_MAX_AGE_H)


def fetch_site(site: dict, rasp_site: Optional[dict] = None, rasp_model: str = 'RASP') -> dict:
    """Fetch and compute forecast for a single site, using RASP for the days it covers."""
    try:
        data = fetch_open_meteo(site['lat'], site['lon'])
        
        elevation = site.get('elevation_m') or data.get('elevation', 0)
        site_updated = {**site, 'elevation_m': elevation}
        
        daily = data.get('daily', {})
        hourly = data.get('hourly', {})
        
        # Get dates (skip past_days, take next 7 days)
        # Use the site's local date, not UTC — Open-Meteo returns utc_offset_seconds
        all_dates = daily.get('time', [])
        utc_offset = data.get('utc_offset_seconds', 0)
        local_now = datetime.now(timezone.utc) + timedelta(seconds=utc_offset)
        today = local_now.strftime('%Y-%m-%d')
        
        rasp_days = (rasp_site or {}).get('days', {})
        now = datetime.now(timezone.utc)
        days = []
        for date_str in all_dates:
            # Skip past dates, take today and next 6 days (site-local)
            if date_str >= today:
                om_hourly = get_hourly_for_date(hourly, date_str)
                day_data = None
                rasp_day = rasp_days.get(date_str)
                if rasp_day and rasp_is_fresh(rasp_day, now):
                    try:
                        r_hourly, r_profile, r_range = rasp_day_inputs(rasp_day, date_str, om_hourly, elevation)
                        day_data = compute_day(site_updated, date_str, daily, r_hourly,
                                               profile=r_profile, t_range=r_range)
                        if day_data:
                            day_data['source'] = rasp_model
                            day_data['gfs_cycle_utc'] = rasp_day['gfs_cycle_utc']
                            day_data['rasp'] = rasp_page_data(rasp_day)
                            add_rasp_climb(day_data, rasp_day)
                    except (KeyError, TypeError, ValueError) as e:
                        print(f"RASP data for {site['id']} {date_str} unusable: {e}", file=sys.stderr)
                        day_data = None
                if day_data is None:
                    day_data = compute_day(site_updated, date_str, daily, om_hourly)
                    if day_data:
                        day_data['source'] = 'Open-Meteo'
                if day_data:
                    days.append(day_data)
                if len(days) >= 7:
                    break
        
        return {
            'id': site['id'],
            'name': site['name'],
            'elevation_m': elevation,
            'timezone': data.get('timezone', 'UTC'),
            'model': 'best_match',
            'stale': False,
            'days': days,
        }
        
    except Exception as e:
        print(f"Error fetching site {site['id']}: {e}", file=sys.stderr)
        return {
            'id': site['id'],
            'name': site['name'],
            'elevation_m': site.get('elevation_m'),
            'timezone': 'UTC',
            'model': 'unknown',
            'stale': True,
            'days': [],
        }


def main():
    """Main entry point."""
    # Load sites
    sites_path = Path(__file__).parent.parent / 'sites.json'
    if not sites_path.exists():
        print(f"sites.json not found at {sites_path}", file=sys.stderr)
        sys.exit(1)
    
    with open(sites_path) as f:
        sites = json.load(f)
    
    rasp = load_rasp(Path(__file__).parent.parent / 'docs' / 'data' / 'rasp_points.json')
    rasp_model = rasp.get('model', 'RASP')

    # Fetch all sites
    sites_data = []
    for site in sites:
        print(f"Fetching {site['name']}...")
        site_data = fetch_site(site, rasp.get('sites', {}).get(site['id']), rasp_model)
        sites_data.append(site_data)
        time.sleep(0.5)  # Rate limiting between sites
    
    # Build output
    used_rasp = any(d.get('source') != 'Open-Meteo' for s in sites_data for d in s['days'])
    source = 'RASP + Open-Meteo' if used_rasp else 'Open-Meteo'
    output = {
        'generated_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'source': source,
        'sites': sites_data,
    }
    
    # Write output
    output_path = Path(__file__).parent.parent / 'docs' / 'data' / 'forecast.json'
    output_path.parent.mkdir(parents=True, exist_ok=True)
    
    with open(output_path, 'w') as f:
        json.dump(output, f, separators=(',', ':'))
    
    print(f"Wrote {output_path}")


if __name__ == '__main__':
    main()