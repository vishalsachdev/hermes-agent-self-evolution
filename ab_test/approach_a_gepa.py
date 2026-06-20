#!/usr/bin/env python3
"""
Approach A: GEPA-style genetic evolution of debugging skill.

Takes the baseline debugging skill and evolves it using the 231 training
bugfix observations as eval examples. Uses the LLM judge as the fitness
function. GEPA proposes genetic variations, evaluates them, and keeps
the best through reflective feedback.

This is adapted from the existing evolve_skill.py but uses:
- Real bugfix data (not synthetic)
- LLM judge metric (not keyword overlap)
- Same Teacher/Student models as Approach B for fairness
"""
import json, os, time, sys, re, random, copy
from pathlib import Path
from collections import defaultdict

# Add parent for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from ab_test.eval_harness import get_api_key, JUDGE_PROMPT, evaluate_skill_on_bugfix

TEACHER_MODEL = "gpt-4.1"       # Strong model for generating variations
STUDENT_MODEL = "gpt-4.1-mini"  # Same as Approach B's student

VARIATION_PROMPT = """You are a skill optimization expert. Your task is to improve a debugging skill
based on real failure data from AI coding sessions.

## Current Skill
{skill_text}

## Bugfix Examples (real cases from coding sessions)
{bugfix_examples}

## Previous Evaluation Feedback
{feedback}

## Your Task
Revise the skill to better handle the types of bugs shown above. Make it:
1. More specific — include concrete patterns seen in the real bugfixes
2. More actionable — exact steps, not generic advice
3. Broader coverage — address bug categories you see in the examples
4. Concise — don't bloat, keep it under 2000 words

Output the COMPLETE revised skill in markdown format (with frontmatter).
Start with --- and end with ---.
"""

REFLECTION_PROMPT = """You are analyzing why a debugging skill scored poorly on certain bugfix cases.

## Current Skill
{skill_text}

## Low-Scoring Cases (score < 0.5)
{low_score_cases}

## High-Scoring Cases (score > 0.7)
{high_score_cases}

## Your Task
Analyze the gap: what does the skill cover well (high scores) vs. poorly (low scores)?
Write a concise analysis (max 200 words) identifying:
1. Bug categories the skill handles well
2. Bug categories the skill misses
3. Specific improvements needed

Analysis:
"""

MAX_VARIATIONS_PER_GEN = 4
MAX_GENERATIONS = 4
EVAL_SAMPLE_SIZE = 40  # Sample from train set per generation (cost control)
TOP_K_KEEP = 2


def generate_variation(client, skill_text, train_bugfixes, feedback=""):
    """Teacher model generates a revised skill."""
    # Sample bugfixes for context
    sample = random.sample(train_bugfixes, min(8, len(train_bugfixes)))
    examples = "\n\n".join([
        f"### Bug: {b['task_input'][:200]}\nFix: {b['expected_behavior'][:300]}"
        for b in sample
    ])

    prompt = VARIATION_PROMPT.format(
        skill_text=skill_text[:4000],
        bugfix_examples=examples,
        feedback=feedback or "No previous feedback (first generation).",
    )

    response = client.chat.completions.create(
        model=TEACHER_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.8,
        max_tokens=3000,
    )

    text = response.choices[0].message.content.strip()
    cost = (response.usage.prompt_tokens or 0) * 2.0 / 1e6 + (response.usage.completion_tokens or 0) * 8.0 / 1e6
    return text, cost


def evaluate_on_sample(client, skill_text, train_bugfixes, sample_size=EVAL_SAMPLE_SIZE):
    """Evaluate skill on a sample of training bugfixes."""
    sample = random.sample(train_bugfixes, min(sample_size, len(train_bugfixes)))
    scores = []
    total_cost = 0
    for bugfix in sample:
        score, reasoning, usage = evaluate_skill_on_bugfix(client, skill_text, bugfix)
        scores.append((score, bugfix, reasoning))
        if usage:
            total_cost += (usage.prompt_tokens or 0) * 0.40 / 1e6 + (usage.completion_tokens or 0) * 1.60 / 1e6
    avg = sum(s[0] for s in scores) / len(scores) if scores else 0
    return avg, scores, total_cost


def reflect_on_results(client, skill_text, eval_scores):
    """Teacher analyzes high/low scoring cases to generate feedback."""
    low = [(s, b, r) for s, b, r in eval_scores if s < 0.5]
    high = [(s, b, r) for s, b, r in eval_scores if s > 0.7]

    low_text = "\n".join([f"- Score {s:.2f}: {b['task_input'][:100]}" for s, b, r in low[:10]])
    high_text = "\n".join([f"- Score {s:.2f}: {b['task_input'][:100]}" for s, b, r in high[:10]])

    prompt = REFLECTION_PROMPT.format(
        skill_text=skill_text[:2000],
        low_score_cases=low_text or "None",
        high_score_cases=high_text or "None",
    )

    response = client.chat.completions.create(
        model=TEACHER_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.3,
        max_tokens=500,
    )
    cost = (response.usage.prompt_tokens or 0) * 2.0 / 1e6 + (response.usage.completion_tokens or 0) * 8.0 / 1e6
    return response.choices[0].message.content.strip(), cost


