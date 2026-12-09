#!/usr/bin/env python3
"""Pure calculation functions for thermal soaring scorecard.

All internal math in °C and metres MSL. Convert heights to ft AGL only for output.
Profile format: list of (pressure_hPa, z_m_msl, T_c, Td_c) sorted by height, above-ground only.
"""

from typing import Optional

# Constants
GAMMA_D_C_PER_M = 0.0098  # Dry adiabatic lapse rate in °C/m
M_PER_FT = 0.3048
FT_PER_M = 3.28084


def interpolate_t(profile: list[tuple[float, float, float, float]], target_z: float) -> Optional[float]:
    """Interpolate temperature at target height. Returns None if profile empty."""
    if not profile:
        return None
    
    if target_z <= profile[0][1]:
        return profile[0][2]
    
    if target_z >= profile[-1][1]:
        return profile[-1][2]
    
    for i in range(len(profile) - 1):
        z1 = profile[i][1]
        z2 = profile[i + 1][1]
        if z1 <= target_z <= z2:
            frac = (target_z - z1) / (z2 - z1)
            t1 = profile[i][2]
            t2 = profile[i + 1][2]
            return t1 + frac * (t2 - t1)
    
    return profile[-1][2]


def compute_k_index(profile: list[tuple[float, float, float, float]], z_sfc: float) -> Optional[float]:
    """
    K = (T850 − T500) + Td850 − (T700 − Td700)
    Returns None if 850 hPa is below ground or not in profile.
    """
    levels = {p: (z, t, td) for p, z, t, td in profile}
    
    if 850 not in levels or 700 not in levels or 500 not in levels:
        return None
    
    z850, t850, td850 = levels[850]
    z700, t700, td700 = levels[700]
    z500, t500, td500 = levels[500]
    
    # Check if 850 is below ground
    if z850 < z_sfc:
        return None
    
    return (t850 - t500) + td850 - (t700 - td700)


def parcel_temp(t_sfc: float, z: float, z_sfc: float) -> float:
    """Temperature of dry parcel lifted from z_sfc to z."""
    return t_sfc - GAMMA_D_C_PER_M * (z - z_sfc)


def compute_ti(profile: list[tuple[float, float, float, float]], t_max: float, z_sfc: float) -> float:
    """
    Thermal Index = T_env - T_parcel at target level.
    Negative TI means buoyant air.
    Uses 850 hPa or lowest level >300m above ground.
    """
    target = None
    
    # Try 850 hPa first
    for p, z, t, td in profile:
        if p == 850 and z > z_sfc:
            target = (z, t)
            break
    
    # Fallback: lowest level >300m AGL
    if target is None:
        min_z = z_sfc + 300
        for p, z, t, td in sorted(profile, key=lambda x: x[1]):
            if z > min_z:
                target = (z, t)
                break
    
    if target is None:
        return 0.0
    
    z_target, t_env = target
    t_parcel = parcel_temp(t_max, z_target, z_sfc)
    return t_env - t_parcel


def compute_dry_top(profile: list[tuple[float, float, float, float]], t_max: float, z_sfc: float) -> float:
    """
    Height where dry parcel becomes neutrally buoyant (parcel - env <= 0).
    Returns height in meters AGL, or 0 if never buoyant.
    Interpolates linearly between levels.
    """
    # Filter above-ground levels
    above = [(p, z, t, td) for p, z, t, td in profile if z > z_sfc]
    if not above:
        return 0.0
    
    above.sort(key=lambda x: x[1])
    
    # Check first level - if parcel is already below env, never buoyant
    first_z, first_t = above[0][1], above[0][2]
    first_parcel = parcel_temp(t_max, first_z, z_sfc)
    
    if first_parcel <= first_t:
        return 0.0
    
    # Find where parcel-env goes from positive to <=0
    prev_z = z_sfc
    prev_diff = first_parcel - first_t
    
    for i in range(len(above)):
        z, t_env = above[i][1], above[i][2]
        t_parcel = parcel_temp(t_max, z, z_sfc)
        diff = t_parcel - t_env
        
        if diff <= 0:
            # Found crossing point - interpolate
            if prev_diff > 0:
                # Linear interpolation: z_cross = prev_z + (z - prev_z) * prev_diff / (prev_diff - diff)
                z_cross = prev_z + (z - prev_z) * prev_diff / (prev_diff - diff)
                return z_cross - z_sfc
            else:
                return 0.0
        
        prev_z = z
        prev_diff = diff
    
    # Parcel stayed buoyant to top of profile
    return above[-1][1] - z_sfc


