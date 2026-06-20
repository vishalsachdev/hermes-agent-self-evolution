#!/usr/bin/env python3
"""
Approach B: UpSkill-style Ralph Loop for generating debugging skills.

Adapts UpSkill's core mechanism:
1. For each training bugfix: Teacher analyzes the failure, generates a skill
2. Student model "retries" — LLM judge evaluates if the skill would help
3. If judge says no (score < 0.5): Teacher refines based on what went wrong
4. Repeat up to 3 rounds (Ralph Loop)
5. Merge validated skills into a single debugging skill

Key difference from GEPA: UpSkill generates skills FROM individual failures,
then validates each one. GEPA evolves ONE skill through genetic operations.

For fairness: same models, same data, same judge, same budget.
"""
import json, os, time, sys, re, random
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).parent.parent))
from ab_test.eval_harness import get_api_key, JUDGE_PROMPT, evaluate_skill_on_bugfix

TEACHER_MODEL = "gpt-4.1"       # Same as GEPA
STUDENT_MODEL = "gpt-4.1-mini"  # Same as GEPA
MAX_RALPH_ROUNDS = 3
PASS_THRESHOLD = 0.5
BATCH_SIZE = 15                  # Bugfixes per batch (Teacher generates one skill per batch)
MAX_BATCHES = 16                 # ~240 bugfixes covered (231 train)


BREW_PROMPT = """You are a TEACHER agent. Your student (a weaker AI model) has been failing at debugging tasks.
Analyze the following real bugfix cases from coding sessions and generate a debugging skill that would help
the student avoid these types of bugs in the future.

## Bugfix Cases (real failures from AI coding sessions)
{bugfix_cases}

## Your Task
Generate a debugging skill in markdown format (with --- frontmatter). The skill should:
1. Identify the COMMON PATTERNS across these bugs (what types of bugs recur?)
2. Provide SPECIFIC, ACTIONABLE steps — not generic advice
3. Include exact commands or code patterns where relevant
4. Have a verification checklist
5. Be concise — target 500-1500 words

This skill will be loaded into the student's context to help it debug better.

Output the COMPLETE skill in markdown format (with --- frontmatter at top).
"""

REFINE_PROMPT = """You are the TEACHER. Your student FAILED even WITH your debugging skill.
The skill scored {score:.2f}/1.0 on the following bug case.

## Your Current Skill
{skill_text}

## Bug Case That Scored Low
Bug: {bug_description}
Actual Fix: {actual_fix}

## Judge Feedback
{judge_reasoning}

## Your Task
REVISE the skill to better handle this type of bug. Make the instructions MORE EXPLICIT.
Add specific steps or patterns that would have helped with this exact bug type.

Output the COMPLETE revised skill in markdown format (with --- frontmatter).
"""

MERGE_PROMPT = """You are a skill consolidation expert. You have multiple debugging skills,
each generated from different sets of real bugfix cases. Merge them into a single,
comprehensive debugging skill.

## Individual Skills
{individual_skills}

## Your Task
Merge these into ONE debugging skill that:
1. Covers all bug categories from the individual skills
2. Deduplicates overlapping advice
3. Organizes by bug category (type mismatches, import errors, logic errors, etc.)
4. Keeps the most specific, actionable advice from each skill
5. Is concise — target 1000-2500 words total

Output the COMPLETE merged skill in markdown format (with --- frontmatter).
"""


def brew_skill(client, bugfix_batch):
    """Teacher generates a skill from a batch of bugfix cases (UpSkill Phase 3)."""
    cases = "\n\n".join([
        f"### Case {i+1}: {b['task_input'][:200]}\nFix: {b['expected_behavior'][:300]}"
        for i, b in enumerate(bugfix_batch)
    ])
    prompt = BREW_PROMPT.format(bugfix_cases=cases)

    response = client.chat.completions.create(
        model=TEACHER_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.7,
        max_tokens=2500,
    )
    cost = (response.usage.prompt_tokens or 0) * 2.0 / 1e6 + (response.usage.completion_tokens or 0) * 8.0 / 1e6
    return response.choices[0].message.content.strip(), cost


def ralph_validate(client, skill_text, bugfix, round_num):
    """Ralph Loop: evaluate skill on a bugfix, return score and feedback (UpSkill Phase 5)."""
    score, reasoning, usage = evaluate_skill_on_bugfix(client, skill_text, bugfix)
    eval_cost = 0
    if usage:
        eval_cost = (usage.prompt_tokens or 0) * 0.40 / 1e6 + (usage.completion_tokens or 0) * 1.60 / 1e6
    return score, reasoning, eval_cost


def ralph_refine(client, skill_text, bugfix, score, reasoning):
    """Teacher refines skill based on Ralph Loop failure (UpSkill Phase 5 refinement)."""
    prompt = REFINE_PROMPT.format(
        score=score,
        skill_text=skill_text[:3000],
        bug_description=bugfix.get("task_input", "")[:300],
        actual_fix=bugfix.get("expected_behavior", "")[:500],
        judge_reasoning=reasoning or "No specific feedback available.",
    )

    response = client.chat.completions.create(
        model=TEACHER_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.5,
        max_tokens=2500,
    )
    cost = (response.usage.prompt_tokens or 0) * 2.0 / 1e6 + (response.usage.completion_tokens or 0) * 8.0 / 1e6
    return response.choices[0].message.content.strip(), cost


