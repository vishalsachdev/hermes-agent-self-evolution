#!/usr/bin/env python3
"""
LLM-as-judge evaluation harness for the GEPA vs UpSkill A/B test.

The judge receives:
1. A debugging skill (the candidate)
2. A bugfix observation (the eval case)

The judge answers: "On a scale of 0-1, would having this skill loaded in context
have helped the agent prevent or fix this bug more efficiently?"

Both approaches (GEPA and UpSkill) are evaluated on the SAME holdout set
with the SAME judge prompt, ensuring a fair comparison.
"""
import json, os, time, sys, re
from pathlib import Path
from collections import defaultdict

def get_api_key():
    """Load OpenAI API key from environment, Codex auth, or .env file."""
    key = os.environ.get("OPENAI_API_KEY", "")
    if key:
        return key
    auth_path = Path.home() / ".codex" / "auth.json"
    if auth_path.exists():
        with open(auth_path) as f:
            auth = json.load(f)
            key = auth.get("OPENAI_API_KEY", "")
            if key:
                return key
    env_path = Path(__file__).parent.parent / ".env"
    if env_path.exists():
        with open(env_path) as f:
            for line in f:
                if line.startswith("OPENAI_API_KEY="):
                    return line.strip().split("=", 1)[1].strip('"').strip("'")
    raise ValueError("No OpenAI API key found")


JUDGE_MODEL = "gpt-4.1-mini"
EVAL_MODEL = "gpt-4.1-mini"

JUDGE_PROMPT = """You are an expert evaluator judging whether a debugging skill would help with a specific bug.

## Debugging Skill
{skill_text}

## Bug Description (what went wrong)
{bug_description}

## Actual Fix (what was done to resolve it)
{actual_fix}

## Your Task
Rate on a scale of 0.0 to 1.0 how much this skill would have helped an AI agent prevent or fix this bug more efficiently.

Consider:
- Does the skill cover the type of bug encountered? (0-0.3)
- Does the skill's approach match what was needed? (0-0.3)
- Are the specific steps/commands in the skill relevant? (0-0.2)
- Would following the skill's checklist have caught this bug earlier? (0-0.2)

Respond in EXACTLY this format:
SCORE: <float between 0.0 and 1.0>
REASONING: <one sentence explanation>
"""


def evaluate_skill_on_bugfix(client, skill_text, bugfix, max_retries=3):
    """Evaluate a single skill against a single bugfix. Returns (score, reasoning, usage)."""
    bug_desc = bugfix.get("task_input", "")[:500]
    actual_fix = bugfix.get("expected_behavior", "")[:1000]

    prompt = JUDGE_PROMPT.format(
        skill_text=skill_text[:3000],
        bug_description=bug_desc,
        actual_fix=actual_fix,
    )

    for attempt in range(max_retries):
        try:
            response = client.chat.completions.create(
                model=JUDGE_MODEL,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=200,
            )
            text = response.choices[0].message.content.strip()
            score = None
            reasoning = ""
            for line in text.split("\n"):
                if line.startswith("SCORE:"):
                    try:
                        score = float(line.split(":")[1].strip())
                    except ValueError:
                        pass
                elif line.startswith("REASONING:"):
                    reasoning = line.split(":", 1)[1].strip()
            if score is not None:
                return score, reasoning, response.usage
            match = re.search(r'(\d+\.?\d*)', text)
            if match:
                return float(match.group(1)), text, response.usage
        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
            else:
                print(f"  ERROR evaluating: {e}")
                return 0.5, f"eval_error: {e}", None
    return 0.5, "parse_failed", None


def evaluate_skill_on_holdout(skill_text, holdout_path, batch_size=10):
    """Evaluate a skill against the full holdout set. Returns aggregate metrics."""
    from openai import OpenAI
    api_key = get_api_key()
    client = OpenAI(api_key=api_key)

    with open(holdout_path) as f:
        holdout = json.load(f)

    print(f"Evaluating skill on {len(holdout)} holdout bugfixes...")
    scores = []
    total_cost = 0
    total_tokens = 0

    for i, bugfix in enumerate(holdout):
        score, reasoning, usage = evaluate_skill_on_bugfix(client, skill_text, bugfix)
        scores.append({
            "score": score,
            "reasoning": reasoning,
            "project": bugfix.get("project", ""),
            "bug": bugfix.get("task_input", "")[:100],
        })
        if usage:
            input_cost = (usage.prompt_tokens or 0) * 0.40 / 1e6
            output_cost = (usage.completion_tokens or 0) * 1.60 / 1e6
            total_cost += input_cost + output_cost
            total_tokens += (usage.prompt_tokens or 0) + (usage.completion_tokens or 0)
        if (i + 1) % 20 == 0:
            avg = sum(s["score"] for s in scores) / len(scores)
            print(f"  [{i+1}/{len(holdout)}] avg={avg:.3f} cost=${total_cost:.4f}")

    avg_score = sum(s["score"] for s in scores) / len(scores)
    proj_scores = defaultdict(list)
    for s in scores:
        proj_scores[s["project"]].append(s["score"])

    return {
        "avg_score": avg_score,
        "total_cost": total_cost,
        "total_tokens": total_tokens,
        "n_evaluated": len(scores),
        "per_project": {p: sum(v)/len(v) for p, v in sorted(proj_scores.items())},
        "scores": scores,
    }


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--skill", required=True, help="Path to skill file to evaluate")
    p.add_argument("--holdout", default="ab_test/data/holdout_bugfixes.json")
    p.add_argument("--output", default=None, help="Save results JSON here")
    args = p.parse_args()

    skill_text = Path(args.skill).read_text()
    results = evaluate_skill_on_holdout(skill_text, args.holdout)

    print(f"\n{'='*60}")
    print(f"RESULTS: {args.skill}")
    print(f"{'='*60}")
    print(f"  Avg score: {results['avg_score']:.4f}")
    print(f"  Cost: ${results['total_cost']:.4f}")
    print(f"  Tokens: {results['total_tokens']:,}")
    print(f"  Evaluated: {results['n_evaluated']} bugfixes")
    print(f"\nPer-project scores:")
    for proj, score in sorted(results['per_project'].items(), key=lambda x: -x[1]):
        print(f"  {proj:30s} {score:.3f}")

    if args.output:
        with open(args.output, 'w') as f:
            json.dump(results, f, indent=2)
        print(f"\nSaved to {args.output}")
