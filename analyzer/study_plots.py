# ruff: noqa: RUF001, PLR0913
"""Графики наблюдений и межпрогонного разброса без реконструкции latency."""

from __future__ import annotations

import csv
import hashlib

import matplotlib as mpl

mpl.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

COLORS = {"fastid": "#2064ad", "keycloak": "#d46b17", "authentik": "#39844a"}


def save(fig, output, name):
    fig.tight_layout()
    fig.savefig(output / f"{name}.png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def scenario_groups(trials):
    return list(trials.groupby(["cohort", "role", "users", "mode", "database_mode"], dropna=False))


def plot_metric(trials, output, metric, ylabel, name):
    groups = scenario_groups(trials)
    fig, axes = plt.subplots(max(1, len(groups)), 1, figsize=(9, max(4, 3.8 * len(groups))), squeeze=False)
    for ax, (scenario, frame) in zip(axes[:, 0], groups, strict=True):
        for (system, image), group in frame.groupby(["system", "images"], dropna=False):
            color = COLORS.get(system, "#666666")
            digest = hashlib.sha256(str(image).encode()).hexdigest()[:6]
            label = system if group["role"].eq("main").all() else f"{system} [{digest}]"
            med_x, med_y = [], []
            for cpu, points in group.groupby("cpu", dropna=False):
                values = pd.to_numeric(points.get(metric, pd.Series(index=points.index, dtype=float)), errors="coerce")
                offsets = np.linspace(-0.055, 0.055, len(points)) if len(points) > 1 else [0]
                for offset, (index, row) in zip(offsets, points.iterrows(), strict=True):
                    if pd.notna(values.loc[index]) and pd.notna(cpu):
                        eligible = bool(row["analysis_eligible"])
                        ax.scatter(
                            cpu + offset,
                            values.loc[index],
                            marker="o" if eligible else "x",
                            s=36,
                            color=color,
                            alpha=0.7,
                            zorder=3,
                        )
                valid = values[points["analysis_eligible"]].dropna()
                if len(valid) and pd.notna(cpu):
                    median = valid.median()
                    ax.errorbar(
                        cpu,
                        median,
                        yerr=[[median - valid.min()], [valid.max() - median]],
                        fmt="s",
                        capsize=5,
                        color=color,
                        markersize=5,
                    )
                    med_x.append(cpu)
                    med_y.append(median)
                    ax.annotate(
                        f"n={len(valid)}", (cpu, valid.max()), xytext=(3, 5), textcoords="offset points", fontsize=8
                    )
            if med_x:
                ax.plot(med_x, med_y, color=color, linewidth=1, label=label)
            else:
                ax.plot([], [], color=color, marker="x", label=label + " (только флаги/NA)")
        ax.set(title=f"{scenario[2]} клиентов · {scenario[3]} · PostgreSQL {scenario[4]}", xlabel="Выделенная квота CPU IAM, ядра", ylabel=ylabel)
        ax.grid(alpha=0.2)
        ax.legend(fontsize=8)
    fig.suptitle("Точки — повторы; квадрат — медиана; диапазон — min/max; × — исключённый")
    save(fig, output, name)


def plot_components(trials, resources, output, metric, ylabel, name):
    if resources.empty:
        return
    merged = resources.merge(
        trials[["trial_path", "analysis_eligible", "users", "mode", "database_mode", "images"]],
        on="trial_path",
        how="left",
    )
    components = sorted(set(resources["component"]) - {"loadgen"})
    fig, axes = plt.subplots(max(1, len(components)), 1, figsize=(10, max(4, 3 * len(components))), squeeze=False)
    for ax, component in zip(axes[:, 0], components, strict=True):
        frame = merged[merged["component"] == component]
        for key, group in frame.groupby(
            ["cohort", "role", "system", "users", "mode", "database_mode", "images"], dropna=False
        ):
            xs, ys = [], []
            for cpu, point in group.groupby("cpu"):
                values = pd.to_numeric(point[metric], errors="coerce")
                valid = values[point["analysis_eligible"]].dropna()
                offsets = np.linspace(-0.05, 0.05, len(point)) if len(point) > 1 else [0]
                for offset, value, eligible in zip(offsets, values, point["analysis_eligible"], strict=True):
                    if pd.notna(value):
                        ax.scatter(
                            cpu + offset,
                            value,
                            color=COLORS.get(key[2], "gray"),
                            marker="o" if eligible else "x",
                            alpha=0.65,
                        )
                if len(valid):
                    med = valid.median()
                    ax.errorbar(
                        cpu,
                        med,
                        yerr=[[med - valid.min()], [valid.max() - med]],
                        color=COLORS.get(key[2], "gray"),
                        fmt="s",
                        capsize=4,
                    )
                    xs.append(cpu)
                    ys.append(med)
            ax.plot(xs, ys, label="/".join(map(str, key[:6])), color=COLORS.get(key[2], "gray"))
        ax.set(title=component, xlabel="Квота CPU IAM, ядра", ylabel=ylabel)
        ax.grid(alpha=0.2)
        ax.legend(fontsize=7)
    save(fig, output, name)


def history_rows(path):
    if not path.exists():
        return []
    with path.open(newline="") as stream:
        return [r for r in csv.DictReader(stream) if r.get("Name") == "Aggregated"]


def plot_time_series(trials, series, repo_root, output):
    frame = pd.DataFrame(series)
    for _, trial in trials.iterrows():
        start, end = trial["measurement_start"], trial["measurement_end"]
        if pd.isna(start) or pd.isna(end):
            continue
        trial_dir = repo_root / trial["trial_path"]
        rows = [
            r for r in history_rows(trial_dir / "including_warmup_stats_history.csv") if float(r["Timestamp"]) < start
        ]
        rows += history_rows(trial_dir / "token_stats_history.csv")
        history = pd.DataFrame(rows)
        fig, axes = plt.subplots(4, 1, figsize=(11, 10), sharex=True)
        if not history.empty:
            history = history.drop_duplicates("Timestamp", keep="last").sort_values("Timestamp")
            times = pd.to_numeric(history["Timestamp"], errors="coerce") - start
            rps = pd.to_numeric(history["Requests/s"], errors="coerce")
            failures = pd.to_numeric(history["Failures/s"], errors="coerce")
            axes[0].plot(times, rps - failures, label="Locust recent successful RPS (скользящее окно)")
            for metric in ("50%", "95%", "99%"):
                if metric in history:
                    axes[1].plot(times, pd.to_numeric(history[metric], errors="coerce"), label=metric)
        if not frame.empty:
            selected = frame[frame["trial_path"] == trial["trial_path"]]
            for component in ("iam", "backend", "loadgen"):
                data = selected[selected["component"] == component].sort_values("timestamp")
                if len(data):
                    axes[2].plot(data["timestamp"] - start, data["cpu_cores"], label=component)
                    if component != "loadgen":
                        axes[3].plot(data["timestamp"] - start, data["ram_mib"], label=component)
        for ax, ylabel in zip(axes, ("RPS", "Latency, ms", "CPU, ядра", "Working set, MiB"), strict=True):
            ax.axvline(0, color="black", linestyle="--")
            ax.axvline(end - start, color="black", linestyle="--")
            ax.axvspan(0, end - start, color="#77bb88", alpha=0.1, label="measured")
            ax.set_ylabel(ylabel)
            ax.grid(alpha=0.2)
            ax.legend(fontsize=7, loc="upper left")
        axes[-1].set_xlabel("Секунды от начала measured; слева — ramp/warmup")
        fig.suptitle(f"{trial['trial_path']}\n{trial['quality_flags'] or 'без quality flags'}", fontsize=9)
        digest = hashlib.sha256(trial["trial_path"].encode()).hexdigest()[:10]
        save(fig, output, f"timeseries_{digest}")


def plot_throughput_latency(trials, output):
    groups = scenario_groups(trials)
    fig, axes = plt.subplots(max(1, len(groups)), 1, figsize=(9, max(4, 3.8 * len(groups))), squeeze=False)
    for ax, (scenario, frame) in zip(axes[:, 0], groups, strict=True):
        for system, group in frame.groupby("system"):
            for row in group.itertuples():
                if pd.notna(row.successful_rps) and pd.notna(row.p95_ms):
                    ax.scatter(
                        row.successful_rps,
                        row.p95_ms,
                        color=COLORS.get(system, "gray"),
                        marker="o" if row.analysis_eligible else "x",
                        alpha=0.7,
                    )
                    ax.annotate(
                        f"CPU{row.cpu}/r{row.repeat}",
                        (row.successful_rps, row.p95_ms),
                        xytext=(3, 3),
                        textcoords="offset points",
                        fontsize=6,
                    )
            ax.scatter([], [], color=COLORS.get(system, "gray"), label=system)
        ax.set(
            title=" / ".join(map(str, scenario)), xlabel="Наблюдаемые successful requests/s", ylabel="p95 прогона, ms"
        )
        ax.grid(alpha=0.2)
        ax.legend(fontsize=8)
    save(fig, output, "throughput_latency")


def plot_study(trials, resources, series, repo_root, output):
    # Report figures contain the benchmark comparison; diagnostic cohorts stay in the audit CSV.
    trials = trials[trials["role"].eq("main")].copy()
    paths = set(trials["trial_path"])
    resources = resources[resources["trial_path"].isin(paths)].copy()
    series = [sample for sample in series if sample["trial_path"] in paths]
    for metric, ylabel, name in (
        ("successful_rps", "Наблюдаемые successful requests/s", "throughput"),
        ("p50_ms", "p50 прогона, ms", "latency_p50"),
        ("p95_ms", "p95 прогона, ms", "latency_p95"),
        ("p99_ms", "p99 прогона, ms", "latency_p99"),
        ("failure_rate", "Доля неуспешных запросов", "errors"),
        ("failure_count", "Неуспешные запросы", "error_counts"),
        ("timeout_count", "Timeout (только классифицированные Locust errors)", "timeouts"),
        ("successful_rps_per_allocated_cpu", "Successful RPS / выделенное ядро IAM", "efficiency_allocated"),
        ("backend_sampled_cpu_ms_per_success", "Backend sampled CPU-ms / success", "efficiency_consumed"),
        ("iam_ram_mean_mib", "IAM mean working set, MiB", "ram_iam"),
        ("backend_ram_mean_mib", "Backend mean working set, MiB", "ram_backend"),
        ("iam_cpu_mean_cores", "IAM mean CPU, ядра", "cpu_iam"),
        ("backend_cpu_mean_cores", "Backend mean CPU, ядра", "cpu_backend"),
    ):
        plot_metric(trials, output, metric, ylabel, name)
    for metric, ylabel, name in (
        ("cpu_mean_cores", "Mean CPU, ядра", "cpu_components"),
        ("ram_mean_mib", "Mean working set, MiB", "ram_components"),
        ("ram_sampled_peak_mib", "Sampled peak working set, MiB", "ram_sampled_peaks"),
    ):
        plot_components(trials, resources, output, metric, ylabel, name)
    plot_throughput_latency(trials, output)
    plot_time_series(trials, series, repo_root, output)
    fig, ax = plt.subplots(figsize=(11, max(3, 0.45 * len(trials))))
    values = trials["analysis_eligible"].astype(int).to_numpy()[:, None]
    ax.imshow(values, aspect="auto", vmin=0, vmax=1, cmap="RdYlGn")
    ax.set_yticks(
        range(len(trials)),
        [f"{r.system}/CPU{r.cpu}/r{r.repeat}: {r.quality_flags or 'OK'}" for r in trials.itertuples()],
        fontsize=7,
    )
    ax.set_xticks([0], ["Пригодность для основной сводки; n=3 ожидается"])
    save(fig, output, "coverage")
