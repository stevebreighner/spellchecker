from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import language_tool_python
import threading
import time
import re
import os
import glob
import difflib
from collections import defaultdict

app = FastAPI(title="Grammar & Spellcheck API")
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
BOOK_TERMS_PATH = os.path.join(PROJECT_DIR, "book_terms.txt")

# Allow cross-origin requests for local HTML page
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Root route to avoid 404
@app.get("/")
def root():
    return {"message": "Grammar API running. Use /check endpoint."}

# Initialize LanguageTool safely
tool = None
word_set = set()
word_buckets = defaultdict(set)
book_terms_map = {}
book_terms_lower = []


def load_wordlist():
    """
    Build a local English dictionary from LanguageTool hunspell files if present.
    """
    candidates = [
        os.path.expanduser(
            "~/.cache/language_tool_python/LanguageTool-*/org/languagetool/resource/en/hunspell/spelling*.txt"
        ),
    ]

    paths = []
    for pattern in candidates:
        paths.extend(glob.glob(pattern))

    words = set()
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    token = line.strip().lower()
                    if (
                        token
                        and token.isalpha()
                        and len(token) > 1
                        and not token.startswith("#")
                    ):
                        words.add(token)
        except OSError:
            continue

    buckets = defaultdict(set)
    for token in words:
        buckets[(token[0], len(token))].add(token)

    return words, buckets


def load_book_terms(path: str = BOOK_TERMS_PATH):
    """
    Load canonical book terms (one term per line).
    - Blank lines and lines beginning with # are ignored.
    - Terms are stored lowercase -> canonical spelling.
    """
    terms = {}
    if not os.path.exists(path):
        return terms

    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            for raw in fh:
                term = raw.strip()
                if not term or term.startswith("#"):
                    continue
                terms[term.lower()] = term
    except OSError:
        return {}
    return terms


def best_spelling_suggestions(word: str, limit: int = 3):
    lw = word.lower()
    if not lw or not lw.isalpha():
        return []
    if lw in word_set:
        return []

    pool = set()
    first = lw[0]
    for ln in (len(lw) - 1, len(lw), len(lw) + 1):
        if ln > 1:
            pool.update(word_buckets.get((first, ln), set()))

    if not pool:
        return []

    # cutoff tuned to catch common typos without flooding false positives.
    suggestions = difflib.get_close_matches(lw, list(pool), n=limit, cutoff=0.74)
    return suggestions


def best_book_term_suggestions(word: str, limit: int = 2):
    lw = word.lower()
    if not lw or not lw.isalpha() or not book_terms_lower:
        return []
    close = difflib.get_close_matches(lw, book_terms_lower, n=limit, cutoff=0.84)
    return [book_terms_map[c] for c in close if c in book_terms_map and c != lw]


def start_tool():
    global tool, word_set, word_buckets, book_terms_map, book_terms_lower
    tool = language_tool_python.LanguageTool('en-US')
    word_set, word_buckets = load_wordlist()
    book_terms_map = load_book_terms()
    book_terms_lower = sorted(book_terms_map.keys())

thread = threading.Thread(target=start_tool)
thread.start()

# Wait until tool is ready
while tool is None:
    time.sleep(0.1)

class TextRequest(BaseModel):
    text: str


def tokenize_words(text):
    return list(re.finditer(r"\b[A-Za-z][A-Za-z'-]{1,}\b", text))


def split_sentences_with_offsets(text):
    parts = []
    for m in re.finditer(r"[^.!?]+[.!?]?", text):
        s = m.group(0).strip()
        if not s:
            continue
        parts.append({"text": s, "start": m.start(), "end": m.end()})
    return parts


def sentence_for_offset(text, sentence_boundaries, offset):
    for start, end in sentence_boundaries:
        if offset >= start and offset < end:
            return start, end
    return None, None


def apply_word_case(src, suggestion):
    if src.isupper():
        return suggestion.upper()
    if src[:1].isupper():
        return suggestion.capitalize()
    return suggestion


PAST_MARKERS = {
    "was", "were", "had", "did", "said", "went", "came", "felt", "thought", "knew", "saw"
}
PRESENT_MARKERS = {
    "is", "are", "am", "has", "have", "do", "does", "say", "says", "go", "goes", "feel", "feels", "think", "thinks", "know", "knows", "see", "sees"
}
FIRST_PERSON_PRONOUNS = {"i", "me", "my", "mine", "myself", "we", "us", "our", "ours", "ourselves"}
SECOND_PERSON_PRONOUNS = {"you", "your", "yours", "yourself", "yourselves"}
THIRD_PERSON_PRONOUNS = {"he", "him", "his", "himself", "she", "her", "hers", "herself", "they", "them", "their", "theirs", "themselves", "it", "its", "itself"}


