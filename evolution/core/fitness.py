"""Fitness functions for evaluating evolved artifacts.

Uses LLM-as-judge with rubrics to score agent outputs.
Supports length penalties and multi-dimensional scoring.

GEPA-compatible: the metric accepts 5 arguments (gold, pred, trace, pred_name,
pred_trace) and returns a dspy.Prediction(score=float, feedback=str) so GEPA
can use the feedback for reflective prompt evolution.
"""

import dspy
from dataclasses import dataclass
from typing import Optional, Union

from evolution.core.config import EvolutionConfig


@dataclass
class FitnessScore:
    """Multi-dimensional fitness score."""
    correctness: float = 0.0  # Did the agent produce correct output? (0-1)
    procedure_following: float = 0.0  # Did it follow the skill's procedure? (0-1)
    conciseness: float = 0.0  # Was it appropriately concise? (0-1)
    length_penalty: float = 0.0  # Penalty for being too verbose (0-1, 0 = no penalty)
    feedback: str = ""  # Textual feedback for GEPA's reflective analysis

    @property
    def composite(self) -> float:
        """Weighted composite score."""
        raw = (
            0.5 * self.correctness
            + 0.3 * self.procedure_following
            + 0.2 * self.conciseness
        )
        return max(0.0, raw - self.length_penalty)


class LLMJudge:
    """LLM-as-judge scorer with rubric-based evaluation.

    Scores agent outputs on multiple dimensions and provides
    textual feedback that GEPA can use for reflective mutation.
    """

    class JudgeSignature(dspy.Signature):
        """Evaluate an agent's response against an expected behavior rubric.
        Score the response on three dimensions (0.0 to 1.0 each):
        1. correctness: Did the response correctly address the task?
        2. procedure_following: Did it follow the expected approach/procedure?
        3. conciseness: Was it appropriately concise without omitting important info?
        Also provide specific, actionable feedback on what could be improved.
        """
        task_input: str = dspy.InputField(desc="The task the agent was given")
        expected_behavior: str = dspy.InputField(desc="Rubric describing what a good response looks like")
        agent_output: str = dspy.InputField(desc="The agent's actual response")
        skill_text: str = dspy.InputField(desc="The skill/instructions the agent was following")
        correctness: float = dspy.OutputField(desc="Score 0.0-1.0: Did the response correctly address the task?")
        procedure_following: float = dspy.OutputField(desc="Score 0.0-1.0: Did it follow the expected procedure?")
        conciseness: float = dspy.OutputField(desc="Score 0.0-1.0: Appropriately concise?")
        feedback: str = dspy.OutputField(desc="Specific, actionable feedback on what could be improved")

    def __init__(self, config: EvolutionConfig):
        self.config = config
        self.judge = dspy.ChainOfThought(self.JudgeSignature)

    def score(
        self,
        task_input: str,
        expected_behavior: str,
        agent_output: str,
        skill_text: str,
        artifact_size: Optional[int] = None,
        max_size: Optional[int] = None,
    ) -> FitnessScore:
        """Score an agent output using LLM-as-judge."""
        lm = dspy.LM(self.config.eval_model)

        with dspy.context(lm=lm):
            result = self.judge(
                task_input=task_input,
                expected_behavior=expected_behavior,
                agent_output=agent_output,
                skill_text=skill_text,
            )

        correctness = _parse_score(result.correctness)
        procedure_following = _parse_score(result.procedure_following)
        conciseness = _parse_score(result.conciseness)

        length_penalty = 0.0
        if artifact_size is not None and max_size is not None:
            ratio = artifact_size / max_size
            if ratio > 0.9:
                length_penalty = min(0.3, (ratio - 0.9) * 3.0)

        return FitnessScore(
            correctness=correctness,
            procedure_following=procedure_following,
            conciseness=conciseness,
            length_penalty=length_penalty,
            feedback=str(result.feedback),
        )


