from unittest.mock import patch

from hfp_trial import Admission
from workstation.demo import Demo


def test_offline_dialogue_requires_exact_sample_and_confirmation():
    demo = Demo()
    assert "运输中" not in demo.answer("是的")[0]
    assert "只支持" in demo.answer("运单九八七六五四三二")[0]
    assert "请确认" in demo.answer("一二三四五六七八")[0]
    assert "运输中" not in demo.answer("不是")[0]
    assert "请确认" in demo.answer("12345678")[0]
    assert "模拟运单的最新状态" in demo.answer("确认")[0]
    assert demo.answer("我要人工")[1] == "take"


def test_trial_wait_is_bounded_and_does_not_change_one_shot_default():
    caller = "1" + "3" + "0" * 9
    with patch("hfp_trial.time.monotonic", return_value=0):
        short = Admission(caller)
        long = Admission(caller, window=1800)
    with patch("hfp_trial.time.monotonic", return_value=110):
        short.observe("RING")
        long.observe("RING")
        assert short.finished and not long.finished
    with patch("hfp_trial.time.monotonic", return_value=1801):
        assert not long.observe("NUMBER " + caller)
        assert not long.command("ANSWER")