def classify_sentence_tense(sentence_text):
    words = [w.group(0).lower() for w in re.finditer(r"\b[A-Za-z']+\b", sentence_text)]
    if not words:
        return "neutral", 0, 0

    past_hits = 0
    present_hits = 0
    for w in words:
        if w in PAST_MARKERS or w.endswith("ed"):
            past_hits += 1
        if w in PRESENT_MARKERS:
            present_hits += 1

    # Lenient mode: only assign tense when there is at least one strong marker.
    if past_hits == 0 and present_hits == 0:
        return "neutral", past_hits, present_hits
    if past_hits > present_hits:
        return "past", past_hits, present_hits
    if present_hits > past_hits:
        return "present", past_hits, present_hits
    return "neutral", past_hits, present_hits


def build_tense_drift_report(text):
    sentences = split_sentences_with_offsets(text)
    if len(sentences) < 3:
        return {"detected": False, "reason": "not_enough_sentences", "details": []}

    labels = []
    for s in sentences:
        tense, past_hits, present_hits = classify_sentence_tense(s["text"])
        if tense == "neutral":
            continue
        labels.append({
            "tense": tense,
            "start": s["start"],
            "sentence": s["text"],
            "past_hits": past_hits,
            "present_hits": present_hits,
        })

    if len(labels) < 3:
        return {"detected": False, "reason": "not_enough_tense_markers", "details": []}

    past_count = sum(1 for x in labels if x["tense"] == "past")
    present_count = sum(1 for x in labels if x["tense"] == "present")
    total = past_count + present_count
    minority = min(past_count, present_count)

    # Lenient threshold to preserve stylistic freedom:
    # flag only when there is meaningful mixed tense usage, not occasional intentional shifts.
    drift = total >= 4 and minority >= 2 and (minority / total) >= 0.25
    return {
        "detected": drift,
        "past_sentences": past_count,
        "present_sentences": present_count,
        "details": labels[:10],
    }


def classify_sentence_pronouns(sentence_text):
    words = [w.group(0).lower() for w in re.finditer(r"\b[A-Za-z']+\b", sentence_text)]
    first = sum(1 for w in words if w in FIRST_PERSON_PRONOUNS)
    second = sum(1 for w in words if w in SECOND_PERSON_PRONOUNS)
    third = sum(1 for w in words if w in THIRD_PERSON_PRONOUNS)
    if first == second == third == 0:
        return "neutral", first, second, third
    if first >= second and first >= third:
        return "first_person", first, second, third
    if second >= first and second >= third:
        return "second_person", first, second, third
    return "third_person", first, second, third


def build_pronoun_drift_report(text):
    sentences = split_sentences_with_offsets(text)
    labels = []
    for s in sentences:
        perspective, first, second, third = classify_sentence_pronouns(s["text"])
        if perspective == "neutral":
            continue
        labels.append({
            "perspective": perspective,
            "start": s["start"],
            "sentence": s["text"],
            "first_count": first,
            "second_count": second,
            "third_count": third,
        })

    if len(labels) < 3:
        return {"detected": False, "reason": "not_enough_pronoun_data", "details": []}

    bucket_counts = defaultdict(int)
    for item in labels:
        bucket_counts[item["perspective"]] += 1

    dominant = max(bucket_counts, key=bucket_counts.get)
    dominant_count = bucket_counts[dominant]
    total = sum(bucket_counts.values())
    mixed_count = total - dominant_count

    # Lenient threshold: only flag when drift is sustained, not isolated.
    drift = mixed_count >= 2 and (mixed_count / total) >= 0.25
    return {
        "detected": drift,
        "dominant_perspective": dominant,
        "distribution": dict(bucket_counts),
        "details": labels[:10],
    }


