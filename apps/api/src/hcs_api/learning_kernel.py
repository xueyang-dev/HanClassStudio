"""Design-time learning state planning for the State-Evidence Kernel."""

from __future__ import annotations

from .models import LearningGoal, LearningState, LearningStatePlan, LearningTransition, LessonProfile, TeachingCandidates


def build_learning_state_plan(
    profile: LessonProfile,
    candidates: TeachingCandidates,
    language_items: list | None = None,
) -> LearningStatePlan:
    """Create source-derived states and goals; no blueprint or renderer data is read."""
    vocabulary = [item["word"] for item in candidates.core_vocabulary if item.get("word")]
    route = candidates.route_hint or "mixed_lesson"
    plan = LearningStatePlan(
        lesson_title=profile.lesson_title,
        route_hint=route,
        learner_level=profile.learner_level,
        language_background=profile.scaffolding_language,
        topic_domain=profile.lesson_type,
        prior_knowledge_assumptions=["Learners can follow teacher modeling with scaffold support."],
        constraints=[f"Use {profile.scaffolding_language} only as support; Chinese remains the target language."],
        risks=["Do not require open production before recognition is established."],
    )
    if route == "greeting_lesson":
        _build_greeting_plan(plan, vocabulary or ["你好", "您好", "你", "您"])
    elif route == "vocabulary_lesson":
        _build_vocabulary_plan(plan, vocabulary[:6] or ["你好", "谢谢"])
    elif route == "dialogue_lesson":
        _build_dialogue_plan(plan, candidates, vocabulary[:6] or ["你好", "谢谢"])
    elif route == "character_lesson":
        _build_character_plan(plan, candidates, vocabulary[:6] or ["你", "好"])
    elif route == "grammar_pattern_lesson":
        _build_grammar_plan(plan, candidates, vocabulary[:6] or ["你好", "谢谢"])
    else:
        _build_mixed_plan(plan, candidates, vocabulary[:6] or ["你好", "谢谢"])
    return plan


def _goal(
    goal_id: str,
    description: str,
    skill_focus: str,
    target_language: list[str],
    target_state: str,
) -> LearningGoal:
    return LearningGoal(
        id=goal_id,
        description=description,
        skill_focus=skill_focus,
        target_language=target_language,
        expected_behavior=description,
        difficulty="beginner",
        success_criteria=["The learner demonstrates the observable behavior with the target language."],
        required_state_to_reach=target_state,
    )


def _build_greeting_plan(plan: LearningStatePlan, vocabulary: list[str]) -> None:
    plan.states = [
        LearningState(state_id="unseen_greeting", state_type="unseen", target_items=vocabulary),
        LearningState(state_id="noticed_greeting", state_type="noticed", target_items=vocabulary, prerequisites=["unseen_greeting"]),
        LearningState(state_id="recognized_nihao", state_type="recognized", target_items=["你好"], prerequisites=["noticed_greeting"]),
        LearningState(state_id="recognized_ninhao", state_type="recognized", target_items=["您好"], prerequisites=["noticed_greeting"]),
        LearningState(state_id="understood_politeness", state_type="understood", target_items=["你好", "您好"], prerequisites=["recognized_nihao", "recognized_ninhao"]),
        LearningState(state_id="controlled_dialogue", state_type="controlled_production", target_items=["你好", "您好"], prerequisites=["understood_politeness"]),
    ]
    plan.learning_goals = [
        _goal("goal_recognize_nihao", "Recognize 你好 as a greeting.", "recognition", ["你好"], "recognized_nihao"),
        _goal("goal_recognize_ninhao", "Recognize 您好 as a polite greeting.", "recognition", ["您好"], "recognized_ninhao"),
        _goal("goal_understand_politeness", "Choose an appropriate greeting for a social relationship.", "understanding", ["你好", "您好"], "understood_politeness"),
        _goal("goal_produce_greeting", "Produce an appropriate greeting in a controlled dialogue.", "production", ["你好", "您好"], "controlled_dialogue"),
    ]
    plan.transitions = [
        LearningTransition(from_state="unseen_greeting", to_state="noticed_greeting", transition_intent="first_exposure", transition_policy="exposure_only"),
        LearningTransition(from_state="noticed_greeting", to_state="recognized_nihao", transition_intent="recognition", required_evidence_ids=["ev_recognize_nihao"]),
        LearningTransition(from_state="noticed_greeting", to_state="recognized_ninhao", transition_intent="recognition", required_evidence_ids=["ev_recognize_ninhao"]),
        LearningTransition(from_state="recognized_nihao", to_state="understood_politeness", transition_intent="understanding", required_evidence_ids=["ev_understand_politeness"]),
        LearningTransition(from_state="understood_politeness", to_state="controlled_dialogue", transition_intent="controlled_production", required_evidence_ids=["ev_produce_greeting"]),
    ]


def _build_recognition_plan(plan: LearningStatePlan, vocabulary: list[str]) -> None:
    plan.states = [
        LearningState(state_id="unseen", state_type="unseen", target_items=vocabulary),
        LearningState(state_id="noticed", state_type="noticed", target_items=vocabulary, prerequisites=["unseen"]),
        LearningState(state_id="recognized", state_type="recognized", target_items=vocabulary, prerequisites=["noticed"]),
    ]
    plan.learning_goals = [_goal("goal_recognize", "Recognize the core vocabulary.", "recognition", vocabulary, "recognized")]
    plan.transitions = [
        LearningTransition(from_state="unseen", to_state="noticed", transition_intent="first_exposure", transition_policy="exposure_only"),
        LearningTransition(from_state="noticed", to_state="recognized", transition_intent="recognition", required_evidence_ids=["ev_recognize"]),
    ]


