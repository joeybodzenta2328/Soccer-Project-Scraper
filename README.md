# Soccer-Project-Scraper
# Women's Soccer RPI Optimization & Data Hub

Automated backend data engine for Ohio State Women's Soccer RPI modeling and tournament qualification analysis.

### Features
- Nightly automated match result and schedule updates via GitHub Actions.
- Calculates rolling NCAA RPI components (WP, OWP, OOWP) with official venue multipliers (1.4x away, 0.6x home, 0.333x draws).
- Generates `ncaa_data.json` to feed the interactive frontend scenario model.
