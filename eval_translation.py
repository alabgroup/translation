#!/usr/bin/env python3
"""Score translation quality against human reference translations.

eval.py measures transcription. This measures the step after it: given the
English text, how good is the Spanish and Chinese the congregation reads? It
is the number to watch before swapping Argos for another backend.

The test set is a TSV (opens in Coda, Sheets or Excel) with one row per
English sentence:

    id  category  source  ref_Spanish  ref_Chinese  terms_Spanish  terms_Chinese

* ref_<Language>   - a human translation. Rows left blank are translated and
                     written to the review sheet, but not scored.
* terms_<Language> - words that must appear, separated by "|", e.g. the
                     standard Bible spelling of a name ("Moisés", "摩西").
                     Scored even without a reference, so this column gives
                     a signal from day one.

Two numbers per language:

* chrF (0-100)   - character n-gram overlap with the reference. Chosen over
                   BLEU because it works for Chinese without a word
                   segmenter and is steadier on short sentences.
* term accuracy  - share of required terms present in the output.

chrF only means something relative to another run on the same test set.
Compare backends; do not read a single score as "good" or "bad".

Usage:
    python eval_translation.py                       # score evals/translation.tsv with Argos
    python eval_translation.py --testset my.tsv
    python eval_translation.py --from-run output/20261220-101500
        # append a service's real sentences to the test set, references blank
"""

import argparse
import csv
import json
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_TESTSET = ROOT / "evals" / "translation.tsv"
OUTPUT_ROOT = ROOT / "output"
BASE_COLUMNS = ["id", "category", "source"]


# --- Test set ---------------------------------------------------------------

def load_testset(path):
    """Rows of the test set as dicts. Every cell is a stripped string."""
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    for row in rows:
        for key in list(row):
            row[key] = (row[key] or "").strip()
    missing = [c for c in BASE_COLUMNS if rows and c not in rows[0]]
    if missing:
        sys.exit(f"{path} is missing columns: {', '.join(missing)}")
    return [r for r in rows if r["source"]]


def languages_in(rows):
    """Languages the test set covers, from its ref_/terms_ column names."""
    if not rows:
        return []
    names = []
    for column in rows[0]:
        for prefix in ("ref_", "terms_"):
            if column.startswith(prefix) and column[len(prefix):] not in names:
                names.append(column[len(prefix):])
    return names


def split_terms(cell):
    return [t.strip() for t in cell.split("|") if t.strip()]


