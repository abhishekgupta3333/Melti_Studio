"""
Core logic for the Segment Builder page. No web code here, so it can be tested on its own.

Pipeline:
    upload (Excel, fixed schema) -> validate columns -> filters (AND) -> segment
    -> brief (aggregated, no personal data) -> payload (JSON) -> agent API
"""
import json
import os
from datetime import datetime, timezone

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "schema_columns.json"), encoding="utf-8") as f:
    EXPECTED_COLUMNS = json.load(f)

SHEET_NAME = "Respondents"
MULTI_SEP = " | "
MIN_PCT_N = 15      # below this, the brief reports counts only, no percentages
MIN_SEGMENT_N = 10  # below this, the UI warns the segment is too small

# ---------------------------------------------------------------------------
# Categories shown in the filter panel. Every column in the schema appears once.
# ---------------------------------------------------------------------------
CATEGORIES = {
    "Demographics": [
        "age", "age_group_bracket", "gender", "city", "locality", "marital_status",
        "children_count", "living_arrangement", "language", "education",
    ],
    "Work and income": [
        "occupation", "occupation_class", "employment_type", "work_mode", "commute_type",
        "personal_income", "income_bracket",
    ],
    "Spending and financial": [
        "monthly_grocery_spend", "monthly_food_spend", "monthly_snack_spend",
        "monthly_beverage_spend", "monthly_qcommerce_spend", "monthly_savings",
        "emi_burden_score", "price_sensitivity_score", "discount_dependency",
        "premium_affinity_score", "impulse_purchase_score", "switch_for_price_discount",
        "acceptable_price_point",
    ],
    "Lifestyle and social": [
        "exercise_frequency", "gaming_frequency", "travel_frequency_per_year",
        "weekend_outing_frequency_per_month", "stress_level", "try_new_things",
        "lifestyle_interests", "daily_social_media_usage", "primary_social_media_platform",
        "social_platforms_used",
    ],
    "Everyday food and drink": [
        "tea_frequency", "coffee_frequency", "milk_frequency", "protein_drink_frequency",
        "energy_drink_frequency", "cafe_visit_frequency", "chocolate_frequency",
        "milk_chocolate_affinity", "dark_chocolate_affinity", "dessert_frequency",
        "sweetness_preference", "other_beverages_consumed",
    ],
    "Hot chocolate habits": [
        "hot_chocolate_awareness", "hot_chocolate_frequency", "cafe_hot_chocolate_frequency",
        "home_hot_chocolate_frequency", "hc_consumption_frequency", "hc_consumption_occasions",
        "hc_preparation_method", "hc_purchase_channel", "instant_mix_usage",
        "single_serve_interest", "family_pack_interest", "usual_hc_brand_text",
        "brand_preference_reasons", "brand_satisfaction_rating", "switch_for_better_taste",
        "hc_primary_motivation", "hc_product_pain_points", "hc_desired_improvements",
    ],
    "Product preferences": [
        "preferred_hc_formulation", "preferred_product_format", "flavour_interest_list",
        "preferred_packaging_style", "new_brand_purchase_barrier",
    ],
    "Purchase drivers and psychology": [
        "price_importance", "brand_importance", "convenience_importance", "reviews_importance",
        "health_importance", "ingredient_importance", "comfort_seeking", "nostalgia_orientation",
        "indulgence_seeking_tendency", "brand_loyalty_score", "social_trend_susceptibility_score",
        "reward_seeking_score", "trend_following_score", "influenced_by_reviews",
        "influenced_by_endorsements",
    ],
    "Health and dietary (sensitive)": [
        "sugar_consciousness", "diabetic", "lactose_intolerance", "lactose_intolerant_flag",
        "vegan", "vegan_flag", "has_allergies",
    ],
    "Internal labels": [
        "personality_primary", "personality_secondary", "personality_description",
    ],
    "Identifiers": ["respondent_id", "residence_location_text", "email"],
}

