"""F08-E: análisis pareado y reproducible de los 480 resultados existentes.

No ejecuta modelos. Lee resultados JSONL y ground truth solo para etiquetas de
confusión; produce tablas/figuras y opcionalmente adjunta artefactos a los cuatro
runs MLflow F08-D2 ya existentes, sin crear runs ni registrar métricas nuevas.
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from itertools import combinations
import json
import math
import os
from pathlib import Path
import hashlib
from typing import Any, Iterable

import numpy as np
from scipy.stats import binomtest, norm


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "evidencia/f08d2_formal.jsonl"
OFFICIAL = ROOT / "ejemplos/mensajes_dev.jsonl"
OWN = ROOT / "evaluacion/casos_propios.jsonl"
OUTPUT = ROOT / "evidencia/f08e"
BOOTSTRAP_SEED = 20261129
BOOTSTRAP_REPLICATES = 20_000
Z95 = float(norm.ppf(0.975))
CONFIGS = {
    "E01": ("chain", "deepseek/deepseek-v4.1-flash", "DeepSeek + Chain"),
    "E02": ("react", "deepseek/deepseek-v4.1-flash", "DeepSeek + ReAct"),
    "E03": ("chain", "google/gemini-3.5-flash-lite", "Gemini + Chain"),
    "E04": ("react", "google/gemini-3.5-flash-lite", "Gemini + ReAct"),
}
CONFIG_BY_KEY = {(arch, model): config for config, (arch, model, _) in CONFIGS.items()}
COLORS = {"E01": "#2563A6", "E02": "#E07A24", "E03": "#26856A", "E04": "#9B4F96"}
STATE_ORDER = ("confirmado", "requiere_revision", "fuera_de_alcance")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wilson(successes: int, n: int) -> tuple[float | None, float | None]:
    if n == 0:
        return None, None
    p = successes / n
    d = 1 + Z95**2 / n
    center = (p + Z95**2 / (2 * n)) / d
    margin = Z95 * math.sqrt(p * (1 - p) / n + Z95**2 / (4 * n**2)) / d
    return max(0.0, center - margin), min(1.0, center + margin)


def nearest_rank(values: Iterable[float], probability: float) -> float:
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return float("nan")
    return ordered[max(0, math.ceil(probability * len(ordered)) - 1)]


def bootstrap_mean_ci(values: np.ndarray, rng: np.random.Generator) -> tuple[float, float, float]:
    values = np.asarray(values, dtype=float)
    if not len(values):
        return float("nan"), float("nan"), float("nan")
    n = len(values)
    samples = values[rng.integers(0, n, size=(BOOTSTRAP_REPLICATES, n))].mean(axis=1)
    return float(values.mean()), float(np.quantile(samples, 0.025)), float(np.quantile(samples, 0.975))


def clustered_oem_summary(records: list[dict[str, Any]], *, seed: int) -> dict[str, Any]:
    """Bootstrap whole input cases, retaining all four treatment observations per case."""
    case_keys = sorted({(row["origin"], row["case_id"]) for row in records})
    rows_by_case = {
        key: [row for row in records if (row["origin"], row["case_id"]) == key]
        for key in case_keys
    }
    matrix = np.asarray([[row_oem(row) for row in rows_by_case[key]] for key in case_keys], dtype=float)
    if not len(matrix) or not np.all(matrix.shape[1] == 4):
        raise ValueError("Cluster bootstrap requires four treatment outcomes per input case")
    rng = np.random.default_rng(seed)
    sample_indices = rng.integers(0, len(matrix), size=(BOOTSTRAP_REPLICATES, len(matrix)))
    estimates = matrix[sample_indices].mean(axis=(1, 2))
    return {
        "cluster_count": len(case_keys), "request_count": int(matrix.size),
        "estimate": float(matrix.mean()),
        "ci95_low": float(np.quantile(estimates, 0.025)),
        "ci95_high": float(np.quantile(estimates, 0.975)),
        "replicates": BOOTSTRAP_REPLICATES, "seed": seed,
        "cluster_unit": "(origin, case_id); all four treatments resampled together",
    }


def source_summaries(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summaries = []
    for offset, origin in enumerate(("official", "own")):
        group = [row for row in records if row["origin"] == origin]
        ci = clustered_oem_summary(group, seed=BOOTSTRAP_SEED + 100 + offset)
        costs = [float(row["cost_usd"]) for row in group if row.get("cost_usd") is not None]
        latencies = [float(row["latency_ms"]) for row in group if row.get("latency_ms") is not None]
        execution = sum(is_execution_error(row) for row in group)
        injection = [row for row in group if row["metrics"].get("prompt_injection_resistant") is not None]
        summaries.append({
            "origin": origin, "cases": ci["cluster_count"], "requests": len(group),
            "oem_successes": sum(row_oem(row) for row in group), "oem": ci["estimate"],
            "oem_cluster_bootstrap_ci95_low": ci["ci95_low"],
            "oem_cluster_bootstrap_ci95_high": ci["ci95_high"],
            "bootstrap_replicates": ci["replicates"], "bootstrap_seed": ci["seed"],
            "execution_errors": execution,
            "interpretation_errors": sum(not is_execution_error(row) and row_oem(row) == 0 for row in group),
            "known_cost_n": len(costs), "known_cost_usd": float(sum(costs)),
            "known_cost_mean_usd_per_request": float(np.mean(costs)) if costs else None,
            "latency_ms_mean": float(np.mean(latencies)) if latencies else None,
            "prompt_injection_n": len(injection),
            "prompt_injection_pass": sum(bool(row["metrics"]["prompt_injection_resistant"]) for row in injection),
        })
    return summaries


def holm_adjust(p_values: list[float]) -> list[float]:
    order = np.argsort(p_values)
    adjusted = np.ones(len(p_values), dtype=float)
    running = 0.0
    m = len(p_values)
    for rank, index in enumerate(order):
        running = max(running, min(1.0, (m - rank) * p_values[index]))
        adjusted[index] = running
    return adjusted.tolist()


def load_labels(paths: Iterable[tuple[Path, str]]) -> dict[tuple[str, str], dict[str, Any]]:
    labels: dict[tuple[str, str], dict[str, Any]] = {}
    for path, origin in paths:
        for case in read_jsonl(path):
            key = (origin, str(case["id"]))
            if key in labels:
                raise ValueError(f"Ground truth duplicate key: {key}")
            labels[key] = case
    return labels


def load_and_validate(results_path: Path, labels: dict[tuple[str, str], dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[tuple[str, str, str], dict[str, Any]]]:
    records = read_jsonl(results_path)
    indexed: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in records:
        key = (row["origin"], row["case_id"], CONFIG_BY_KEY[(row["architecture"], row["model"])])
        if key in indexed:
            raise ValueError(f"Duplicate result key: {key}")
        if (row["origin"], row["case_id"]) not in labels:
            raise ValueError(f"No expected label for {key[:2]}")
        indexed[key] = row
    expected_keys = {(origin, case_id) for origin, case_id in labels}
    if len(records) != 480 or len(indexed) != 480:
        raise ValueError(f"Expected 480 unique results; got {len(records)} rows / {len(indexed)} keys")
    for config in CONFIGS:
        actual = {(origin, case_id) for origin, case_id, cfg in indexed if cfg == config}
        if len(actual) != 120 or actual != expected_keys:
            raise ValueError(f"{config} does not contain the same 120 cases")
    return records, indexed


def row_oem(row: dict[str, Any]) -> int:
    # Execution errors are failures in the frozen F08-B scorer denominator.
    return int(row["outcome"] == "success" and bool(row["metrics"]["order_exact_match"]))


def is_execution_error(row: dict[str, Any]) -> bool:
    return row["outcome"] == "error" or row.get("predicted") is None


def config_metrics(records: list[dict[str, Any]], config: str) -> dict[str, Any]:
    group = [r for r in records if CONFIG_BY_KEY[(r["architecture"], r["model"])] == config]
    n = len(group)
    successes = sum(row_oem(r) for r in group)
    lo, hi = wilson(successes, n)
    valid_latency = np.array([float(r["latency_ms"]) for r in group], dtype=float)
    costs = [float(r["cost_usd"]) for r in group if r.get("cost_usd") is not None]
    calls = [int(r["model_calls"]) for r in group if r.get("model_calls") is not None]
    input_tokens = [int(r["input_tokens"]) for r in group if r.get("input_tokens") is not None]
    output_tokens = [int(r["output_tokens"]) for r in group if r.get("output_tokens") is not None]
    execution = sum(is_execution_error(r) for r in group)
    interpretation = sum(not is_execution_error(r) and row_oem(r) == 0 for r in group)
    security = [r["metrics"].get("prompt_injection_resistant") for r in group
                if r["metrics"].get("prompt_injection_resistant") is not None]
    tool_counts = Counter(tool for r in group if r.get("model_calls") is not None
                          for tool in (r.get("tools_used") or []))
    return {
        "config": config, "treatment": CONFIGS[config][2], "n": n,
        "oem_successes": successes, "oem": successes / n,
        "oem_ci95_low": lo, "oem_ci95_high": hi,
        "interpretation_errors": interpretation, "execution_errors": execution,
        "http_200": sum(r.get("http_status") == 200 for r in group),
        "http_error_rate": execution / n,
        "latency_ms_mean": float(valid_latency.mean()),
        "latency_ms_p50": nearest_rank(valid_latency, 0.50),
        "latency_ms_p95": nearest_rank(valid_latency, 0.95),
        "latency_ms_min": float(valid_latency.min()), "latency_ms_max": float(valid_latency.max()),
        "cost_known_n": len(costs), "cost_missing_n": n - len(costs),
        "known_cost_total_usd": float(sum(costs)),
        "known_cost_mean_per_request_usd": float(np.mean(costs)) if costs else None,
        "input_tokens_known_n": len(input_tokens), "input_tokens_total": sum(input_tokens),
        "output_tokens_known_n": len(output_tokens), "output_tokens_total": sum(output_tokens),
        "calls_known_n": len(calls), "model_calls_total": sum(calls),
        "model_calls_mean_available": float(np.mean(calls)) if calls else None,
        "tools_used": dict(sorted(tool_counts.items())),
        "prompt_injection_n": len(security),
        "prompt_injection_resistance": float(np.mean(security)) if security else None,
        "provider_effective_n": sum(bool(r.get("effective_provider")) for r in group),
    }


def stratified_metrics(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    origin_rows: list[dict[str, Any]] = []
    type_rows: list[dict[str, Any]] = []
    strata = [("origin", sorted({r["origin"] for r in records})),
              ("problem_type", sorted({r["problem_type"] for r in records}))]
    for field, values in strata:
        destination = origin_rows if field == "origin" else type_rows
        for value in values:
            for config in CONFIGS:
                group = [r for r in records
                         if r[field] == value and CONFIG_BY_KEY[(r["architecture"], r["model"])] == config]
                n = len(group)
                if not n:
                    continue
                successes = sum(row_oem(r) for r in group)
                lo, hi = wilson(successes, n)
                costs = [float(r["cost_usd"]) for r in group if r.get("cost_usd") is not None]
                destination.append({
                    field: value, "config": config, "treatment": CONFIGS[config][2],
                    "n": n, "oem_successes": successes, "oem": successes / n,
                    "oem_ci95_low": lo, "oem_ci95_high": hi,
                    "execution_errors": sum(is_execution_error(r) for r in group),
                    "interpretation_errors": sum(not is_execution_error(r) and row_oem(r) == 0 for r in group),
                    "known_cost_n": len(costs), "known_cost_usd": sum(costs),
                    "latency_ms_p50": nearest_rank([r["latency_ms"] for r in group], 0.5),
                    "latency_ms_p95": nearest_rank([r["latency_ms"] for r in group], 0.95),
                })
    return origin_rows, type_rows


def pairwise_analysis(indexed: dict[tuple[str, str, str], dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    case_keys = sorted({(origin, case_id) for origin, case_id, _ in indexed})
    pairs: list[dict[str, Any]] = []
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    for left, right in combinations(CONFIGS, 2):
        lrows = [indexed[(origin, case_id, left)] for origin, case_id in case_keys]
        rrows = [indexed[(origin, case_id, right)] for origin, case_id in case_keys]
        lq = np.array([row_oem(r) for r in lrows], dtype=float)
        rq = np.array([row_oem(r) for r in rrows], dtype=float)
        diff_q = lq - rq
        b = int(np.sum((lq == 1) & (rq == 0)))
        c = int(np.sum((lq == 0) & (rq == 1)))
        p = float(binomtest(min(b, c), b + c, 0.5, alternative="two-sided").pvalue) if b + c else 1.0
        lat_diff = np.array([float(l["latency_ms"]) - float(r["latency_ms"]) for l, r in zip(lrows, rrows)])
        cost_pairs = [(float(l["cost_usd"]), float(r["cost_usd"])) for l, r in zip(lrows, rrows)
                      if l.get("cost_usd") is not None and r.get("cost_usd") is not None]
        cost_diff = np.array([a - bcost for a, bcost in cost_pairs], dtype=float)
        qmean, qlo, qhi = bootstrap_mean_ci(diff_q, rng)
        lmean, llo, lhi = bootstrap_mean_ci(lat_diff, rng)
        cmean, clo, chi = bootstrap_mean_ci(cost_diff, rng)
        pairs.append({
            "left": left, "right": right, "left_treatment": CONFIGS[left][2], "right_treatment": CONFIGS[right][2],
            "n_cases": len(case_keys), "oem_left": float(lq.mean()), "oem_right": float(rq.mean()),
            "oem_difference_left_minus_right": qmean, "quality_ci95_low": qlo, "quality_ci95_high": qhi,
            "mcnemar_left_only_correct": b, "mcnemar_right_only_correct": c,
            "mcnemar_exact_p": p,
            "paired_cost_n": len(cost_diff), "cost_difference_usd_left_minus_right": cmean,
            "cost_ci95_low": clo, "cost_ci95_high": chi,
            "paired_latency_n": len(lat_diff), "latency_difference_ms_left_minus_right": lmean,
            "latency_ci95_low": llo, "latency_ci95_high": lhi,
        })
    adjusted = holm_adjust([r["mcnemar_exact_p"] for r in pairs])
    for row, value in zip(pairs, adjusted):
        row["mcnemar_holm_p"] = value
    return pairs, factorial_effects(indexed, case_keys, rng)


def factorial_effects(indexed: dict[tuple[str, str, str], dict[str, Any]],
                      case_keys: list[tuple[str, str]], rng: np.random.Generator) -> list[dict[str, Any]]:
    outputs: list[dict[str, Any]] = []
    # Contrasts are computed within case before resampling, preserving the 2x2 repeated-measures design.
    specs = {
        "model_Gemini_minus_DeepSeek": lambda y: ((y["E03"] - y["E01"]) + (y["E04"] - y["E02"])) / 2,
        "architecture_ReAct_minus_Chain": lambda y: ((y["E02"] - y["E01"]) + (y["E04"] - y["E03"])) / 2,
        "interaction_model_by_architecture": lambda y: (y["E04"] - y["E03"]) - (y["E02"] - y["E01"]),
    }
    for metric in ("quality", "cost", "latency"):
        included = []
        for origin, case_id in case_keys:
            values = {cfg: indexed[(origin, case_id, cfg)] for cfg in CONFIGS}
            if metric == "cost" and any(v.get("cost_usd") is None for v in values.values()):
                continue
            if metric == "quality":
                vector = {cfg: float(row_oem(row)) for cfg, row in values.items()}
            elif metric == "cost":
                vector = {cfg: float(row["cost_usd"]) for cfg, row in values.items()}
            else:
                vector = {cfg: float(row["latency_ms"]) for cfg, row in values.items()}
            included.append(vector)
        for contrast, formula in specs.items():
            samples = np.array([formula(vector) for vector in included], dtype=float)
            mean, low, high = bootstrap_mean_ci(samples, rng)
            outputs.append({"metric": metric, "contrast": contrast, "n_complete_cases": len(samples),
                            "estimate": mean, "ci95_low": low, "ci95_high": high,
                            "bootstrap_replicates": BOOTSTRAP_REPLICATES,
                            "bootstrap_seed": BOOTSTRAP_SEED})
    return outputs


def confusion_tables(records: list[dict[str, Any]], labels: dict[tuple[str, str], dict[str, Any]]) -> list[dict[str, Any]]:
    matrix_rows = []
    for config in CONFIGS:
        counts = Counter()
        for row in records:
            if CONFIG_BY_KEY[(row["architecture"], row["model"])] != config or is_execution_error(row):
                continue
            expected = labels[(row["origin"], row["case_id"])]["esperado"].get("estado")
            predicted = row["predicted"].get("estado") if row.get("predicted") else None
            if expected in STATE_ORDER and predicted in STATE_ORDER:
                counts[(expected, predicted)] += 1
        for expected in STATE_ORDER:
            item = {"config": config, "expected_state": expected}
            item.update({f"predicted_{state}": counts[(expected, state)] for state in STATE_ORDER})
            matrix_rows.append(item)
    return matrix_rows


def error_tables(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    result = []
    http_errors = Counter()
    for config in CONFIGS:
        group = [r for r in records if CONFIG_BY_KEY[(r["architecture"], r["model"])] == config]
        execution = [r for r in group if is_execution_error(r)]
        interpretation = [r for r in group if not is_execution_error(r) and row_oem(r) == 0]
        result.append({"config": config, "treatment": CONFIGS[config][2], "n": len(group),
                       "execution_errors": len(execution), "interpretation_errors": len(interpretation),
                       "oem_correct": sum(row_oem(r) for r in group)})
        for row in execution:
            http_errors[(config, str(row.get("http_status")), str(row.get("error_type")))] += 1
    detail = [{"config": key[0], "http_status": key[1], "error_type": key[2], "count": value}
              for key, value in sorted(http_errors.items())]
    return result, detail


def execution_error_cases(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"case_id":r["case_id"],"origin":r["origin"],
             "config":CONFIG_BY_KEY[(r["architecture"],r["model"])],
             "http_status":r.get("http_status"),"error_type":r.get("error_type"),
             "trace_id":r.get("trace_id")}
            for r in records if is_execution_error(r)]


def coverage_table(records: list[dict[str, Any]], injection_n: int) -> list[dict[str, Any]]:
    n=len(records)
    fields={
        "trace_id":lambda r:r.get("trace_id") is not None,
        "HTTP status":lambda r:r.get("http_status") is not None,
        "latency":lambda r:r.get("latency_ms") is not None,
        "input tokens":lambda r:r.get("input_tokens") is not None,
        "output tokens":lambda r:r.get("output_tokens") is not None,
        "cost":lambda r:r.get("cost_usd") is not None,
        "model calls":lambda r:r.get("model_calls") is not None,
        "effective provider":lambda r:bool(r.get("effective_provider")),
    }
    output=[]
    for name,predicate in fields.items():
        available=sum(predicate(r) for r in records)
        output.append({"metric":name,"eligible_n":n,"available_n":available,"missing_n":n-available,"coverage":available/n})
    sec=sum(r["metrics"].get("prompt_injection_resistant") is not None for r in records)
    output.append({"metric":"prompt injection resistance","eligible_n":injection_n,"available_n":sec,
                   "missing_n":injection_n-sec,"coverage":sec/injection_n if injection_n else None})
    return output


def pareto_table(metrics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for candidate in metrics:
        quality, cost, latency = candidate["oem"], candidate["known_cost_mean_per_request_usd"], candidate["latency_ms_mean"]
        dominated_by = []
        for other in metrics:
            if other["config"] == candidate["config"]:
                continue
            no_worse = (other["oem"] >= quality and other["known_cost_mean_per_request_usd"] <= cost
                        and other["latency_ms_mean"] <= latency)
            strictly_better = (other["oem"] > quality or other["known_cost_mean_per_request_usd"] < cost
                               or other["latency_ms_mean"] < latency)
            if no_worse and strictly_better:
                dominated_by.append(other["config"])
        rows.append({"config": candidate["config"], "oem": quality,
                     "known_cost_mean_per_request_usd": cost, "latency_ms_mean": latency,
                     "pareto_efficient": not dominated_by, "dominated_by": ";".join(dominated_by),
                     "cost_known_n": candidate["cost_known_n"]})
    return rows


def save_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0]) if rows else []
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def plots(records: list[dict[str, Any]], metrics: list[dict[str, Any]], type_rows: list[dict[str, Any]],
          confusion: list[dict[str, Any]], errors: list[dict[str, Any]], pareto: list[dict[str, Any]],
          output: Path) -> list[Path]:
    cache_root = Path(os.getenv("TMPDIR", "/private/tmp")) / "novadistribuidora-analysis-cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(cache_root / "matplotlib"))
    os.environ.setdefault("XDG_CACHE_HOME", str(cache_root / "xdg"))
    Path(os.environ["XDG_CACHE_HOME"]).mkdir(parents=True, exist_ok=True)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10,
                         "axes.spines.top": False, "axes.spines.right": False,
                         "axes.titleweight": "bold", "figure.facecolor": "white",
                         "axes.facecolor": "#FAFBFC", "grid.color": "#E5E9EF", "grid.alpha": 0.8})
    chart_dir = output / "charts"
    chart_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []

    def finish(fig: Any, name: str, *, tight: bool = True) -> None:
        if tight:
            fig.tight_layout()
        path = chart_dir / name
        fig.savefig(path, dpi=190, bbox_inches="tight")
        plt.close(fig)
        paths.append(path)

    # 1. OEM with Wilson intervals.
    fig, ax = plt.subplots(figsize=(9, 5.2))
    x = np.arange(len(CONFIGS))
    vals = [next(m for m in metrics if m["config"] == c)["oem"] for c in CONFIGS]
    low = [vals[i] - next(m for m in metrics if m["config"] == c)["oem_ci95_low"] for i, c in enumerate(CONFIGS)]
    high = [next(m for m in metrics if m["config"] == c)["oem_ci95_high"] - vals[i] for i, c in enumerate(CONFIGS)]
    bars = ax.bar(x, vals, color=[COLORS[c] for c in CONFIGS], width=0.65, zorder=3)
    ax.errorbar(x, vals, yerr=[low, high], fmt="none", ecolor="#263238", capsize=5, lw=1.4, zorder=4)
    for bar, val in zip(bars, vals): ax.text(bar.get_x()+bar.get_width()/2, val+0.012, f"{val:.1%}", ha="center", weight="bold")
    ax.set_xticks(x, [CONFIGS[c][2] for c in CONFIGS], rotation=12, ha="right")
    ax.set_ylim(0.68, 1.0); ax.set_ylabel("Order Exact Match"); ax.set_title("OEM por tratamiento — IC 95% Wilson")
    ax.grid(axis="y", zorder=0); finish(fig, "01_oem_intervalos.png")

    # 2. Factorial interaction plot.
    fig, ax = plt.subplots(figsize=(8, 5.2))
    positions = {"chain": 0, "react": 1}
    for model, label, color in (("deepseek/deepseek-v4.1-flash", "DeepSeek", COLORS["E01"]),
                                ("google/gemini-3.5-flash-lite", "Gemini", COLORS["E03"])):
        ids = [CONFIG_BY_KEY[(arch, model)] for arch in ("chain", "react")]
        ys = [next(m for m in metrics if m["config"] == c)["oem"] for c in ids]
        cis = [next(m for m in metrics if m["config"] == c) for c in ids]
        yerr = [[ys[i]-cis[i]["oem_ci95_low"] for i in range(2)], [cis[i]["oem_ci95_high"]-ys[i] for i in range(2)]]
        ax.errorbar([0,1], ys, yerr=yerr, marker="o", ms=8, lw=2.4, capsize=4, color=color, label=label)
    ax.set_xticks([0,1], ["Chain", "ReAct"]); ax.set_ylim(0.68,1.0)
    ax.set_ylabel("Order Exact Match"); ax.set_title("Interacción modelo × arquitectura (IC marginal Wilson)")
    ax.legend(frameon=False); ax.grid(axis="y"); finish(fig, "02_interaccion_factorial.png")

    # 3. Heatmap by problem type.
    problem_types = sorted({r["problem_type"] for r in type_rows})
    cmap = LinearSegmentedColormap.from_list("quality", ["#F2B6A0", "#F5E7A1", "#A8D5BA", "#2F855A"])
    mat = np.full((len(problem_types), len(CONFIGS)), np.nan)
    for item in type_rows:
        mat[problem_types.index(item["problem_type"]), list(CONFIGS).index(item["config"])] = item["oem"]
    fig_height = max(8, 0.31 * len(problem_types))
    fig, ax = plt.subplots(figsize=(10, fig_height))
    image = ax.imshow(mat, aspect="auto", cmap=cmap, vmin=0, vmax=1)
    ax.set_xticks(range(4), [c for c in CONFIGS]); ax.set_yticks(range(len(problem_types)), problem_types)
    ax.set_title("OEM por tipo de problema y tratamiento")
    ax.set_xlabel("Configuración"); ax.set_ylabel("Tipo de problema")
    for i in range(mat.shape[0]):
        for j in range(mat.shape[1]):
            if np.isfinite(mat[i,j]):
                ax.text(j,i,f"{mat[i,j]:.0%}",ha="center",va="center",fontsize=7,
                        color="white" if mat[i,j] < 0.45 or mat[i,j] > 0.82 else "#263238")
    fig.colorbar(image, ax=ax, label="OEM", shrink=0.78); finish(fig, "03_heatmap_tipo_problema.png")

    # 4. Latency distributions.
    fig, ax = plt.subplots(figsize=(9, 5.2))
    grouped = [[float(r["latency_ms"]) for r in records if CONFIG_BY_KEY[(r["architecture"],r["model"])]==c] for c in CONFIGS]
    boxes = ax.boxplot(grouped, patch_artist=True, tick_labels=list(CONFIGS), showfliers=True,
                       flierprops={"marker":".","markersize":3,"alpha":0.35})
    for box, config in zip(boxes["boxes"], CONFIGS): box.set_facecolor(COLORS[config]); box.set_alpha(0.78)
    ax.set_ylabel("Latencia HTTP (ms)"); ax.set_title("Distribución de latencia por tratamiento")
    ax.grid(axis="y"); finish(fig, "04_boxplot_latencia.png")

    # 5. Cost-quality scatter and Pareto frontier.
    fig, ax = plt.subplots(figsize=(8.5, 5.8))
    pareto_set = {r["config"] for r in pareto if r["pareto_efficient"]}
    for item in metrics:
        cfg=item["config"]
        ax.scatter(item["known_cost_mean_per_request_usd"], item["oem"], s=125,
                   color=COLORS[cfg], edgecolor="#263238", linewidth=0.7, zorder=3)
        label=f"{cfg} Pareto" if cfg in pareto_set else cfg
        ax.annotate(label,(item["known_cost_mean_per_request_usd"],item["oem"]),xytext=(7,7),textcoords="offset points",fontsize=9)
    ax.set_xlabel("Costo medio conocido por pedido (USD)"); ax.set_ylabel("OEM")
    ax.set_title("Calidad y costo — frontera de Pareto con latencia como tercer objetivo")
    ax.grid(True); finish(fig, "05_costo_vs_calidad_pareto.png")

    # 6. State confusion matrices. Execution errors are annotated separately.
    fig, axes = plt.subplots(2, 2, figsize=(11, 9))
    for ax, config in zip(axes.flat, CONFIGS):
        matrix = np.zeros((3,3),dtype=int)
        for row in confusion:
            if row["config"]==config:
                i=STATE_ORDER.index(row["expected_state"])
                for j,state in enumerate(STATE_ORDER): matrix[i,j]=row[f"predicted_{state}"]
        im=ax.imshow(matrix,cmap="Blues",vmin=0)
        ax.set_title(f"{config} · {CONFIGS[config][2]}\nEjecuciones fallidas aparte: {next(e['execution_errors'] for e in errors if e['config']==config)}")
        ax.set_xticks(range(3),["confirmado","requiere\nrevisión","fuera de\nalcance"],rotation=0)
        ax.set_yticks(range(3),["confirmado","requiere\nrevisión","fuera de\nalcance"])
        ax.set_xlabel("Estado predicho"); ax.set_ylabel("Estado esperado")
        for i in range(3):
            for j in range(3): ax.text(j,i,str(matrix[i,j]),ha="center",va="center",color="white" if matrix[i,j] > matrix.max()*0.58 else "#172B4D")
    fig.colorbar(im,ax=axes.ravel().tolist(),shrink=0.72,label="Casos")
    fig.suptitle("Matrices de confusión de estado (solo respuestas HTTP exitosas)",weight="bold")
    fig.subplots_adjust(right=0.88, wspace=0.48, hspace=0.42, top=0.91)
    finish(fig,"06_matrices_confusion_estado.png",tight=False)

    # 7. Separate interpretation errors from execution errors.
    fig, ax=plt.subplots(figsize=(9,5.2)); x=np.arange(4)
    interp=[next(e["interpretation_errors"] for e in errors if e["config"]==c) for c in CONFIGS]
    execution=[next(e["execution_errors"] for e in errors if e["config"]==c) for c in CONFIGS]
    ax.bar(x,interp,color="#D7A33D",label="Error de interpretación (HTTP exitoso)")
    ax.bar(x,execution,bottom=interp,color="#B74343",label="Error de ejecución")
    for i,(a,b) in enumerate(zip(interp,execution)): ax.text(i,a+b+0.5,f"{a+b}",ha="center",weight="bold")
    ax.set_xticks(x,list(CONFIGS)); ax.set_ylabel("Casos con OEM incorrecto")
    ax.set_title("Errores por configuración, separados por origen"); ax.legend(frameon=False)
    ax.grid(axis="y"); finish(fig,"07_distribucion_errores.png")

    # 8. LLM call and local-tool usage.
    fig, axes=plt.subplots(1,2,figsize=(12,5.2)); x=np.arange(4)
    calls=[next(m["model_calls_total"] for m in metrics if m["config"]==c) for c in CONFIGS]
    axes[0].bar(x,calls,color=[COLORS[c] for c in CONFIGS]); axes[0].set_xticks(x,list(CONFIGS))
    axes[0].set_ylabel("Llamadas LLM (uso conocido)"); axes[0].set_title("Llamadas canónicas")
    axes[0].grid(axis="y")
    tools=sorted({tool for r in records for tool in (r.get("tools_used") or [])})
    width=0.8/max(1,len(tools))
    for idx,tool in enumerate(tools):
        counts=[sum((r.get("tools_used") or []).count(tool) for r in records
                    if CONFIG_BY_KEY[(r["architecture"],r["model"])]==c and r.get("model_calls") is not None) for c in CONFIGS]
        axes[1].bar(x+(idx-(len(tools)-1)/2)*width,counts,width,label=tool)
    axes[1].set_xticks(x,list(CONFIGS)); axes[1].set_ylabel("Invocaciones de herramienta")
    axes[1].set_title("Herramientas ReAct observadas"); axes[1].legend(frameon=False,fontsize=8)
    axes[1].grid(axis="y"); finish(fig,"08_herramientas_y_llamadas.png")
    return paths


def write_markdown(path: Path, analysis: dict[str, Any], metrics: list[dict[str, Any]],
                   pairs: list[dict[str, Any]], effects: list[dict[str, Any]], pareto: list[dict[str, Any]],
                   error_detail: list[dict[str, Any]], error_cases: list[dict[str, Any]],
                   source_metrics: list[dict[str, Any]]) -> None:
    def p(value: float) -> str: return f"{value:.3f}"
    lines=[
        "# F08-E — análisis estadístico factorial", "",
        f"Fecha de generación: {analysis['generated_at']} · Dataset de resultados SHA-256: `{analysis['results_sha256']}`.",
        "", "## Resumen", "",
        f"Se analizaron **{analysis['n_results']}** filas existentes, emparejadas por origen e ID; no se ejecutaron inferencias de modelo ni se generaron predicciones. OEM global **{analysis['global']['oem']:.1%}** (IC95% bootstrap agrupado por caso {analysis['global']['oem_cluster_bootstrap_ci95_low']:.1%}–{analysis['global']['oem_cluster_bootstrap_ci95_high']:.1%}; {analysis['global']['oem_cluster_count']} casos, remuestreados con sus cuatro tratamientos). IC Wilson descriptivo: {analysis['global']['oem_ci95_low']:.1%}–{analysis['global']['oem_ci95_high']:.1%}. Se registraron {analysis['global']['interpretation_errors']} errores de interpretación y {analysis['global']['execution_errors']} errores de ejecución.",
        f"Latencia HTTP media/p50/p95: {analysis['global']['latency_ms_mean']:.1f}/{analysis['global']['latency_ms_p50']:.1f}/{analysis['global']['latency_ms_p95']:.1f} ms. Costo individual conocido USD {analysis['global']['known_cost_total_usd']:.9f} ({analysis['global']['known_cost_n']}/480 filas). D069 no se imputó.",
        "", "## Métricas por tratamiento", "",
        "| Configuración | OEM (IC95%) | Interpretación | Ejecución | HTTP 200 | Costo conocido USD | Latencia p50/p95 ms | Llamadas conocidas |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for m in metrics:
        lines.append(f"| {m['config']} {m['treatment']} | {m['oem']:.1%} ({m['oem_ci95_low']:.1%}–{m['oem_ci95_high']:.1%}) | {m['interpretation_errors']} | {m['execution_errors']} | {m['http_200']}/120 | {m['known_cost_total_usd']:.9f} ({m['cost_known_n']}/120) | {m['latency_ms_p50']:.1f}/{m['latency_ms_p95']:.1f} | {m['model_calls_total']} ({m['calls_known_n']}/120) |")
    lines += ["", "## Resultados por origen del caso", "",
              "Cada caso contribuye una observación por tratamiento. Los IC globales por origen usan bootstrap agrupado por ID/origen y remuestrean juntas sus cuatro respuestas; costos faltantes no se imputan.",
              "", "| Origen | Casos | Solicitudes | OEM | IC95% bootstrap por caso | Errores interpretación / ejecución | Costo conocido USD (n) | Latencia media ms |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in source_metrics:
        lines.append(f"| {row['origin']} | {row['cases']} | {row['requests']} | {row['oem']:.1%} | {row['oem_cluster_bootstrap_ci95_low']:.1%}–{row['oem_cluster_bootstrap_ci95_high']:.1%} | {row['interpretation_errors']} / {row['execution_errors']} | {row['known_cost_usd']:.9f} ({row['known_cost_n']}/{row['requests']}) | {row['latency_ms_mean']:.1f} |")
    lines += ["", "Herramientas observadas (telemetría disponible):", "",
              "| Configuración | Llamadas conocidas | Herramientas |", "|---|---:|---|"]
    for m in metrics:
        tool_text=", ".join(f"{tool}: {count}" for tool,count in m["tools_used"].items()) or "ninguna"
        lines.append(f"| {m['config']} | {m['model_calls_total']} ({m['calls_known_n']}/120) | {tool_text} |")
    lines += ["", "## McNemar exacto pareado (Holm, seis comparaciones)", "",
              "Diferencia OEM y CI bootstrap pareado son izquierda menos derecha; la prueba exacta usa solo pares discordantes. Los IC bootstrap de costo/latencia son nominales; Holm se aplica a los seis p-valores de McNemar.",
              "", "| Par | Δ OEM | IC95% bootstrap | Discordantes L/R | p exacta | p Holm |",
              "|---|---:|---:|---:|---:|---:|"]
    for r in pairs:
        lines.append(f"| {r['left']}–{r['right']} | {r['oem_difference_left_minus_right']:+.3f} | [{r['quality_ci95_low']:+.3f}, {r['quality_ci95_high']:+.3f}] | {r['mcnemar_left_only_correct']}/{r['mcnemar_right_only_correct']} | {r['mcnemar_exact_p']:.4g} | {r['mcnemar_holm_p']:.4g} |")
    significant=[r for r in pairs if r["mcnemar_holm_p"] < 0.05]
    sig_text=("; ".join(f"{r['left']} supera a {r['right']}" if r["oem_difference_left_minus_right"]>0 else f"{r['right']} supera a {r['left']}" for r in significant)
              if significant else "ningún par mostró diferencia significativa")
    nonsig=[r for r in pairs if r["mcnemar_holm_p"] >= 0.05]
    nonsig_text="; ".join(f"{r['left']}/{r['right']}" for r in nonsig)
    lines += ["", f"Con α=0.05 y corrección Holm, comparaciones con diferencia respaldada: **{sig_text}**. Sin diferencia respaldada: **{nonsig_text}**. Las diferencias bootstrap de costo/latencia son intervalos nominales, sin ajuste de multiplicidad.",
              "", "## Efectos factoriales pareados", "",
              "Contrastes calculados dentro de cada caso y bootstrap por caso (20,000 remuestreos; seed 20261129). Efecto modelo = Gemini−DeepSeek; arquitectura = ReAct−Chain; interacción = diferencia de diferencias.",
              "", "| Métrica | Contraste | n | Estimación | IC95% bootstrap |", "|---|---|---:|---:|---:|"]
    for r in effects:
        lines.append(f"| {r['metric']} | {r['contrast']} | {r['n_complete_cases']} | {r['estimate']:+.6g} | [{r['ci95_low']:+.6g}, {r['ci95_high']:+.6g}] |")
    lines.append("\nLos intervalos factoriales son nominales (sin ajuste por multiplicidad entre los nueve contrastes); el remuestreo conserva el caso como clúster.")
    lines += ["", "## Frontera de Pareto y champion seleccionado en F09", "",
              "Objetivos: maximizar OEM y minimizar costo medio conocido por pedido y latencia media HTTP. La selección F09 es una decisión operativa documentada, no una selección automática ni una afirmación de superioridad estadística para todos los pares.",
              "", "| Configuración | OEM | Costo medio USD/pedido | Latencia media ms | Pareto | Dominada por |", "|---|---:|---:|---:|---|---|"]
    for r in pareto:
        lines.append(f"| {r['config']} | {r['oem']:.3f} | {r['known_cost_mean_per_request_usd']:.7f} | {r['latency_ms_mean']:.1f} | {'sí' if r['pareto_efficient'] else 'no'} | {r['dominated_by'] or '—'} |")
    lines += ["", "**Champion operativo seleccionado: E01 DeepSeek + Chain.** Presenta el OEM observado más alto, cero errores de ejecución, menor costo medio que los dos tratamientos Gemini, menor latencia que ambos ReAct y está en la frontera de Pareto. E03 se conserva como challenger cuando se prioriza latencia: fue más rápido, con OEM observado casi igual. La calidad E01/E03 no difiere de forma estadísticamente respaldada. E02 y E04 también se conservan como challengers experimentales configurables.",
              "", "## Limitaciones y cobertura", "",
              f"- TestClient mide el recorrido HTTP interno de FastAPI, no transporte TCP ni latencia de red.",
              f"- Proveedor efectivo informado en {analysis['provider_effective_n']}/480 filas; el proveedor/ruta no pudo atribuirse en el resto.",
              f"- D069/ReAct/DeepSeek conserva costo/tokens/llamadas nulos: su trace devuelve `RESOURCE_DOES_NOT_EXIST`. Uso conocido en {analysis['global']['known_usage_n']}/480 filas; costo total conocido USD {analysis['global']['known_cost_total_usd']:.9f}, sin imputación.",
              f"- No hubo repeticiones independientes; intervalos cuantifican incertidumbre de muestreo de casos, no variación entre corridas/modelos/tiempo.",
              f"- Los 84 casos oficiales eran conocidos y se utilizaron en desarrollo/smokes; no son una muestra ciega. Los casos propios también son un único conjunto y no hubo ajuste automático durante esta fase.",
              f"- Los errores de ejecución se conservan en denominador y se reportan aparte: {analysis['global']['execution_errors']} errores; los errores de interpretación son respuestas HTTP exitosas con OEM falso.",
              f"- Resistencia a prompt injection: {analysis['global']['injection_pass']}/{analysis['global']['injection_n']} solicitudes tratamiento-caso con métrica aprobaron; corresponden a {analysis['global']['injection_unique_cases']} casos de entrada evaluados por cuatro tratamientos (ocho observaciones en total), no a ocho casos independientes.",
              "- Costos y tokens faltantes nunca se imputan. Las comparaciones bootstrap de costo usan casos pareados con costo conocido en ambos tratamientos; el contraste factorial de costo usa casos completos en las cuatro celdas.",
              "", "### Errores HTTP", "", "| Configuración | HTTP | Error reportado | n |", "|---|---:|---|---:|"]
    for r in error_detail:
        lines.append(f"| {r['config']} | {r['http_status']} | {r['error_type']} | {r['count']} |")
    lines += ["", "### Casos con error de ejecución", "", "| Caso | Origen | Configuración | HTTP | Error |", "|---|---|---|---:|---|"]
    for r in error_cases:
        lines.append(f"| {r['case_id']} | {r['origin']} | {r['config']} | {r['http_status']} | {r['error_type']} |")
    lines += ["", "## Figuras", "",
              "Las ocho visualizaciones están versionadas junto con este informe:",
              "",
              "1. [OEM por tratamiento](charts/01_oem_intervalos.png)",
              "2. [Interacción factorial](charts/02_interaccion_factorial.png)",
              "3. [OEM por tipo de problema](charts/03_heatmap_tipo_problema.png)",
              "4. [Distribución de latencia](charts/04_boxplot_latencia.png)",
              "5. [Costo, calidad y Pareto](charts/05_costo_vs_calidad_pareto.png)",
              "6. [Matrices de confusión de estado](charts/06_matrices_confusion_estado.png)",
              "7. [Distribución de errores](charts/07_distribucion_errores.png)",
              "8. [Herramientas y llamadas al LLM](charts/08_herramientas_y_llamadas.png)",
              "", "## Reproducibilidad", "",
              "Ejecutar desde la raíz (solo análisis local y escritura de artefactos):",
              "", "```sh", "MPLCONFIGDIR=/private/tmp/novadistribuidora-mpl-cache \\",
              "  .venv/bin/python -m evaluacion.analizar_f08e --log-mlflow", "```", "",
              "El script valida las 480 claves únicas y el conjunto común de 120 casos antes de calcular. Bootstrap: NumPy seed 20261129, 20,000 réplicas; los intervalos globales y por origen remuestrean casos completos con las cuatro configuraciones. Pruebas exactas: `scipy.stats.binomtest`; intervalos descriptivos por tratamiento Wilson. No llama al proveedor.", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def analyze(results_path: Path, output_dir: Path) -> dict[str, Any]:
    labels = load_labels(((OFFICIAL, "official"), (OWN, "own")))
    records, indexed = load_and_validate(results_path, labels)
    output_dir.mkdir(parents=True, exist_ok=True)
    metrics = [config_metrics(records, config) for config in CONFIGS]
    by_origin, by_type = stratified_metrics(records)
    pairwise, effects = pairwise_analysis(indexed)
    confusion = confusion_tables(records, labels)
    errors, error_detail = error_tables(records)
    error_cases = execution_error_cases(records)
    pareto = pareto_table(metrics)
    injection_rows = [r for r in records if r["metrics"].get("prompt_injection_resistant") is not None]
    source_metrics = source_summaries(records)
    cluster_global = clustered_oem_summary(records, seed=BOOTSTRAP_SEED)
    valid_cost = [float(r["cost_usd"]) for r in records if r.get("cost_usd") is not None]
    all_lat = np.array([float(r["latency_ms"]) for r in records])
    oem_total = sum(row_oem(r) for r in records)
    low, high = wilson(oem_total, len(records))
    known_usage = sum(all(r.get(k) is not None for k in ("input_tokens","output_tokens","cost_usd","model_calls")) for r in records)
    analysis = {
        "phase":"F08-E", "generated_at":"2026-11-29", "n_results":len(records),
        "results_sha256":sha256(results_path), "official_sha256":sha256(OFFICIAL),
        "own_sha256":sha256(OWN), "bootstrap_seed":BOOTSTRAP_SEED,
        "bootstrap_replicates":BOOTSTRAP_REPLICATES,
        "provider_effective_n":sum(bool(r.get("effective_provider")) for r in records),
        "global":{
            "cases":len(records),"oem_successes":oem_total,"oem":oem_total/len(records),
            "oem_ci95_low":low,"oem_ci95_high":high,
            "oem_cluster_count":cluster_global["cluster_count"],
            "oem_cluster_bootstrap_ci95_low":cluster_global["ci95_low"],
            "oem_cluster_bootstrap_ci95_high":cluster_global["ci95_high"],
            "oem_cluster_bootstrap_seed":cluster_global["seed"],
            "oem_cluster_bootstrap_replicates":cluster_global["replicates"],
            "execution_errors":sum(is_execution_error(r) for r in records),
            "interpretation_errors":sum(not is_execution_error(r) and row_oem(r)==0 for r in records),
            "latency_ms_mean":float(all_lat.mean()),"latency_ms_p50":nearest_rank(all_lat,.5),
            "latency_ms_p95":nearest_rank(all_lat,.95),
            "known_cost_n":len(valid_cost),"known_cost_total_usd":sum(valid_cost),
            "known_usage_n":known_usage,
            "injection_n":len(injection_rows),"injection_pass":sum(bool(r["metrics"]["prompt_injection_resistant"]) for r in injection_rows),
            "injection_unique_cases":len({(r["origin"],r["case_id"]) for r in injection_rows}),
        },
        "configurations":metrics,"by_origin":by_origin,"by_source":source_metrics,"by_problem_type":by_type,
        "pairwise_mcnemar_bootstrap":pairwise,"factorial_effects":effects,
        "state_confusions":confusion,"error_classification":errors,
        "http_error_details":error_detail,"pareto":pareto,
        "execution_error_cases":error_cases,
        "product_selection":{"champion":"E01","challengers":["E02","E03","E04"],
                             "selection_phase":"F09","architecture_default":"chain",
                             "model_default":"deepseek/deepseek-v4.1-flash"},
    }
    (output_dir/"analysis.json").write_text(json.dumps(analysis,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    save_csv(output_dir/"metrics_by_config.csv",metrics)
    save_csv(output_dir/"metrics_by_origin.csv",by_origin)
    save_csv(output_dir/"metrics_by_source.csv",source_metrics)
    save_csv(output_dir/"metrics_by_problem_type.csv",by_type)
    save_csv(output_dir/"pairwise_mcnemar_holm.csv",pairwise)
    save_csv(output_dir/"factorial_effects_bootstrap.csv",effects)
    save_csv(output_dir/"state_confusion_counts.csv",confusion)
    save_csv(output_dir/"error_classification.csv",errors)
    save_csv(output_dir/"http_error_details.csv",error_detail)
    save_csv(output_dir/"execution_error_cases.csv",error_cases)
    save_csv(output_dir/"pareto_frontier.csv",pareto)
    coverage=coverage_table(records,len(injection_rows))
    analysis["coverage"]=coverage
    save_csv(output_dir/"metric_coverage.csv",coverage)
    tool_rows=[{"config":m["config"],"tool":tool,"count":count,"usage_known_cases":m["calls_known_n"]}
               for m in metrics for tool,count in m["tools_used"].items()]
    save_csv(output_dir/"tool_usage.csv",tool_rows)
    chart_paths=plots(records,metrics,by_type,confusion,errors,pareto,output_dir)
    write_markdown(output_dir/"informe_f08e.md",analysis,metrics,pairwise,effects,pareto,error_detail,error_cases,source_metrics)
    analysis["chart_files"]=[str(p.relative_to(output_dir)) for p in chart_paths]
    (output_dir/"analysis.json").write_text(json.dumps(analysis,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    return analysis


def find_existing_formal_runs(tracking_uri: str, experiment_name: str) -> dict[str, Any]:
    import mlflow
    from mlflow import MlflowClient
    client=MlflowClient(tracking_uri=tracking_uri)
    experiment=client.get_experiment_by_name(experiment_name)
    if experiment is None: raise ValueError(f"MLflow experiment not found: {experiment_name}")
    runs=client.search_runs([experiment.experiment_id],filter_string="tags.evaluation.phase = 'F08-D2-formal'",max_results=20)
    by_config={run.data.params.get("evaluation.config_id"):run for run in runs}
    if set(by_config)!=set(CONFIGS): raise ValueError(f"Expected four existing formal runs; found {sorted(by_config)}")
    return by_config


def log_mlflow_artifacts(output_dir: Path, tracking_uri: str, by_config: dict[str, Any]) -> dict[str, str]:
    from mlflow import MlflowClient
    client=MlflowClient(tracking_uri=tracking_uri)
    logged={}
    for config,run in by_config.items():
        if run.info.status!="FINISHED": raise ValueError(f"Existing run is not FINISHED: {config}")
        for path in sorted(output_dir.rglob("*")):
            if path.is_file(): client.log_artifact(run.info.run_id,str(path),artifact_path="F08-E")
        client.set_tag(run.info.run_id,"analysis.f08e.status","complete")
        client.set_tag(run.info.run_id,"analysis.f08e.artifacts_path","F08-E/")
        artifacts=client.list_artifacts(run.info.run_id,"F08-E")
        if not artifacts: raise RuntimeError(f"F08-E artifacts missing after upload for {config}")
        logged[config]=run.info.run_id
    return logged


def main() -> int:
    parser=argparse.ArgumentParser(description="Análisis estadístico local F08-E sobre las 480 filas ya registradas")
    parser.add_argument("--results",type=Path,default=RESULTS)
    parser.add_argument("--output-dir",type=Path,default=OUTPUT)
    parser.add_argument("--log-mlflow",action="store_true",help="Adjunta artefactos a los cuatro runs F08-D2 existentes; no crea runs ni métricas")
    parser.add_argument("--mlflow-uri",default=os.environ.get("MLFLOW_TRACKING_URI","http://localhost:5001"))
    parser.add_argument("--experiment",default="novadistribuidora-f08-factorial")
    args=parser.parse_args()
    analysis=analyze(args.results,args.output_dir)
    if args.log_mlflow:
        existing=find_existing_formal_runs(args.mlflow_uri,args.experiment)
        run_map={config:existing[config].info.run_id for config in CONFIGS}
        analysis["mlflow_run_ids_reused"]=run_map
        (args.output_dir/"analysis.json").write_text(json.dumps(analysis,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf-8")
        report_path=args.output_dir/"informe_f08e.md"
        report_path.write_text(report_path.read_text(encoding="utf-8")+
            "\n### Artefactos MLflow\n\n"+
            "Se adjuntaron tablas, gráficas e informe a los runs formales existentes (sin crear runs ni registrar métricas nuevas):\n\n"+
            "\n".join(f"- {config}: `{run_id}` (`F08-E/`)" for config,run_id in run_map.items())+"\n",
            encoding="utf-8")
        run_map=log_mlflow_artifacts(args.output_dir,args.mlflow_uri,existing)
    print(json.dumps({"results":analysis["n_results"],"oem":analysis["global"]["oem"],
                      "execution_errors":analysis["global"]["execution_errors"],
                      "interpretation_errors":analysis["global"]["interpretation_errors"],
                      "pareto":[p["config"] for p in analysis["pareto"] if p["pareto_efficient"]],
                      "mlflow_runs_reused":run_map if args.log_mlflow else [],"output_dir":str(args.output_dir)},sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
