import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2

MAX_IMAGE_DIM = 1024
PREVIEW_NAMES = (
    "original-preview.jpg",
    "cleaned-preview.jpg",
    "diff-preview.jpg",
    "masks-preview.jpg",
)
FULL_NAMES = ("original.png", "cleaned.png", "diff.png", "masks.png")
LABELS = ("original", "cleaned", "diff heatmap", "masks")
PROFILE_ORDER = ("gemini", "deepseek", "openrouter", "openrouter-alt", "ollama", "openai")


class JudgeError(RuntimeError):
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _local_key(*names: str) -> str:
    path = Path.home() / ".local" / "share" / "opencode" / "auth.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    for name in names:
        entry = data.get(name)
        if isinstance(entry, dict):
            for field in ("key", "apiKey", "token"):
                value = str(entry.get(field) or "").strip()
                if value:
                    return value
        elif isinstance(entry, str) and entry.strip():
            return entry.strip()
    return ""


def profile_config(name: str) -> dict[str, Any]:
    key = name.strip().lower()
    if key == "gemini":
        model = _env("PIPELINE_GEMINI_MODEL") or _env("PIPELINE_JUDGE_MODEL") or "gemini-2.5-flash-lite"
        url = _env("PIPELINE_GEMINI_URL") or _env("PIPELINE_JUDGE_URL") or "https://generativelanguage.googleapis.com/v1beta"
        secret = _env("PIPELINE_GEMINI_API_KEY") or _env("PIPELINE_JUDGE_API_KEY") or _local_key("google", "gemini")
        ready = bool(model and url and secret)
        return {
            "name": "gemini",
            "label": "Gemini",
            "provider": "gemini",
            "model": model,
            "url": url,
            "key": secret,
            "ready": ready,
            "reason": "" if ready else "Set PIPELINE_GEMINI_API_KEY for the Gemini judge.",
        }
    if key == "deepseek":
        model = _env("PIPELINE_DEEPSEEK_MODEL") or _env("PIPELINE_JUDGE_MODEL") or "deepseek-flash"
        url = _env("PIPELINE_DEEPSEEK_URL") or _env("PIPELINE_JUDGE_URL") or "https://api.deepseek.com"
        secret = _env("PIPELINE_DEEPSEEK_API_KEY") or _env("PIPELINE_JUDGE_API_KEY") or _local_key("deepseek")
        thinking = _env("PIPELINE_DEEPSEEK_THINKING", "disabled").lower()
        if thinking not in ("enabled", "disabled"):
            thinking = "disabled"
        ready = bool(model and url and secret)
        return {
            "name": "deepseek",
            "label": "DeepSeek",
            "provider": "deepseek",
            "model": model,
            "url": url,
            "key": secret,
            "thinking": thinking,
            "ready": ready,
            "reason": "" if ready else "Set PIPELINE_DEEPSEEK_API_KEY for the DeepSeek judge.",
        }
    if key == "openrouter":
        model = _env("PIPELINE_OPENROUTER_MODEL") or "google/gemini-2.5-flash-lite"
        url = _env("PIPELINE_OPENROUTER_URL") or "https://openrouter.ai/api/v1"
        secret = _env("PIPELINE_OPENROUTER_API_KEY") or _env("PIPELINE_JUDGE_API_KEY") or _local_key("openrouter")
        ready = bool(model and url and secret)
        return {
            "name": "openrouter",
            "label": "OpenRouter",
            "provider": "openai",
            "model": model,
            "url": url,
            "key": secret,
            "ready": ready,
            "reason": "" if ready else "Set PIPELINE_OPENROUTER_API_KEY or add openrouter to the opencode auth file.",
        }
    if key == "openrouter-alt":
        model = _env("PIPELINE_OPENROUTER_ALT_MODEL") or "openai/gpt-4o-mini"
        url = _env("PIPELINE_OPENROUTER_ALT_URL") or _env("PIPELINE_OPENROUTER_URL") or "https://openrouter.ai/api/v1"
        secret = (
            _env("PIPELINE_OPENROUTER_ALT_API_KEY")
            or _env("PIPELINE_OPENROUTER_API_KEY")
            or _local_key("openrouter")
        )
        ready = bool(model and url and secret)
        return {
            "name": "openrouter-alt",
            "label": "OpenRouter alt",
            "provider": "openai",
            "model": model,
            "url": url,
            "key": secret,
            "ready": ready,
            "reason": "" if ready else "Set PIPELINE_OPENROUTER_API_KEY or add openrouter to the opencode auth file.",
        }
    if key == "ollama":
        model = _env("PIPELINE_OLLAMA_MODEL") or _env("PIPELINE_JUDGE_MODEL")
        url = _env("PIPELINE_OLLAMA_URL") or _env("PIPELINE_JUDGE_URL") or "http://127.0.0.1:11434"
        ready = bool(model and url)
        return {
            "name": "ollama",
            "label": "Ollama",
            "provider": "ollama",
            "model": model,
            "url": url,
            "key": "",
            "ready": ready,
            "reason": "" if ready else "Set PIPELINE_OLLAMA_MODEL to a vision model.",
        }
    if key == "openai":
        model = _env("PIPELINE_OPENAI_MODEL") or _env("PIPELINE_JUDGE_MODEL")
        url = _env("PIPELINE_OPENAI_URL") or _env("PIPELINE_JUDGE_URL") or "https://api.openai.com/v1"
        secret = _env("PIPELINE_OPENAI_API_KEY") or _env("PIPELINE_JUDGE_API_KEY") or _local_key("openai")
        ready = bool(model and url and secret)
        return {
            "name": "openai",
            "label": "OpenAI-compatible",
            "provider": "openai",
            "model": model,
            "url": url,
            "key": secret,
            "ready": ready,
            "reason": "" if ready else "Set PIPELINE_OPENAI_API_KEY and PIPELINE_OPENAI_MODEL.",
        }
    raise JudgeError(f"unknown judge profile: {name}")


