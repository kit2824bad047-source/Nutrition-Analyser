"""Deterministic personalized food recommendation engine backed by SQLite Food catalogue (Phase 7 Stage 2)."""

from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any
from sqlalchemy import or_

from backend.database.models import Food, User
from backend.services.food_service import (
    FOOD_CATEGORIES,
    MAX_PORTION_GRAMS,
    MIN_PORTION_GRAMS,
    calculate_portion_nutrition,
    validate_meal_type,
)

DEFAULT_MAX_RECOMMENDATION_PORTION_G = 300.0
DEFAULT_PORTION_STEP_G = 10.0
MIN_USEFUL_CALORIES_PER_100G = 10.0

MEANINGFUL_GAP_THRESHOLDS: dict[str, float] = {
    "calories": 50.0,
    "protein": 5.0,
    "carbs": 10.0,
    "fat": 3.0,
}

DATA_QUALITY_TIEBREAK_BONUS: dict[str, float] = {
    "verified_sourced": 0.03,
    "approximate_estimate": 0.015,
    "user_provided": 0.0,
}

MEAL_CATEGORY_MAP: dict[str, frozenset[str]] = {
    "breakfast": frozenset(
        {"indian_breakfast", "dairy", "eggs", "fruits", "rice_and_grains", "nuts_and_seeds", "other_foods"}
    ),
    "lunch": frozenset(
        {"rice_and_grains", "vegetables", "dairy", "meat_and_poultry", "seafood", "eggs", "other_foods"}
    ),
    "dinner": frozenset(
        {"rice_and_grains", "vegetables", "dairy", "meat_and_poultry", "seafood", "eggs", "other_foods"}
    ),
    "snacks": frozenset(
        {"snacks", "fruits", "nuts_and_seeds", "dairy", "eggs", "indian_breakfast", "other_foods"}
    ),
}

RECOMMENDATION_DISCLAIMER = (
    "Food suggestions are deterministic calorie- and macro-based estimates from the app catalogue and are not medical advice. "
    "Log items only after reviewing portions and nutrition provenance."
)


def _extract_nutrients_state(analysis: dict[str, Any]) -> dict[str, dict[str, float]]:
    raw = analysis.get("nutrients") or {}
    state: dict[str, dict[str, float]] = {}
    for key in ("calories", "protein", "carbs", "fat"):
        entry = raw.get(key) or {}
        state[key] = {
            "consumed": float(entry.get("consumed") or 0.0),
            "target": float(entry.get("target") or 0.0),
            "remaining": float(entry.get("remaining") or 0.0),
            "excess": float(entry.get("excess") or 0.0),
        }
    return state


def _identify_active_gaps(nutrients: dict[str, dict[str, float]]) -> dict[str, float]:
    """Return nutrients with meaningful remaining gap weighted by relative shortfall."""
    gaps: dict[str, float] = {}
    for key, threshold in MEANINGFUL_GAP_THRESHOLDS.items():
        rem = nutrients[key]["remaining"]
        target = nutrients[key]["target"]
        if target > 0.0 and rem >= threshold:
            gaps[key] = round(min(1.0, rem / target), 4)
    return gaps


