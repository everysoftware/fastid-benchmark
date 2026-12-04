# FastID Benchmark

Docker Compose and Locust benchmarks for FastID, Keycloak, and Authentik using
OAuth 2.0 `client_credentials` and form-based client ID/secret authentication.

The default comparison checks HS256 access tokens under equal IAM resource
ceilings. Provisioning explicitly selects HS256 for the dedicated Keycloak client;
FastID and Authentik keep their existing HS256 settings. This does **not** imply
identical token-issuance work. Token algorithms, claim names, extra tokens, and
response sizes are recorded. Known native differences are explained in
[`token-policy.json`](token-policy.json); unexplained differences stop the run.

## Setup

Requires Docker Compose, Python 3.11+, `uv`, Make, and OpenSSL. Run commands from
the repository root. These services are a local benchmark deployment using HTTP.

```sh
cp .env.example .env
uv sync --locked
mkdir -p certs
openssl rand -hex 32 > certs/secret.key
openssl genrsa -out certs/jwt-private.pem 2048
openssl rsa -in certs/jwt-private.pem -pubout -out certs/jwt-public.pem
```

Generate local infrastructure secrets without discarding the benchmark settings:

```sh
uv run python - <<'PY'
import secrets
from dotenv import set_key
for name in ('PG_PASS', 'REDIS_PASSWORD', 'AUTHENTIK_SECRET_KEY', 'AUTHENTIK_BOOTSTRAP_TOKEN'):
    set_key('.env', name, secrets.token_urlsafe(48))
PY
```

Keep the same database passwords when using existing Docker volumes. Likewise,
bootstrap tokens only initialize **new** Authentik installations. For an existing
installation, set `AUTHENTIK_API_TOKEN` to an administrative API token.

Set client IDs and secrets in `.env`. Keep grant types `client_credentials`,
scopes empty, and legacy `BENCHMARK_*_USERNAME` / `PASSWORD` fields unset or empty.
Endpoint defaults match Compose ports: FastID 8012, Keycloak 8087, Authentik 9000.
Keycloak uses a dedicated `benchmark` realm, not `master`.

Provision each system once:

```sh
make provision NAME=fastid CPU=1
make provision NAME=keycloak CPU=1
make provision NAME=authentik CPU=1
make preflight CPU=1
```

Provisioning creates a minimal Keycloak service-account client and an Authentik
provider/application named `benchmark`, with no optional profile/email mappings
and a 300-second access-token lifetime (one second rounding is allowed in observations).
Keycloak's dedicated client defaults to `BENCHMARK_KEYCLOAK_ACCESS_TOKEN_ALGORITHM=HS256`;
`native` preserves its existing setting, and `RS256` explicitly selects RSA.
Authentik provisioning preserves its provider signing setting. Keycloak also gets
a minimal client-audience mapper so its access tokens can pass introspection;
this additional native claim is recorded in the token policy.
For FastID, existing working client credentials are reused; to create a missing
client, provide `BENCHMARK_FASTID_ADMIN_TOKEN`. Compose sets FastID's token lifetime
to 300 seconds and production mode explicitly, without changing its algorithm.