# Medical or health-status fields: filterable, but never sent to the agent.
SENSITIVE = {
    "diabetic", "lactose_intolerance", "lactose_intolerant_flag", "vegan", "vegan_flag",
    "has_allergies",
}
# Internal labels and free text are not offered as filters.
NOT_FILTERABLE = {
    "respondent_id", "residence_location_text", "personality_description", "usual_hc_brand_text",
    "email",
}
MULTI_VALUED = {
    "lifestyle_interests", "social_platforms_used", "other_beverages_consumed",
    "hc_consumption_occasions", "hc_product_pain_points", "hc_desired_improvements",
    "flavour_interest_list", "brand_preference_reasons",
}

# Fields the brief may contain. Anything not listed here never reaches the agent.
AUDIENCE_FIELDS = ["age_group_bracket", "income_bracket", "occupation_class", "employment_type"]
TRAIT_FIELDS = [
    "dark_chocolate_affinity", "milk_chocolate_affinity", "sweetness_preference",
    "sugar_consciousness", "health_importance", "ingredient_importance", "exercise_frequency",
    "price_importance", "discount_dependency", "reviews_importance", "convenience_importance",
    "comfort_seeking", "nostalgia_orientation", "indulgence_seeking_tendency", "try_new_things",
    "hot_chocolate_frequency", "single_serve_interest", "family_pack_interest",
    "instant_mix_usage", "cafe_visit_frequency",
]
PRODUCT_FIELDS = [
    "preferred_product_format", "preferred_hc_formulation", "acceptable_price_point",
    "flavour_interest_list",
]
MOTIVATION_FIELDS = [
    "hc_primary_motivation", "hc_product_pain_points", "hc_purchase_channel",
    "hc_consumption_occasions", "hc_desired_improvements",
]
TONE_FIELDS = ["preferred_packaging_style", "lifestyle_interests"]
INDIVIDUAL_FIELDS = [
    "flavour_interest_list", "hc_product_pain_points", "hc_consumption_occasions",
    "hc_purchase_channel",
]

AVOID = [
    "Do not mention filters, segment rules, or how the audience was selected.",
    "Do not mention income, spending, savings, or any financial figures.",
    "Do not mention health conditions, allergies, dietary restrictions, or medical terms.",
    "Do not mention internal labels, personas, or scores.",
    "Do not use names, locations, or exact ages.",
    "Do not make nutrition, health, or organic claims without flagging them for review.",
    "Use counts or vague words such as 'many' when the group is small.",
]


# ---------------------------------------------------------------------------
# Validation and schema description
# ---------------------------------------------------------------------------
def category_of(col):
    for cat, cols in CATEGORIES.items():
        if col in cols:
            return cat
    return "Other"


def validate_upload(file_obj):
    """Return (df, None) if the file matches the fixed schema, else (None, error message)."""
    try:
        df = pd.read_excel(file_obj, sheet_name=SHEET_NAME)
    except ValueError as e:
        return None, f"Could not find a sheet named '{SHEET_NAME}': {e}"
    except Exception as e:  # corrupt file, wrong format
        return None, f"Could not read the Excel file: {e}"

    got = list(df.columns)
    if got == EXPECTED_COLUMNS:
        return df, None

    missing = [c for c in EXPECTED_COLUMNS if c not in got]
    extra = [c for c in got if c not in EXPECTED_COLUMNS]
    msg = [f"This file does not match the required format ({len(EXPECTED_COLUMNS)} columns, fixed order)."]
    if missing:
        msg.append(f"Missing columns: {', '.join(missing)}")
    if extra:
        msg.append(f"Unexpected columns: {', '.join(extra)}")
    if not missing and not extra:
        msg.append("The columns are the right names but in a different order.")
    return None, " ".join(msg)


def split_multi(value):
    if pd.isna(value):
        return []
    return [x.strip() for x in str(value).split(MULTI_SEP) if x.strip()]