def _set_route_states(plan: LearningStatePlan, target_items: list[str], goals: list[LearningGoal]) -> None:
    """Keep the kernel compact while giving every route more than one observable step."""
    plan.states = [
        LearningState(state_id="unseen", state_type="unseen", target_items=target_items),
        LearningState(state_id="noticed", state_type="noticed", target_items=target_items, prerequisites=["unseen"]),
        LearningState(state_id="understood", state_type="understood", target_items=target_items, prerequisites=["noticed"]),
        LearningState(state_id="controlled", state_type="controlled_production", target_items=target_items, prerequisites=["understood"]),
    ]
    plan.learning_goals = goals
    understood_evidence = [
        f"ev_{goal.goal_id.removeprefix('goal_')}"
        for goal in goals
        if goal.required_state_to_reach == "understood"
    ]
    controlled_evidence = [
        f"ev_{goal.goal_id.removeprefix('goal_')}"
        for goal in goals
        if goal.required_state_to_reach == "controlled"
    ]
    plan.transitions = [
        LearningTransition(
            from_state="unseen",
            to_state="noticed",
            transition_intent="first_exposure",
            transition_policy="exposure_only",
        ),
    ]
    if understood_evidence:
        plan.transitions.append(LearningTransition(
            from_state="noticed",
            to_state="understood",
            transition_intent="understanding",
            required_evidence_ids=understood_evidence,
        ))
    if controlled_evidence:
        plan.transitions.append(LearningTransition(
            from_state="understood",
            to_state="controlled",
            transition_intent="controlled_production",
            required_evidence_ids=controlled_evidence,
        ))


def _build_vocabulary_plan(plan: LearningStatePlan, vocabulary: list[str]) -> None:
    goals = [
        _goal(
            "goal_vocabulary_recognition",
            "Recognize the core vocabulary for this lesson.",
            "recognition",
            vocabulary,
            "understood",
        ),
        _goal(
            "goal_vocabulary_use",
            "Use the core vocabulary in a guided response.",
            "production",
            vocabulary[:3],
            "controlled",
        ),
    ]
    _set_route_states(plan, vocabulary, goals)


def _build_dialogue_plan(plan: LearningStatePlan, candidates, vocabulary: list[str]) -> None:
    dialogue = [
        f"{item.get('speaker', '')}：{item.get('text', '')}".strip("：")
        for item in candidates.dialogue_candidates
        if item.get("text")
    ]
    dialogue = dialogue[:4] or ["A：你好！", "B：你好！"]
    goals = [
        _goal(
            "goal_dialogue_input",
            "Follow the approved dialogue input and identify its meaning.",
            "understanding",
            dialogue,
            "understood",
        ),
        _goal(
            "goal_dialogue_response",
            "Choose an appropriate response from the approved dialogue.",
            "recognition",
            vocabulary[:3],
            "understood",
        ),
        _goal(
            "goal_role_play_dialogue",
            "Role-play the approved dialogue with a partner.",
            "communicative",
            dialogue,
            "controlled",
        ),
    ]
    _set_route_states(plan, list(dict.fromkeys([*dialogue, *vocabulary])), goals)


def _build_character_plan(plan: LearningStatePlan, candidates, vocabulary: list[str]) -> None:
    characters = candidates.character_candidates or list(dict.fromkeys("".join(vocabulary)))[:6] or ["你", "好"]
    goals = [
        _goal(
            "goal_character_recognition",
            "Recognize the target Chinese characters and their forms.",
            "recognition",
            characters,
            "understood",
        ),
        _goal(
            "goal_character_formation",
            "Trace the approved character strokes and formation.",
            "understanding",
            characters,
            "controlled",
        ),
    ]
    _set_route_states(plan, characters, goals)


def _build_grammar_plan(plan: LearningStatePlan, candidates, vocabulary: list[str]) -> None:
    patterns = [item.get("pattern", "") for item in candidates.grammar_candidates if item.get("pattern")]
    patterns = patterns[:4] or ["approved sentence pattern"]
    goals = [
        _goal(
            "goal_grammar_pattern",
            f"Identify the approved grammar pattern: {patterns[0]}.",
            "understanding",
            patterns,
            "understood",
        ),
        _goal(
            "goal_apply_grammar_pattern",
            f"Apply the approved grammar pattern {patterns[0]} in a guided response.",
            "production",
            patterns + vocabulary[:2],
            "controlled",
        ),
    ]
    _set_route_states(plan, list(dict.fromkeys([*patterns, *vocabulary])), goals)


def _build_mixed_plan(plan: LearningStatePlan, candidates, vocabulary: list[str]) -> None:
    goals = [
        _goal(
            "goal_mixed_vocabulary",
            "Recognize the core vocabulary in this mixed lesson.",
            "recognition",
            vocabulary,
            "understood",
        ),
    ]
    if candidates.dialogue_candidates:
        goals.append(
            _goal(
                "goal_role_play_mixed_dialogue",
                "Use the approved dialogue input in a short role-play.",
                "communicative",
                [item.get("text", "") for item in candidates.dialogue_candidates[:4] if item.get("text")] or vocabulary,
                "controlled",
            )
        )
    elif candidates.grammar_candidates:
        pattern = candidates.grammar_candidates[0].get("pattern", "approved sentence pattern")
        goals.append(
            _goal(
                "goal_mixed_grammar_pattern",
                f"Apply the approved grammar pattern {pattern}.",
                "production",
                [pattern, *vocabulary[:2]],
                "controlled",
            )
        )
    else:
        goals.append(
            _goal(
                "goal_mixed_guided_response",
                "Use the approved vocabulary in a guided response.",
                "production",
                vocabulary[:3],
                "controlled",
            )
        )
    _set_route_states(plan, vocabulary, goals)
