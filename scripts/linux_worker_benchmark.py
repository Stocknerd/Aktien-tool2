#!/usr/bin/env python3
"""Isolated Linux Gunicorn & update-job benchmark (AP2 / S40-AT2-RUN05).

Runs inside a cgroup-limited Linux container (never against live production).
Generates an identical synthetic 5,095-row CSV (4,541 EQUITY_ACTIVE + 554 special cases)
in /tmp and measures cold/warm memory, /proc/<pid>/smaps_rollup (RSS/PSS/SwapPss),
cgroup memory.peak & oom events, CPU, p50/p95/p99 across 1/5/10/40 concurrent requests,
1/2/3 Gunicorn workers with --preload on/off (2 repetitions), and parallel/separate
synthetic update job with LKG integrity verification.
"""

from __future__ import annotations

import concurrent.futures
import csv
import hashlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


TOTAL_ROWS = 5095
ACTIVE_ROWS = 4541
SPECIAL_ROWS = TOTAL_ROWS - ACTIVE_ROWS  # 554

ENDPOINTS = [
    "/",
    "/api/search-all?q=SYN00",
    "/api/screener",
    "/api/v1/public/instrument/SYN0001",
    "/health/data",
]


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return round(sorted_vals[int(k)], 2)
    return round(sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f), 2)


def generate_synthetic_csv(dest: Path) -> str:
    """Create deterministic 5,095-row synthetic stock_data.csv and return SHA256."""
    headers = [
        "Symbol", "Security", "GICS Sector", "valid_yahoo_ticker", "resolved_name",
        "resolved_exchange", "resolved_score", "SourceIndex", "Sektor", "Währung",
        "Region", "Branche", "Vortagesschlusskurs", "Dividendenrendite", "Ausschüttungsquote",
        "KGV", "Forward PE", "KBV", "KUV", "PEG-Ratio", "EV/EBITDA", "EBIT",
        "Bruttomarge", "Operative Marge", "Nettomarge", "Marktkapitalisierung",
        "Free Cashflow", "Free Cashflow Yield", "Operativer Cashflow",
        "Eigenkapitalrendite", "Return on Assets", "ROIC", "Umsatzwachstum 3J (erwartet)",
        "Analyst Mean Target", "Analyst High Target", "Analyst Low Target",
        "Current Price", "Recommendation Key", "Number of Analysts",
        "Ex-Dividenden-Datum", "Dividenden-Frequenz", "Dividenden-Betrag",
        "Abfragedatum", "Datenquelle", "Datenqualität", "Fehlende_Kennzahlen",
    ]
    sectors = ["Technology", "Healthcare", "Financials", "Industrials", "Energy"]
    regions = ["US", "DE", "GB", "JP", "CH"]
    with dest.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for i in range(1, TOTAL_ROWS + 1):
            sym = f"SYN{i:04d}"
            sec = sectors[i % len(sectors)]
            reg = regions[i % len(regions)]
            is_special = i > ACTIVE_ROWS
            price = "" if is_special else f"{50.0 + (i % 300):.2f}"
            pe = "" if is_special else f"{12.0 + (i % 25):.2f}"
            src_idx = "SYN_SPECIAL" if is_special else "SP500"
            w.writerow([
                sym, f"Synthetic Corp {i}", sec, sym, f"Synthetic Corp {i}",
                "NMS", "1000.0", src_idx, sec, "USD", reg, sec,
                price, "1.50", "0.30", pe, pe, "2.5", "3.1", "1.4", "11.0",
                "1000000000", "0.45", "0.22", "0.18", "50000000000",
                "2000000000", "0.04", "3000000000", "0.18", "0.09", "0.14",
                "0.08", "120", "150", "90", price, "buy", "12",
                "2026-08-10", "Quarterly", "0.50", "2026-12-23",
                "SYNTHETIC_FIXTURE", "0.95" if not is_special else "0.50",
                "0" if not is_special else "5",
            ])
    return hashlib.sha256(dest.read_bytes()).hexdigest()


