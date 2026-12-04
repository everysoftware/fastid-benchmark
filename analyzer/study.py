# ruff: noqa: RUF001, EM101, PLR0912, PLR0913, PLR0915, PD101, PERF401, PLC0415
"""Анализ явно выбранных сессий; никаких оценок памяти и распределений запросов."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from itertools import pairwise
from pathlib import Path

import numpy as np
import pandas as pd

MAX_GAP = 15.0
POLICY_TTL_SECONDS = 300
MIN_ROUNDED_TTL_SECONDS = POLICY_TTL_SECONDS - 1


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def memory_mib(value):
    """Docker stats MemUsage — working set, не RSS; SI и IEC различаются."""
    match = re.fullmatch(r"\s*([\d.]+)\s*(B|KiB|MiB|GiB|TiB|kB|KB|MB|GB|TB)\s*", str(value).split("/")[0])
    if not match:
        return None
    units = {
        "B": 1,
        "KiB": 2**10,
        "MiB": 2**20,
        "GiB": 2**30,
        "TiB": 2**40,
        "kB": 1000,
        "KB": 1000,
        "MB": 1000**2,
        "GB": 1000**3,
        "TB": 1000**4,
    }
    result = number(match[1])
    return result * units[match[2]] / 2**20 if result is not None else None


def read_json(path, default=None):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except (ValueError, OSError):
        return default


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def component_name(container, deployment):
    name = container.get("Name", container.get("name", ""))
    ident = container.get("Container", container.get("ID", ""))
    for item in deployment.get("containers", []):
        if name == item.get("name") or (ident and item.get("container_id", "").startswith(ident)):
            return item.get("service", name)
    for service in (
        "authentik-server",
        "authentik-worker",
        "fastid-server",
        "keycloak-server",
        "postgresql",
        "pgbouncer",
        "redis",
        "mailpit",
    ):
        if service in name:
            return service
    return name or "unknown"


def weighted_series(points, start, end):
    """Линейная интерполяция и интеграл трапеций, обрезанные границами окна.

    На краях допускается удержание ближайшего sample не более 15 секунд.
    Большие интервалы не заполняются; среднее и интеграл становятся NA.
    p95 и peak относятся только к фактическим samples внутри окна.
    """
    invalid_inside = any(start <= t <= end and v is None for t, v in points)
    points = sorted({t: v for t, v in points if v is not None}.items())
    inside = [v for t, v in points if start <= t <= end]
    result = {
        "mean": None,
        "p95": float(np.percentile(inside, 95)) if inside else None,
        "peak": max(inside) if inside else None,
        "integral": None,
        "coverage_seconds": 0.0,
        "max_gap_seconds": end - start,
        "flags": "missing_samples",
    }
    if not points or end <= start:
        return result
    times = np.array([t for t, _ in points])
    values = np.array([v for _, v in points])
    grid = sorted({start, end, *(t for t in times if start < t < end)})
    integral = 0.0
    covered = 0.0
    gaps = []
    for left, right in pairwise(grid):
        center = (left + right) / 2
        i = int(np.searchsorted(times, center))
        if i == 0:
            gap = times[0] - left
        elif i == len(times):
            gap = right - times[-1]
        else:
            gap = times[i] - times[i - 1]
        gaps.append(float(gap))
        if gap <= MAX_GAP:
            y0, y1 = np.interp([left, right], times, values)
            integral += (right - left) * (y0 + y1) / 2
            covered += right - left
    max_gap = max(gaps, default=end - start)
    complete = math.isclose(covered, end - start, abs_tol=1e-6) and not invalid_inside
    result.update(
        mean=integral / (end - start) if complete else None,
        integral=integral if complete else None,
        coverage_seconds=covered,
        max_gap_seconds=max_gap,
        flags="invalid_resource_sample" if invalid_inside else "" if complete else "resource_gap_gt_15s",
    )
    return result


def resource_metrics(samples, deployment, system, start, end):
    """Возвращает measured метрики и все сырые ряды для графиков фаз."""
    if start is None or end is None or end <= start:
        return [], []
    iam_services = {"authentik-server", "authentik-worker"} if system == "authentik" else {f"{system}-server"}
    expected = {c["service"] for c in deployment.get("containers", []) if c.get("service")}
    backend_services = set(expected)
    if not backend_services:
        backend_services = set(iam_services)
        backend_services.update(
            component_name(c, deployment)
            for s in samples
            for c in s.get("containers", [])
            if component_name(c, deployment) != "unknown"
        )
    else:
        backend_services |= iam_services
    series = []
    for sample in samples:
        timestamp = number(sample.get("timestamp"))
        if timestamp is None:
            continue
        components = {}
        for c in sample.get("containers", []):
            service = component_name(c, deployment)
            cpu = number(str(c.get("CPUPerc", "")).rstrip("%"))
            components[service] = {
                "cpu_cores": cpu / 100 if cpu is not None else None,
                "ram_mib": memory_mib(c.get("MemUsage")),
            }
        for group, required in [("iam", iam_services), ("backend", backend_services)]:
            components[group] = {
                metric: sum(components[s][metric] for s in required)
                if required and all(s in components and components[s][metric] is not None for s in required)
                else None
                for metric in ("cpu_cores", "ram_mib")
            }
        components["loadgen"] = {"cpu_cores": number(sample.get("loadgen_cpu_percent")), "ram_mib": None}
        if components["loadgen"]["cpu_cores"] is not None:
            components["loadgen"]["cpu_cores"] /= 100
        for component, metrics in components.items():
            series.append(
                {
                    "timestamp": timestamp,
                    "component": component,
                    **metrics,
                    "phase": "measured" if start <= timestamp <= end else "warmup" if timestamp < start else "after",
                }
            )
    rows = []
    for component in sorted({s["component"] for s in series} | {"iam", "backend"}):
        points = [s for s in series if s["component"] == component]
        cpu = weighted_series([(s["timestamp"], s["cpu_cores"]) for s in points], start, end)
        ram = weighted_series([(s["timestamp"], s["ram_mib"]) for s in points], start, end)
        rows.append(
            {
                "component": component,
                "cpu_mean_cores": cpu["mean"],
                "cpu_sampled_p95_cores": cpu["p95"],
                "cpu_sampled_peak_cores": cpu["peak"],
                "cpu_seconds": cpu["integral"],
                "ram_mean_mib": ram["mean"],
                "ram_sampled_p95_mib": ram["p95"],
                "ram_sampled_peak_mib": ram["peak"],
                "cpu_coverage_seconds": cpu["coverage_seconds"],
                "ram_coverage_seconds": ram["coverage_seconds"],
                "max_gap_seconds": max(cpu["max_gap_seconds"], ram["max_gap_seconds"])
                if component != "loadgen"
                else cpu["max_gap_seconds"],
                "resource_flags": ";".join(
                    sorted({x for x in (cpu["flags"], ram["flags"] if component != "loadgen" else "") if x})
                ),
            }
        )
    return rows, series


def load_samples(path):
    result, errors = [], []
    if not path.exists():
        return result, ["missing_resources"]
    for index, line in enumerate(path.read_text().splitlines(), 1):
        try:
            result.append(json.loads(line))
        except ValueError:
            errors.append(f"invalid_resource_line_{index}")
    return result, errors


def stats_row(path):
    if not path.exists():
        return None
    with path.open(newline="") as stream:
        return next((row for row in csv.DictReader(stream) if row.get("Name") == "Aggregated"), None)


def load_manifest(path, repo_root):
    manifest = json.loads(path.read_text())
    if (
        manifest.get("schema_version") != 1
        or not manifest.get("study_id")
        or not isinstance(manifest.get("entries"), list)
    ):
        raise ValueError("Ожидается manifest v1 с study_id и entries")
    seen = set()
    for entry in manifest["entries"]:
        if (
            entry.get("role") not in {"main", "pilot", "control"}
            or not entry.get("cohort")
            or not isinstance(entry.get("include"), bool)
        ):
            raise ValueError("Некорректная роль, когорта или include в manifest")
        session_path = Path(entry["session_path"])
        if session_path.is_absolute() or not (repo_root / session_path).resolve().is_relative_to(repo_root.resolve()):
            raise ValueError("session_path должен находиться внутри репозитория")
        if entry["session_path"] in seen:
            raise ValueError("Сессия повторяется в manifest")
        seen.add(entry["session_path"])
        if not entry["include"] and not entry.get("exclusion_reason"):
            raise ValueError("Исключению требуется exclusion_reason")
    return manifest


def trial_directories(session_path, metadata, session):
    """Порядок числовых каталогов соответствует schedule; пустые испытания сохраняются."""
    directories = sorted(p for p in session_path.iterdir() if p.is_dir()) if session_path.exists() else []
    by_index = {}
    for directory in directories:
        match = re.match(r"^(\d+)_", directory.name)
        if match:
            by_index[int(match[1]) - 1] = directory
    schedule = session.get("schedule", [])
    total = max(len(metadata), len(schedule), max(by_index, default=-1) + 1, 1)
    for index in range(total):
        info = dict(schedule[index]) if index < len(schedule) else {}
        if index < len(metadata):
            info.update(metadata[index])
        yield info, by_index.get(index), index + 1


def image_signature(deployment):
    return {c["service"]: c.get("image_id") for c in deployment.get("containers", []) if c.get("service")}


def cpu_affinity_signature(deployment):
    return {c["service"]: c.get("cpuset_cpus") for c in deployment.get("containers", []) if c.get("service")}


def component_limits_signature(deployment):
    fields = ("nano_cpus", "cpu_quota", "cpu_period", "memory", "memory_swap", "memory_reservation")
    return {
        c["service"]: {key: c.get(key) for key in fields} for c in deployment.get("containers", []) if c.get("service")
    }


def token_policy(observation):
    """TTL 299..300 допустим для политики 300: секундное округление runner.

    Остальные поля остаются фактическими; отсутствующие значения не дополняются.
    """
    fields = (
        "algorithm",
        "client_authentication",
        "lifetime",
        "expires_in",
        "claims",
        "scopes",
        "extra_tokens",
        "token_type",
    )
    policy = {key: observation[key] for key in fields if key in observation}
    for key in ("lifetime", "expires_in"):
        value = number(policy.get(key))
        if value is not None and MIN_ROUNDED_TTL_SECONDS <= value <= POLICY_TTL_SECONDS:
            policy[key] = POLICY_TTL_SECONDS
    return policy


def read_trial(entry, session_path, session, status, info, directory, index):
    options = session.get("options", {})
    base = directory or session_path / f"missing_trial_{index}"
    phase = read_json(base / "phase.json", {})
    deployment = read_json(base / "deployment.json", {})
    after = read_json(base / "deployment_after.json", {})
    token = read_json(base / "token.json", {})
    flags = list(info.get("quality_flags", []))
    start, end = number(phase.get("measurement_start")), number(phase.get("measurement_end"))
    duration = end - start if start is not None and end is not None and end > start else None
    if info.get("outcome") in {"failed", "interrupted", "error", "preflight_failed"}:
        flags.append("failed_trial")
    # Session termination may be intentional (e.g. the FastID zero-failure
    # guard stops later trials). Validate each saved trial on its own phase,
    # outcome, and before/after deployment evidence instead of invalidating
    # already completed trials in that session.
    if duration is None:
        flags.append("missing_measurement_bounds")
    elif number(options.get("duration")) and abs(duration - float(options["duration"])) > max(
        2, float(options["duration"]) * 0.05
    ):
        flags.append("incomplete_measurement")
    for name, value in [("deployment", deployment), ("deployment_after", after), ("token", token)]:
        if not value:
            flags.append(f"missing_{name}")
    if image_signature(deployment) != image_signature(after):
        flags.append("image_changed_during_trial")
    if cpu_affinity_signature(deployment) != cpu_affinity_signature(after):
        flags.append("cpu_affinity_changed_during_trial")
    if component_limits_signature(deployment) != component_limits_signature(after):
        flags.append("component_limits_changed_during_trial")
    if deployment.get("tuning") != after.get("tuning"):
        flags.append("tuning_changed_during_trial")
    before_containers = {c.get("service"): c for c in deployment.get("containers", [])}
    for c in after.get("containers", []):
        old = before_containers.get(c.get("service"), {})
        if c.get("oom_killed"):
            flags.append("oom")
        if c.get("restart_count", 0) > old.get("restart_count", 0):
            flags.append("restart")
    token_after = read_json(base / "token_after.json")
    if token_after and token_policy(token_after) != token_policy(token):
        flags.append("token_semantics_changed")
    stats = stats_row(base / "token_stats.csv")
    if stats is None:
        flags.append("missing_aggregated_stats")
    stats = stats or {}
    requests, failures = number(stats.get("Request Count")), number(stats.get("Failure Count"))
    success = (
        requests - failures if requests is not None and failures is not None and 0 <= failures <= requests else None
    )
    if success is None:
        flags.append("invalid_or_missing_counts")
    system = info.get("system", "unknown")
    cpu = number(info.get("cpu"))
    if system == "fastid" and entry["role"] == "main" and cpu is not None:
        configured_workers = number(
            deployment.get("tuning", {}).get("fastid-server", {}).get("FASTID_GUNICORN_WORKERS")
        )
        if configured_workers is None or configured_workers != cpu:
            flags.append("fastid_workers_not_equal_cpu")
    if (
        system == "fastid"
        and entry["role"] == "main"
        and ((failures is not None and failures > 0) or (number(phase.get("warmup_failures")) or 0) > 0)
    ):
        flags.append("fastid_errors_rejected")
    row = {
        "session_path": entry["session_path"],
        "trial_path": str(base.relative_to(session_path.parent.parent.parent)),
        "trial_index": index,
        "system": system,
        "cpu": cpu,
        "repeat": info.get("repeat"),
        "role": entry["role"],
        "cohort": entry["cohort"],
        "include": entry["include"],
        "exclusion_reason": entry.get("exclusion_reason"),
        "session_state": status.get("state", "missing"),
        "users": phase.get("users", options.get("users")),
        "mode": info.get("mode", options.get("mode")),
        "database_mode": info.get("database_mode", options.get("database_mode")),
        "warmup_seconds": options.get("warmup"),
        "configured_duration_seconds": options.get("duration"),
        "duration_seconds": duration,
        "measurement_start": start,
        "measurement_end": end,
        "request_timeout": options.get("request_timeout"),
        "warmup_requests": phase.get("warmup_requests"),
        "warmup_failures": phase.get("warmup_failures"),
        "request_count": requests,
        "failure_count": failures,
        "successful_request_count": success,
        "successful_rps": number(stats.get("Requests/s")) * success / requests
        if success is not None and requests and number(stats.get("Requests/s")) is not None
        else None,
        "counts_per_phase_second": success / duration if success is not None and duration else None,
        "total_rps": number(stats.get("Requests/s")),
        "reported_rps": number(stats.get("Requests/s")),
        "failure_rate": failures / requests if requests and failures is not None else None,
        "p50_ms": number(stats.get("50%")),
        "p95_ms": number(stats.get("95%")),
        "p99_ms": number(stats.get("99%")),
        "images": canonical(image_signature(deployment)),
        "cpu_affinity": canonical(cpu_affinity_signature(deployment)),
        "component_limits": canonical(component_limits_signature(deployment)),
        "tuning": canonical(deployment.get("tuning", {})),
        "token_semantics": canonical(token_policy(token)),
        "generator": canonical(
            {
                k: options[k]
                for k in ("locust_processes", "locust_workers", "workers", "processes", "ramp")
                if k in options
            }
        ),
        "backend_scope": "all active deployment containers including mailpit; loadgen separate",
        "signing_profile": options.get("signing_profile", session.get("signing_comparison")),
        "capacity_eligible": False,
        "postflight_available": token_after is not None,
        "method_limitations": "" if token_after is not None else "no_postflight_token_check",
    }
    row["rps_phase_discrepancy"] = (
        row["successful_rps"] - row["counts_per_phase_second"]
        if row["successful_rps"] is not None and row["counts_per_phase_second"] is not None
        else None
    )
    samples, errors = load_samples(base / "resources.jsonl")
    flags.extend(errors)
    resource_rows, series = resource_metrics(samples, deployment, system, start, end)
    for resource in resource_rows:
        resource.update({k: row[k] for k in ("trial_path", "system", "cpu", "cohort", "role")})
        component = resource["component"]
        resource["sampled_cpu_ms_per_success"] = (
            resource["cpu_seconds"] * 1000 / success if resource["cpu_seconds"] is not None and success else None
        )
        if component in {"iam", "backend"}:
            for metric in ("cpu_mean_cores", "ram_mean_mib", "ram_sampled_peak_mib", "sampled_cpu_ms_per_success"):
                row[f"{component}_{metric}"] = resource[metric]
            if resource["resource_flags"]:
                flags.append(f"{component}_{resource['resource_flags']}")
    row["successful_rps_per_allocated_cpu"] = (
        row["successful_rps"] / cpu if row["successful_rps"] is not None and cpu else None
    )
    failures_path = base / "token_failures.csv"
    row["timeout_count"] = None
    if failures_path.exists():
        with failures_path.open(newline="") as stream:
            error_rows = list(csv.DictReader(stream))
        row["timeout_count"] = sum(
            int(r.get("Occurrences", 0))
            for r in error_rows
            if re.search(r"timeout|timed out", r.get("Error", ""), re.IGNORECASE)
        )
    for sample in series:
        sample.update(trial_path=row["trial_path"], system=system, measurement_start=start, measurement_end=end)
    row["quality_flags"] = ";".join(sorted(set(map(str, flags))))
    return row, resource_rows, series


def comparability(trials):
    """Согласованность конфигурации внутри когорты; различия не маскируются pooling."""
    if trials.empty:
        return
    selected = trials[trials["include"]]
    common = [
        "users",
        "mode",
        "database_mode",
        "warmup_seconds",
        "configured_duration_seconds",
        "request_timeout",
        "generator",
        "signing_profile",
    ]
    for _, group in selected.groupby(["cohort", "role"], dropna=False):
        for col in common:
            if group[col].dropna().nunique() > 1:
                for i in group.index:
                    trials.loc[i, "quality_flags"] += f";cohort_mismatch_{col}"
    for _, group in selected.groupby(["cohort", "role", "system"], dropna=False):
        # A failed FastID run is retained as a rejected observation, but its
        # deliberately changed worker configuration must not invalidate clean
        # repeats made after that diagnostic.
        invalid_fastid_trial = group["quality_flags"].str.contains(
            "fastid_errors_rejected|fastid_workers_not_equal_cpu", na=False
        )
        comparable = group[~invalid_fastid_trial]
        for _, point in comparable.groupby("cpu", dropna=False):
            if point.loc[~point["images"].isin(["{}", "null"]), "images"].nunique() > 1:
                for i in point.index:
                    trials.loc[i, "quality_flags"] += ";image_mismatch"
            for col in ("tuning", "token_semantics", "cpu_affinity", "component_limits"):
                if point.loc[~point[col].isin(["{}", "null"]), col].nunique() > 1:
                    for i in point.index:
                        trials.loc[i, "quality_flags"] += f";configuration_mismatch_{col}"
    # Ошибки запросов остаются измерениями; любой quality flag исключает из основной сводки.
    trials["analysis_eligible"] = trials["include"] & trials["quality_flags"].eq("") & trials["successful_rps"].notna()


def summarize(trials):
    metrics = [
        "successful_rps",
        "total_rps",
        "p50_ms",
        "p95_ms",
        "p99_ms",
        "failure_count",
        "failure_rate",
        "timeout_count",
        "successful_rps_per_allocated_cpu",
        "iam_cpu_mean_cores",
        "backend_cpu_mean_cores",
        "iam_ram_mean_mib",
        "backend_ram_mean_mib",
        "iam_ram_sampled_peak_mib",
        "backend_ram_sampled_peak_mib",
        "iam_sampled_cpu_ms_per_success",
        "backend_sampled_cpu_ms_per_success",
    ]
    keys = ["cohort", "role", "system", "cpu", "users", "mode", "database_mode"]
    rows = []
    for group_key, group in trials[trials["analysis_eligible"]].groupby(keys, dropna=False):
        row = dict(zip(keys, group_key, strict=True))
        row.update(
            n=len(group),
            n_expected=3 if row["role"] == "main" else 1,
            percentile_semantics="межпрогонная медиана перцентилей; не pooled percentile",
        )
        for metric in metrics:
            values = pd.to_numeric(group.get(metric, pd.Series(dtype=float)), errors="coerce").dropna()
            row[f"{metric}_n"] = len(values)
            for stat in ("median", "min", "max"):
                row[f"{metric}_{stat}"] = getattr(values, stat)() if len(values) else None
            row[f"{metric}_iqr"] = values.quantile(0.75) - values.quantile(0.25) if len(values) else None
        rows.append(row)
    return pd.DataFrame(rows, columns=None if rows else [*keys, "n"])


def analyze(manifest_path, output, repo_root=None, *, plots=True):
    manifest_path, output = Path(manifest_path), Path(output)
    repo_root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[1]
    manifest = load_manifest(manifest_path, repo_root)
    output.mkdir(parents=True, exist_ok=True)
    rows, resources, series, coverage, provenance = [], [], [], [], []
    for entry in manifest["entries"]:
        session_path = repo_root / entry["session_path"]
        session = read_json(session_path / "session.json", {})
        status = read_json(session_path / "status.json", {})
        metadata = read_json(session_path / "trials.json", [])
        for info, directory, index in trial_directories(session_path, metadata, session):
            row, resource_rows, time_rows = read_trial(entry, session_path, session, status, info, directory, index)
            rows.append(row)
            resources.extend(resource_rows)
            series.extend(time_rows)
        if session_path.exists():
            for path in sorted(session_path.rglob("*")):
                if path.suffix in {".json", ".jsonl", ".csv"}:
                    provenance.append(
                        {
                            "path": str(path.relative_to(repo_root)),
                            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        }
                    )
    trials = pd.DataFrame(rows)
    if trials.empty:
        raise ValueError("Manifest не содержит сессий")
    comparability(trials)
    summary = summarize(trials)
    for _, group in trials.groupby(["cohort", "role", "system", "cpu", "users"], dropna=False):
        coverage.append(
            {k: group.iloc[0][k] for k in ("cohort", "role", "system", "cpu", "users")}
            | {
                "n_observed": len(group),
                "n_eligible": int(group["analysis_eligible"].sum()),
                "n_expected": 3 if group.iloc[0]["role"] == "main" else 1,
                "quality_flags": ";".join(sorted(set(group["quality_flags"]) - {""})),
                "exclusion_reasons": ";".join(sorted(set(group["exclusion_reason"].dropna()))),
            }
        )
    resources_df = (
        pd.DataFrame(resources)
        if resources
        else pd.DataFrame(
            columns=[
                "trial_path",
                "system",
                "cpu",
                "cohort",
                "role",
                "component",
                "cpu_mean_cores",
                "cpu_seconds",
                "ram_mean_mib",
                "ram_sampled_peak_mib",
                "resource_flags",
            ]
        )
    )
    coverage_df = pd.DataFrame(coverage)
    for name, frame in [
        ("trials", trials),
        ("summary", summary),
        ("resources", resources_df),
        ("coverage", coverage_df),
    ]:
        frame.to_csv(output / f"{name}.csv", index=False, na_rep="NA")
    pd.DataFrame(series).to_csv(output / "resource_timeseries.csv", index=False, na_rep="NA")
    pd.DataFrame(provenance, columns=["path", "sha256"]).to_csv(output / "provenance.csv", index=False)
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    (output / "METHOD.md").write_text(
        "# Семантика анализа\n\n"
        "Закрытая модель: observed successful RPS = CSV Requests/s * (requests - failures) / requests, "
        "согласно знаменателю Locust и runner. counts_per_phase_second = successes / длительность phase; "
        "rps_phase_discrepancy показывает разность оценок. "
        "Максимальная capacity не установлена. Ошибки сохраняются в знаменателе.\n\n"
        "Каждая точка — отдельный прогон; медиана, min/max и IQR описывают прогоны. "
        "p50/p95/p99 взяты из Locust каждого прогона и не являются pooled перцентилями. "
        "Token lifetime/expires_in в диапазоне 299..300 нормализованы к политике 300 секунд "
        "согласно допустимому округлению runner; остальные поля семантики сравниваются фактически. "
        "Ошибки и timeout входят в Locust latency; дедлайн цензурирует долгие операции. "
        "Индивидуальные latency отсутствуют: CDF и request-level boxplot не строятся.\n\n"
        "Docker MemUsage — working set MiB, не RSS. Backend включает все работающие компоненты, включая Mailpit; "
        "Authentik worker входит в IAM. Backend sampled peak вычислен после синхронного суммирования. "
        "CPU% / 100 = занятые ядра. Среднее и CPU-seconds: трапеции с интерполяцией границ; "
        "на краях удерживается ближайшее значение до 15 секунд. Разрывы свыше 15 секунд и невалидные "
        "samples внутри окна дают NA среднего и efficiency. "
        "p95 и peak дискретные и относятся только к samples внутри measured. "
        "CPU-ms/success — приближённая стоимость всей измеренной работы, включая неуспешные запросы.\n\n"
        "Все raw строки, исключённые сессии и quality flags сохраняются в trials.csv; "
        "summary.csv содержит только включённые прогоны без quality flags, отдельно по роли и когорте. "
        "CPU affinity и лимиты CPU/RAM каждого компонента сверяются before/after и между повторами "
        "одной точки system/CPU; ожидаемое изменение affinity между уровнями CPU допускается. "
        "По правилу исследования FastID main с ошибками measured либо ramp/warmup исключается с "
        "fastid_errors_rejected; ошибки Keycloak и Authentik остаются частью сравнения. "
        "Неизвестные данные обозначаются NA. Отсутствующий token_after отмечен информационно в method_limitations: "
        "warmup_requests/warmup_failures включают ramp, если так записал runner. "
        "preflight и before-trial проверка не доказывают неизменность операции к концу измерения. "
        "provenance.csv содержит SHA-256 исходных JSON/JSONL/CSV.\n"
    )
    if plots:
        from analyzer.study_plots import plot_study

        plot_study(trials, resources_df, series, repo_root, output)
    return trials, summary, resources_df, coverage_df
