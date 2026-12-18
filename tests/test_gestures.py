from dhbridge.gestures import DIRECT, NOOP, plan_gaze, plan_gesture


def test_supported_gestures_map_to_reviewed_body_actions():
    assert plan_gesture({"name": "nod", "duration": 0.8}).body_name == "nod"
    plan = plan_gesture({"name": "shake", "duration": 1.3}, speed=2.0)
    assert plan.mode == "play" and plan.body_name == "shake_head"
    assert plan.duration_hint == 0.65
    assert plan_gesture({"name": "wave"}).body_name == "wave"
    assert plan_gesture({"name": "offer"}).body_name == "offer_hand"


def test_unsupported_gestures_fail_closed_and_neutral_cues_are_explicit_noops():
    assert {"nod", "shake", "wave", "offer"} <= set(DIRECT)
    for name in ("listen", "blink", "pause", "look"):
        assert name in NOOP
        assert plan_gesture({"name": name}).mode == "noop"
    for name in ("heart", "bow", "shrug", "tilt", "yawn", "smile", "dance", ""):
        plan = plan_gesture({"name": name})
        assert plan.mode == "unsupported"
        assert plan.body_name == ""
        assert plan.detail.startswith("unsupported_gesture:")


def test_gaze_is_ignored_by_default_because_face_target_turns_the_whole_body():
    args = {"target": "object", "xyz": [0.3, 0.95, 0.91], "yaw": 18.0}
    assert plan_gaze(args).mode == "ignore"
    assert plan_gaze(args, mode="face_target").mode == "face_target"
    plan = plan_gaze(args, mode="face_target")
    # world.look(): x=right, z=forward metres; body stage: X=forward,Y=right cm.
    assert (plan.x_cm, plan.y_cm) == (91.0, 30.0)


def test_gaze_refuses_screen_bearing_and_missing_or_nonfinite_positions():
    assert plan_gaze({"target": "marker", "frame": "screen", "yaw": 34}, mode="face_target").mode == "ignore"
    for args in (
        {"target": "object"}, {"xyz": [1, 2]}, {"xyz": [1, float("nan"), 2]},
        {"xyz": [1, float("inf"), 2]}, {"xyz": [True, 1, 2]}, {"xyz": "x"},
    ):
        assert plan_gaze(args, mode="face_target").mode == "ignore"
