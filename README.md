# Thermal Soaring Scorecard

Automated go/no-go scorecard for thermal soaring, powered by Open-Meteo forecast data.

**Live site:** [nephi.fiveminutecloud.com](https://nephi.fiveminutecloud.com)

## Features

- **Automated forecasts**: Fetches temperature, pressure levels, cloud cover, and wind data from Open-Meteo API every 3 hours
- **17-factor scorecard**: Rates stability, heating, cloud, wind, and expected results
- **Interactive controls**: Override any forecast value with sliders or taps
- **Site selection**: Support for multiple gliderports (configurable in `sites.json`)
- **No servers**: Runs entirely on GitHub Pages and GitHub Actions (free tier)

## Local Setup

### Requirements

- Python 3.12 or higher
- pip

### Installation

```bash
# Clone the repository
git clone https://github.com/YOUR_USERNAME/thermal-scorecard.git
cd thermal-scorecard

# Install dependencies
pip install -r requirements.txt
```

### Configuration

Edit `sites.json` to add your gliderports:

```json
[
  {
    "id": "home",
    "name": "Home gliderport",
    "lat": 40.0000,
    "lon": -105.0000,
    "elevation_m": null,
    "trigger_target_ft_agl": 3000
  },
  {
    "id": "auxfield",
    "name": "Auxiliary strip",
    "lat": 39.5000,
    "lon": -105.5000,
    "elevation_m": 2100,
    "trigger_target_ft_agl": 4000
  }
]
```

**Fields:**
- `id`: Unique identifier (used internally)
- `name`: Display name for the site
- `lat`, `lon`: Coordinates (decimal degrees)
- `elevation_m`: Site elevation in meters (null = use Open-Meteo's elevation)
- `trigger_target_ft_agl`: Height thermals must reach to be "useful" (default: 3000 ft)

### Running the Forecast Script

```bash
# Fetch forecast data and generate docs/data/forecast.json
python scripts/fetch_forecast.py

# Run tests
python -m pytest tests/ -v
```

The script will:
1. Fetch forecast data for each site in `sites.json`
2. Compute soaring factors (K index, thermal index, trigger temperature, etc.)
3. Write results to `docs/data/forecast.json`

### Viewing Locally

Serve the `docs/` folder with any static file server:

```bash
# Using Python's built-in server
cd docs
python -m http.server 8000

# Then open http://localhost:8000 in your browser
```

## GitHub Pages Deployment

### Enable GitHub Pages

1. Go to your repository settings
2. Scroll to "Pages" section
3. Under "Source", select:
   - **Branch**: `main`
   - **Folder**: `/docs`
4. Click "Save"

GitHub will publish your site at `https://YOUR_USERNAME.github.io/thermal-scorecard/`

### Custom Domain Setup

The site is configured for `nephi.fiveminutecloud.com` via `docs/CNAME`.

#### DNS Configuration

Add these DNS records at your domain registrar:

**For subdomain (nephi.fiveminutecloud.com):**

| Type  | Name  | Value                  |
|-------|-------|------------------------|
| CNAME | nephi | YOUR_USERNAME.github.io |

**For apex domain (fiveminutecloud.com):**

| Type | Name | Value                                   |
|------|------|-----------------------------------------|
| A    | @    | 185.199.108.153                         |
| A    | @    | 185.199.109.153                         |
| A    | @    | 185.199.110.153                         |
| A    | @    | 185.199.111.153                         |
| AAAA | @    | 2606:50c0:8000::153                     |
| AAAA | @    | 2606:50c0:8001::153                     |
| AAAA | @    | 2606:50c0:8002::153                     |
| AAAA | @    | 2606:50c0:8003::153                     |

#### Enable HTTPS

1. Wait for DNS to propagate (up to 24 hours)
2. Go to Settings → Pages
3. Under "Custom domain", enter your domain
4. Check "Enforce HTTPS" once DNS resolves

**Security note:** Verify your domain in your GitHub account settings to prevent domain takeover.

## GitHub Actions Workflow

The `.github/workflows/forecast.yml` workflow runs automatically every 3 hours:

- Fetches fresh forecast data from Open-Meteo
- Runs unit tests
- Commits updated `forecast.json` if changed

### Workflow Inactivity Rule

**Important:** GitHub disables scheduled workflows in **public** repositories after **60 days of inactivity** (no commits, PRs, or other repo activity). You'll receive an email warning before this happens.

**To prevent this:**
- Make at least one commit to the repository every 60 days
- Or enable "Keep workflows alive" by adding a dummy commit regularly
- Or manually trigger the workflow via the Actions tab

To re-enable a disabled workflow:
1. Go to Actions tab
2. Click "I understand my workflows, go ahead and enable them"

## Architecture

```
GitHub Actions (cron, every 3h)
  └─ scripts/fetch_forecast.py
       for each site in sites.json:
         GET Open-Meteo forecast API
         compute factors with scripts/soaring.py
       write docs/data/forecast.json
       commit if changed

GitHub Pages (serves /docs from main)
  └─ docs/index.html
       fetches data/forecast.json
       displays interactive scorecard
```

## Data Source

**Open-Meteo API**: https://open-meteo.com/

- Free for non-commercial use
- ~10,000 requests/day limit
- Forecast data from multiple models (best_match)
- Variables: temperature, dew point, pressure levels, cloud cover, wind, CAPE, visibility

**License note:** Open-Meteo's free tier is for non-commercial use only. Commercial applications require a paid plan.

## Formulas and Calculations

All calculations are in `scripts/soaring.py`:

- **K index**: Thunderstorm potential `(T850 − T500) + Td850 − (T700 − Td700)`
- **Thermal index**: Parcel buoyancy at 850 hPa
- **Dry thermal top**: Height where lifted parcel becomes neutrally buoyant
- **Cloud base**: 125 m/°C rule from surface temperature-dew point spread
- **Trigger temperature**: Surface temp needed for thermals to reach target height
- **Lapse rate**: Temperature decrease from surface to 700 hPa
- **Inversion detection**: Temperature rise with height

See `SPEC.md` for detailed formulas and test fixtures.

## Known Limitations

1. **Model error**: Forecast soundings often miss shallow surface inversions and timing of moisture changes. Ratings are guidance; the pilot decides.

2. **Simplified formulas**:
   - Cloud base uses the 125 m/°C rule (actual LCL varies with humidity profile)
   - Thermal tops use dry parcel lifting (no moisture contribution)
   - No superadiabatic surface layer modeling

3. **Estimates**: Ground condition, cumulus coverage, and visibility are approximate. Some models cap visibility at ~24 km.

4. **Pressure levels**: At high-elevation sites, 1000 and 925 hPa levels may be below ground and are dropped from calculations.

5. **Timezone**: All times are in the site's local timezone (Open-Meteo `timezone=auto`).

## Testing

Run the test suite:

```bash
python -m pytest tests/ -v
```

Tests cover:
- K index calculation
- Thermal index at various pressure levels
- Dry thermal top determination
- Cloud base computation
- Trigger temperature and time
- Lapse rate and inversion detection
- Rating logic (green/amber/red)
- Verdict computation

See `tests/test_soaring.py` for the hand-worked fixtures from the spec.

## Adding a New Site

1. Edit `sites.json`:
```json
{
  "id": "newsite",
  "name": "New Gliderport",
  "lat": 41.1234,
  "lon": -106.5678,
  "elevation_m": 1800,
  "trigger_target_ft_agl": 3500
}
```

2. Commit and push:
```bash
git add sites.json
git commit -m "Add new site: New Gliderport"
git push
```

3. The next workflow run will include the new site.

## Troubleshooting

**Workflow not running:**
- Check that the repository is public (private repos have limited free minutes)
- Verify the workflow file is in `.github/workflows/forecast.yml`
- Check Actions tab for error messages

**Stale data warning:**
- Data older than 12 hours shows a warning
- Check if the GitHub Action ran successfully
- Manually trigger: Actions → Forecast Update → Run workflow

**Site not loading:**
- Check browser console for errors
- Verify `docs/data/forecast.json` exists
- Ensure GitHub Pages is enabled and serving from `/docs`

**Custom domain not working:**
- Wait for DNS propagation (up to 24 hours)
- Verify CNAME/A records are correct
- Check that "Enforce HTTPS" is enabled after DNS resolves

## Contributing

Contributions welcome! Please:
1. Fork the repository
2. Create a feature branch
3. Add tests for new calculations
4. Submit a pull request

## License

This project is for personal, non-commercial use.

**Data license:** Forecast data from Open-Meteo is subject to their terms:
- Free for non-commercial use
- Commercial use requires a paid plan
- See https://open-meteo.com/en/terms for details

## Support

- **Issues**: Report bugs via GitHub Issues
- **Discussions**: Ask questions in GitHub Discussions
- **Open-Meteo**: https://open-meteo.com/ for API documentation

## Acknowledgments

- **Open-Meteo**: For providing free weather forecast APIs
- **Prototype**: Based on the thermal-scorecard.html interactive scorecard
- **Spec**: Detailed technical specification in SPEC.md

---

**Fly safely! Always check current conditions, NOTAMs, and your own judgment before flight.**