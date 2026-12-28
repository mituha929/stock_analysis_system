"""Per-daily-run attempt counters; never infer historical baselines."""
KEYS = ("processed", "completed", "insufficient_history", "failed")


def run_counts(result, run_id):
    return (result.get("run_statistics") or {}).get(str(run_id))


def log_counts(result, run_id):
    stats = run_counts(result, run_id)
    source = stats if stats is not None else result
    return dict(processed_jobs=int(source.get("processed", 0)),
                completed_jobs=int(source.get("completed", 0)),
                insufficient_jobs=int(source.get("insufficient_history", 0)),
                failed_jobs=int(source.get("failed", 0)),
                **({"queued_jobs":int(stats.get("queued_jobs", 0))} if stats is not None else {}))
