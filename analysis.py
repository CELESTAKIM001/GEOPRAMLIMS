"""GEOPRAM LIMS - automatic results analysis for an assessment."""
import statistics


def grade_of(pct, bands):
    for b in bands:
        if pct >= b["min"]:
            return b["grade"]
    return bands[-1]["grade"] if bands else ""


DEFAULT_BANDS = [{"grade": "A", "min": 70}, {"grade": "B", "min": 60}, {"grade": "C", "min": 50},
                 {"grade": "D", "min": 40}, {"grade": "E", "min": 0}]


def analyse(a, attempts):
    done = [t for t in attempts if t.get("submitted") and t.get("max_score")]
    total = a_total(a)
    out = {"count": len(done), "total_marks": total, "questions": [], "grades": [], "hist": []}
    if not done:
        return out
    pcts = [100 * t["score"] / t["max_score"] for t in done]
    scores = [t["score"] for t in done]
    pass_mark = float(a.get("pass_mark") or 50)
    bands = a.get("grade_bands") or DEFAULT_BANDS
    out.update({
        "mean": statistics.mean(scores), "median": statistics.median(scores),
        "high": max(scores), "low": min(scores),
        "stdev": statistics.pstdev(scores) if len(scores) > 1 else 0.0,
        "mean_pct": statistics.mean(pcts), "pass_mark": pass_mark,
        "passed": sum(1 for p in pcts if p >= pass_mark),
    })
    out["pass_rate"] = 100 * out["passed"] / len(done)
    # grade distribution
    counts = {b["grade"]: 0 for b in bands}
    for p in pcts:
        counts[grade_of(p, bands)] += 1
    out["grades"] = [{"grade": g, "n": n, "pct": 100 * n / len(done)} for g, n in counts.items()]
    # score histogram in 10% bins
    bins = [0] * 10
    for p in pcts:
        bins[min(9, int(p // 10))] += 1
    out["hist"] = [{"label": f"{i * 10}-{i * 10 + 9 if i < 9 else 100}%", "n": n,
                    "pct": 100 * n / len(done)} for i, n in enumerate(bins)]
    # item analysis: difficulty (share correct) and discrimination (top 27% vs bottom 27%)
    ranked = sorted(done, key=lambda t: t["score"], reverse=True)
    k = max(1, round(len(ranked) * 0.27))
    top, bottom = ranked[:k], ranked[-k:]
    for i, q in enumerate(a.get("questions", []), 1):
        right = next((c["id"] for c in q["choices"] if c.get("correct")), None)
        picks = {c["id"]: 0 for c in q["choices"]}
        blank = 0
        for t in done:
            ans = (t.get("answers") or {}).get(q["id"])
            if ans in picks:
                picks[ans] += 1
            else:
                blank += 1
        n_right = picks.get(right, 0)
        p_top = sum(1 for t in top if (t.get("answers") or {}).get(q["id"]) == right) / len(top)
        p_bot = sum(1 for t in bottom if (t.get("answers") or {}).get(q["id"]) == right) / len(bottom)
        wrong = [(cid, n) for cid, n in picks.items() if cid != right and n]
        top_wrong = max(wrong, key=lambda x: x[1]) if wrong else None
        texts = {c["id"]: c["text"] for c in q["choices"]}
        out["questions"].append({
            "n": i, "text": q["text"], "difficulty": 100 * n_right / len(done),
            "discrimination": p_top - p_bot, "blank": blank,
            "choices": [{"text": c["text"], "n": picks[c["id"]], "pct": 100 * picks[c["id"]] / len(done),
                         "correct": c["id"] == right} for c in q["choices"]],
            "top_wrong": {"text": texts[top_wrong[0]], "n": top_wrong[1]} if top_wrong else None,
        })
    return out


def a_total(a):
    return sum(float(q.get("marks") or 0) for q in a.get("questions", []))