def available_profiles() -> list[dict[str, Any]]:
    return [profile_config(name) for name in PROFILE_ORDER]


def public_profile(profile: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in profile.items() if key != "key"}


def default_profile() -> dict[str, Any]:
    requested = _env("PIPELINE_JUDGE_PROFILE").lower() or _env("PIPELINE_JUDGE_PROVIDER").lower()
    if requested:
        if requested in PROFILE_ORDER:
            return profile_config(requested)
        return {
            "name": requested,
            "label": requested,
            "provider": "",
            "model": "",
            "url": "",
            "key": "",
            "ready": False,
            "reason": f"Unknown judge profile: {requested}",
        }
    for name in PROFILE_ORDER:
        profile = profile_config(name)
        if profile["ready"]:
            return profile
    return profile_config("gemini")


def config() -> dict[str, Any]:
    return default_profile()


def config_summary() -> dict[str, Any]:
    profiles = available_profiles()
    default = default_profile()
    return {
        "profiles": [public_profile(profile) for profile in profiles],
        "default": default["name"],
        "ready": any(profile["ready"] for profile in profiles),
        "provider": default["provider"],
        "model": default["model"],
        "reason": default["reason"],
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _encode(path: Path) -> str:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise JudgeError(f"cannot read judge image: {path}")
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest > MAX_IMAGE_DIM:
        scale = MAX_IMAGE_DIM / longest
        image = cv2.resize(
            image,
            (int(width * scale), int(height * scale)),
            interpolation=cv2.INTER_AREA,
        )
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise JudgeError(f"cannot encode judge image: {path}")
    return base64.b64encode(buffer).decode("ascii")


def _image_paths(item_dir: Path) -> list[Path]:
    previews = [item_dir / name for name in PREVIEW_NAMES]
    if all(path.is_file() for path in previews):
        return previews
    full = [item_dir / name for name in FULL_NAMES]
    missing = [str(path.name) for path in full if not path.is_file()]
    if missing:
        raise JudgeError("missing artifacts: " + ", ".join(missing))
    return full


def _prompt(metrics: dict[str, Any]) -> str:
    staged = "product_coverage" in metrics
    if staged:
        from stage import SPEC

        body = (
            "You are auditing an automated product-photo staging pass. Return JSON only.\n"
            "You will see four images in this order: original, cleaned, diff heatmap, masks.\n"
            "In the masks image, blue marks the protected product, red marks pixels that were "
            "replaced, and a green outline marks the closed geometry around the product space. "
            "Everything outside that geometry is meant to become background.\n\n"
            "Staging rules:\n"
            f"{SPEC}\n"
            "Audit the cleaned image against these rules, not against the pipeline's own diff:\n"
            "- Every non-product item listed above must be absent from the cleaned image.\n"
            "- The background must read as one continuous paper field: no horizon, table edge, "
            "shadow band, crease, ghost outline, smear, halo, or invented structure.\n"
            "- The paper tone inside the closed geometry must match the paper outside it.\n"
            "- The product must be identical to the original: contour, print, ports, screws, scuffs.\n"
            "- Any leftover prop, tape, enclosure, stand, shadow, crease, dust or second object is a fail.\n"
            "- Any erased, warped or invented part of the product is a fail.\n"
            "Metrics:\n"
            f"{json.dumps(metrics, indent=2)}\n"
            "Decision rules:\n"
            "- Product delta should be near zero.\n"
            "- Background variation and luminance range should be small.\n"
            "- Dark pixels outside the product should be essentially absent.\n"
            "- A seam delta spike suggests a visible boundary artifact.\n"
            "- Hard rule: if product_delta_max is greater than 3, verdict must be fail.\n"
            "- Hard rule: if lasso_diff_level is medium or high, or lasso_diff_pixels is at "
            "least 2000, verdict must be fail.\n"
        )
    else:
        body = (
            "You are auditing an automated photo cleanup. Return JSON only.\n"
            "You will see four images in this order: original, cleaned, diff heatmap, masks.\n"
            "In the masks image, blue marks the protected object and red marks the defect regions.\n"
            "The pipeline may change only defect regions outside the object. The object must stay intact.\n"
            "Flag seams, smears, invented structure, or changes that do not match a marked defect.\n"
            "Metrics:\n"
            f"{json.dumps(metrics, indent=2)}\n"
            "Decision rules:\n"
            "- Object delta should be near zero.\n"
            "- Defect delta should be clearly above zero when defects are marked.\n"
            "- Changed area and defect coverage should be small.\n"
            "- A seam delta spike suggests a visible boundary artifact.\n"
        )
    return (
        body
        + "Return exactly these keys:\n"
        '{"object_preserved": true, "defects_repaired": true, "new_artifacts": false, '
        '"verdict": "pass", "reasons": ["short evidence"]}\n'
        "Do not copy the example values. Inspect the images and use the metrics as evidence.\n"
        'verdict must be "pass", "fail", or "review". '
        "Fail if the product or object changed, if the background still contains a listed "
        "non-product item, if the background has visible seams or invented structure, "
        "or if visible changes sit where no change was intended. Pass only when the evidence supports it."
    )


def _post(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    for key, value in headers.items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise JudgeError(f"judge request failed: HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise JudgeError(f"judge endpoint unreachable: {exc.reason}") from exc


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    if start < 0:
        raise JudgeError("judge response has no JSON object")
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(cleaned)):
        char = cleaned[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        else:
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return json.loads(cleaned[start : index + 1])
    raise JudgeError("judge response has unbalanced JSON")


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return bool(value)


def _normalize(data: dict[str, Any]) -> dict[str, Any]:
    object_preserved = _as_bool(data.get("object_preserved"))
    defects_repaired = _as_bool(data.get("defects_repaired"))
    new_artifacts = _as_bool(data.get("new_artifacts"))
    verdict = str(data.get("verdict", "")).strip().lower()
    if verdict not in ("pass", "fail", "review"):
        if not object_preserved or new_artifacts:
            verdict = "fail"
        elif defects_repaired:
            verdict = "pass"
        else:
            verdict = "review"
    reasons = data.get("reasons") or data.get("reason") or []
    if isinstance(reasons, str):
        reasons = [reasons]
    return {
        "object_preserved": object_preserved,
        "defects_repaired": defects_repaired,
        "new_artifacts": new_artifacts,
        "verdict": verdict,
        "reasons": [str(item) for item in reasons][:8],
    }


def _image_parts(prompt: str, encoded: list[str]) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for label, image in zip(LABELS, encoded):
        content.append({"type": "text", "text": f"Image: {label}"})
        content.append(
            {
                "type": "image_url",
                "image_url": {
                    "url": "data:image/jpeg;base64," + image,
                    "detail": "high",
                },
            }
        )
    return content


def _call_openai_compatible(
    cfg: dict[str, Any],
    prompt: str,
    encoded: list[str],
    timeout: int,
    thinking: str | None = None,
) -> tuple[str, dict[str, Any] | None]:
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "temperature": 0,
        "max_tokens": 600,
        "messages": [{"role": "user", "content": _image_parts(prompt, encoded)}],
        "response_format": {"type": "json_object"},
    }
    if thinking is not None:
        payload["thinking"] = {"type": thinking}
    response = _post(
        cfg["url"].rstrip("/") + "/chat/completions",
        payload,
        {"Authorization": "Bearer " + cfg["key"]},
        timeout,
    )
    content = response["choices"][0]["message"]["content"]
    if isinstance(content, list):
        raw = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    else:
        raw = str(content)
    return raw, response.get("usage")


def _call_ollama(
    cfg: dict[str, Any],
    prompt: str,
    encoded: list[str],
    timeout: int,
) -> tuple[str, dict[str, Any] | None]:
    payload = {
        "model": cfg["model"],
        "stream": False,
        "options": {"temperature": 0},
        "messages": [{"role": "user", "content": prompt, "images": encoded}],
    }
    response = _post(cfg["url"].rstrip("/") + "/api/chat", payload, {}, timeout)
    raw = response.get("message", {}).get("content", "")
    usage = {
        "prompt_tokens": response.get("prompt_eval_count"),
        "completion_tokens": response.get("eval_count"),
    }
    return raw, usage


def _call_gemini(
    cfg: dict[str, Any],
    prompt: str,
    encoded: list[str],
    timeout: int,
) -> tuple[str, dict[str, Any] | None]:
    model = cfg["model"]
    if model.startswith("models/"):
        model = model[len("models/") :]
    parts: list[dict[str, Any]] = [{"text": prompt}]
    for label, image in zip(LABELS, encoded):
        parts.append({"text": f"Image: {label}"})
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": image}})
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0,
            "maxOutputTokens": 600,
            "responseMimeType": "application/json",
        },
    }
    response = _post(
        cfg["url"].rstrip("/") + "/models/" + model + ":generateContent",
        payload,
        {"x-goog-api-key": cfg["key"]},
        timeout,
    )
    candidates = response.get("candidates") or []
    if not candidates:
        raise JudgeError("Gemini returned no candidates")
    parts_out = candidates[0].get("content", {}).get("parts", [])
    raw = "".join(
        part.get("text", "")
        for part in parts_out
        if isinstance(part, dict) and not part.get("thought")
    )
    return raw, response.get("usageMetadata")