def run_gepa(baseline_skill_path, train_path, output_dir):
    """Run GEPA evolution pipeline."""
    from openai import OpenAI
    api_key = get_api_key()
    client = OpenAI(api_key=api_key)

    # Load data
    baseline = Path(baseline_skill_path).read_text()
    with open(train_path) as f:
        train_bugfixes = json.load(f)

    print(f"GEPA Evolution Pipeline")
    print(f"  Baseline skill: {len(baseline)} chars")
    print(f"  Training bugfixes: {len(train_bugfixes)}")
    print(f"  Generations: {MAX_GENERATIONS}")
    print(f"  Variations/gen: {MAX_VARIATIONS_PER_GEN}")
    print(f"  Eval sample/gen: {EVAL_SAMPLE_SIZE}")
    print()

    # Evaluate baseline
    print("Evaluating baseline...")
    baseline_score, baseline_scores, baseline_cost = evaluate_on_sample(client, baseline, train_bugfixes)
    print(f"  Baseline score: {baseline_score:.4f} (cost ${baseline_cost:.4f})")

    # Track best
    best_skill = baseline
    best_score = baseline_score
    best_feedback = ""
    total_cost = baseline_cost
    history = [{"generation": 0, "score": baseline_score, "skill_len": len(baseline), "cost": baseline_cost}]

    for gen in range(1, MAX_GENERATIONS + 1):
        print(f"\n{'='*50}")
        print(f"Generation {gen}/{MAX_GENERATIONS}")
        print(f"{'='*50}")

        # Generate variations
        candidates = []
        for v in range(MAX_VARIATIONS_PER_GEN):
            print(f"  Generating variation {v+1}/{MAX_VARIATIONS_PER_GEN}...")
            variation, var_cost = generate_variation(client, best_skill, train_bugfixes, best_feedback)
            total_cost += var_cost

            # Evaluate variation
            score, scores, eval_cost = evaluate_on_sample(client, variation, train_bugfixes)
            total_cost += eval_cost
            candidates.append((score, variation, scores))
            print(f"    Score: {score:.4f} (len={len(variation)}, cost ${var_cost + eval_cost:.4f})")

        # Sort by score
        candidates.sort(key=lambda x: x[0], reverse=True)

        # Keep best
        if candidates[0][0] > best_score:
            best_score = candidates[0][0]
            best_skill = candidates[0][1]
            print(f"  ★ NEW BEST: {best_score:.4f}")

            # Reflect on the best
            print("  Reflecting on results...")
            best_feedback, reflect_cost = reflect_on_results(client, best_skill, candidates[0][2])
            total_cost += reflect_cost
        else:
            print(f"  No improvement (best still {best_score:.4f})")
            # Reflect on top candidate anyway for next gen
            best_feedback, reflect_cost = reflect_on_results(client, candidates[0][1], candidates[0][2])
            total_cost += reflect_cost

        history.append({
            "generation": gen,
            "score": best_score,
            "skill_len": len(best_skill),
            "cost": total_cost,
        })

        # Check budget
        if total_cost > 5.0:
            print(f"  Budget limit reached (${total_cost:.2f}), stopping")
            break

    # Save results
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "gepa_evolved_skill.md").write_text(best_skill)
    (out / "gepa_history.json").write_text(json.dumps({
        "baseline_score": baseline_score,
        "final_score": best_score,
        "improvement": best_score - baseline_score,
        "total_cost": total_cost,
        "generations_run": gen,
        "history": history,
    }, indent=2))

    print(f"\n{'='*60}")
    print(f"GEPA COMPLETE")
    print(f"{'='*60}")
    print(f"  Baseline: {baseline_score:.4f}")
    print(f"  Final:    {best_score:.4f}")
    print(f"  Delta:    {best_score - baseline_score:+.4f}")
    print(f"  Cost:     ${total_cost:.4f}")
    print(f"  Output:   {out / 'gepa_evolved_skill.md'}")

    return best_skill, best_score, total_cost


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--baseline", default="ab_test/baseline_debugging_skill.md")
    p.add_argument("--train", default="ab_test/data/train_bugfixes.json")
    p.add_argument("--output", default="ab_test/output/gepa")
    args = p.parse_args()
    run_gepa(args.baseline, args.train, args.output)