def append_from_run(run_dir, testset_path):
    """Add a recorded service's sentences to the test set, references blank.

    The live translations are deliberately NOT copied in as draft references:
    a volunteer who edits Argos output ends up with a reference that already
    agrees with Argos, and every later comparison is tilted toward it.
    """
    records = [
        json.loads(line)
        for line in (Path(run_dir) / "transcript.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if testset_path.exists():
        with open(testset_path, encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle, delimiter="\t")
            columns, existing = reader.fieldnames, list(reader)
    else:
        columns, existing = BASE_COLUMNS, []

    seen = {r["source"].strip() for r in existing}
    run_name = Path(run_dir).name
    added = 0
    needs_header = not testset_path.exists() or testset_path.stat().st_size == 0
    with open(testset_path, "a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, delimiter="\t")
        if needs_header:
            writer.writeheader()
        for record in records:
            source = record["source"].strip()
            if not source or source in seen:
                continue
            seen.add(source)
            added += 1
            writer.writerow({"id": f"{run_name}-{record['index']}",
                             "category": "service", "source": source})
    return added


# --- Scoring ----------------------------------------------------------------

def _fold(text):
    """Case- and accent-insensitive form, for matching required terms.

    Accents are folded so a missing accent ("Moises") still counts as the
    right name: that is a typo, not the wrong person. Chinese is untouched.
    """
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def missing_terms(hypothesis, terms):
    folded = _fold(hypothesis)
    return [t for t in terms if _fold(t) not in folded]


def chrf(hypotheses, references):
    """Corpus chrF, 0-100. Imported lazily: only this script needs sacrebleu."""
    from sacrebleu.metrics import CHRF
    return CHRF().corpus_score(hypotheses, [references]).score


def sentence_chrf(hypothesis, reference):
    from sacrebleu.metrics import CHRF
    return CHRF().sentence_score(hypothesis, [reference]).score


def score(rows, translate, languages):
    """Translate every row and score it.

    `translate(text)` returns {language: translation}, the same shape as
    app.translate.Translator.translate, so any backend with that method fits.
    Returns (per-row results, per-language summary).
    """
    results = []
    for row in rows:
        output = translate(row["source"])
        for language in languages:
            hypothesis = output.get(language, "")
            reference = row.get(f"ref_{language}", "")
            terms = split_terms(row.get(f"terms_{language}", ""))
            results.append({
                "id": row["id"],
                "category": row.get("category", ""),
                "language": language,
                "source": row["source"],
                "reference": reference,
                "hypothesis": hypothesis,
                "chrF": round(sentence_chrf(hypothesis, reference), 1) if reference else "",
                "terms": len(terms),
                "missing_terms": " | ".join(missing_terms(hypothesis, terms)),
            })

    summary = {}
    for language in languages:
        mine = [r for r in results if r["language"] == language]
        scored = [r for r in mine if r["reference"]]
        terms = sum(r["terms"] for r in mine)
        missed = sum(len(split_terms(r["missing_terms"])) for r in mine)
        summary[language] = {
            "sentences": len(mine),
            "with_reference": len(scored),
            "chrF": round(chrf([r["hypothesis"] for r in scored],
                               [r["reference"] for r in scored]), 1) if scored else None,
            "terms": terms,
            "term_accuracy": round(1 - missed / terms, 3) if terms else None,
        }
    return results, summary


# --- Reporting ----------------------------------------------------------------

def _worst_first(result):
    # Missing names first (the error people notice), then lowest chrF.
    return (-len(split_terms(result["missing_terms"])),
            result["chrF"] if result["chrF"] != "" else 101.0)


def write_report(out_dir, backend, testset, results, summary):
    out_dir.mkdir(parents=True, exist_ok=True)
    columns = ["id", "category", "language", "source", "reference", "hypothesis",
               "chrF", "missing_terms"]
    with open(out_dir / "results.tsv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, delimiter="\t",
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(sorted(results, key=_worst_first))
    (out_dir / "summary.json").write_text(json.dumps(
        {"backend": backend, "testset": str(testset), "summary": summary},
        ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def print_summary(backend, summary):
    print(f"\nBackend: {backend}\n")
    print(f"{'Language':<12}{'Sentences':>10}{'Refs':>6}{'chrF':>8}{'Terms':>8}{'Term acc':>10}")
    for language, s in summary.items():
        chrf_text = f"{s['chrF']:.1f}" if s["chrF"] is not None else "—"
        acc_text = f"{s['term_accuracy']:.0%}" if s["term_accuracy"] is not None else "—"
        print(f"{language:<12}{s['sentences']:>10}{s['with_reference']:>6}"
              f"{chrf_text:>8}{s['terms']:>8}{acc_text:>10}")
    if any(s["with_reference"] == 0 for s in summary.values()):
        print("\nchrF shows — until the ref_ columns are filled in by a fluent speaker.")


# --- Backends ---------------------------------------------------------------

def argos_backend():
    """The live pipeline's translator, corrections included."""
    import config
    from app.translate import Translator
    translator = Translator().install_missing_packages()
    print(f"[eval] translating into {', '.join(config.TARGET_LANGS)}")
    return translator.translate


# Add a new backend here to compare it against Argos on the same test set.
BACKENDS = {"argos": argos_backend}


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--testset", type=Path, default=DEFAULT_TESTSET)
    parser.add_argument("--backend", choices=sorted(BACKENDS), default="argos")
    parser.add_argument("--from-run", metavar="RUN_DIR",
                        help="Append a run's transcript sentences to the test set and exit")
    args = parser.parse_args()

    if args.from_run:
        added = append_from_run(args.from_run, args.testset)
        print(f"Added {added} sentences to {args.testset}. "
              f"Fill in the ref_ columns before scoring.")
        return

    rows = load_testset(args.testset)
    languages = languages_in(rows)
    if not rows or not languages:
        sys.exit(f"{args.testset} has no sentences, or no ref_/terms_ columns")

    translate = BACKENDS[args.backend]()
    results, summary = score(rows, translate, languages)

    out_dir = OUTPUT_ROOT / "eval-translation" / (
        datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{args.backend}")
    write_report(out_dir, args.backend, args.testset, results, summary)
    print_summary(args.backend, summary)
    print(f"\nPer-sentence review sheet (worst first): {out_dir / 'results.tsv'}")


if __name__ == "__main__":
    main()