def judge_item(item_dir: str | Path, profile: str | None = None) -> dict[str, Any]:
    directory = Path(item_dir)
    cfg = default_profile() if profile is None else profile_config(profile)
    if not cfg["ready"]:
        return {
            "status": "not_configured",
            "profile": cfg["name"],
            "provider": cfg["provider"],
            "model": cfg["model"],
            "reason": cfg["reason"],
            "judged_at": _now(),
        }

    result_path = directory / "result.json"
    if not result_path.is_file():
        return {
            "status": "error",
            "profile": cfg["name"],
            "error": f"missing {result_path.name}",
            "judged_at": _now(),
        }
    try:
        data = json.loads(result_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "status": "error",
            "profile": cfg["name"],
            "error": f"cannot read result.json: {exc}",
            "judged_at": _now(),
        }

    try:
        paths = _image_paths(directory)
        encoded = [_encode(path) for path in paths]
    except Exception as exc:
        return {
            "status": "error",
            "profile": cfg["name"],
            "provider": cfg["provider"],
            "model": cfg["model"],
            "error": str(exc),
            "judged_at": _now(),
        }

    prompt = _prompt(data.get("metrics", {}))
    timeout = int(os.environ.get("PIPELINE_JUDGE_TIMEOUT", "120"))
    start = time.perf_counter()
    raw = ""
    usage: dict[str, Any] | None = None
    try:
        if cfg["provider"] == "gemini":
            raw, usage = _call_gemini(cfg, prompt, encoded, timeout)
        elif cfg["provider"] == "deepseek":
            raw, usage = _call_openai_compatible(
                cfg,
                prompt,
                encoded,
                timeout,
                thinking=cfg.get("thinking", "disabled"),
            )
        elif cfg["provider"] == "ollama":
            raw, usage = _call_ollama(cfg, prompt, encoded, timeout)
        else:
            raw, usage = _call_openai_compatible(cfg, prompt, encoded, timeout)
    except Exception as exc:
        return {
            "status": "error",
            "profile": cfg["name"],
            "provider": cfg["provider"],
            "model": cfg["model"],
            "error": str(exc),
            "latency_ms": round((time.perf_counter() - start) * 1000),
            "raw": raw,
            "judged_at": _now(),
        }

    latency_ms = round((time.perf_counter() - start) * 1000)
    try:
        parsed = _extract_json(raw)
    except Exception as exc:
        return {
            "status": "error",
            "profile": cfg["name"],
            "provider": cfg["provider"],
            "model": cfg["model"],
            "error": str(exc),
            "latency_ms": latency_ms,
            "raw": raw,
            "judged_at": _now(),
        }

    normalized = _normalize(parsed)
    from stage import hard_gate

    gate = hard_gate(data.get("metrics", {}))
    if gate["fail"]:
        normalized["verdict"] = "fail"
        normalized["reasons"] = (gate["violations"] + normalized["reasons"])[:8]
    return {
        "status": "ok",
        "profile": cfg["name"],
        "provider": cfg["provider"],
        "model": cfg["model"],
        "latency_ms": latency_ms,
        "usage": usage,
        "hard_gate": gate,
        **normalized,
        "raw": raw,
        "judged_at": _now(),
    }