def compute_cloud_base(t_2m: float, td_2m: float) -> float:
    """Cloud base in meters AGL using 125 m/°C rule."""
    return 125.0 * (t_2m - td_2m)


def compute_trigger(profile: list[tuple[float, float, float, float]], z_sfc: float, target_ft: float) -> float:
    """
    Lowest surface temperature for thermals to reach target_ft AGL.
    Uses max of T_env(z) + GAMMA_D*(z - z_sfc) over levels up to target_z.
    """
    target_z = z_sfc + target_ft * M_PER_FT
    
    max_trigger = float('-inf')
    
    # Check all levels up to target_z
    for p, z, t_env, td in profile:
        if z <= z_sfc:
            continue
        
        if z <= target_z:
            trigger_at_z = t_env + GAMMA_D_C_PER_M * (z - z_sfc)
            max_trigger = max(max_trigger, trigger_at_z)
    
    # Also interpolate at target_z if it's between levels
    t_at_target = interpolate_t(profile, target_z)
    if t_at_target is not None:
        trigger_at_target = t_at_target + GAMMA_D_C_PER_M * (target_z - z_sfc)
        max_trigger = max(max_trigger, trigger_at_target)
    
    # Return 0 if no valid levels found above ground
    if max_trigger == float('-inf') or max_trigger <= 0:
        return 0.0
    
    return max_trigger


def find_trigger_time(times: list[str], temps: list[float], trigger: float,
                      sunrise_h: float, sunset_h: float) -> Optional[float]:
    """
    First time temperature >= trigger, interpolated between hours.
    Returns decimal hour or None if never reached.
    Times format: 'HH:MM'
    """
    # Convert times to decimal hours
    hour_decimals = []
    for t in times:
        parts = t.split(':')
        hour_decimals.append(int(parts[0]) + int(parts[1]) / 60.0)
    
    # Find first crossing point where temp goes from below to above trigger
    for i in range(len(temps) - 1):
        if temps[i] is None or temps[i + 1] is None:
            continue
        
        # Check if we cross trigger between these hours
        if temps[i] < trigger <= temps[i + 1]:
            # Interpolate
            frac = (trigger - temps[i]) / (temps[i + 1] - temps[i])
            h1 = hour_decimals[i]
            h2 = hour_decimals[i + 1]
            result = h1 + frac * (h2 - h1)
            
            # Clip to daylight
            if result < sunrise_h:
                result = sunrise_h
            if result > sunset_h:
                result = sunset_h
            
            return result
    
    # Check if already above trigger at start
    for i in range(len(temps)):
        if temps[i] is None:
            continue
        if temps[i] >= trigger:
            h = hour_decimals[i]
            if h < sunrise_h:
                return sunrise_h
            if h > sunset_h:
                return None
            return h
    
    return None


def find_window_end(times: list[str], temps: list[float], trigger: float,
                    sunset_h: float) -> Optional[float]:
    """
    Last time before sunset where temperature >= trigger.
    Returns decimal hour or None if never reached.
    """
    hour_decimals = []
    for t in times:
        parts = t.split(':')
        hour_decimals.append(int(parts[0]) + int(parts[1]) / 60.0)
    
    last_above = None
    
    for i in range(len(temps)):
        if hour_decimals[i] > sunset_h:
            break
        
        if temps[i] is None:
            continue
        
        if temps[i] >= trigger:
            last_above = hour_decimals[i]
            
            # Check if next hour drops below trigger - interpolate
            if i < len(temps) - 1 and temps[i + 1] is not None:
                if temps[i] >= trigger > temps[i + 1]:
                    frac = (trigger - temps[i]) / (temps[i + 1] - temps[i])
                    h1 = hour_decimals[i]
                    h2 = hour_decimals[i + 1]
                    last_above = h1 + frac * (h2 - h1)
                    break
    
    return last_above