Authentik uses a pre-created `benchmark-m2m` service account and an app password.
`make provision NAME=authentik` creates or reuses the account/password and stores
`BENCHMARK_AUTHENTIK_APP_PASSWORD` only in the ignored local `.env`. Each request
still uses `client_credentials` and `client_id`, with `client_secret` containing
Base64 of `username:app_password`. The OAuth provider secret remains separate and
is not replaced by this encoded credential. Re-provisioning reuses the existing
password; it does not rotate it or create another account. This is the documented
[static M2M method](https://version-2026-2.goauthentik.io/add-secure-apps/providers/oauth2/machine_to_machine/).

`BENCHMARK_AUTHENTIK_AUTH_METHOD=service_account` is the default. To reproduce the
older provider-secret/automatic-account path, explicitly select `provider_secret`.
Keep those results in separate sessions: it is a different authentication path
with different database contention. Do not mix its results with static-account
results. The selected path is recorded as `client_authentication` in token metadata.
Missing app credentials stop the run instead of falling back to provider-secret auth.

The pinned Authentik version returns an additional ID token even for empty scopes.
Its native claim and response costs remain in measurements and are documented in
the policy. New image versions may change these behaviors: review the policy
rather than automatically accepting new exceptions.

## Run comparisons

```sh
# Three trials per system, separately for paced and saturation workloads.
make compare CPU=1

# Full CPU matrix; runs sequentially, with the order shuffled within each repeat.
make compare CPU="1 2 4 8 16" REPEATS=5 SEED=42

# Check sensitivity to the Authentik server/worker CPU allocation.
make compare CPU=1 SPLITS="0.5 0.75 0.9"

# View the schedule without stopping containers or sending requests.
uv run python -m fastid_benchmark.run --dry-run --cpus 1 --repeats 3
```

The runner stops IAM containers and unused supporting services when finished.
Each trial stops competing IAM containers and unused supporting services, starts
only the selected stack, checks its token policy, and waits for all Locust users
to spawn. It then warms up for 60 seconds, resets statistics in the **same** process,
and measures for 120 seconds. Database contents and caches are not cleared: this
is a warmed steady-state comparison, not a cold-start test. Randomized repeated
trials reduce order effects; they do not remove unrelated host workloads.

`paced` retains a random 0.5–2 second pause per user. `saturation` has no think time.
It is a fixed-concurrency throughput trial; increase concurrency until throughput
plateaus before claiming maximum capacity. A saturated load generator or shared
dependency invalidates a capacity claim. Run on an otherwise idle host with enough
CPU and RAM for the IAM stack, dependencies, and the load generator.

The runner starts Locust with local worker processes. By default, each trial uses the
same number of Locust workers as its IAM CPU budget (`--cpus 1 2 4` uses 1, 2, then
4 workers); override this with `--locust-processes N` to hold the count fixed.
Resource samples record total Locust CPU and the busiest individual process so
generator saturation remains visible.

For benchmark runs, FastID defaults to four Gunicorn workers at every tested CPU
budget. With 2,000 users and the same 10-second client deadline, CPU=1 runs with 1
and 2 workers had 304 and 151 `ReadTimeout` failures; CPU=8 runs with 8 and 16 workers
had 6 and 277 failures. Two CPU=8 validation runs with four workers had zero errors
across warmup and measurement. The measurements support four workers for this
benchmark host and workload; they do not prove which internal request stage caused
the delays or establish a universal production setting. Set `FASTID_GUNICORN_WORKERS`
or `--request-timeout` to override these settings for a separate tuning run.

`SIGNING_PROFILE=hs256` is the default and requires HS256 from all systems.
`SIGNING_PROFILE=native` does not require matching algorithms; `SIGNING_PROFILE=rs256` requires RS256 and
2048-bit public keys. These runner options **check** the deployed services; they never
reconfigure them. Keycloak signing is set separately during provisioning. For the RSA profile, set each provider's `JWKS_URL` first.
Equal algorithms alone do not remove documented claim and extra-token costs.

Single-system targets use the same runner, with one trial and paced load:

| Target | Users | Ramp (users/s) | Measured seconds |
|--------|------:|---------------:|-----------------:|
| `test-token-smoke` | 10 | 5 | 30 |
| `test-token-baseline` | 100 | 10 | 60 |
| `test-token-medium` | 500 | 25 | 90 |
| `test-token-high` | 1000 | 50 | 120 |
| `test-token-very-high` | 2000 | 50 | 120 |

For example, `make test-token-baseline NAME=fastid CPU=1 MODE=saturation`.
`WARMUP=60` controls warm-up independently of the measured duration.
Every provider uses the same 10-second request deadline by default. The runner's
`--request-timeout` option changes it for all systems in that run and is recorded
in `session.json`; do not silently lengthen it only for a slower provider.
Transport failures are reported by exception class (e.g. `ReadTimeout`), not as
an invented HTTP status code 0.

## Resource budgets

| System/container | CPU ceiling | RAM ceiling |
|------------------|-------------|-------------|
| FastID server | Selected CPU | 4 GiB |
| Keycloak server | Selected CPU | 4 GiB |
| Authentik server | 75% of selected CPU | 3 GiB |
| Authentik worker | 25% of selected CPU | 1 GiB |

Profiles cover 1, 2, 4, 8, and 16 CPUs. Compose without a profile defaults to a
combined 1 CPU and 4 GiB per IAM system. These are hard ceilings, not reservations.
Authentik's split is fixed; idle worker CPU cannot be borrowed by the server.
Sensitivity trials change the CPU split while retaining the same combined budget
and the same 3/1 GiB memory split.

Shared infrastructure is outside the IAM budget, with fixed limits across trials.
The default `DATABASE_MODE=direct` routes **all three** IAM systems to the same
PostgreSQL service, without PgBouncer. Poolers are not started in this scenario.

The separate `DATABASE_MODE=session` scenario routes **all three** systems through
their respective PgBouncers using the same `session` mode, 100 default backend
connections, 10 reserve connections, 2000 client connections, and equal CPU/RAM
limits. PostgreSQL and IAM budgets remain unchanged. Select it with:

```sh
make compare CPU=1 DATABASE_MODE=session
make preflight CPU=1 DATABASE_MODE=session
```

The equivalent Compose configuration is `docker compose -f docker-compose.yml
-f docker-compose.session.yml --profile session`. Never add a pooler to only one
system's baseline. Route/dependency checks reject mixed configurations, and each
measured trial checks that only its scenario's pooler is running.

`database_mode` is recorded in the session, trial names and summaries. Summary
aggregation separates the two modes; older records without this field are labeled
`legacy_unspecified`, never assumed to be direct. Historical mixed-topology
results must not be pooled with either uniform scenario.

Application connection settings remain explicit: FastID's `FASTID_DB_POOL_SIZE`
is per worker (default 100), Keycloak's `KC_DB_POOL_MAX_SIZE` is per instance
(default 100), and pinned Authentik uses its native Django connections with
`CONN_MAX_AGE=0` and no supported built-in pool. These are documented native
settings, not a claim of identical total connection counts. Connection exhaustion
and failed requests remain visible outcomes. Database routes and safe connection
settings are saved in deployment metadata.

Resource limits:

| Dependency | CPUs | RAM |
|------------|-----:|-----|
| PostgreSQL | 2 | 4 GiB |
| Each active PgBouncer | 0.5 | 256 MiB |
| Redis (FastID dependency) | 1 | 1 GiB |
| Mailpit (FastID dependency) | 0.25 | 128 MiB |

This is equal **IAM** allocation with bounded dependencies, not equal total-stack
allocation. Redis and Mailpit usage is part of FastID's reported dependency cost.
All images, including dependencies, are pinned by registry digest. Changing an
image requires updating its full `*_IMAGE` reference; the runner rejects mutable
tags. Keycloak uses production `start`, local single-node cache, and an HTTP
readiness check that verifies the response status.

## Results and checks

New artifacts go under `results/runs/<UTC timestamp>/`, separated by system, CPU,
mode, CPU split, and repeat. Historical `results/cpu_*` files are retained and must
not be combined with the new policy's results.

- `session.json`: schedule, seed, host/Docker capacity, source hashes, and signing profile.
- `preflight_*.json`, `policy.json`: token-cost metadata and explained differences.
- `deployment*.json`: actual image IDs and enforced container resource limits.
- `phase.json`: full-load warm-up boundary, measured window, and warm-up failures.
- `token_*.csv`, `token.html`: Locust statistics for the measured window.
- `including_warmup_stats_history.csv`: separate full history for diagnosis.
- `resources.jsonl`: timestamped container CPU/RAM/I/O and aggregate/per-process Locust CPU samples.
- `trials.json`, `summary.json`: all trials, median/min/max/stdev RPS, median trial
  p95, failures, and quality flags. `rps_*` includes failed requests; use
  `successful_rps_*` for successful token issuance. `trials_with_no_success`
  explicitly counts zero-goodput trials; these remain results, not harness crashes.
  Latency percentiles include failed requests and are not pooled across requests.

Quality flags identify shared CPU saturation, memory pressure, a busy load generator,
and missing samples. They are heuristics, not proof that unflagged runs are free of
bottlenecks. Failure counts remain visible; summaries never choose the fastest run.
Tokens, credentials, private keys, and raw environment settings are not saved in
run artifacts. Native HMAC token metadata is decoded for inspection without
exporting the signing secret; it is not a signature-verification test.

```sh
make check
uv run ruff check fastid_benchmark tests
```

The report analyzer reads an explicit study manifest and derives figures from raw
session CSV/JSON/JSONL files. It does not substitute estimated RAM or reconstruct
request distributions from aggregate percentiles.

```sh
# Sequential study: FastID, Keycloak, Authentik; CPU 1 (3 repeats), 4/8 (2 repeats).
# Four FastID workers and uvloop; zero-failure guard stops on any FastID timeout/error.
# About one hour of load plus startup/preflight overhead on the reference host.
sh scripts/run-study.sh

# Reproduce the committed report figures without running Docker.
uv run python -m analyzer.main --manifest results/studies/2026-12-04/manifest.json --output results/studies/2026-12-04/analyzed
```

See [the performance report](REPORT.md) for measured results, resource accounting,
limitations and provenance. Results cover warmed `client_credentials` token issuance
on the recorded local host, not a general IAM feature or security ranking.
The historical plotting helpers remain available in `analyzer/` for old datasets;
they are not used in the current report.

## FastID benchmark image

The default benchmark image is built from the sibling `../fastid` checkout and
tagged locally as `fastid:prod`. It layers the current FastID source over the
pinned production dependencies, so benchmark runs use the checked-out fixes by
default. Rebuild it after changing FastID source:

```sh
docker compose -f docker-compose.yml --env-file .env build fastid-server
```

Use a short FastID-only regression run after local fixes. Keep 100 users so the
50-connection Redis pool is actually exercised; 75 measured seconds also cross
the client's 60-second cache TTL. This is a functional load check, not a capacity
comparison. The standard `compare` matrix is reserved for explicit full comparisons.

```sh
make test-token NAME=fastid CPU=1 MODE=saturation USERS=100 RAMP=20 DURATION=75 WARMUP=15
```

Keep different image versions and workload lengths in separate sessions. The
private implementation reviews are stored under notes/superpowers/ and are not
part of the public documentation site.
