#!/usr/bin/env python3
"""
Master A/B test runner: executes both approaches, evaluates on holdout, compares.

Approach A: GEPA — genetic evolution of baseline skill on 231 training bugfixes
Approach B: UpSkill Ralph Loop — generate+validate skills from individual failure batches

Both are evaluated on the SAME 122 holdout bugfixes with the SAME LLM judge.
"""
import json, sys, time, os
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).parent.parent))

from ab_test.eval_harness import evaluate_skill_on_holdout, get_api_key
from ab_test.approach_a_gepa import run_gepa
from ab_test.approach_b_upskill import run_upskill


def main():
    base_dir = Path(__file__).parent
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = base_dir / "output" / f"run_{timestamp}"
    output_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 60)
    print("GEPA vs UPSKILL A/B TEST")
    print(f"Run: {timestamp}")
    print("=" * 60)
    print()

    # Step 1: Evaluate baseline on holdout
    print("STEP 0: Evaluate baseline skill on holdout")
    print("-" * 40)
    baseline_path = base_dir / "baseline_debugging_skill.md"
    baseline_text = baseline_path.read_text()
    baseline_results = evaluate_skill_on_holdout(
        baseline_text,
        str(base_dir / "data" / "holdout_bugfixes.json"),
    )
    print(f"  Baseline holdout score: {baseline_results['avg_score']:.4f}")
    print(f"  Baseline cost: ${baseline_results['total_cost']:.4f}")
    with open(output_dir / "baseline_holdout.json", 'w') as f:
        json.dump(baseline_results, f, indent=2)

    # Step 2: Run Approach A (GEPA)
    print(f"\n{'='*60}")
    print("STEP 1: Approach A — GEPA Genetic Evolution")
    print(f"{'='*60}")
    gepa_start = time.time()
    gepa_skill, gepa_train_score, gepa_train_cost = run_gepa(
        str(baseline_path),
        str(base_dir / "data" / "train_bugfixes.json"),
        str(output_dir / "gepa"),
    )
    gepa_time = time.time() - gepa_start

    # Step 3: Run Approach B (UpSkill)
    print(f"\n{'='*60}")
    print("STEP 2: Approach B — UpSkill Ralph Loop")
    print(f"{'='*60}")
    upskill_start = time.time()
    upskill_skill, upskill_train_cost, upskill_stats = run_upskill(
        str(base_dir / "data" / "train_bugfixes.json"),
        str(output_dir / "upskill"),
    )
    upskill_time = time.time() - upskill_start

    # Step 4: Evaluate both on holdout
    print(f"\n{'='*60}")
    print("STEP 3: Evaluate both approaches on holdout (122 bugfixes)")
    print(f"{'='*60}")

    print("\nEvaluating GEPA evolved skill on holdout...")
    gepa_holdout = evaluate_skill_on_holdout(
        gepa_skill,
        str(base_dir / "data" / "holdout_bugfixes.json"),
    )
    with open(output_dir / "gepa_holdout.json", 'w') as f:
        json.dump(gepa_holdout, f, indent=2)

    print("\nEvaluating UpSkill evolved skill on holdout...")
    upskill_holdout = evaluate_skill_on_holdout(
        upskill_skill,
        str(base_dir / "data" / "holdout_bugfixes.json"),
    )
    with open(output_dir / "upskill_holdout.json", 'w') as f:
        json.dump(upskill_holdout, f, indent=2)

    # Step 5: Compare
    print(f"\n{'='*60}")
    print("A/B TEST RESULTS")
    print(f"{'='*60}")

    baseline_s = baseline_results['avg_score']
    gepa_s = gepa_holdout['avg_score']
    upskill_s = upskill_holdout['avg_score']

    print(f"\n{'Metric':<30} {'Baseline':>12} {'GEPA':>12} {'UpSkill':>12}")
    print(f"{'-'*30} {'-'*12} {'-'*12} {'-'*12}")
    print(f"{'Holdout Score':<30} {baseline_s:>12.4f} {gepa_s:>12.4f} {upskill_s:>12.4f}")
    print(f"{'Δ vs Baseline':<30} {'—':>12} {gepa_s-baseline_s:>+12.4f} {upskill_s-baseline_s:>+12.4f}")
    print(f"{'Holdout Eval Cost':<30} ${baseline_results['total_cost']:>10.4f} ${gepa_holdout['total_cost']:>10.4f} ${upskill_holdout['total_cost']:>10.4f}")
    print(f"{'Training Cost':<30} {'—':>12} ${gepa_train_cost:>10.4f} ${upskill_train_cost:>10.4f}")
    print(f"{'Total Cost':<30} ${baseline_results['total_cost']:>10.4f} ${gepa_train_cost+gepa_holdout['total_cost']:>10.4f} ${upskill_train_cost+upskill_holdout['total_cost']:>10.4f}")
    print(f"{'Training Time (sec)':<30} {'—':>12} {gepa_time:>12.1f} {upskill_time:>12.1f}")
    print(f"{'Skill Length (chars)':<30} {len(baseline_text):>12} {len(gepa_skill):>12} {len(upskill_skill):>12}")

    # Winner
    if gepa_s > upskill_s:
        winner = "GEPA"
        delta = gepa_s - upskill_s
    elif upskill_s > gepa_s:
        winner = "UpSkill"
        delta = upskill_s - gepa_s
    else:
        winner = "TIE"
        delta = 0

    print(f"\n{'='*60}")
    print(f"WINNER: {winner}" + (f" (by {delta:.4f})" if winner != "TIE" else ""))
    print(f"{'='*60}")

    # Save summary
    summary = {
        "timestamp": timestamp,
        "baseline_holdout": baseline_s,
        "gepa_holdout": gepa_s,
        "upskill_holdout": upskill_s,
        "gepa_delta": gepa_s - baseline_s,
        "upskill_delta": upskill_s - baseline_s,
        "gepa_total_cost": gepa_train_cost + gepa_holdout['total_cost'],
        "upskill_total_cost": upskill_train_cost + upskill_holdout['total_cost'],
        "gepa_time_sec": gepa_time,
        "upskill_time_sec": upskill_time,
        "winner": winner,
        "margin": delta,
        "upskill_stats": upskill_stats,
    }
    with open(output_dir / "summary.json", 'w') as f:
        json.dump(summary, f, indent=2)

    print(f"\nFull results saved to: {output_dir}")


if __name__ == "__main__":
    main()
