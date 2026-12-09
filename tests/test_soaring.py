#!/usr/bin/env python3
"""Unit tests for soaring.py using the hand-worked fixture from SPEC.md section 9."""

import pytest
import sys
sys.path.insert(0, 'scripts')

from soaring import (
    compute_k_index, compute_ti, compute_dry_top, compute_cloud_base,
    compute_trigger, find_trigger_time, find_window_end, compute_lapse_rate,
    compute_inversion, rate_k, rate_ti, rate_tops, rate_spread, rate_lapse,
    rate_trigger_time, rate_window, rate_margin, rate_range, rate_inv,
    compute_verdict, parcel_temp, M_PER_FT, FT_PER_M
)


# Fixture from SPEC.md section 9: elevation 305m, trigger target 3000 ft AGL
Z_SFC = 305
TARGET_FT = 3000

# Profile: (pressure_hPa, z_m_msl, T_c, Td_c) sorted by height above ground
FIXTURE_PROFILE = [
    (925, 800, 21, 8),
    (850, 1500, 14, 4),
    (700, 3100, 0, -17),
    (600, 4300, -9, -25),
    (500, 5700, -18, -32),
]

# Day parameters
T_MIN = 9
T_MAX = 28
TD_PEAK = 10  # Td_2m at peak hour

# Hourly temperature_2m from 06:00 to 20:00
HOURLY_TIMES = ['06:00', '07:00', '08:00', '09:00', '10:00', '11:00',
                '12:00', '13:00', '14:00', '15:00', '16:00', '17:00',
                '18:00', '19:00', '20:00']
HOURLY_TEMPS = [9, 12, 16, 19.5, 22.5, 25, 26.5, 27.5, 28, 28, 27.5, 26.5, 25, 22.5, 19.5]
SUNRISE_H = 6.25   # 06:15
SUNSET_H = 20.0    # 20:00


class TestKIndex:
    def test_k_index_fixture(self):
        """K = (14 − (−18)) + 4 − (0 − (−17)) = 19 → green."""
        k = compute_k_index(FIXTURE_PROFILE, Z_SFC)
        assert k == 19.0
        assert rate_k(k) == 'g'

    def test_k_index_850_below_ground(self):
        """If 850 hPa is below ground, return None (amber)."""
        # Site at 1600m elevation, so 850 hPa (1500m) is below ground
        profile_no_850 = [
            (700, 3100, 0, -17),
            (500, 5700, -18, -32),
        ]
        k = compute_k_index(profile_no_850, 1600)
        assert k is None
        assert rate_k(None) == 'a'


class TestThermalIndex:
    def test_ti_850_fixture(self):
        """TI 850 = 14 − (28 − 0.0098·1195) = −2.29 ±0.01 → amber."""
        ti = compute_ti(FIXTURE_PROFILE, T_MAX, Z_SFC)
        assert abs(ti - (-2.29)) < 0.01
        assert rate_ti(ti) == 'a'

    def test_ti_700_direct(self):
        """TI 700 = 0 − (28 − 0.0098·2795) = −0.61 ±0.01."""
        t_parcel_700 = parcel_temp(T_MAX, 3100, Z_SFC)
        ti_700 = 0 - t_parcel_700
        assert abs(ti_700 - (-0.61)) < 0.01


class TestDryThermalTop:
    def test_dry_top_fixture(self):
        """
        Dry top: D(3100)=0.609, D(4300)=−2.151 → interpolate.
        Expected: 3364.8 m MSL → 3059.8 m AGL ≈ 10,040 ft ±20.
        """
        dry_top_agl_m = compute_dry_top(FIXTURE_PROFILE, T_MAX, Z_SFC)
        dry_top_ft = dry_top_agl_m * FT_PER_M
        assert abs(dry_top_ft - 10040) < 20

    def test_dry_top_never_buoyant(self):
        """Profile where parcel is never buoyant: top should be 0."""
        # Very stable profile: env temperature stays high
        profile_stable = [
            (850, 1500, 25, 20),
            (700, 3100, 23, 18),
            (500, 5700, 20, 15),
        ]
        # Parcel from T_MAX=28 at Z_SFC=305
        # At 1500m: 28 - 0.0098*(1500-305) = 28 - 11.71 = 16.29, env=25, diff=-8.71
        # Never buoyant from the start
        dry_top_m = compute_dry_top(profile_stable, 28, 305)
        assert dry_top_m == 0.0


class TestCloudBase:
    def test_cloud_base_fixture(self):
        """Cloud base = 125 · (28 − 10) = 2250 m ≈ 7,380 ft ±10 → green."""
        cloud_base_m = compute_cloud_base(T_MAX, TD_PEAK)
        cloud_base_ft = cloud_base_m * FT_PER_M
        assert abs(cloud_base_m - 2250) < 1
        assert abs(cloud_base_ft - 7380) < 10
        assert rate_spread(cloud_base_ft) == 'g'


