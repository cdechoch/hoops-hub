"""Translate foreign basketball headlines into English with the free MyMemory API.

Safeguards: results are cached by story id, a daily character budget is tracked in state, titles are translated before
summaries, and a failed or over-quota call leaves the story untranslated so the next run retries it.
Set the repo variable MYMEMORY_EMAIL to raise MyMemory's free daily limit from about 5,000 to 50,000 characters.
"""
import os

import common as c

API = "https://api.mymemory.translated.net/get"
LANG_NAMES = {"fr": "French", "es": "Spanish", "it": "Italian", "lt": "Lithuanian", "de": "German", "pt": "Portuguese",
              "el": "Greek", "tr": "Turkish", "sr": "Serbian", "hr": "Croatian", "sl": "Slovenian", "pl": "Polish", "ru": "Russian"}
MAX_CHARS = 450  # MyMemory allows 500 bytes per request


def budget_limit():
    return 45000 if os.environ.get("MYMEMORY_EMAIL") else 4500


def translate_text(text, lang):
    """Returns English text, '' when the service is unavailable, or None when the daily quota is gone."""
    text = (text or "").strip()[:MAX_CHARS]
    if not text:
        return ""
    params = {"q": text, "langpair": f"{lang}|en"}
    if os.environ.get("MYMEMORY_EMAIL"):
        params["de"] = os.environ["MYMEMORY_EMAIL"]
    data = c.get_json(API, params=params, timeout=15, retries=1)
    if not data:
        return ""
    status = str(data.get("responseStatus", ""))
    if status == "429" or "QUOTA" in str((data.get("responseDetails") or "")).upper():
        return None
    out = ((data.get("responseData") or {}).get("translatedText") or "").strip()
    if status != "200" or not out or "MYMEMORY WARNING" in out.upper() or "PLEASE SELECT" in out.upper():
        return ""
    return out


def label(lang, country):
    return f"{LANG_NAMES.get(lang, lang.upper())}, {country}"


def apply(items, feed_meta, max_new=40, translator=translate_text):
    """Mark foreign stories with language and country, then translate the newest untranslated ones.
    feed_meta: {source: (lang, country)}. Every foreign story keeps title_orig and gets 'Title (Language, Country)'."""
    state = c.read_state("translations", {})
    cache = state.get("items", {})
    today = c.now().strftime("%Y-%m-%d")
    used = state.get("used", 0) if state.get("day") == today else 0
    limit = budget_limit()
    with_summaries = bool(os.environ.get("MYMEMORY_EMAIL"))
    new = 0
    stop = False
    foreign = sorted((i for i in items if i["source"] in feed_meta), key=lambda i: i["published"], reverse=True)
    for it in foreign:
        lang, country = feed_meta[it["source"]]
        it["lang"], it["country"] = lang, country
        it["title_orig"] = it["title"]
        hit = cache.get(it["id"])
        if not hit and not stop and new < max_new and used + len(it["title"]) <= limit:
            t = translator(it["title"], lang)
            if t is None:
                stop = True
            elif t:
                used += len(it["title"])
                hit = {"title": t}
                if with_summaries and it.get("summary") and used + len(it["summary"]) <= limit:
                    s = translator(it["summary"], lang)
                    if s:
                        used += len(it["summary"])
                        hit["summary"] = s
                    elif s is None:
                        stop = True
                cache[it["id"]] = hit
                new += 1
        tag = f" ({label(lang, country)})"
        if hit:
            it["title"] = hit["title"] + tag
            if hit.get("summary"):
                it["summary"] = hit["summary"]
            it["translated"] = True
        else:
            it["title"] = it["title"] + tag
            it["translated"] = False
            it["summary"] = ""  # a foreign blurb under an English title would mislead
    keep = {i["id"] for i in items}
    cache = {k: v for k, v in cache.items() if k in keep or len(cache) < 600}
    c.write_state("translations", {"day": today, "used": used, "items": cache})
    print(f"news translation: {new} new, {used}/{limit} characters used today" + (", daily quota reached" if stop else ""))
    return items
