"""Translation scoring (eval_translation.py).

No Argos here: a fake backend returns fixed text, so every number below is
hand-checkable and nothing reaches the network.
"""

import csv
import importlib
import json

import pytest

pytest.importorskip("sacrebleu")
evaluation = importlib.import_module("eval_translation")

HEADER = "id\tcategory\tsource\tref_Spanish\tref_Chinese\tterms_Spanish\tterms_Chinese\n"


def write_testset(path, rows):
    path.write_text(HEADER + "".join("\t".join(r) + "\n" for r in rows), encoding="utf-8")
    return path


def fake(outputs):
    return lambda text: outputs[text]


# --- required terms ---

def test_missing_terms_ignores_case_and_accents():
    assert evaluation.missing_terms("moises guió al pueblo", ["Moisés"]) == []


def test_missing_terms_reports_the_wrong_name():
    assert evaluation.missing_terms("Mosés guió al pueblo", ["Moisés"]) == ["Moisés"]


def test_missing_terms_matches_chinese_inside_a_longer_word():
    assert evaluation.missing_terms("请翻到约翰福音三章十六节", ["约翰"]) == []


# --- loading ---

def test_languages_come_from_the_column_names(tmp_path):
    rows = evaluation.load_testset(write_testset(
        tmp_path / "t.tsv", [("a", "names", "Moses.", "", "", "Moisés", "摩西")]))

    assert evaluation.languages_in(rows) == ["Spanish", "Chinese"]


def test_rows_without_source_text_are_skipped(tmp_path):
    rows = evaluation.load_testset(write_testset(
        tmp_path / "t.tsv", [("a", "", "", "", "", "", ""), ("b", "", "Amen.", "", "", "", "")]))

    assert [r["id"] for r in rows] == ["b"]


# --- scoring ---

def test_rows_without_a_reference_are_translated_but_not_scored(tmp_path):
    rows = evaluation.load_testset(write_testset(
        tmp_path / "t.tsv", [("a", "names", "Moses.", "", "", "Moisés", "摩西")]))
    results, summary = evaluation.score(
        rows, fake({"Moses.": {"Spanish": "Moisés.", "Chinese": "摩西。"}}), ["Spanish", "Chinese"])

    assert summary["Spanish"]["chrF"] is None
    assert summary["Spanish"]["term_accuracy"] == 1.0
    assert all(r["chrF"] == "" for r in results)


def test_identical_translation_scores_100_and_a_wrong_name_costs_term_accuracy(tmp_path):
    rows = evaluation.load_testset(write_testset(tmp_path / "t.tsv", [
        ("a", "names", "Moses.", "Moisés.", "摩西。", "Moisés", "摩西"),
        ("b", "names", "Paul.", "Pablo.", "保罗。", "Pablo", "保罗"),
    ]))
    outputs = {"Moses.": {"Spanish": "Moisés.", "Chinese": "摩西。"},
               "Paul.": {"Spanish": "Paul.", "Chinese": "保罗。"}}
    results, summary = evaluation.score(rows, fake(outputs), ["Spanish", "Chinese"])

    assert summary["Chinese"]["chrF"] == 100.0
    assert summary["Chinese"]["term_accuracy"] == 1.0
    assert summary["Spanish"]["chrF"] < 100.0
    assert summary["Spanish"]["term_accuracy"] == 0.5
    paul = next(r for r in results if r["id"] == "b" and r["language"] == "Spanish")
    assert paul["missing_terms"] == "Pablo"


def test_review_sheet_puts_missing_names_first(tmp_path):
    rows = evaluation.load_testset(write_testset(tmp_path / "t.tsv", [
        ("good", "names", "Moses.", "", "", "Moisés", ""),
        ("bad", "names", "Paul.", "", "", "Pablo", ""),
    ]))
    outputs = {"Moses.": {"Spanish": "Moisés."}, "Paul.": {"Spanish": "Paul."}}
    results, summary = evaluation.score(rows, fake(outputs), ["Spanish"])
    evaluation.write_report(tmp_path / "out", "fake", "t.tsv", results, summary)

    with open(tmp_path / "out" / "results.tsv", encoding="utf-8") as handle:
        sheet = list(csv.DictReader(handle, delimiter="\t"))
    assert [r["id"] for r in sheet] == ["bad", "good"]


# --- importing a recorded service ---

def test_from_run_appends_new_sentences_without_draft_references(tmp_path):
    run = tmp_path / "20261220-101500"
    run.mkdir()
    records = [
        {"index": 1, "source": "Good morning, church.", "translations": {"Spanish": "Buenos días."}},
        {"index": 2, "source": "Amen.", "translations": {"Spanish": "Amén."}},
    ]
    (run / "transcript.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    testset = write_testset(tmp_path / "t.tsv", [("short-01", "short", "Amen.", "", "", "Amén", "")])

    added = evaluation.append_from_run(run, testset)

    rows = evaluation.load_testset(testset)
    assert added == 1
    assert [r["source"] for r in rows] == ["Amen.", "Good morning, church."]
    assert rows[1]["id"] == "20261220-101500-1"
    assert rows[1]["ref_Spanish"] == ""


def test_the_shipped_test_set_loads():
    rows = evaluation.load_testset(evaluation.DEFAULT_TESTSET)

    assert len(rows) >= 40
    assert evaluation.languages_in(rows) == ["Spanish", "Chinese"]
    assert len({r["id"] for r in rows}) == len(rows)


def test_from_run_into_a_new_file_writes_one_header(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "transcript.jsonl").write_text(
        json.dumps({"index": 1, "source": "Amen."}) + "\n", encoding="utf-8")
    testset = tmp_path / "new.tsv"

    evaluation.append_from_run(run, testset)

    lines = testset.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "id\tcategory\tsource"
    assert len(lines) == 2