def _compute_safe_portion(
    food: Food,
    nutrients: dict[str, dict[str, float]],
    active_gaps: dict[str, float],
    max_portion_g: float,
    step_g: float,
) -> dict[str, Any] | None:
    """
    Calculate a realistic, calorie-safe serving size in grams using only stored Food fields.
    Returns None if no useful portion fits safely within the remaining calorie budget.
    """
    cal_100 = float(food.calories_per_100g or 0.0)
    pro_100 = float(food.protein_per_100g or 0.0)
    carb_100 = float(food.carbs_per_100g or 0.0)
    fat_100 = float(food.fat_per_100g or 0.0)

    if cal_100 < MIN_USEFUL_CALORIES_PER_100G:
        return None

    rem_cal = nutrients["calories"]["remaining"]
    if rem_cal <= 0.0:
        return None

    # Ceiling so recommended portion never exceeds remaining calorie target, max grams,
    # or a single-item reasonable meal energy share (~35% of remaining budget up to 550 kcal).
    calorie_cap_g = (rem_cal / cal_100) * 100.0
    reasonable_meal_kcal = min(rem_cal, max(200.0, min(550.0, rem_cal * 0.35)))
    practical_cal_cap_g = (reasonable_meal_kcal / cal_100) * 100.0
    upper_cap_g = min(max_portion_g, calorie_cap_g, practical_cal_cap_g)
    if upper_cap_g < MIN_PORTION_GRAMS:
        upper_cap_g = min(max_portion_g, calorie_cap_g)
    if upper_cap_g < MIN_PORTION_GRAMS:
        return None

    # Determine desired gram estimates based on active nutritional gaps (never overshooting ~40% of huge deficits)
    candidate_grams: list[float] = []
    macro_gaps_present = any(k in active_gaps for k in ("protein", "carbs", "fat"))

    if "protein" in active_gaps and pro_100 >= 3.0:
        desired_pro = min(nutrients["protein"]["remaining"], max(15.0, nutrients["protein"]["remaining"] * 0.40))
        candidate_grams.append((desired_pro / pro_100) * 100.0)
    if "carbs" in active_gaps and carb_100 >= 5.0:
        desired_carb = min(nutrients["carbs"]["remaining"], max(25.0, nutrients["carbs"]["remaining"] * 0.40))
        candidate_grams.append((desired_carb / carb_100) * 100.0)
    if "fat" in active_gaps and fat_100 >= 3.0:
        desired_fat = min(nutrients["fat"]["remaining"], max(10.0, nutrients["fat"]["remaining"] * 0.40))
        candidate_grams.append((desired_fat / fat_100) * 100.0)

    if not candidate_grams:
        if macro_gaps_present and "calories" not in active_gaps:
            return None
        if cal_100 > 0.0:
            desired_cal = min(rem_cal, max(150.0, rem_cal * 0.35))
            candidate_grams.append((desired_cal / cal_100) * 100.0)

    if not candidate_grams:
        return None

    # Use conservative tightest-matching gap estimate within calorie & practical single-serving caps
    raw_grams = min(upper_cap_g, min(candidate_grams))

    # Snap cleanly to configured step_g (default 10g) without exceeding upper_cap_g
    if step_g > 0 and raw_grams >= step_g:
        snapped = math.floor(raw_grams / step_g) * step_g
    else:
        # Check verified serving conversions when portion is small (e.g. nuts/spreads <= 30g), else snap to integer g
        conversions = food.get_serving_conversions() if hasattr(food, "get_serving_conversions") else {}
        matching_conv = [
            float(g)
            for g in conversions.values()
            if MIN_PORTION_GRAMS <= float(g) <= upper_cap_g
        ]
        if matching_conv:
            snapped = round(max(matching_conv), 2)
        else:
            snapped = round(min(upper_cap_g, math.floor(raw_grams * 2.0) / 2.0), 2)

    snapped = min(snapped, upper_cap_g)
    if snapped < MIN_PORTION_GRAMS:
        return None

    snapshot = calculate_portion_nutrition(food, snapped)

    # Guard floating rounding edge so calories never exceed remaining budget
    if snapshot["calories"] > rem_cal + 0.01:
        if step_g > 0 and snapped - step_g >= MIN_PORTION_GRAMS:
            snapped = round(snapped - step_g, 2)
            snapshot = calculate_portion_nutrition(food, snapped)
        else:
            return None

    if snapshot["calories"] > rem_cal + 0.01 or snapshot["calories"] < 5.0:
        return None

    # Ensure portion meaningfully contributes to at least one active gap
    matched_gaps = _evaluate_matched_gaps(snapshot, active_gaps)
    if not matched_gaps:
        return None

    snapshot["matched_gaps"] = matched_gaps
    return snapshot


def _evaluate_matched_gaps(snapshot: dict[str, Any], active_gaps: dict[str, float]) -> list[str]:
    matched: list[str] = []
    if "protein" in active_gaps and snapshot["protein"] >= 3.0:
        matched.append("protein")
    if "carbs" in active_gaps and snapshot["carbs"] >= 5.0:
        matched.append("carbs")
    if "fat" in active_gaps and snapshot["fat"] >= 2.0:
        matched.append("fat")
    if "calories" in active_gaps and snapshot["calories"] >= 35.0:
        matched.append("calories")
    return matched