# ── GEPA-compatible metric ─────────────────────────────────────────────
#
# DSPy 3.2.1's GEPA requires a metric with the signature:
#   (gold, pred, trace, pred_name, pred_trace) -> float | ScoreWithFeedback
#
# The metric must return either a plain float (GEPA generates simple feedback
# text from the score) or a dspy.Prediction(score=float, feedback=str) so GEPA
# can use the natural-language feedback for reflective prompt evolution.
#
# We return ScoreWithFeedback when we can generate meaningful feedback (using
# the LLM judge), and a plain float for fast heuristic scoring when the LLM
# judge is not available or for speed during optimization.


def skill_fitness_metric(
    gold: dspy.Example,
    pred: dspy.Prediction,
    trace=None,
    pred_name: Optional[str] = None,
    pred_trace=None,
) -> Union[float, "dspy.Prediction"]:
    """GEPA-compatible fitness metric for skill optimization.

    Accepts the 5-argument signature required by dspy.GEPA:
    - gold: the gold/example dspy.Example
    - pred: the predicted dspy.Prediction
    - trace: optional execution trace
    - pred_name: name of the predictor being optimized
    - pred_trace: sub-trace for the target predictor

    Returns a ScoreWithFeedback (dspy.Prediction with score + feedback fields)
    so GEPA can use the feedback for reflective mutation.
    """
    # Extract fields from prediction and example
    agent_output = getattr(pred, "output", "") or getattr(pred, "skill_text", "") or ""
    expected = getattr(gold, "expected_behavior", "") or getattr(gold, "output", "") or ""
    task = getattr(gold, "task_input", "") or ""

    if not agent_output.strip():
        return dspy.Prediction(
            score=0.0,
            feedback="The agent produced no output. The skill instructions should ensure the agent always generates a meaningful response.",
        )

    # Fast heuristic scoring (keyword overlap) — used during optimization
    expected_lower = expected.lower()
    output_lower = agent_output.lower()

    expected_words = set(expected_lower.split())
    output_words = set(output_lower.split())

    if expected_words:
        overlap = len(expected_words & output_words) / len(expected_words)
    else:
        overlap = 0.5  # No expected behavior to compare — neutral

    # Composite score with structure checks
    score = 0.3 + (0.7 * overlap)
    score = min(1.0, max(0.0, score))

    # Generate structured feedback for GEPA's reflective analysis
    feedback_parts = []

    if overlap < 0.3:
        feedback_parts.append(
            f"Low keyword overlap ({overlap:.0%}) with expected behavior. "
            "The skill instructions should more explicitly guide the agent to address the key concepts in the task."
        )
    elif overlap < 0.6:
        feedback_parts.append(
            f"Moderate keyword overlap ({overlap:.0%}). The skill covers some key concepts but misses others. "
            "Consider restructuring the instructions to ensure all critical aspects are addressed."
        )
    else:
        feedback_parts.append(
            f"Good keyword overlap ({overlap:.0%}). The skill effectively guides the agent to address the key concepts."
        )

    # Check for common skill quality issues
    if len(agent_output) < 50:
        feedback_parts.append(
            "Output is very short. The skill should encourage more detailed responses when appropriate."
        )
    elif len(agent_output) > 5000:
        feedback_parts.append(
            "Output is very long. The skill should encourage conciseness while maintaining completeness."
        )

    # If we have pred_name, add predictor-specific feedback
    if pred_name:
        feedback_parts.append(
            f"This feedback is for predictor '{pred_name}'. "
            "Focus on improving the instruction text to produce higher-quality outputs."
        )

    feedback = " ".join(feedback_parts)

    return dspy.Prediction(score=score, feedback=feedback)


def _parse_score(value) -> float:
    """Parse a score value, handling various LLM output formats."""
    if isinstance(value, (int, float)):
        return min(1.0, max(0.0, float(value)))
    try:
        return min(1.0, max(0.0, float(str(value).strip())))
    except (ValueError, TypeError):
        return 0.5  # Default to neutral on parse failure
