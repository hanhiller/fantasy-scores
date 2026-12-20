# Fantasy situation scores

A static site (no build step): `index.html` loads `players.json` and `meta.json` and recomputes
every score in the browser, so the weights and RB2/WR1 multipliers are live sliders.

## Put it on GitHub Pages (once)
```bash
gh repo create fantasy-scores --public --source . --push
gh api -X POST repos/{owner}/fantasy-scores/pages -f "source[branch]=main" -f "source[path]=/"
```
Or on github.com: New repository → upload these files → Settings → Pages → Branch: main, folder: / (root) → Save.
The site appears at `https://<your-username>.github.io/fantasy-scores/` within a minute or two.

## Weekly update
Replace `players.json` and `meta.json` with the new ones, then:
```bash
git add players.json meta.json && git commit -m "Week N data" && git push
```

## Run it locally
`python -m http.server` in this folder, then open http://localhost:8000 (opening the file directly blocks the data fetch).

Data: nflverse-data (CC BY 4.0), ESPN depth charts via nflverse.