def _score_candidate(
    food: Food,
    snapshot: dict[str, Any],
    nutrients: dict[str, dict[str, float]],
    active_gaps: dict[str, float],
    primary_gaps: list[str],
) -> float:
    """
    Deterministic multi-factor score balancing gap coverage, macro-per-calorie efficiency,
    and spillover penalty, with data quality strictly limited to tie-breaking.
    """
    score = 0.0
    cal_val = max(snapshot["calories"], 1.0)

    # 1. Weighted remaining-gap coverage (macro deficits prioritized appropriately)
    for idx, gap_key in enumerate(("protein", "carbs", "fat", "calories")):
        if gap_key not in active_gaps:
            continue
        rem = max(nutrients[gap_key]["remaining"], 1.0)
        contrib = float(snapshot.get(gap_key, 0.0))
        coverage = min(1.0, contrib / rem)
        gap_weight = 1.0 + active_gaps[gap_key]
        if primary_gaps and gap_key == primary_gaps[0]:
            gap_weight *= 1.45
        elif len(primary_gaps) > 1 and gap_key == primary_gaps[1]:
            gap_weight *= 1.15
        score += coverage * gap_weight

    # 2. Macro-calorie efficiency so high-calorie dense foods do not overpower macro-lean options
    pro_kcal_share = (snapshot["protein"] * 4.0) / cal_val
    carb_kcal_share = (snapshot["carbs"] * 4.0) / cal_val
    fat_kcal_share = (snapshot["fat"] * 9.0) / cal_val

    if primary_gaps:
        top_gap = primary_gaps[0]
        if top_gap == "protein":
            score += pro_kcal_share * 0.90
        elif top_gap == "carbs":
            score += carb_kcal_share * 0.70
        elif top_gap == "fat":
            score += fat_kcal_share * 0.65
        elif top_gap == "calories":
            # Balanced multi-macro foods score smoothly on general calorie shortfalls
            score += (min(pro_kcal_share, 0.45) + min(carb_kcal_share, 0.55) + min(fat_kcal_share, 0.40)) * 0.35

    # 3. Macro spillover penalty: avoid pushing non-deficit or already-exceeded macros far over target
    for macro_key in ("protein", "carbs", "fat"):
        macro_rem = nutrients[macro_key]["remaining"]
        macro_excess = nutrients[macro_key]["excess"]
        macro_add = float(snapshot.get(macro_key, 0.0))
        if macro_excess > 0.0 and macro_add > 2.0:
            target = max(nutrients[macro_key]["target"], 1.0)
            score -= (macro_add / target) * 1.40
        elif macro_key not in active_gaps and macro_rem >= 0.0 and macro_add > macro_rem + 2.0:
            target = max(nutrients[macro_key]["target"], 1.0)
            score -= ((macro_add - macro_rem) / target) * 0.90

    # 4. Data-quality preference strictly as small tie-breaker (never overrides nutritional suitability)
    score += DATA_QUALITY_TIEBREAK_BONUS.get(food.data_quality, 0.0)
    return round(score, 6)


def _build_reason(
    food: Food,
    snapshot: dict[str, Any],
    nutrients: dict[str, dict[str, float]],
    meal_type: str | None,
    meal_match: bool,
) -> str:
    matched = snapshot["matched_gaps"]
    parts: list[str] = []

    highlight_bits: list[str] = []
    if "protein" in matched:
        highlight_bits.append(
            f"{snapshot['protein']}g protein toward {nutrients['protein']['remaining']}g remaining"
        )
    if "carbs" in matched:
        highlight_bits.append(
            f"{snapshot['carbs']}g carbohydrates toward {nutrients['carbs']['remaining']}g remaining"
        )
    if "fat" in matched:
        highlight_bits.append(
            f"{snapshot['fat']}g fat toward {nutrients['fat']['remaining']}g remaining"
        )
    if "calories" in matched and not highlight_bits:
        highlight_bits.append(
            f"{snapshot['calories']} kcal toward {nutrients['calories']['remaining']} kcal remaining"
        )
    elif "calories" in matched:
        highlight_bits.append(
            f"within your {nutrients['calories']['remaining']} kcal remaining calorie budget"
        )

    parts.append(
        f"A {snapshot['portion_grams']}g serving provides " + ", ".join(highlight_bits) + "."
    )

    if meal_type and not meal_match:
        parts.append(
            f"General catalogue option shown because fewer direct {meal_type}-category foods fit your remaining gaps."
        )

    if food.data_quality == "approximate_estimate":
        parts.append("Nutrition values come from approximate culinary estimates.")
    elif food.data_quality == "user_provided":
        parts.append("Nutrition values come from your custom user-provided food entry.")

    return " ".join(parts)