def build_datetime_style_report(text):
    styles = {
        "date_iso": re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text),
        "date_slash_numeric": re.findall(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", text),
        "date_month_name": re.findall(
            r"\b(?:Jan|January|Feb|February|Mar|March|Apr|April|May|Jun|June|Jul|July|Aug|August|Sep|Sept|September|Oct|October|Nov|November|Dec|December)\s+\d{1,2}(?:,\s*\d{4})?\b",
            text,
            flags=re.IGNORECASE,
        ),
        "time_12h": re.findall(r"\b\d{1,2}:\d{2}\s?(?:AM|PM|am|pm)\b", text),
        "time_24h": re.findall(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b", text),
    }

    present = {k: v for k, v in styles.items() if v}
    date_types_present = [k for k in ("date_iso", "date_slash_numeric", "date_month_name") if k in present]
    time_types_present = [k for k in ("time_12h", "time_24h") if k in present]

    date_drift = len(date_types_present) > 1
    # Only call time drift if both styles appear with enough evidence.
    time_drift = len(time_types_present) > 1 and sum(len(styles[k]) for k in time_types_present) >= 3

    examples = {}
    for k, vals in present.items():
        examples[k] = vals[:5]

    return {
        "detected": date_drift or time_drift,
        "date_style_drift": date_drift,
        "time_style_drift": time_drift,
        "present_styles": list(present.keys()),
        "examples": examples,
    }


def build_typo_issues(text, sentence_boundaries, occupied_offsets):
    typo_issues = []
    token_pattern = re.compile(r"\b[A-Za-z]{3,}\b")

    for m in token_pattern.finditer(text):
        offset = m.start()
        word = m.group(0)
        lower = word.lower()

        if offset in occupied_offsets:
            continue
        if lower in word_set or lower in book_terms_map:
            continue
        # Skip likely proper nouns unless at sentence start.
        if word[:1].isupper():
            s_start, _ = sentence_for_offset(text, sentence_boundaries, offset)
            if s_start is None or offset != s_start:
                continue

        book_suggestions = best_book_term_suggestions(word)
        suggestions = book_suggestions + [s for s in best_spelling_suggestions(word) if s not in book_suggestions]
        if not suggestions:
            continue

        replacement = apply_word_case(word, suggestions[0])
        sentence_start, sentence_end = sentence_for_offset(text, sentence_boundaries, offset)
        fixed_sentence = None
        if sentence_start is not None and sentence_end is not None:
            local_start = offset - sentence_start
            local_end = local_start + len(word)
            sentence_text = text[sentence_start:sentence_end]
            fixed_sentence = sentence_text[:local_start] + replacement + sentence_text[local_end:]

        typo_issues.append({
            "message": f"Possible typo: '{word}'",
            "offset": offset,
            "length": len(word),
            "context": text[max(0, offset - 30): offset + len(word) + 30],
            "replacements": [apply_word_case(word, s) for s in suggestions],
            "replacement": replacement,
            "fixed_sentence": fixed_sentence,
            "sentence_start": sentence_start,
            "sentence_end": sentence_end,
            "source": "local_typo",
        })

    return typo_issues


def build_book_term_issues(text, sentence_boundaries, occupied_offsets):
    issues = []
    if not book_terms_lower:
        return issues

    for m in re.finditer(r"\b[A-Za-z]{3,}\b", text):
        offset = m.start()
        word = m.group(0)
        lower = word.lower()
        if lower in book_terms_map:
            continue
        if offset in occupied_offsets:
            continue

        close = difflib.get_close_matches(lower, book_terms_lower, n=1, cutoff=0.87)
        if not close:
            continue
        canonical = book_terms_map[close[0]]
        replacement = apply_word_case(word, canonical)
        if replacement.lower() == lower:
            continue

        sentence_start, sentence_end = sentence_for_offset(text, sentence_boundaries, offset)
        fixed_sentence = None
        if sentence_start is not None and sentence_end is not None:
            local_start = offset - sentence_start
            local_end = local_start + len(word)
            sentence_text = text[sentence_start:sentence_end]
            fixed_sentence = sentence_text[:local_start] + replacement + sentence_text[local_end:]

        issues.append({
            "message": f"Book term mismatch: '{word}' -> '{replacement}'",
            "offset": offset,
            "length": len(word),
            "context": text[max(0, offset - 30): offset + len(word) + 30],
            "replacements": [replacement],
            "replacement": replacement,
            "fixed_sentence": fixed_sentence,
            "sentence_start": sentence_start,
            "sentence_end": sentence_end,
            "source": "book_terms",
        })
        occupied_offsets.add(offset)

    return issues


def build_consistency_report(text):
    tokens = tokenize_words(text)
    counts = defaultdict(int)
    offsets = defaultdict(list)
    titlecase_counts = defaultdict(int)

    for m in tokens:
        token = m.group(0)
        lw = token.lower()
        counts[lw] += 1
        if len(offsets[lw]) < 8:
            offsets[lw].append(m.start())
        if token[:1].isupper():
            titlecase_counts[lw] += 1

    term_mismatches = []
    if book_terms_lower:
        for lw, count in counts.items():
            if lw in book_terms_map:
                continue
            close = difflib.get_close_matches(lw, book_terms_lower, n=1, cutoff=0.87)
            if not close:
                continue
            canonical = book_terms_map[close[0]]
            term_mismatches.append({
                "observed": lw,
                "canonical": canonical,
                "count": count,
                "offsets": offsets[lw],
            })

    # Detect near-duplicate proper names when no explicit canonical term is provided.
    proper_candidates = [w for w, c in titlecase_counts.items() if c >= 1 and len(w) >= 3]
    proper_candidates.sort()
    variant_pairs = []
    seen_pairs = set()
    for i, a in enumerate(proper_candidates):
        for b in proper_candidates[i + 1:]:
            if a == b:
                continue
            if a in book_terms_map and b in book_terms_map:
                continue
            if a[0] != b[0]:
                continue
            if abs(len(a) - len(b)) > 2:
                continue
            ratio = difflib.SequenceMatcher(None, a, b).ratio()
            if ratio < 0.86:
                continue
            key = tuple(sorted((a, b)))
            if key in seen_pairs:
                continue
            seen_pairs.add(key)

            # Suggest the more frequent one as canonical.
            suggested = a if counts[a] >= counts[b] else b
            variant_pairs.append({
                "variant_a": a,
                "variant_b": b,
                "count_a": counts[a],
                "count_b": counts[b],
                "suggested_canonical": suggested,
            })

    variant_pairs.sort(key=lambda x: (x["count_a"] + x["count_b"]), reverse=True)
    term_mismatches.sort(key=lambda x: x["count"], reverse=True)

    tense_drift = build_tense_drift_report(text)
    pronoun_drift = build_pronoun_drift_report(text)
    datetime_style = build_datetime_style_report(text)

    return {
        "book_terms_path": BOOK_TERMS_PATH,
        "book_terms_loaded": len(book_terms_map),
        "term_mismatches": term_mismatches,
        "name_variants": variant_pairs,
        "tense_drift": tense_drift,
        "pronoun_drift": pronoun_drift,
        "datetime_style": datetime_style,
        "mode": "lenient",
    }


@app.post("/check")
def check_text(request: TextRequest):
    if tool is None:
        raise HTTPException(status_code=503, detail="Grammar engine not ready yet. Try again in a few seconds.")

    if not request.text:
        raise HTTPException(status_code=400, detail="No text provided.")

    matches = tool.check(request.text)
    corrected_text = tool.correct(request.text)  # full corrected text

    # Split original text into sentences for sentence-level fixes
    sentence_boundaries = [(m.start(), m.end()) for m in re.finditer(r'[^.!?]+[.!?]?', request.text)]

    result = []
    occupied_offsets = set()
    for match in matches:
        # Determine which sentence contains this match
        sentence_fixed = None
        sentence_start, sentence_end = sentence_for_offset(request.text, sentence_boundaries, match.offset)
        if sentence_start is not None and sentence_end is not None:
            # Apply corrections to just this sentence
            sentence_fixed = tool.correct(request.text[sentence_start:sentence_end])

        occupied_offsets.add(match.offset)

        result.append({
            "message": match.message,
            "offset": match.offset,
            "length": getattr(match, "errorLength", len(match.context)),
            "context": match.context,
            "replacements": match.replacements,  # list of suggestions
            "replacement": (match.replacements[0] if match.replacements else ""),
            "fixed_sentence": sentence_fixed or corrected_text,  # full corrected sentence
            "sentence_start": sentence_start,
            "sentence_end": sentence_end,
            "source": "languagetool",
        })

    term_issues = build_book_term_issues(request.text, sentence_boundaries, occupied_offsets)
    typo_issues = build_typo_issues(request.text, sentence_boundaries, occupied_offsets)
    all_issues = sorted(result + term_issues + typo_issues, key=lambda i: i["offset"])

    return {"original": request.text, "issues": all_issues}


@app.post("/consistency")
def consistency_report(request: TextRequest):
    if not request.text:
        raise HTTPException(status_code=400, detail="No text provided.")
    return build_consistency_report(request.text)