def judge_profiles(item_dir: str | Path, profiles: list[str]) -> dict[str, dict[str, Any]]:
    return {name: judge_item(item_dir, profile=name) for name in profiles}


CONDITION_RULES = (
    (r"discolou?r|stain|yellow|foxing|water damage|tarnish", "Discoloration/stains", "Close-up of the discoloration or stains"),
    (r"scuff|scratch|scraped|rubbed", "Scuffs/scratches", "Close-up of the scuffs or scratches"),
    (r"ring|binder|spine|hinge|lined up|alignment", "Ring/spine alignment", "Photo showing the rings, spine, and alignment"),
    (r"tear|rip|crease|folded|bent", "Tears/creases", "Close-up of the tears or creases"),
    (r"chip|crack|broken|missing|loose|detach|split", "Damage/missing parts", "Close-up of the damage or missing part"),
    (r"fad|sun[- ]?faded|bleach", "Fading", "Photo showing the faded area"),
    (r"writ|ink|pencil|mark|sticker|residue|label", "Markings/labels", "Close-up of the markings, labels, or residue"),
    (r"dent|ding|crush|puncture", "Dents", "Close-up of the dent or puncture"),
)

# Generic condition wording ("edge wear", "some wear", "signs of use", "good used
# condition") is NOT specific enough to justify a photo. Only keep a need when it
# names a concrete, localized, photographable defect.
_GENERIC_WEAR_RE = re.compile(
    r"\b(wear|worn|wearing|wear\s*(?:and|&)\s*tear|signs?\s+of\s+(?:use|wear)|"
    r"used|pre-?owned|age[- ]?appropriate)\b",
    re.IGNORECASE,
)
_SPECIFIC_DEFECT_RE = re.compile(
    r"(scuff|scratch|scraped|stain|discolou?r|water\s*damage|foxing|tarnish|"
    r"tear|\brip\b|\brips?\b|creased?|folded|bent|"
    r"chip|chipped|crack(?:ed)?|broken|missing|loose|detach(?:ed)?|\bsplit\b|"
    r"dent|ding|crush|puncture|fad(?:ed|ing)?|sun[- ]?fad|bleach(?:ed|ing)?|"
    r"writ(?:ing|ten)?|\bink\b|pencil|marker|marking|sticker|residue|label|"
    r"\brings?\b|binder|spine|hinge|misalign|alignment)",
    re.IGNORECASE,
)