class TestUsableTopAndCumulus:
    def test_usable_top_fixture(self):
        """Usable top = min(dry_top, cloud_base) = min(10040, 7380) = 7380 ft → green."""
        dry_top_m = compute_dry_top(FIXTURE_PROFILE, T_MAX, Z_SFC)
        dry_top_ft = dry_top_m * FT_PER_M
        cloud_base_ft = compute_cloud_base(T_MAX, TD_PEAK) * FT_PER_M
        
        usable_ft = min(dry_top_ft, cloud_base_ft)
        assert abs(usable_ft - 7380) < 10
        assert rate_tops(usable_ft) == 'g'


class TestTriggerTemperature:
    def test_trigger_fixture(self):
        """
        Trigger: z_t = 1219.4 m. At 925: 21 + 0.0098·495 = 25.851.
        At z_t: env 16.806 + 8.961 = 25.767. Max = 25.85 ±0.01.
        """
        trigger = compute_trigger(FIXTURE_PROFILE, Z_SFC, TARGET_FT)
        assert abs(trigger - 25.85) < 0.01

    def test_trigger_with_inversion_raises(self):
        """Profile with inversion should raise trigger above no-inversion case."""
        # No inversion profile
        profile_no_inv = [
            (850, 1500, 14, 4),
            (700, 3100, 0, -17),
            (500, 5700, -18, -32),
        ]
        # Profile with strong low inversion at ~600m AGL
        profile_inv = [
            (850, 905, 15, 5),    # 600m AGL
            (850, 1200, 18, 8),   # Inversion top, +3°C
            (700, 3100, 0, -17),
            (500, 5700, -18, -32),
        ]
        
        trigger_no = compute_trigger(profile_no_inv, Z_SFC, TARGET_FT)
        trigger_inv = compute_trigger(profile_inv, Z_SFC, TARGET_FT)
        
        assert trigger_inv > trigger_no


class TestTriggerTimeAndWindow:
    def test_trigger_time_fixture(self):
        """Trigger time: 11 + (25.851 − 25)/1.5 = 11:34 (11.567 h) → amber."""
        trigger = compute_trigger(FIXTURE_PROFILE, Z_SFC, TARGET_FT)
        trigger_time = find_trigger_time(HOURLY_TIMES, HOURLY_TEMPS, trigger,
                                        SUNRISE_H, SUNSET_H)
        
        assert trigger_time is not None
        assert abs(trigger_time - 11.567) < 0.02
        assert rate_trigger_time(trigger_time) == 'a'

    def test_window_end_fixture(self):
        """Window end: 17 + (26.5 − 25.851)/1.5 = 17:26 (17.433 h)."""
        trigger = compute_trigger(FIXTURE_PROFILE, Z_SFC, TARGET_FT)
        window_end = find_window_end(HOURLY_TIMES, HOURLY_TEMPS, trigger, SUNSET_H)
        
        assert window_end is not None
        assert abs(window_end - 17.433) < 0.02

    def test_window_length_fixture(self):
        """Window length: 17.433 − 11.567 = 5.87 h ±0.02 → amber."""
        trigger = compute_trigger(FIXTURE_PROFILE, Z_SFC, TARGET_FT)
        trigger_time = find_trigger_time(HOURLY_TIMES, HOURLY_TEMPS, trigger,
                                        SUNRISE_H, SUNSET_H)
        window_end = find_window_end(HOURLY_TIMES, HOURLY_TEMPS, trigger, SUNSET_H)
        
        window_h = window_end - trigger_time
        assert abs(window_h - 5.87) < 0.02
        assert rate_window(window_h) == 'a'

    def test_no_window_never_reaches_trigger(self):
        """Day where T never reaches trigger: trigger time and window are None."""
        times = ['06:00', '12:00', '18:00']
        temps = [10, 15, 12]  # Never reaches 20
        trigger = 20
        
        trigger_time = find_trigger_time(times, temps, trigger, 6.0, 20.0)
        window_end = find_window_end(times, temps, trigger, 20.0)
        
        assert trigger_time is None
        assert window_end is None


class TestLapseRate:
    def test_lapse_rate_fixture(self):
        """
        Lapse rate: (21 − 0)/2.3 km = 9.13 °C/km × 0.3048 = 2.78 °C/1000 ft ±0.01 → green.
        Uses lowest above-ground level (925 at 800m) to 700 hPa (3100m).
        """
        lapse = compute_lapse_rate(FIXTURE_PROFILE, Z_SFC)
        assert lapse is not None
        assert abs(lapse - 2.78) < 0.01
        assert rate_lapse(lapse) == 'g'


class TestInversion:
    def test_inversion_none_fixture(self):
        """No level warms with height: inversion = 'none' → green."""
        inv = compute_inversion(FIXTURE_PROFILE, Z_SFC)
        assert inv == 'none'
        assert rate_inv(inv) == 'g'

    def test_inversion_strong_and_low(self):
        """Profile with +3 °C inversion at 600 m AGL: 'strong and low'."""
        # Inversion at 600m AGL (905m MSL) with base at z_sfc+600
        profile = [
            (850, 905, 15, 5),    # Base of inversion at 600m AGL
            (850, 1205, 18, 8),   # Top of inversion, +3°C rise
            (700, 3100, 0, -17),
            (500, 5700, -18, -32),
        ]
        inv = compute_inversion(profile, Z_SFC)
        assert inv == 'strong and low'
        assert rate_inv(inv) == 'r'