def generate_food_recommendations(
    user: User,
    analysis: dict[str, Any],
    meal_type: str | None = None,
    limit: int = 5,
    app_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Generate deterministic, safe, explainable Food catalogue recommendations sized via calculate_portion_nutrition().
    Never writes FoodLog rows and never exposes another user's custom foods.
    """
    if isinstance(limit, bool):
        raise ValueError("limit must be an integer between 1 and 20.")
    try:
        parsed_limit = int(limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer between 1 and 20.") from exc
    if not (1 <= parsed_limit <= 20):
        raise ValueError("limit must be between 1 and 20.")

    canonical_meal = validate_meal_type(meal_type, allow_none=True)

    cfg = app_config or {}
    max_portion_g = float(cfg.get("MAX_RECOMMENDATION_PORTION_G", DEFAULT_MAX_RECOMMENDATION_PORTION_G))
    max_portion_g = max(MIN_PORTION_GRAMS, min(MAX_PORTION_GRAMS, max_portion_g))
    step_g = float(cfg.get("RECOMMENDATION_PORTION_STEP_G", DEFAULT_PORTION_STEP_G))

    target_status = analysis.get("target_status")
    base_warnings = list(analysis.get("warnings") or [])

    if target_status != "ok":
        return {
            "date": analysis.get("date"),
            "meal_type": canonical_meal,
            "status": target_status or "unavailable",
            "focus_nutrients": [],
            "recommendations": [],
            "warnings": base_warnings,
            "message": (
                base_warnings[0]
                if base_warnings
                else "Complete a valid adult profile to receive personalized food recommendations."
            ),
            "auto_logged": False,
            "disclaimer": RECOMMENDATION_DISCLAIMER,
        }

    accessible_foods = (
        Food.query.filter(or_(Food.is_custom.is_(False), Food.created_by_user_id == user.id))
        .order_by(Food.id.asc())
        .all()
    )
    if not accessible_foods:
        return {
            "date": analysis.get("date"),
            "meal_type": canonical_meal,
            "status": "empty_catalogue",
            "focus_nutrients": [],
            "recommendations": [],
            "warnings": base_warnings + ["The food catalogue currently contains no foods available to you."],
            "message": "No foods are available in the catalogue to recommend.",
            "auto_logged": False,
            "disclaimer": RECOMMENDATION_DISCLAIMER,
        }

    nutrients = _extract_nutrients_state(analysis)
    active_gaps = _identify_active_gaps(nutrients)
    primary_gaps = list(analysis.get("primary_gaps") or [])

    # Safety: if calories are exhausted or exceeded, never recommend additional foods that push calories over target
    rem_cal = nutrients["calories"]["remaining"]
    if nutrients["calories"]["excess"] > 0.0 or rem_cal < 15.0:
        remaining_macros = [k for k in ("protein", "carbs", "fat") if k in active_gaps]
        note = "Daily calorie budget has already been reached or exceeded; no additional foods are recommended so your calorie target is not pushed higher."
        if remaining_macros:
            note += f" (Unfilled macro gap(s): {', '.join(remaining_macros)}.)"
        return {
            "date": analysis.get("date"),
            "meal_type": canonical_meal,
            "status": "calorie_budget_reached",
            "focus_nutrients": [],
            "recommendations": [],
            "warnings": base_warnings + [note],
            "message": note,
            "auto_logged": False,
            "disclaimer": RECOMMENDATION_DISCLAIMER,
        }

    if not active_gaps:
        msg = "Logged intake already meets or tracks closely with your daily calorie and macronutrient targets."
        return {
            "date": analysis.get("date"),
            "meal_type": canonical_meal,
            "status": "targets_met",
            "focus_nutrients": [],
            "recommendations": [],
            "warnings": base_warnings,
            "message": msg,
            "auto_logged": False,
            "disclaimer": RECOMMENDATION_DISCLAIMER,
        }

    scored_meal_matches: list[tuple[float, Food, dict[str, Any], bool]] = []
    scored_general_fallbacks: list[tuple[float, Food, dict[str, Any], bool]] = []

    allowed_meal_cats = MEAL_CATEGORY_MAP.get(canonical_meal) if canonical_meal else None

    for food in accessible_foods:
        snapshot = _compute_safe_portion(
            food=food,
            nutrients=nutrients,
            active_gaps=active_gaps,
            max_portion_g=max_portion_g,
            step_g=step_g,
        )
        if snapshot is None:
            continue

        score = _score_candidate(
            food=food,
            snapshot=snapshot,
            nutrients=nutrients,
            active_gaps=active_gaps,
            primary_gaps=primary_gaps,
        )
        is_meal_match = True if allowed_meal_cats is None else (food.category in allowed_meal_cats)
        entry = (score, food, snapshot, is_meal_match)
        if is_meal_match:
            scored_meal_matches.append(entry)
        else:
            scored_general_fallbacks.append(entry)

    scored_meal_matches.sort(key=lambda item: (-item[0], item[1].name.lower(), item[1].id))
    scored_general_fallbacks.sort(key=lambda item: (-item[0], item[1].name.lower(), item[1].id))

    selected = scored_meal_matches[:parsed_limit]
    used_meal_fallback = False
    if len(selected) < parsed_limit and scored_general_fallbacks:
        needed = parsed_limit - len(selected)
        selected.extend(scored_general_fallbacks[:needed])
        used_meal_fallback = True

    if not selected:
        msg = (
            "No catalogue food could be safely sized within your remaining calorie budget "
            f"({round(rem_cal, 1)} kcal) without creating an excessive nutrient imbalance."
        )
        return {
            "date": analysis.get("date"),
            "meal_type": canonical_meal,
            "status": "no_suitable_food",
            "focus_nutrients": primary_gaps or list(active_gaps.keys()),
            "recommendations": [],
            "warnings": base_warnings + [msg],
            "message": msg,
            "auto_logged": False,
            "disclaimer": RECOMMENDATION_DISCLAIMER,
        }

    recommendations: list[dict[str, Any]] = []
    has_approx = False
    has_custom = False

    for score, food, snapshot, is_meal_match in selected:
        if food.data_quality == "approximate_estimate":
            has_approx = True
        if food.data_quality == "user_provided" or food.is_custom:
            has_custom = True

        item_dict: dict[str, Any] = {
            "food_id": food.id,
            "food_name": food.name,
            "category": food.category,
            "category_label": FOOD_CATEGORIES.get(food.category, food.category),
            "suggested_portion_grams": snapshot["portion_grams"],
            "serving_note": (
                f"{snapshot['portion_grams']}g calculated from catalogue per-100g data"
            ),
            "calories": snapshot["calories"],
            "protein": snapshot["protein"],
            "carbs": snapshot["carbs"],
            "fat": snapshot["fat"],
            "data_quality": food.data_quality,
            "source": food.source,
            "is_custom": bool(food.is_custom),
            "meal_match": is_meal_match,
            "matched_gaps": snapshot["matched_gaps"],
            "reason": _build_reason(
                food=food,
                snapshot=snapshot,
                nutrients=nutrients,
                meal_type=canonical_meal,
                meal_match=is_meal_match,
            ),
            "score": round(score, 4),
        }
        if "fiber" in snapshot:
            item_dict["fiber"] = snapshot["fiber"]
        if "sugar" in snapshot:
            item_dict["sugar"] = snapshot["sugar"]
        recommendations.append(item_dict)

    warnings = list(base_warnings)
    if used_meal_fallback and canonical_meal:
        warnings.append(
            f"Fewer suitable {canonical_meal}-category options matched your remaining budget; general catalogue foods were included."
        )
    if has_approx:
        warnings.append(
            "One or more suggestions use approximate culinary estimates rather than lab-verified nutrition."
        )
    if has_custom:
        warnings.append(
            "One or more suggestions come from your user-provided custom food entries."
        )

    return {
        "date": analysis.get("date"),
        "meal_type": canonical_meal,
        "status": "ok",
        "focus_nutrients": primary_gaps or list(active_gaps.keys()),
        "recommendations": recommendations,
        "warnings": warnings,
        "message": f"Found {len(recommendations)} catalogue suggestion(s) fitting your remaining budget.",
        "auto_logged": False,
        "disclaimer": RECOMMENDATION_DISCLAIMER,
    }
