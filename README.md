# Nick's Fantasy

Live at https://hanhiller.github.io/fantasy-scores/

A static site: `index.html` loads `players.json` and `meta.json` and recomputes every score in the
browser, so the weights and RB2/WR1 multipliers are live sliders.

## How it stays up to date
- **Scores** — a GitHub Action (`.github/workflows/update.yml`) runs `scripts/build_data.py` every
  3 hours. It downloads the latest nflverse stats, play-by-play, snap counts and ESPN depth charts,
  rebuilds `players.json`/`meta.json`, commits them if anything changed, and redeploys the site.
  nflverse posts each game's full stats overnight. To rebuild right away, go to Actions →
  "Update data and deploy" → Run workflow.
- **Live points** — during games, the page fetches ESPN's scoreboard and box scores directly every
  30 seconds and shows each player's half-PPR points so far in the "This week" column and on the
  scoreboard strip. 2-point conversions aren't counted live; the overnight rebuild has exact numbers.
- Open pages also check for a new rebuild every 10 minutes, so nobody has to reload.

## Your list ("Mine")
Edit `my_players.txt` (one name per line, spelled as on the site). It takes effect at the next rebuild.

## Run it locally
```bash
pip install -r requirements.txt
python scripts/build_data.py           # refresh the data
python -m http.server                  # then open http://localhost:8000
```
Opening the file directly blocks the data fetch.

Data: nflverse-data (CC BY 4.0), ESPN depth charts via nflverse, live scores from ESPN.
