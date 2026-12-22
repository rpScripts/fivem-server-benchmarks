#!/usr/bin/env python3
"""Reads results/<recipe>-<n>/result.json, writes runs.csv (every run) and medians.csv (completed runs only)."""
import csv, json, pathlib, statistics

FIELDS = ["recipe_s", "boot_s", "fx_container_mb", "fx_container_peak_mb", "fx_cpu_pct_of_core", "db_container_mb",
          "db_container_peak_mb", "db_cpu_pct_of_core", "resources_started", "server_folder_mb", "db_growth_mb", "db_tables", "download_mb"]
root = pathlib.Path(__file__).parent
runs = sorted((json.loads(p.read_text()) for p in root.glob("results/*/result.json")), key=lambda r: (r["recipe"], r["run"]))
assert runs, "no results"

with open(root / "runs.csv", "w", newline="") as f:
    w = csv.DictWriter(f, ["recipe", "run", "date", "artifact", "status", *FIELDS, "recipe_sha256"], extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(runs)

with open(root / "medians.csv", "w", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(["recipe", "completed_runs", *FIELDS])
    for name in dict.fromkeys(r["recipe"] for r in runs):
        done = [r for r in runs if r["recipe"] == name and r["status"] == "done"]
        cell = lambda k: round(statistics.median(v), 1) if (v := [r[k] for r in done if r.get(k) is not None]) else ""
        w.writerow([name, len(done), *map(cell, FIELDS)])
