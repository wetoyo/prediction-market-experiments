#!/usr/bin/env bash
# Trim the Pi's clone to what resolution_alpha needs to run LIVE. Safe to rerun; never
# restarts anything, and never touches .env, keys, logs or ledgers (all gitignored).
# Run from a dev machine:
#   ssh wetoyo@100.109.148.56 'bash -s' < deploy/pi/slim.sh
# To run another experiment on the Pi, add its files to KEEP. Undo: git sparse-checkout disable
set -euo pipefail
REPO=${REPO:-$HOME/prediction-market-experiments}
cd "$REPO"

RA=/experiments/resolution_alpha
KEEP=(
  /.gitignore /.gitattributes /.gitmodules /prediction_market_scraper /derbit
  # .gitignore files keep .env, logs and ledgers out of git
  $RA/.gitignore $RA/live/.gitignore /experiments/shared/.gitignore
  # runner.py and everything it imports, plus the two ops CLIs
  $RA/{runner,config,discovery,fees,kalshi_gateway,order_manager,market_plan,orderbook,probability,sampling,spot_feed,ws_feed}.py
  $RA/{account_reconciler,skim_ctl}.py
  $RA/requirements.txt
  $RA/live/{arm_killswitch.sh,pnl_killswitch.sh,profit_skim_rules.json}
  "$RA/live/systemd/*.service"
  /experiments/shared/{allocation_guard,profit_skim,sim_bankroll}.py
  "/experiments/shared/live_engine/*.py"
)
SCRAPER_KEEP=(/.gitignore /Clients/Kalshi/{__init__,fetch_historical,live_datastream,live_execution}.py)

git sparse-checkout set --no-cone "${KEEP[@]}"
git -C prediction_market_scraper sparse-checkout set --no-cone "${SCRAPER_KEEP[@]}"

# derbit: unused live. deinit refuses, and the script stops, if it has local changes.
if [ -e derbit/.git ]; then
  git submodule deinit -q derbit
  rm -rf .git/modules/derbit
fi

# Dev-only packages and caches.
.venv/bin/python -m pip uninstall -qy pytest pluggy iniconfig pygments packaging 2>/dev/null || true
find experiments -name .pytest_cache -type d -prune -exec rm -rf {} +
find . -path ./.git -prune -o -path ./.venv -prune -o -name __pycache__ -type d -prune -exec rm -rf {} +
find experiments prediction_market_scraper -type d -empty -delete 2>/dev/null || true
rm -rf .pytest_cache "$HOME/.cache/pip"

# The runner must still import from what's left.
( cd experiments/resolution_alpha
  ../../.venv/bin/python -c 'import runner, account_reconciler, skim_ctl, allocation_guard' )
echo "imports OK"
git status --short
du -sh .