def _is_generic_wear(text: str) -> bool:
    if not _GENERIC_WEAR_RE.search(text):
        return False
    return not _SPECIFIC_DEFECT_RE.search(text)


def _strip_generic_wear(needs: list[dict[str, str]]) -> list[dict[str, str]]:
    kept: list[dict[str, str]] = []
    for need in needs or []:
        text = " ".join(str(need.get(key) or "") for key in ("label", "prompt"))
        if _is_generic_wear(text):
            continue
        kept.append(need)
    return kept


def _condition_rules(text: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for pattern, label, prompt in CONDITION_RULES:
        if label in seen:
            continue
        if re.search(pattern, text, re.IGNORECASE):
            seen.add(label)
            found.append({"label": label, "prompt": prompt})
    return _strip_generic_wear(found)[:5]


def _condition_prompt(part: str, title: str, condition: str, description: str) -> str:
    return (
        "You help a product photographer decide which extra photos to take for an item, "
        "based on its condition description.\n"
        'Return JSON only: {"needs":[{"label":"short issue","prompt":"what to photograph"}]}.\n'
        "Include ONLY specific, localized, photographable defects: discoloration, stains, "
        "scuffs, scratches, chips, cracks, tears, creases, missing/broken/loose parts, "
        "fading, markings, alignment issues, dents, punctures.\n"
        "Do NOT include generic condition wording: wear, worn, 'edge/surface wear', "
        "'signs of use', 'good used condition', 'pre-owned', 'age-appropriate'. "
        "Each need must say WHERE the defect is and what it is (for example "
        "'scratch on the left edge', 'stain on the cover').\n"
        "If the condition only says the item is used or shows wear with no specific "
        "defect, return {\"needs\":[]}. Ignore smells or anything that cannot be photographed.\n"
        "Keep 1-5 needs.\n\n"
        f"Part: {part}\nTitle: {title}\nCondition: {condition}\nDescription: {description}\n"
    )


def _call_text_openai(cfg: dict[str, Any], prompt: str, timeout: int) -> tuple[str, dict[str, Any] | None]:
    payload = {
        "model": cfg["model"],
        "temperature": 0,
        "max_tokens": 500,
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
    }
    if cfg.get("provider") == "deepseek":
        payload["thinking"] = {"type": cfg.get("thinking", "disabled")}
    response = _post(
        cfg["url"].rstrip("/") + "/chat/completions",
        payload,
        {"Authorization": "Bearer " + cfg["key"]},
        timeout,
    )
    content = response["choices"][0]["message"]["content"]
    if isinstance(content, list):
        raw = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    else:
        raw = str(content)
    return raw, response.get("usage")


def _call_text_gemini(cfg: dict[str, Any], prompt: str, timeout: int) -> tuple[str, dict[str, Any] | None]:
    model = cfg["model"]
    if model.startswith("models/"):
        model = model[len("models/") :]
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0,
            "maxOutputTokens": 500,
            "responseMimeType": "application/json",
        },
    }
    response = _post(
        cfg["url"].rstrip("/") + "/models/" + model + ":generateContent",
        payload,
        {"x-goog-api-key": cfg["key"]},
        timeout,
    )
    candidates = response.get("candidates") or []
    if not candidates:
        raise JudgeError("Gemini returned no candidates")
    parts = candidates[0].get("content", {}).get("parts", [])
    raw = "".join(
        part.get("text", "")
        for part in parts
        if isinstance(part, dict) and not part.get("thought")
    )
    return raw, response.get("usageMetadata")


