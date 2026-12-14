"""3-Tier Hybrid Retrieval Grader for EduRAG (Subsystem 4).

Evaluates the relevance and factual sufficiency of retrieved candidate passages:
- Tier 1 (>= 68% confidence): Auto-Pass. Zero extra LLM calls needed.
- Tier 2 (60% - 67.9% confidence): Borderline range. Calls a fast Groq check.
- Tier 3 (< 60% confidence): Auto-Fail / Retry. Triggers CRAG reformulator or fallback.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, List, Optional, Sequence, Union

from src.config.settings import get_settings
from src.retrieval.contracts import GraderResult

logger = logging.getLogger(__name__)

TIER_1_AUTO_PASS_THRESHOLD = 0.68  # 68%
TIER_2_BORDERLINE_THRESHOLD = 0.60  # 60%
DEFAULT_GROQ_MODEL = get_settings().groq_fast_model


def normalize_confidence_score(score: float) -> float:
    """Normalizes score to 0.0 - 1.0 range regardless of whether it was passed as percentage (0-100) or ratio (0-1)."""
    if score > 1.0:
        return min(max(0.0, score / 100.0), 1.0)
    return min(max(0.0, score), 1.0)


class HybridRetrievalGrader:
    """3-Tier Hybrid Grader evaluating candidate retrieval sufficiency."""

    def __init__(
        self,
        groq_client: Optional[Any] = None,
        model_name: str = DEFAULT_GROQ_MODEL,
    ) -> None:
        self.groq_client = groq_client
        self.model_name = model_name

    def _init_groq_if_needed(self) -> Optional[Any]:
        """Lazy-inits Groq client from environment if not supplied."""
        if self.groq_client is not None:
            return self.groq_client
        
        api_key = os.getenv("GROQ_API_KEY")
        if api_key:
            try:
                from groq import Groq
                self.groq_client = Groq(api_key=api_key)
                return self.groq_client
            except Exception as e:
                logger.warning(f"Could not initialize Groq client: {e}")
        return None

    def evaluate_with_llm(
        self,
        query: str,
        passages: Sequence[Any],
    ) -> tuple[bool, str]:
        """Invokes a fast Groq check for borderline Tier 2 retrieval."""
        client = self._init_groq_if_needed()
        if client is None:
            # Fallback if no Groq key: safe heuristic
            return True, "Groq API key not configured; accepted based on upper borderline score."

        passages_text_blocks = []
        for idx, p in enumerate(passages[:3], start=1):
            text = getattr(p, "full_text", None) or (p.get("full_text") if isinstance(p, dict) else str(p))
            title = getattr(p, "filename", "") or (p.get("filename", "") if isinstance(p, dict) else f"Document {idx}")
            passages_text_blocks.append(f"[{title}]\n{text[:400]}")

        combined_passages = "\n\n".join(passages_text_blocks) or "No text available."

        system_prompt = (
            "You are a strict academic retrieval evaluator. "
            "Determine whether the retrieved context contains sufficient facts, dates, venues, or policy clauses "
            "to answer the student query accurately without hallucination.\n"
            "Format your reply in exactly one line:\n"
            "DECISION: YES or NO | REASON: <one concise sentence>"
        )
        user_message = (
            f"Student Query: {query}\n\n"
            f"Retrieved Passages:\n{combined_passages}\n\n"
            "Does this context contain sufficient information to answer the inquiry?"
        )

        try:
            response = client.chat.completions.create(
                model=self.model_name,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.0,
                max_tokens=60,
                timeout=2.0,
            )
            content = response.choices[0].message.content.strip()
            
            # Parse decision
            is_pass = "DECISION: YES" in content.upper() or content.upper().startswith("YES")
            reason = content
            if "REASON:" in content:
                reason = content.split("REASON:", 1)[1].strip()
            return is_pass, reason
        except Exception as e:
            logger.warning(f"Groq Tier 2 evaluation failed: {e}")
            # Graceful fallback: do not crash the pipeline
            return True, f"Tier 2 check bypassed due to transient LLM error: {str(e)}"

    def grade(
        self,
        query: str = "",
        confidence_score: Optional[float] = None,
        candidates: Optional[Sequence[Any]] = None,
        passages: Optional[Sequence[Any]] = None,
        allow_llm: bool = True,
    ) -> GraderResult:
        """Grades retrieval context across the 3 tiers.

        Args:
            query: The user/regenerated search query.
            confidence_score: Numeric confidence score (0.0 to 1.0 or 0 to 100).
            candidates: Ranked candidate chunks (used to extract confidence if score is omitted).
            passages: Resolved parent document passages (used for LLM check in Tier 2).

        Returns:
            GraderResult with tier, pass_grade, confidence_score, action, and reasoning.
        """
        # Determine confidence score
        score = 0.0
        if confidence_score is not None:
            score = normalize_confidence_score(confidence_score)
        elif candidates:
            top_cand = candidates[0]
            # Check for dense_score, similarity, or score attribute
            top_score = (
                getattr(top_cand, "dense_score", None)
                or getattr(top_cand, "score", None)
                or (top_cand.get("dense_score") if isinstance(top_cand, dict) else None)
                or (top_cand.get("score") if isinstance(top_cand, dict) else 0.0)
            )
            if top_score is not None:
                score = normalize_confidence_score(float(top_score))

        # ---------------------------------------------------------------------
        # Tier 1: Auto-Pass (>= 68%)
        # ---------------------------------------------------------------------
        if score >= TIER_1_AUTO_PASS_THRESHOLD:
            return GraderResult(
                tier="TIER_1_PASS",
                pass_grade=True,
                confidence_score=round(score * 100.0, 2),
                action="PROCEED",
                reasoning=f"High confidence semantic match ({score * 100:.1f}% >= 68%). Auto-passed without extra LLM overhead.",
                llm_called=False,
            )

        # ---------------------------------------------------------------------
        # Tier 2: Borderline Range (60% to 67.9%)
        # ---------------------------------------------------------------------
        if score >= TIER_2_BORDERLINE_THRESHOLD and allow_llm:
            # Borderline: invoke Groq sufficiency check
            passages_to_check = passages or candidates or []
            is_sufficient, reason = self.evaluate_with_llm(query, passages_to_check)
            if is_sufficient:
                return GraderResult(
                    tier="TIER_2_LLM_PASS",
                    pass_grade=True,
                    confidence_score=round(score * 100.0, 2),
                    action="PROCEED",
                    reasoning=f"Tier 2 Groq check PASSED ({score * 100:.1f}%): {reason}",
                    llm_called=True,
                )
            else:
                return GraderResult(
                    tier="TIER_2_LLM_FAIL",
                    pass_grade=False,
                    confidence_score=round(score * 100.0, 2),
                    action="RETRY",
                    reasoning=f"Tier 2 Groq check REJECTED ({score * 100:.1f}%): Context insufficient. {reason}",
                    llm_called=True,
                )

        # ---------------------------------------------------------------------
        # Tier 3: Auto-Fail (< 60%)
        # ---------------------------------------------------------------------
        return GraderResult(
            tier="TIER_3_FAIL",
            pass_grade=False,
            confidence_score=round(score * 100.0, 2),
            action="RETRY",
            reasoning=f"Low semantic confidence ({score * 100:.1f}% < 60%). Context fails verification to prevent hallucination.",
            llm_called=False,
        )