def compute_lapse_rate(profile: list[tuple[float, float, float, float]], z_sfc: float) -> Optional[float]:
    """
    Lapse rate from lowest above-ground level to 700 hPa.
    Returns °C per 1000 ft, or None if can't compute.
    """
    # Find lowest above-ground level
    z_low = None
    t_low = None
    
    for p, z, t, td in sorted(profile, key=lambda x: x[1]):
        if z > z_sfc:
            z_low = z
            t_low = t
            break
    
    # Find 700 hPa
    z_700 = None
    t_700 = None
    
    for p, z, t, td in profile:
        if p == 700:
            z_700 = z
            t_700 = t
            break
    
    if z_low is None or z_700 is None or z_700 <= z_low:
        return None
    
    lapse_c_per_km = (t_low - t_700) / ((z_700 - z_low) / 1000.0)
    lapse_c_per_1000ft = lapse_c_per_km * M_PER_FT
    
    return lapse_c_per_1000ft


def compute_inversion(profile: list[tuple[float, float, float, float]], z_sfc: float) -> str:
    """
    Check for temperature inversion (T rising with height) in the atmosphere.
    Returns 'none', 'weak', or 'strong and low'.
    Spec 5.10: Look at consecutive above-ground levels where T rises with height by at least 0.5 °C.
    Strong and low: the rise is ≥ 2 °C and the base is below 3,000 ft AGL.
    Weak: any other inversion.
    """
    # Filter above-ground levels and sort by height
    above_ground = [(p, z, t, td) for p, z, t, td in profile if z > z_sfc]
    
    if len(above_ground) < 2:
        return 'none'
    
    above_ground.sort(key=lambda x: x[1])
    
    has_strong_low = False
    has_weak = False
    
    # Check consecutive pairs for temperature rise
    for i in range(len(above_ground) - 1):
        p1, z1, t1, td1 = above_ground[i]
        p2, z2, t2, td2 = above_ground[i + 1]
        
        temp_rise = t2 - t1
        
        if temp_rise >= 0.5:  # At least 0.5°C rise
            if temp_rise >= 2.0:  # Strong inversion
                base_agl_ft = (z1 - z_sfc) * FT_PER_M
                if base_agl_ft < 3000:
                    has_strong_low = True
                else:
                    has_weak = True
            else:
                has_weak = True
    
    if has_strong_low:
        return 'strong and low'
    elif has_weak:
        return 'weak'
    else:
        return 'none'


# Rating functions - boundaries take better rating except K=20 which is amber

def rate_lapse(lapse: Optional[float]) -> str:
    """g >= 2.5, a 1.8-2.5, r < 1.8."""
    if lapse is None:
        return 'a'
    if lapse >= 2.5:
        return 'g'
    if lapse >= 1.8:
        return 'a'
    return 'r'


def rate_inv(inv: str) -> str:
    """none: g, weak: a, strong and low: r."""
    if inv == 'none':
        return 'g'
    if inv == 'weak':
        return 'a'
    return 'r'


def rate_ti(ti: float) -> str:
    """g <= -3, a -3 < TI <= -1, r > -1."""
    if ti <= -3:
        return 'g'
    if ti <= -1:
        return 'a'
    return 'r'


def rate_k(k: Optional[float]) -> str:
    """g < 20, a 20-30 (K=20 is amber), r > 30."""
    if k is None:
        return 'a'
    if k < 20:
        return 'g'
    if k <= 30:
        return 'a'
    return 'r'


def rate_range(range_c: float) -> str:
    """g >= 15, a 10-15, r < 10."""
    if range_c >= 15:
        return 'g'
    if range_c >= 10:
        return 'a'
    return 'r'


def rate_margin(margin: float) -> str:
    """g >= 5, a 0-5, r < 0."""
    if margin >= 5:
        return 'g'
    if margin >= 0:
        return 'a'
    return 'r'


def rate_trigger_time(trigger_time_h: Optional[float]) -> str:
    """g < 11:00, a 11:00-13:00, r > 13:00 or never."""
    if trigger_time_h is None:
        return 'r'
    if trigger_time_h < 11:
        return 'g'
    if trigger_time_h <= 13:
        return 'a'
    return 'r'


def rate_ground(precip_48h_mm: float) -> str:
    """g < 2mm, a 2-10mm, r > 10mm."""
    if precip_48h_mm < 2:
        return 'g'
    if precip_48h_mm <= 10:
        return 'a'
    return 'r'


def rate_tops(usable_top_ft: float) -> str:
    """g >= 7000ft, a 4000-7000, r < 4000."""
    if usable_top_ft >= 7000:
        return 'g'
    if usable_top_ft >= 4000:
        return 'a'
    return 'r'


def rate_spread(cloud_base_ft: float) -> str:
    """g >= 5000ft, a 3000-5000, r < 3000."""
    if cloud_base_ft >= 5000:
        return 'g'
    if cloud_base_ft >= 3000:
        return 'a'
    return 'r'