def read_cgroup_stats() -> Dict[str, Any]:
    """Read cgroup v2 (or v1 fallback) memory peak, current, and OOM events."""
    stats: Dict[str, Any] = {"cgroup_version": None, "memory_current_mb": None, "memory_peak_mb": None, "oom": 0, "oom_kill": 0}
    cg2_cur = Path("/sys/fs/cgroup/memory.current")
    if cg2_cur.exists():
        stats["cgroup_version"] = 2
        try:
            stats["memory_current_mb"] = round(int(cg2_cur.read_text().strip()) / (1024 * 1024), 2)
        except Exception:
            pass
        cg2_peak = Path("/sys/fs/cgroup/memory.peak")
        if cg2_peak.exists():
            try:
                stats["memory_peak_mb"] = round(int(cg2_peak.read_text().strip()) / (1024 * 1024), 2)
            except Exception:
                pass
        cg2_ev = Path("/sys/fs/cgroup/memory.events")
        if cg2_ev.exists():
            try:
                for line in cg2_ev.read_text().splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[0] in ("oom", "oom_kill"):
                        stats[parts[0]] = int(parts[1])
            except Exception:
                pass
        return stats

    cg1_cur = Path("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    if cg1_cur.exists():
        stats["cgroup_version"] = 1
        try:
            stats["memory_current_mb"] = round(int(cg1_cur.read_text().strip()) / (1024 * 1024), 2)
            stats["memory_peak_mb"] = round(int(Path("/sys/fs/cgroup/memory/memory.max_usage_in_bytes").read_text().strip()) / (1024 * 1024), 2)
        except Exception:
            pass
    return stats


def read_proc_tree_memory(master_pid: int) -> Dict[str, Any]:
    """Sum RSS, PSS, Shared_Clean, Private_Dirty, SwapPss from /proc/<pid>/smaps_rollup for master + workers."""
    pids: List[int] = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        pid = int(p.name)
        if pid == master_pid:
            pids.append(pid)
            continue
        try:
            stat_txt = (p / "stat").read_text()
            rparen = stat_txt.rfind(")")
            ppid = int(stat_txt[rparen + 2 :].split()[1])
            if ppid == master_pid:
                pids.append(pid)
        except Exception:
            continue

    totals = {"rss_mb": 0.0, "pss_mb": 0.0, "shared_clean_mb": 0.0, "private_dirty_mb": 0.0, "swap_pss_mb": 0.0, "cpu_ticks": 0}
    per_pid: List[Dict[str, Any]] = []
    for pid in sorted(pids):
        rollup = Path(f"/proc/{pid}/smaps_rollup")
        rec: Dict[str, Any] = {"pid": pid, "role": "master" if pid == master_pid else "worker"}
        if rollup.exists():
            try:
                for line in rollup.read_text().splitlines():
                    for key, out_key in (
                        ("Rss:", "rss_mb"),
                        ("Pss:", "pss_mb"),
                        ("Shared_Clean:", "shared_clean_mb"),
                        ("Private_Dirty:", "private_dirty_mb"),
                        ("SwapPss:", "swap_pss_mb"),
                    ):
                        if line.startswith(key):
                            kb = int(line.split()[1])
                            mb = round(kb / 1024.0, 2)
                            rec[out_key] = mb
                            totals[out_key] = round(totals[out_key] + mb, 2)
            except Exception:
                pass
        try:
            st = Path(f"/proc/{pid}/stat").read_text()
            fields = st[st.rfind(")") + 2 :].split()
            ticks = int(fields[11]) + int(fields[12])  # utime + stime
            rec["cpu_ticks"] = ticks
            totals["cpu_ticks"] += ticks
        except Exception:
            pass
        per_pid.append(rec)

    return {"process_count": len(pids), "totals": totals, "processes": per_pid}


def wait_for_health(url: str, proc: Optional[subprocess.Popen] = None, timeout_s: float = 45.0) -> Tuple[bool, float]:
    t0 = time.perf_counter()
    deadline = t0 + timeout_s
    while time.perf_counter() < deadline:
        if proc is not None and proc.poll() is not None:
            return False, round((time.perf_counter() - t0) * 1000.0, 2)
        try:
            with urllib.request.urlopen(url, timeout=3.0) as resp:
                if resp.status in (200, 207):
                    return True, round((time.perf_counter() - t0) * 1000.0, 2)
        except Exception:
            time.sleep(0.1)
    return False, round((time.perf_counter() - t0) * 1000.0, 2)


def run_load_batch(base_url: str, concurrency: int, total_requests: int) -> Dict[str, Any]:
    latencies: List[float] = []
    errors = 0

    def _one(idx: int) -> Tuple[bool, float]:
        ep = ENDPOINTS[idx % len(ENDPOINTS)]
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(f"{base_url}{ep}", timeout=15.0) as resp:
                _ = resp.read()
                ok = 200 <= resp.status < 400
                return ok, (time.perf_counter() - t0) * 1000.0
        except Exception:
            return False, (time.perf_counter() - t0) * 1000.0

    t_batch0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        for ok, lat in pool.map(_one, range(total_requests)):
            latencies.append(lat)
            if not ok:
                errors += 1
    dur_s = max(0.001, time.perf_counter() - t_batch0)
    latencies.sort()
    return {
        "concurrency": concurrency,
        "requests": total_requests,
        "errors": errors,
        "rps": round(total_requests / dur_s, 2),
        "p50_ms": _percentile(latencies, 50),
        "p95_ms": _percentile(latencies, 95),
        "p99_ms": _percentile(latencies, 99),
        "max_ms": round(latencies[-1], 2) if latencies else 0.0,
    }


def run_synthetic_update_job(work_dir: Path) -> Dict[str, Any]:
    """Run synthetic LKG-safe update job (5,095 rows) and verify SHA256 atomic integrity."""
    src_csv = work_dir / "stock_data.csv"
    stage_csv = work_dir / "stock_data.stage.csv"
    lkg_csv = work_dir / "stock_data.lkg.csv"
    t0 = time.perf_counter()
    shutil.copy2(src_csv, lkg_csv)
    expected_sha = hashlib.sha256(src_csv.read_bytes()).hexdigest()

    # Simulate validation + atomic replace of 5,095 rows
    rows = 0
    with src_csv.open("r", encoding="utf-8", newline="") as fin, stage_csv.open("w", encoding="utf-8", newline="") as fout:
        reader = csv.reader(fin)
        writer = csv.writer(fout)
        for row in reader:
            writer.writerow(row)
            rows += 1
    os.replace(stage_csv, lkg_csv)
    actual_sha = hashlib.sha256(lkg_csv.read_bytes()).hexdigest()
    dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "rows_processed": rows - 1,
        "duration_ms": dur_ms,
        "lkg_sha_match": expected_sha == actual_sha,
        "sha256": actual_sha,
        "cgroup": read_cgroup_stats(),
    }


