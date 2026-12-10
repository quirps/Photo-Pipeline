import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import judge

WORK = ROOT / "fixtures" / "judge"


def make_images() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    image = np.zeros((120, 180, 3), np.uint8)
    image[:] = (40, 80, 120)
    for name in judge.PREVIEW_NAMES:
        cv2.imwrite(str(WORK / name), image)
    payload = {
        "metrics": {"changed_fraction": 0.01, "object_delta_mean": 0.0},
        "rule": {"verdict": "pass", "checks": []},
    }
    (WORK / "result.json").write_text(json.dumps(payload), encoding="utf-8")


def fake_post(gemini: dict, deepseek: dict):
    def call(url, payload, headers, timeout):
        if "generativelanguage" in url:
            return gemini
        return deepseek

    return call


def main() -> int:
    make_images()
    os.environ["PIPELINE_GEMINI_API_KEY"] = "test-gemini"
    os.environ["PIPELINE_DEEPSEEK_API_KEY"] = "test-deepseek"
    os.environ.pop("PIPELINE_JUDGE_PROVIDER", None)
    os.environ.pop("PIPELINE_JUDGE_PROFILE", None)

    gemini = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": '```json\n{"object_preserved": true, "defects_repaired": true, "new_artifacts": false, "verdict": "pass", "reasons": ["defects removed"]}\n```'
                        }
                    ]
                }
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 10,
            "candidatesTokenCount": 20,
            "totalTokenCount": 30,
        },
    }
    deepseek = {
        "choices": [
            {
                "message": {
                    "content": '{"object_preserved": true, "defects_repaired": true, "new_artifacts": false, "verdict": "pass", "reasons": ["object intact"]}'
                }
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
    }

    with patch("judge._post", side_effect=fake_post(gemini, deepseek)) as mocked:
        gemini_result = judge.judge_item(WORK, profile="gemini")
        deepseek_result = judge.judge_item(WORK, profile="deepseek")

    assert gemini_result["status"] == "ok", gemini_result
    assert gemini_result["provider"] == "gemini", gemini_result
    assert gemini_result["model"] == "gemini-2.5-flash-lite", gemini_result
    assert gemini_result["verdict"] == "pass", gemini_result
    assert gemini_result["usage"]["totalTokenCount"] == 30, gemini_result

    assert deepseek_result["status"] == "ok", deepseek_result
    assert deepseek_result["provider"] == "deepseek", deepseek_result
    assert deepseek_result["model"] == "deepseek-flash", deepseek_result
    assert deepseek_result["verdict"] == "pass", deepseek_result
    assert deepseek_result["usage"]["total_tokens"] == 30, deepseek_result

    def judge_with_metrics(metrics: dict) -> dict:
        payload = {"metrics": metrics, "rule": {"verdict": "pass", "checks": []}}
        (WORK / "result.json").write_text(json.dumps(payload), encoding="utf-8")
        with patch("judge._post", side_effect=fake_post(gemini, deepseek)):
            return judge.judge_item(WORK, profile="gemini")

    changed = judge_with_metrics({"product_delta_max": 88, "product_delta_mean": 4.2})
    assert changed["verdict"] == "fail", changed
    assert changed["hard_gate"]["fail"] is True, changed
    assert "product_delta_max" in changed["reasons"][0], changed

    # The hard gate is fraction/level based, deliberately not an absolute pixel
    # count (a big frame can have many changed px yet a negligible fraction).
    lasso = judge_with_metrics(
        {"product_delta_max": 1, "lasso_diff_level": "medium", "lasso_diff_pixels": 5400}
    )
    assert lasso["verdict"] == "fail", lasso
    assert lasso["hard_gate"]["fail"] is True, lasso
    assert "outline changes" in lasso["reasons"][0], lasso

    lasso_low = judge_with_metrics(
        {"product_delta_max": 1, "lasso_diff_level": "low", "lasso_diff_pixels": 5400}
    )
    assert lasso_low["hard_gate"]["fail"] is False, lasso_low

    clean = judge_with_metrics({"product_delta_max": 1, "lasso_diff_level": "none"})
    assert clean["verdict"] == "pass", clean
    assert clean["hard_gate"]["fail"] is False, clean
    make_images()

    summary = judge.config_summary()
    names = [profile["name"] for profile in summary["profiles"]]
    assert "gemini" in names, summary
    assert "deepseek" in names, summary
    assert summary["default"] == "gemini", summary

    calls = mocked.call_args_list
    assert "generativelanguage" in calls[0].args[0]
    assert "contents" in calls[0].args[1]
    assert "api.deepseek.com" in calls[1].args[0]
    assert calls[1].args[1]["model"] == "deepseek-flash"
    assert calls[1].args[1]["thinking"]["type"] == "disabled"
    assert calls[1].args[1]["messages"][0]["content"][0]["type"] == "text"

    print("JUDGE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