def _call_text_ollama(cfg: dict[str, Any], prompt: str, timeout: int) -> tuple[str, dict[str, Any] | None]:
    payload = {
        "model": cfg["model"],
        "stream": False,
        "options": {"temperature": 0},
        "messages": [{"role": "user", "content": prompt}],
    }
    response = _post(cfg["url"].rstrip("/") + "/api/chat", payload, {}, timeout)
    return response.get("message", {}).get("content", ""), {
        "prompt_tokens": response.get("prompt_eval_count"),
        "completion_tokens": response.get("eval_count"),
    }


def _normalize_condition(data: Any) -> list[dict[str, str]]:
    needs = data.get("needs") if isinstance(data, dict) else data
    if isinstance(needs, dict):
        needs = [needs]
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in needs or []:
        if isinstance(item, str):
            label = prompt = item.strip()
        elif isinstance(item, dict):
            label = str(item.get("label") or item.get("issue") or "").strip()
            prompt = str(item.get("prompt") or item.get("photo") or label).strip()
        else:
            continue
        if not label and not prompt:
            continue
        key = (label or prompt).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append({"label": label or prompt, "prompt": prompt or label})
    return out[:5]


def analyze_condition_text(
    part: str,
    title: str = "",
    condition: str = "",
    description: str = "",
    profile: str | None = None,
) -> dict[str, Any]:
    text = " ".join(value for value in (condition, description) if value)
    rules = _condition_rules(text)
    cfg = default_profile() if profile is None else profile_config(profile)
    if not cfg.get("ready"):
        return {
            "status": "ok",
            "analyzer": "rules",
            "needs": rules,
            "profile": cfg.get("name", ""),
            "reason": cfg.get("reason", ""),
        }
    prompt = _condition_prompt(part, title, condition, description)
    start = time.perf_counter()
    try:
        if cfg["provider"] == "gemini":
            raw, usage = _call_text_gemini(cfg, prompt, 30)
        elif cfg["provider"] == "ollama":
            raw, usage = _call_text_ollama(cfg, prompt, 30)
        else:
            raw, usage = _call_text_openai(cfg, prompt, 30)
        parsed = _extract_json(raw)
        needs = _strip_generic_wear(_normalize_condition(parsed))
        if not needs:
            needs = rules
        return {
            "status": "ok",
            "analyzer": "llm",
            "profile": cfg["name"],
            "provider": cfg["provider"],
            "model": cfg["model"],
            "latency_ms": round((time.perf_counter() - start) * 1000),
            "needs": needs,
            "usage": usage,
            "raw": raw,
        }
    except Exception as exc:
        return {
            "status": "ok",
            "analyzer": "rules",
            "needs": rules,
            "profile": cfg["name"],
            "error": str(exc),
        }