def merge_skills(client, skills):
    """Merge multiple individual skills into one comprehensive skill."""
    skills_text = "\n\n---\n\n".join([
        f"### Skill {i+1}\n{s[:2000]}"
        for i, s in enumerate(skills)
    ])
    prompt = MERGE_PROMPT.format(individual_skills=skills_text)

    response = client.chat.completions.create(
        model=TEACHER_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.3,
        max_tokens=3000,
    )
    cost = (response.usage.prompt_tokens or 0) * 2.0 / 1e6 + (response.usage.completion_tokens or 0) * 8.0 / 1e6
    return response.choices[0].message.content.strip(), cost


def run_upskill(train_path, output_dir):
    """Run UpSkill Ralph Loop pipeline."""
    from openai import OpenAI
    api_key = get_api_key()
    client = OpenAI(api_key=api_key)

    with open(train_path) as f:
        train_bugfixes = json.load(f)

    random.seed(42)
    random.shuffle(train_bugfixes)

    # Create batches
    batches = []
    for i in range(0, len(train_bugfixes), BATCH_SIZE):
        batches.append(train_bugfixes[i:i+BATCH_SIZE])
        if len(batches) >= MAX_BATCHES:
            break

    print(f"UpSkill Ralph Loop Pipeline")
    print(f"  Training bugfixes: {len(train_bugfixes)}")
    print(f"  Batches: {len(batches)} ({BATCH_SIZE} bugfixes each)")
    print(f"  Max Ralph rounds: {MAX_RALPH_ROUNDS}")
    print(f"  Pass threshold: {PASS_THRESHOLD}")
    print()

    total_cost = 0
    validated_skills = []
    ralph_stats = {"validated": 0, "failed_after_3": 0, "total_rounds": 0}

    for batch_idx, batch in enumerate(batches):
        print(f"\n{'='*50}")
        print(f"Batch {batch_idx+1}/{len(batches)}")
        print(f"{'='*50}")

        # Phase 3: Brew skill from batch
        print(f"  Brewing skill from {len(batch)} bugfix cases...")
        skill, brew_cost = brew_skill(client, batch)
        total_cost += brew_cost
        print(f"    Skill generated ({len(skill)} chars, ${brew_cost:.4f})")

        # Phase 5: Ralph Loop validation
        # Test on 3 random bugfixes from the batch
        test_cases = random.sample(batch, min(3, len(batch)))
        all_passed = True

        for round_num in range(1, MAX_RALPH_ROUNDS + 1):
            ralph_stats["total_rounds"] += 1
            print(f"  Ralph Round {round_num}/{MAX_RALPH_ROUNDS}")

            round_scores = []
            for bugfix in test_cases:
                score, reasoning, eval_cost = ralph_validate(client, skill, bugfix, round_num)
                total_cost += eval_cost
                round_scores.append((score, reasoning, bugfix))

            avg_round = sum(s for s, _, _ in round_scores) / len(round_scores)
            print(f"    Avg score: {avg_round:.4f}")

            if avg_round >= PASS_THRESHOLD:
                print(f"    ✅ PASS — skill validated")
                validated_skills.append(skill)
                ralph_stats["validated"] += 1
                break
            elif round_num < MAX_RALPH_ROUNDS:
                # Refine using the lowest-scoring case
                round_scores.sort(key=lambda x: x[0])
                worst_score, worst_reasoning, worst_bug = round_scores[0]
                print(f"    🔄 FAIL — refining (worst case: {worst_score:.2f})")
                skill, refine_cost = ralph_refine(client, skill, worst_bug, worst_score, worst_reasoning)
                total_cost += refine_cost
            else:
                print(f"    ❌ FAIL after {MAX_RALPH_ROUNDS} rounds — discarding")
                ralph_stats["failed_after_3"] += 1

        if total_cost > 5.0:
            print(f"\n  Budget limit reached (${total_cost:.2f}), stopping early")
            break

    # Merge validated skills
    print(f"\n{'='*50}")
    print(f"Merging {len(validated_skills)} validated skills...")
    print(f"{'='*50}")

    if validated_skills:
        if len(validated_skills) == 1:
            final_skill = validated_skills[0]
            merge_cost = 0
        else:
            final_skill, merge_cost = merge_skills(client, validated_skills)
            total_cost += merge_cost
        print(f"  Merged skill: {len(final_skill)} chars (${merge_cost:.4f})")
    else:
        print("  No skills validated! Using first brewed skill as fallback.")
        # Re-brew one from all remaining data
        skill, brew_cost = brew_skill(client, train_bugfixes[:BATCH_SIZE])
        final_skill = skill
        total_cost += brew_cost

    # Save results
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "upskill_evolved_skill.md").write_text(final_skill)
    (out / "upskill_stats.json").write_text(json.dumps({
        "total_cost": total_cost,
        "batches_processed": len(batches),
        "skills_validated": ralph_stats["validated"],
        "skills_failed": ralph_stats["failed_after_3"],
        "total_ralph_rounds": ralph_stats["total_rounds"],
        "final_skill_len": len(final_skill),
    }, indent=2))

    print(f"\n{'='*60}")
    print(f"UPSKILL COMPLETE")
    print(f"{'='*60}")
    print(f"  Batches processed: {len(batches)}")
    print(f"  Skills validated:  {ralph_stats['validated']}")
    print(f"  Skills discarded:  {ralph_stats['failed_after_3']}")
    print(f"  Ralph rounds:      {ralph_stats['total_rounds']}")
    print(f"  Cost:              ${total_cost:.4f}")
    print(f"  Output:            {out / 'upskill_evolved_skill.md'}")

    return final_skill, total_cost, ralph_stats


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--train", default="ab_test/data/train_bugfixes.json")
    p.add_argument("--output", default="ab_test/output/upskill")
    args = p.parse_args()
    run_upskill(args.train, args.output)