class TestMarginAndRange:
    def test_margin_fixture(self):
        """Margin = 28 − 25.851 = 2.15 → amber."""
        trigger = compute_trigger(FIXTURE_PROFILE, Z_SFC, TARGET_FT)
        margin = T_MAX - trigger
        assert abs(margin - 2.15) < 0.01
        assert rate_margin(margin) == 'a'

    def test_range_fixture(self):
        """Range = 28 − 9 = 19 → green."""
        range_c = T_MAX - T_MIN
        assert range_c == 19
        assert rate_range(range_c) == 'g'


class TestVerdictLogic:
    def test_verdict_no_go_critical_red(self):
        """Any red on critical row (lapse, k, cu): no-go."""
        ratings = {
            'lapse': 'r',
            'k': 'g',
            'cu': 'g',
            'ti': 'a',
        }
        verdict, reason = compute_verdict(ratings)
        assert verdict == 'No-go for cross-country'
        assert 'lapse' in reason

    def test_verdict_go_cross_country(self):
        """No reds and >= 70% green: go cross-country."""
        ratings = {
            'lapse': 'g',
            'k': 'g',
            'cu': 'g',
            'ti': 'g',
            'range': 'g',
            'margin': 'a',
            'inv': 'g',
        }
        verdict, reason = compute_verdict(ratings)
        assert verdict == 'Go cross-country'

    def test_verdict_stay_local(self):
        """At most 2 reds (no critical reds): stay local."""
        ratings = {
            'lapse': 'g',   # critical - must not be red
            'k': 'g',       # critical - must not be red
            'cu': 'g',      # critical - must not be red
            'ti': 'r',
            'range': 'r',
            'margin': 'a',
            'inv': 'g',
        }
        verdict, reason = compute_verdict(ratings)
        assert verdict == 'Stay local or fly a short task'

    def test_verdict_poor_day(self):
        """More than 2 reds (no critical reds): poor day."""
        ratings = {
            'lapse': 'g',   # critical - must not be red
            'k': 'g',       # critical - must not be red
            'cu': 'g',      # critical - must not be red
            'ti': 'r',
            'range': 'r',
            'margin': 'r',
            'win': 'a',
        }
        verdict, reason = compute_verdict(ratings)
        assert verdict == 'Poor soaring day'
        assert '3 red factors' in reason


class TestHighElevation:
    def test_drop_below_ground_levels(self):
        """High-elevation site where 925 hPa must be dropped."""
        # Site at 1200m elevation, so 925 hPa (800m) is below ground
        z_sfc = 1200
        profile = [
            (850, 1500, 14, 4),   # 300m AGL
            (700, 3100, 0, -17),
            (500, 5700, -18, -32),
        ]
        
        # K index should still work (850 is above ground)
        k = compute_k_index(profile, z_sfc)
        assert k is not None
        
        # TI should use 850 (above ground)
        ti = compute_ti(profile, 25, z_sfc)
        # At 1500m: parcel = 25 - 0.0098*300 = 22.06, env = 14, TI = 14 - 22.06 = -8.06
        assert abs(ti - (-8.06)) < 0.1


class TestEdgeCases:
    def test_empty_profile(self):
        """Empty profile should handle gracefully."""
        k = compute_k_index([], Z_SFC)
        assert k is None
        
        ti = compute_ti([], T_MAX, Z_SFC)
        assert ti == 0.0
        
        dry_top = compute_dry_top([], T_MAX, Z_SFC)
        assert dry_top == 0.0

    def test_single_level_profile(self):
        """Profile with only one level far above target - trigger returns 0 (no useful levels)."""
        profile = [(500, 5700, -18, -32)]
        
        k = compute_k_index(profile, Z_SFC)
        assert k is None  # Need 850, 700, 500
        
        # With only one level at 5700m (way above target_z ~1219m), 
        # there are no levels between z_sfc and target_z to consider
        trigger = compute_trigger(profile, Z_SFC, TARGET_FT)
        assert trigger == 0.0  # No valid levels in range

class TestVisibility:
    def test_open_meteo_metres_converted_to_km(self):
        """Open-Meteo reports visibility in metres; ratings expect km."""
        from soaring import mean_visibility_km, rate_visibility
        vis_km = mean_visibility_km([16000, 17000, None, 15000])
        assert vis_km == pytest.approx(16.0)
        assert rate_visibility(vis_km) == 'a'
        assert rate_visibility(mean_visibility_km([60000, 50000])) == 'g'
        assert rate_visibility(mean_visibility_km([5000])) == 'r'

    def test_no_visibility_data(self):
        from soaring import mean_visibility_km
        assert mean_visibility_km([]) == 0.0
        assert mean_visibility_km([None, None]) == 0.0