# ---------------------------------------------------------------------------
# Vision stage decision: should the background be replaced at all, and which
# regions are product that must never be erased? Used by the home stage service
# (kit/tools/stage_service.py) before running the wash.
# ---------------------------------------------------------------------------
_STAGE_PROMPT = (
    "You are a product-photo retoucher deciding whether to replace the background.\n"
    "The target look is a clean white/grey paper backdrop for a catalog photo. Look at the image.\n"
    'Return JSON only: {"remove_background": true|false, "reason": "short", "keep_regions": [[x0,y0,x1,y1], ...]}\n'
    "Set remove_background = false when the background is a coloured or textured surface, a garment, a wall or a table,"
    " or when what looks like background is actually part of the product (a hang tag on a shirt, a printed item,"
    " a square object filling the frame, fabric around a label). Replacing it would erase product.\n"
    "Set remove_background = true ONLY when the backdrop is a plain, uniform, neutral paper/sweep and the product is"
    " clearly separate from it.\n"
    "keep_regions: optional tight boxes (x0,y0,x1,y1 in 0..1, origin top-left) around product that a mask might miss"
    " (garments, handles, straps, tags on fabric). Leave it empty if unsure.\n"
)


def _stage_prompt(part: str, title: str, condition: str, description: str) -> str:
    lines = [_STAGE_PROMPT]
    if part:
        lines.append(f"Part: {part}")
    if title:
        lines.append(f"Title: {title}")
    if condition:
        lines.append(f"Condition: {condition}")
    if description:
        lines.append(f"Description: {description}")
    return "\n".join(lines)


