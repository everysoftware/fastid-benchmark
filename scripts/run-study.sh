#!/bin/sh
# Повторы: 3 для CPU=1 и 2 для CPU=4/8 в пределах лимита исследования.
set -eu
study=results/studies/2026-12-04
mkdir -p "$study"
for cpu in 1; do
    result=0
    FASTID_GUNICORN_WORKERS=4 FASTID_UVICORN_LOOP=uvloop \
        uv run python -m fastid_benchmark.run \
        --systems fastid keycloak authentik --cpus "$cpu" \
        --mode saturation --users 2000 --ramp 100 --warmup 120 --duration 60 \
        --locust-processes 10 --repeats 3 --seed 20261204 \
        --signing-profile hs256 --database-mode direct --splits 0.75 \
        --require-fastid-zero-failures \
        > "$study/cpu${cpu}.log" 2>&1 || result=$?
    uv run python scripts/update_study_manifest.py --log "$study/cpu${cpu}.log" \
        --manifest "$study/manifest.json" --cohort hs256-direct-saturation-2000-uvloop
    if [ "$result" -ne 0 ]; then exit "$result"; fi
    printf 'Completed CPU=%s\n' "$cpu"
done

result=0
FASTID_UVICORN_LOOP=uvloop \
    uv run python -m fastid_benchmark.run \
    --systems fastid keycloak authentik --cpus 4 8 \
    --mode saturation --users 2000 --ramp 100 --warmup 120 --duration 60 \
    --locust-processes 10 --repeats 2 --seed 20261204 \
    --signing-profile hs256 --database-mode direct --splits 0.75 \
    --require-fastid-zero-failures \
    > "$study/cpu4-8.log" 2>&1 || result=$?
uv run python scripts/update_study_manifest.py --log "$study/cpu4-8.log" \
    --manifest "$study/manifest.json" --cohort hs256-direct-saturation-2000-uvloop
if [ "$result" -ne 0 ]; then exit "$result"; fi
printf 'Completed CPU=4,8\n'