def _worker_pids(master_pid: int) -> List[int]:
    pids: List[int] = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        pid = int(p.name)
        if pid == master_pid:
            continue
        try:
            stat_txt = (p / "stat").read_text()
            rparen = stat_txt.rfind(")")
            ppid = int(stat_txt[rparen + 2 :].split()[1])
            if ppid == master_pid:
                pids.append(pid)
        except Exception:
            continue
    return sorted(pids)


def run_recycling_test(app_dir: Path, port: int, workers: int, preload: bool) -> Dict[str, Any]:
    """Verify --max-requests worker recycling rotates worker PIDs cleanly with 0 HTTP errors."""
    cmd = [
        sys.executable, "-m", "gunicorn",
        "--workers", str(workers),
        "--max-requests", "30",
        "--max-requests-jitter", "5",
        "--timeout", "120",
        "--bind", f"127.0.0.1:{port}",
        "app:app",
    ]
    if preload:
        cmd.insert(-1, "--preload")
    env = os.environ.copy()
    env.setdefault("SECRET_KEY", "bench-secret-key")
    env.setdefault("INTERNAL_HEALTH_TOKEN", "bench-health-token")
    env["RIGHTS_ENFORCEMENT_MODE"] = "strict"
    proc = subprocess.Popen(cmd, cwd=str(app_dir), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    base_url = f"http://127.0.0.1:{port}"
    try:
        healthy, _ = wait_for_health(f"{base_url}/health/data", proc=proc, timeout_s=45.0)
        if not healthy:
            return {"status": "FAILED_START", "cgroup": read_cgroup_stats()}
        before_pids = _worker_pids(proc.pid)
        before_mem = read_proc_tree_memory(proc.pid)["totals"]
        batch = run_load_batch(base_url, concurrency=max(2, workers), total_requests=80)
        time.sleep(0.5)
        after_pids = _worker_pids(proc.pid)
        after_mem = read_proc_tree_memory(proc.pid)["totals"]
        rotated = set(before_pids) != set(after_pids) and len(after_pids) == workers
        return {
            "status": "OK" if (batch["errors"] == 0 and rotated) else "WARN",
            "before_pids": before_pids,
            "after_pids": after_pids,
            "pids_rotated": rotated,
            "load": batch,
            "before_pss_mb": before_mem.get("pss_mb"),
            "after_pss_mb": after_mem.get("pss_mb"),
            "cgroup": read_cgroup_stats(),
        }
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def run_fault_recovery_test(app_dir: Path, port: int, workers: int, preload: bool) -> Dict[str, Any]:
    """Kill one Gunicorn worker via SIGKILL and verify master respawns and /health/data recovers."""
    cmd = [
        sys.executable, "-m", "gunicorn",
        "--workers", str(workers),
        "--max-requests", "1000",
        "--max-requests-jitter", "100",
        "--timeout", "120",
        "--bind", f"127.0.0.1:{port}",
        "app:app",
    ]
    if preload:
        cmd.insert(-1, "--preload")
    env = os.environ.copy()
    env.setdefault("SECRET_KEY", "bench-secret-key")
    env.setdefault("INTERNAL_HEALTH_TOKEN", "bench-health-token")
    env["RIGHTS_ENFORCEMENT_MODE"] = "strict"
    proc = subprocess.Popen(cmd, cwd=str(app_dir), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    base_url = f"http://127.0.0.1:{port}"
    try:
        healthy, _ = wait_for_health(f"{base_url}/health/data", proc=proc, timeout_s=45.0)
        if not healthy:
            return {"status": "FAILED_START", "cgroup": read_cgroup_stats()}
        before_pids = _worker_pids(proc.pid)
        victim_pid = before_pids[0]
        os.kill(victim_pid, signal.SIGKILL)
        recovered, rec_ms = wait_for_health(f"{base_url}/health/data", proc=proc, timeout_s=20.0)
        time.sleep(0.5)
        after_pids = _worker_pids(proc.pid)
        post_batch = run_load_batch(base_url, concurrency=2, total_requests=10)
        return {
            "status": "OK" if (recovered and post_batch["errors"] == 0 and len(after_pids) == workers and victim_pid not in after_pids) else "FAIL",
            "killed_pid": victim_pid,
            "before_pids": before_pids,
            "after_pids": after_pids,
            "recovery_ms": rec_ms,
            "post_recovery_errors": post_batch["errors"],
            "cgroup": read_cgroup_stats(),
        }
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def bench_profile(app_dir: Path, port: int, workers: int, preload: bool, rep: int, run_parallel_upd: bool = False) -> Dict[str, Any]:
    cmd = [
        sys.executable, "-m", "gunicorn",
        "--workers", str(workers),
        "--max-requests", "1000",
        "--max-requests-jitter", "100",
        "--timeout", "120",
        "--bind", f"127.0.0.1:{port}",
        "app:app",
    ]
    if preload:
        cmd.insert(-1, "--preload")

    env = os.environ.copy()
    env.setdefault("SECRET_KEY", "bench-secret-key")
    env.setdefault("INTERNAL_HEALTH_TOKEN", "bench-health-token")
    env["RIGHTS_ENFORCEMENT_MODE"] = "strict"

    proc = subprocess.Popen(cmd, cwd=str(app_dir), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    base_url = f"http://127.0.0.1:{port}"
    try:
        healthy, cold_ms = wait_for_health(f"{base_url}/health/data", proc=proc, timeout_s=45.0)
        if not healthy or proc.poll() is not None:
            err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
            return {
                "workers": workers, "preload": preload, "repetition": rep,
                "status": "FAILED_START", "cold_start_ms": cold_ms,
                "cgroup": read_cgroup_stats(), "stderr_tail": err[-600:],
            }

        cold_mem = read_proc_tree_memory(proc.pid)
        cold_cg = read_cgroup_stats()

        # Warmup (5 requests)
        _ = run_load_batch(base_url, concurrency=2, total_requests=5)
        warm_mem = read_proc_tree_memory(proc.pid)

        load_results = []
        for conc, reqs in [(1, 5), (5, 10), (10, 20), (40, 40)]:
            load_results.append(run_load_batch(base_url, concurrency=conc, total_requests=reqs))

        post_mem = read_proc_tree_memory(proc.pid)
        post_cg = read_cgroup_stats()
        cpu_ticks_delta = max(0, post_mem["totals"]["cpu_ticks"] - cold_mem["totals"]["cpu_ticks"])

        parallel_update = None
        if run_parallel_upd or (workers == 2 and preload and rep == 1):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f_load = pool.submit(run_load_batch, base_url, 10, 40)
                f_upd = pool.submit(run_synthetic_update_job, app_dir)
                parallel_update = {
                    "concurrent_load": f_load.result(),
                    "update_job": f_upd.result(),
                    "post_parallel_mem": read_proc_tree_memory(proc.pid)["totals"],
                    "post_parallel_cgroup": read_cgroup_stats(),
                }

        return {
            "workers": workers,
            "preload": preload,
            "repetition": rep,
            "status": "OK",
            "cold_start_ms": cold_ms,
            "cold_memory": cold_mem["totals"],
            "cold_cgroup": cold_cg,
            "warm_memory": warm_mem["totals"],
            "post_load_memory": post_mem["totals"],
            "post_load_processes": post_mem["processes"],
            "post_load_cgroup": post_cg,
            "cpu_ticks_delta": cpu_ticks_delta,
            "load_matrix": load_results,
            "parallel_update_with_lkg": parallel_update,
        }
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    budget_label = os.environ.get("BENCH_BUDGET_LABEL", "unknown")
    work_dir = Path(tempfile.mkdtemp(prefix="at2_bench_"))
    try:
        # Copy all root .py modules and asset dirs into isolated /tmp work_dir so repo stock_data.csv is never touched
        for py_f in repo_root.glob("*.py"):
            shutil.copy2(py_f, work_dir / py_f.name)
        for item in ("src", "templates", "static", "data"):
            src_p = repo_root / item
            if src_p.exists():
                shutil.copytree(src_p, work_dir / item)
        csv_sha = generate_synthetic_csv(work_dir / "stock_data.csv")

        separate_update = run_synthetic_update_job(work_dir)
        profiles_env = os.environ.get("BENCH_PROFILES", "").strip()
        if profiles_env:
            selected_profiles = []
            for item in profiles_env.split(","):
                w_str, p_str = item.strip().split(":")
                selected_profiles.append((int(w_str), p_str.lower() in ("1", "true", "yes")))
        else:
            selected_profiles = [(w, p) for w in (1, 2, 3) for p in (False, True)]

        reps = int(os.environ.get("BENCH_REPS", "2"))
        do_parallel = os.environ.get("BENCH_PARALLEL_UPDATE", "0") == "1"
        do_recycling = os.environ.get("BENCH_TEST_RECYCLING", "0") == "1"
        do_fault = os.environ.get("BENCH_TEST_FAULT", "0") == "1"

        profiles: List[Dict[str, Any]] = []
        port = 8100
        for workers, preload in selected_profiles:
            for rep in range(1, reps + 1):
                port += 1
                profiles.append(bench_profile(work_dir, port, workers, preload, rep, run_parallel_upd=(do_parallel and rep == 1)))

        recycling_result = None
        fault_result = None
        if selected_profiles:
            w0, p0 = selected_profiles[0]
            if do_recycling:
                port += 1
                recycling_result = run_recycling_test(work_dir, port, w0, p0)
            if do_fault:
                port += 1
                fault_result = run_fault_recovery_test(work_dir, port, w0, p0)

        ok_count = sum(1 for p in profiles if p.get("status") == "OK")
        result = {
            "budget_label": budget_label,
            "synthetic_rows": TOTAL_ROWS,
            "synthetic_active_rows": ACTIVE_ROWS,
            "synthetic_special_rows": SPECIAL_ROWS,
            "synthetic_csv_sha256": csv_sha,
            "ok_profiles": ok_count,
            "separate_update_job": separate_update,
            "profiles": profiles,
            "recycling_test": recycling_result,
            "fault_recovery_test": fault_result,
        }
        out_path = Path(os.environ.get("BENCH_OUT_JSON", "/tmp/linux_worker_benchmark_raw.json"))
        out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print("<<<BENCHMARK_JSON_START>>>")
        print(json.dumps(result, indent=2))
        print("<<<BENCHMARK_JSON_END>>>")
        return 0 if ok_count > 0 else 1
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
