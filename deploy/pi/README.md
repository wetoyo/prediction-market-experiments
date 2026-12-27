# Pi deployment

The Pi has ~900 MB RAM and a 7 GB card, so it only carries what `resolution_alpha` needs live.

- **Slim the clone:** `ssh wetoyo@100.109.148.56 'bash -s' < deploy/pi/slim.sh`
- **Update the code:** on the Pi, check `git status`, then
  `git pull --ff-only && git submodule update prediction_market_scraper`. The sparse checkout sticks.
- **New imports:** if a commit makes the runner import a new file, add it to `KEEP` and rerun
  `slim.sh` after pulling, before any restart.
- **Compiled engine:** `live_engine_native` is a wheel built on the dev machine; see
  `experiments/shared/live_engine/README.md`. Without it the runner still works, slower.
- Analysis, tests and backtests run on the dev machine, not the Pi.
