import pytest

from dhbridge.emotion import BODY_EMOTIONS, BY_NAME, plan_emotion


EXPECTED = {
    "平静": "idle", "亲近": "happy", "欣喜": "happy", "好奇": "idle",
    "担心": "sad", "难过": "sad", "困惑": "idle", "不耐烦": "anger",
    "生气": "anger", "惊讶": "surprise", "不安": "fear", "疲倦": "sad",
    "慌张": "fear", "害怕": "fear",
}


def test_every_pinned_brain_emotion_has_a_body_label():
    # Mirrors digitalhuman.mind.EMOTION in brain commit ac499962.
    assert set(BY_NAME) == set(EXPECTED)
    assert set(BY_NAME.values()) <= set(BODY_EMOTIONS)
    for name, label in EXPECTED.items():
        plan = plan_emotion({"name": name, "expression": "ignored", "intensity": 0.7})
        assert plan.body_label == label and not plan.fallback
        assert plan.source_name == name


def test_expression_code_is_only_a_fallback():
    assert plan_emotion({"name": "未知", "expression": "joy"}).body_label == "happy"
    assert plan_emotion({"expression": "fear"}).body_label == "fear"
    plan = plan_emotion({"name": "未知", "expression": "not-real"})
    assert plan.body_label == "idle" and plan.fallback
    assert plan_emotion({"intensity": 0.5}).fallback


def test_intensity_is_clamped_and_becomes_fade_not_a_fake_body_strength():
    low = plan_emotion({"name": "生气", "intensity": 0.1}, fade_min=0.25, fade_max=0.6)
    high = plan_emotion({"name": "生气", "intensity": 0.95}, fade_min=0.25, fade_max=0.6)
    assert low.intensity == 0.1 and high.intensity == 0.95
    assert 0.25 <= high.fade_seconds < low.fade_seconds <= 0.6
    assert plan_emotion({"name": "生气", "intensity": -9}).intensity == 0.0
    assert plan_emotion({"name": "生气", "intensity": 9}).intensity == 1.0
    assert plan_emotion({"name": "生气", "intensity": "loud"}).intensity == 0.5
    assert plan_emotion({"name": "平静", "intensity": 0.1}).fade_seconds == 0.45


def test_blend_metadata_is_preserved_not_pretended_to_be_applied():
    plan = plan_emotion({
        "name": "难过", "intensity": 0.6,
        "blend": {"难过": 0.6, "亲近": 0.3, "bad": "x", "too_big": 5},
    })
    assert plan.body_label == "sad"
    assert plan.blend == {"难过": 0.6, "亲近": 0.3, "too_big": 1.0}
    # No raw invalid value is passed anywhere into a body command.
    assert plan.fade_seconds <= 0.6