def describe_columns(df):
    """Filter metadata for the UI: type, options or range, category, sensitivity."""
    out = []
    for col in EXPECTED_COLUMNS:
        if col in NOT_FILTERABLE:
            continue
        s = df[col]
        item = {
            "attribute": col,
            "category": category_of(col),
            "sensitive": col in SENSITIVE,
        }
        if pd.api.types.is_numeric_dtype(s):
            lo, hi = s.min(), s.max()
            item.update(
                type="numeric",
                min=None if pd.isna(lo) else float(lo),
                max=None if pd.isna(hi) else float(hi),
            )
        else:
            if col in MULTI_VALUED:
                opts = sorted({o for v in s for o in split_multi(v)})
            else:
                opts = sorted({str(v) for v in s.dropna()})
            item.update(type="categorical", options=opts, multi=col in MULTI_VALUED)
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------
def apply_filters(df, filters):
    """Filters are combined with AND. Each filter: {attribute, op, value}.
    op 'in'      -> value is a list of allowed options (multi-valued: any match)
    op 'between' -> value is [low, high] (numeric, inclusive)
    """
    mask = pd.Series(True, index=df.index)
    for f in filters:
        col, op, val = f["attribute"], f["op"], f["value"]
        if col not in df.columns or col in NOT_FILTERABLE:
            raise ValueError(f"'{col}' cannot be used as a filter.")
        if op == "in":
            if not val:
                raise ValueError(f"'{col}' needs at least one option.")
            allowed = set(val)
            if col in MULTI_VALUED:
                m = df[col].map(lambda v: any(x in allowed for x in split_multi(v)))
            else:
                m = df[col].astype(str).isin(allowed)
        elif op == "between":
            lo, hi = float(val[0]), float(val[1])
            m = df[col].between(lo, hi)
        else:
            raise ValueError(f"Unknown operator '{op}'.")
        mask &= m.fillna(False)
    return df[mask]


def describe_filter(f):
    if f["op"] == "between":
        return f"{f['attribute']} between {f['value'][0]} and {f['value'][1]}"
    return f"{f['attribute']} is any of: {', '.join(map(str, f['value']))}"


# ---------------------------------------------------------------------------
# Brief builder (aggregated, no individual records except the optional single-person view)
# ---------------------------------------------------------------------------
def top_values(seg, col, k=3):
    n = len(seg)
    if n == 0:
        return []
    if col in MULTI_VALUED:
        counts = pd.Series([o for v in seg[col] for o in split_multi(v)]).value_counts()
    else:
        counts = seg[col].dropna().astype(str).value_counts()
    out = []
    for value, count in counts.head(k).items():
        item = {"value": value, "count": int(count), "of": n}
        if n >= MIN_PCT_N:
            item["share"] = round(count / n, 2)
        out.append(item)
    return out


def top_trait(seg, col):
    """Strongest single answer for a trait, used to pick the segment's core traits."""
    if len(seg) == 0 or col not in seg.columns:
        return None
    vc = seg[col].dropna().astype(str).value_counts()
    if vc.empty:
        return None
    value, count = vc.index[0], int(vc.iloc[0])
    return {"attribute": col, "top_value": value, "count": count, "of": len(seg),
            "_ratio": count / len(seg)}


def build_brief(df_all, seg, segment_name, filters, respondent_id=None):
    n = len(seg)
    total = len(df_all)

    traits = [t for t in (top_trait(seg, c) for c in TRAIT_FIELDS) if t]
    traits.sort(key=lambda t: t["_ratio"], reverse=True)
    core_traits = []
    for t in traits[:3]:
        t.pop("_ratio")
        if n >= MIN_PCT_N:
            t["share"] = round(t["count"] / n, 2)
        core_traits.append(t)

    brief = {
        "segment": {
            "name": segment_name,
            "size": n,
            "size_of_total": total,
            "percentages_reported": n >= MIN_PCT_N,
            "small_group": n < MIN_PCT_N,
        },
        "audience": {c: top_values(seg, c, 3) for c in AUDIENCE_FIELDS},
        "core_traits": core_traits,
        "product": {c: top_values(seg, c, 3) for c in PRODUCT_FIELDS},
        "motivation": {c: top_values(seg, c, 2) for c in MOTIVATION_FIELDS},
        "tone": {c: top_values(seg, c, 2) for c in TONE_FIELDS},
        "constraints": {"avoid": AVOID},
    }

    if respondent_id:
        row = seg[seg["respondent_id"] == respondent_id]
        if row.empty:
            raise ValueError(f"Respondent {respondent_id} is not in the current segment.")
        r = row.iloc[0]
        individual = {}
        for c in INDIVIDUAL_FIELDS:
            vals = split_multi(r[c]) if c in MULTI_VALUED else [str(r[c])]
            individual[c] = vals[:2] if c in MULTI_VALUED else vals
        brief["individual"] = {"note": "Use at most 3 to 4 of these fields in the email.", **individual}
    return brief


