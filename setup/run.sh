#!/usr/bin/env bash
# Builds what the twin needs, skipping each step whose output already exists:
# raw CSVs -> data/processed (Parquet) -> data/models (ML models + twin.json).
set -euo pipefail

if ! ls data/processed/scada/*.parquet >/dev/null 2>&1; then
  if ! ls -d kelmarsh/Kelmarsh_SCADA_2022_* >/dev/null 2>&1; then
    echo "setup: downloading the Kelmarsh data (several GB, once)"
    bash download_kelmarsh.sh
    ls -d kelmarsh/Kelmarsh_SCADA_2022_* >/dev/null 2>&1 || { echo "setup: download incomplete, run again"; exit 1; }
  fi
  echo "setup: preprocessing"
  python -m preprocessing.run
else
  echo "setup: data/processed exists, skipped"
fi

if ! ls data/models/wt*_*.joblib >/dev/null 2>&1; then
  echo "setup: training the component models"
  python -m ml.train
else
  echo "setup: models exist, skipped"
fi

if [ ! -f data/models/twin.json ]; then
  echo "setup: learning the power curve and limits"
  python -m twin.learn
else
  echo "setup: twin.json exists, skipped"
fi
echo "setup: done"