def rate_cu(cu_expected: bool, low_cloud_pct: float, cape: float, k: Optional[float]) -> str:
    """
    g: cu expected, low cloud 15-50%, CAPE < 1000, K <= 30
    a: no cu (blue) OR low cloud 50-65%
    r: low cloud > 65% OR CAPE >= 1000 OR K > 30
    """
    if low_cloud_pct > 65 or cape >= 1000 or (k is not None and k > 30):
        return 'r'
    
    if cu_expected and 15 <= low_cloud_pct <= 50 and cape < 1000:
        return 'g'
    
    return 'a'


def rate_ci(high_cloud_pct: float) -> str:
    """g < 20%, a 20-50%, r > 50%."""
    if high_cloud_pct < 20:
        return 'g'
    if high_cloud_pct <= 50:
        return 'a'
    return 'r'


def rate_wind(wind_kt: float, shear_kt: float) -> str:
    """g < 15kt, a 15-20kt, r > 20kt or shear > 15kt."""
    if wind_kt > 20 or shear_kt > 15:
        return 'r'
    if wind_kt >= 15:
        return 'a'
    return 'g'


def rate_window(window_h: float) -> str:
    """g >= 6h, a 3-6h, r < 3h."""
    if window_h >= 6:
        return 'g'
    if window_h >= 3:
        return 'a'
    return 'r'


def mean_visibility_km(vis_m: list) -> float:
    """Mean of Open-Meteo hourly visibility (metres), returned in km; 0 if no data."""
    vals = [v for v in vis_m if v is not None]
    return sum(vals) / len(vals) / 1000.0 if vals else 0.0


def rate_visibility(vis_km: float) -> str:
    """g > 48 km (30 SM), a 16-48 km (10-30 SM), r < 16 km (10 SM)."""
    if vis_km > 48:
        return 'g'
    if vis_km >= 16:
        return 'a'
    return 'r'


FPM_PER_KT = 101.27
CIRCLING_SINK_KT = 2.0  # typical sink of a glider or paraglider while thermalling


def estimate_climb_kt(wstar_fpm: Optional[float]) -> Optional[float]:
    """Achievable climb (kt) from RASP W* (average updraft, ft/min) minus circling sink."""
    if wstar_fpm is None:
        return None
    return max(0.0, wstar_fpm / FPM_PER_KT - CIRCLING_SINK_KT)


def rate_climb(climb_kt: Optional[float]) -> Optional[str]:
    """g 4 kt+, a 2-4 kt, r under 2 kt; None if unknown (row stays manual)."""
    if climb_kt is None:
        return None
    if climb_kt >= 4:
        return 'g'
    if climb_kt >= 2:
        return 'a'
    return 'r'


def compute_verdict(ratings: dict[str, str]) -> tuple[str, str]:
    """
    Compute verdict from ratings dict.
    Critical rows: lapse, k, cu.
    Returns (verdict_text, reason).
    """
    # Count rated rows (exclude manual rows that aren't set)
    rated = {k: v for k, v in ratings.items() if v in ['g', 'a', 'r']}
    if not rated:
        return ('Unable to rate', 'No factors rated yet')
    
    green = sum(1 for v in rated.values() if v == 'g')
    red = sum(1 for v in rated.values() if v == 'r')
    total = len(rated)
    
    # Check for red on critical rows first
    critical = ['lapse', 'k', 'cu']
    red_critical = [row for row in critical if rated.get(row) == 'r']
    if red_critical:
        return ('No-go for cross-country', f'Red on: {", ".join(red_critical)}')
    
    # No reds and >= 70% green
    if red == 0 and green / total >= 0.7:
        return ('Go cross-country', 'Mostly green with no red factors')
    
    # At most 2 reds
    if red <= 2:
        plural = 's' if red != 1 else ''
        return ('Stay local or fly a short task', f'{red} red factor{plural}: plan conservatively')
    
    return ('Poor soaring day', f'{red} red factors')


def format_time(h: float) -> str:
    """Convert decimal hour to HH:MM string."""
    hours = int(h)
    minutes = int((h - hours) * 60)
    return f"{hours:02d}:{minutes:02d}"


def parse_time_to_hours(t: str) -> float:
    """Convert HH:MM string to decimal hours."""
    parts = t.split(':')
    return int(parts[0]) + int(parts[1]) / 60.0