def _encode_array(image: Any, quality: int = 85) -> str:
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise JudgeError("cannot encode stage image")
    return base64.b64encode(buffer).decode("ascii")


def _normalize_boxes(value: Any) -> list[list[float]]:
    out: list[list[float]] = []
    for box in value or []:
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        try:
            x0, y0, x1, y1 = (float(v) for v in box)
        except (TypeError, ValueError):
            continue
        x0, x1 = sorted((max(0.0, min(1.0, x0)), max(0.0, min(1.0, x1))))
        y0, y1 = sorted((max(0.0, min(1.0, y0)), max(0.0, min(1.0, y1))))
        if x1 - x0 <= 0.001 or y1 - y0 <= 0.001:
            continue
        out.append([round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)])
    return out[:6]


def decide_stage(
    image: Any,
    part: str = "",
    title: str = "",
    condition: str = "",
    description: str = "",
    profile: str | None = None,
) -> dict[str, Any]:
    """Ask a vision model whether to replace the background (and what to keep).

    Returns ``{"remove": bool, "keep_regions": [[x0,y0,x1,y1], ...], "reason": ...}``.
    When no vision profile is ready this returns ``remove=True`` (leave the
    deterministic paper guard in charge) so behaviour is unchanged.
    """
    name = profile or _env("PIPELINE_STAGE_AI_PROFILE") or "openrouter"
    cfg = profile_config(name)
    if not cfg.get("ready"):
        return {
            "status": "skipped",
            "analyzer": "none",
            "remove": True,
            "keep_regions": [],
            "reason": cfg.get("reason") or "stage AI profile not ready",
        }
    prompt = _stage_prompt(part, title, condition, description)
    try:
        encoded = [_encode_array(image)]
        if cfg["provider"] == "gemini":
            raw, usage = _call_gemini(cfg, prompt, encoded, 30)
        elif cfg["provider"] == "ollama":
            raw, usage = _call_ollama(cfg, prompt, encoded, 30)
        else:
            raw, usage = _call_openai_compatible(cfg, prompt, encoded, 30)
        parsed = _extract_json(raw)
        remove = _as_bool(parsed.get("remove_background", parsed.get("remove", True)))
        regions = _normalize_boxes(
            parsed.get("keep_regions") or parsed.get("regions") or []
        )
        return {
            "status": "ok",
            "analyzer": cfg["name"],
            "provider": cfg["provider"],
            "model": cfg["model"],
            "remove": remove,
            "reason": str(parsed.get("reason") or "")[:240],
            "keep_regions": regions,
            "usage": usage,
        }
    except Exception as exc:  # noqa: BLE001 - never block staging on the LLM
        return {
            "status": "error",
            "analyzer": "none",
            "remove": True,
            "keep_regions": [],
            "reason": str(exc)[:240],
        }
