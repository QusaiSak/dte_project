#!/usr/bin/env bash
# Kelmarsh wind farm data v0.1.0 — https://doi.org/10.5281/zenodo.8252025
set -u
BASE="https://zenodo.org/records/8252025/files"
mkdir -p kelmarsh && cd kelmarsh

FILES="
Kelmarsh_WT_static.csv|af3a038f0f7fddfc1608ad0bfc8cf5ba
Kelmarsh_WT_dataSignalMapping.csv|ca8fe399ab15ae7111d3214c632efd36
Kelmarsh_12.3MW_6xSenvion_MM92.kmz|9b40d215744e437f96786a4da2d2845d
Kelmarsh_SCADA_2016_3082.zip|ca8efbb6dbcfae3516583937eb5b5402
Kelmarsh_SCADA_2017_3083.zip|c78263ee52ee0e48e2cb4bbaa1ba211a
Kelmarsh_SCADA_2018_3084.zip|972e5280172216a5fe76dcab19c741b0
Kelmarsh_SCADA_2019_3085.zip|14348a1572b722e1be10e53cd145c39a
Kelmarsh_SCADA_2020_3086.zip|e189e02da98f32e74acc72e8559ef0db
Kelmarsh_SCADA_2021_4456.zip|4e0ef3d65f067fd3d8f3d30e79ab01ae
Kelmarsh_SCADA_2022_4457.zip|b695d2b21cd5a236b2e690e0a43df5ab
"

md5of() { if command -v md5 >/dev/null; then md5 -q "$1"; else md5sum "$1" | cut -d' ' -f1; fi; }

for line in $FILES; do
  f="${line%%|*}"; sum="${line##*|}"; d="${f%.zip}"

  # Skip zips that were already unzipped (and deleted) on an earlier run
  if [[ "$f" == *.zip && -d "$d" ]]; then echo "SKIP $d (already unzipped)"; continue; fi

  for try in 1 2 3 4 5; do
    [ -f "$f" ] && [ "$(md5of "$f")" = "$sum" ] && break
    echo "GET  $f (try $try)"
    curl -L --retry 5 -C - -o "$f" "$BASE/$f?download=1"
    [ -f "$f" ] && [ "$(md5of "$f")" != "$sum" ] && [ "$try" -ge 2 ] && rm -f "$f"
  done

  if [ ! -f "$f" ] || [ "$(md5of "$f")" != "$sum" ]; then
    echo "FAIL $f — run the script again"; continue
  fi

  if [[ "$f" == *.zip ]]; then
    unzip -q "$f" -d "$d" && rm "$f" && echo "DONE $d (zip removed)"
  else
    echo "DONE $f"
  fi
done
echo "Finished."