AGENT_OPTIONS = {
    "professional": "Professional: formal, precise, polished",
    "witty": "Witty: slick, clever, funny",
    "warm": "Warm: friendly, conversational, empathetic",
    "custom": "Custom: your own instructions",
}
MAX_CUSTOM_CHARS = 1000


def build_payload(brief, agent_id="professional", custom_instructions=None):
    """
    Wraps the brief for the workflow. The routing block is read by the workflow's
    conditional logic to choose the agent. Custom instructions are only included
    when agent_id is 'custom'.
    """
    if agent_id not in AGENT_OPTIONS:
        raise ValueError(f"Unknown agent '{agent_id}'.")
    payload = {
        "schema_version": "1.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "routing": {"agent_id": agent_id},
        "brief": brief,
    }
    if agent_id == "custom":
        text = (custom_instructions or "").strip()
        if not text:
            raise ValueError("Enter custom instructions, or choose a predefined agent.")
        if len(text) > MAX_CUSTOM_CHARS:
            raise ValueError(f"Custom instructions must be {MAX_CUSTOM_CHARS} characters or fewer.")
        payload["custom_instructions"] = text
    return payload


# ---------------------------------------------------------------------------
# Helpers added for the web version
# ---------------------------------------------------------------------------
PREVIEW_BASE_COLUMNS = ["respondent_id", "age_group_bracket", "income_bracket", "occupation_class"]


def preview_table(seg, filters, limit=10):
    """First rows of the segment as JSON-safe records, plus the columns shown."""
    cols = list(PREVIEW_BASE_COLUMNS)
    cols += [f["attribute"] for f in filters if f["attribute"] not in cols]
    cols = [c for c in cols if c in seg.columns]
    rows = json.loads(seg[cols].head(limit).to_json(orient="records", force_ascii=False))
    return cols, rows


def build_contact_rows(seg, segment_name):
    """Rows for the Brevo contacts/import call: first_name/last_name/email.

    `respondent_id` is used as the first name (it is the per-person
    identifier in the sheet), `segment_name` is written as the last name for
    every row (so Brevo's LASTNAME attribute carries the segment name), and
    `email` comes straight from the uploaded sheet. Rows with no email are
    skipped — Brevo's import needs one per contact.
    """
    if "email" not in seg.columns:
        raise ValueError(
            "The respondent file has no 'email' column. Add one (see templates/README "
            "and the respondent file schema) before building the Brevo contact list."
        )
    rows = []
    for _, r in seg.iterrows():
        email = str(r.get("email") or "").strip()
        if not email or email.lower() == "nan":
            continue
        rows.append({
            "first_name": str(r.get("respondent_id") or "").strip(),
            "last_name": segment_name,
            "email": email,
        })
    return rows


def segment_warning(n):
    """Same thresholds the Streamlit page used. Returns (level, message) or None."""
    if n == 0:
        return "warn", "No one matches these filters. Loosen one of them."
    if n < MIN_SEGMENT_N:
        return "warn", f"This segment has fewer than {MIN_SEGMENT_N} people. Consider loosening one filter."
    if n < MIN_PCT_N:
        return "info", f"Under {MIN_PCT_N} people: the brief will use counts instead of percentages."
    return None
