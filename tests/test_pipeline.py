"""The quote gate, memory graph rules, language detection, chunking and the outline step."""

from __future__ import annotations

import json

import pytest

from conftest import make_settings
from fakes import EN_SECTIONS, ES_SECTIONS, FakeLLM, paper_pdf, write_pdf
from paperbrief.pipeline import chunk, core, lang, memory, outline, pdfx, quotes
from paperbrief.pipeline.llm import LLMError, ModelOutputError, UsageMeter

PAGE = (
    "Gentle Tuning inserts small adapter matrices between the layers of a frozen network. "
    "Only the adapter matrices are trained, so the number of trainable parameters falls by "
    "ninety nine percent. Training uses one tenth of the memory and finishes in half the time."
)
S1 = "Gentle Tuning inserts small adapter matrices between the layers of a frozen network."
S2 = (
    "Only the adapter matrices are trained, so the number of trainable parameters falls by "
    "ninety nine percent."
)


# ---------------------------------------------------------------------------- quote gate


def test_a_verbatim_quote_is_found_with_exact_offsets():
    start, end = quotes.find_quote(PAGE, S2)
    assert PAGE[start:end] == S2.rstrip(".")  # the span ends at the last letter or digit


def test_case_spacing_hyphenation_and_punctuation_do_not_matter_but_words_do():
    loose = (
        "ONLY the adapter   matrices are trained -- so the number of trainable "
        "parameters falls by ninety nine percent"
    )
    assert quotes.find_quote(PAGE, loose) is not None
    changed = S2.replace("ninety nine", "ninety eight")
    assert quotes.find_quote(PAGE, changed) is None
    assert quotes.find_quote(PAGE, S2 + " And this extra claim was never written.") is None


def test_short_fragments_cannot_pass_as_quotes():
    assert quotes.find_quote(PAGE, "frozen network") is None
    assert quotes.find_quote(PAGE, "adapter matrices") is None


def test_overlong_source_spans_are_refused():
    long_page = ("Word " * 300).strip() + "."
    assert quotes.find_quote(long_page, long_page) is None


def test_the_page_hint_is_tried_first_and_other_pages_are_searched():
    pages = {1: "Nothing here to see at all in this first page of text.", 2: PAGE}
    m = quotes.verify_quote(pages, S1, page_hint=1)
    assert m is not None and m.page_no == 2 and m.text == S1.rstrip(".")
    assert (
        quotes.verify_quote(pages, "A sentence that does not appear anywhere in the paper.", 1)
        is None
    )


def test_gate_report_pass_rate():
    r = quotes.GateReport(checked=4, passed=3, repaired=1, dropped=0)
    assert r.pass_rate == 0.75 and quotes.GateReport().pass_rate == 1.0


# ----------------------------------------------------------------------- memory rules


class Scripted:
    """Returns one canned answer for the concept pass and another for the repair pass."""

    def __init__(self, first: dict, repair: dict | None = None) -> None:
        self.first, self.repair = first, repair or {"fixed": []}
        self.usage = UsageMeter()
        self.calls: list[str] = []

    def complete(self, *, model, system, user, stage, max_tokens=None):
        self.usage.add(stage, 10, 5, 0.01)
        self.calls.append(system[:12])
        return json.dumps(self.repair if system.startswith("Some quotes") else self.first)


def concept(name, quote, **kw):
    return {
        "name": name,
        "kind": "method",
        "definition": f"{name} is a thing the paper uses.",
        "importance": 3,
        "aliases": [],
        "quote": quote,
        "page": 1,
        **kw,
    }


def run_memory(llm):
    pages = [PAGE]
    chunks = chunk.build_chunks(pages, [])
    return memory.build_memory(chunks, pages, llm, "m", workers=1)


def test_concept_with_a_verified_quote_is_kept_with_its_offsets():
    mem = run_memory(Scripted({"concepts": [concept("Adapter", S1)], "relations": []}))
    assert [c.name for c in mem.concepts] == ["Adapter"]
    q = mem.concepts[0].quote
    assert PAGE[q.start : q.end] == q.text == S1.rstrip(".") and q.page_no == 1
    assert mem.gate.checked == 1 and mem.gate.passed == 1 and mem.gate.dropped == 0


def test_concept_with_an_invented_quote_is_dropped_after_one_repair_attempt():
    llm = Scripted({"concepts": [concept("Adapter", "Adapters were invented in nineteen ninety.")]})
    mem = run_memory(llm)
    assert mem.concepts == [] and mem.gate.dropped == 1
    assert llm.calls.count("Some quotes ") == 1  # exactly one repair call


def test_a_repair_that_supplies_a_real_sentence_saves_the_concept():
    llm = Scripted(
        {"concepts": [concept("Adapter", "Adapters are small matrices of weights, they say.")]},
        {"fixed": [{"id": 0, "quote": S1, "page": 1}]},
    )
    mem = run_memory(llm)
    assert [c.name for c in mem.concepts] == ["Adapter"]
    assert mem.concepts[0].quote.text == S1.rstrip(".") and mem.gate.repaired == 1


def test_a_repair_that_is_also_wrong_still_drops_the_concept():
    llm = Scripted(
        {"concepts": [concept("Adapter", "Totally made up wording for this concept here.")]},
        {"fixed": [{"id": 0, "quote": "Another made up sentence that is not present.", "page": 1}]},
    )
    assert run_memory(llm).concepts == []


def test_relations_need_a_verified_quote_and_two_known_concepts():
    rel = {"relation": "uses", "description": "d", "page": 1}
    answer = {
        "concepts": [concept("Gentle Tuning", S1), concept("Adapter", S2)],
        "relations": [
            {**rel, "source": "Gentle Tuning", "target": "Adapter", "quote": S1},  # kept
            {**rel, "source": "Gentle Tuning", "target": "Adapter", "quote": "Never written."},
            {**rel, "source": "Gentle Tuning", "target": "Ghost", "quote": S2},  # no such concept
            {**rel, "source": "Adapter", "target": "Adapter", "quote": S2},  # itself
        ],
    }
    mem = run_memory(Scripted(answer))
    assert [(r.source, r.target) for r in mem.relations] == [("Gentle Tuning", "Adapter")]
    assert mem.relations[0].quote.text == S1.rstrip(".")


def test_unknown_relation_names_become_related_to_and_duplicates_merge():
    c = [concept("Gentle Tuning", S1), concept("Adapter", S2)]
    rel = {
        "source": "Gentle Tuning",
        "target": "Adapter",
        "description": "d",
        "quote": S1,
        "page": 1,
    }
    mem = run_memory(
        Scripted(
            {
                "concepts": c,
                "relations": [{**rel, "relation": "loves"}, {**rel, "relation": "loves"}],
            }
        )
    )
    assert [r.relation for r in mem.relations] == ["related_to"]


def test_a_window_that_the_model_cannot_answer_does_not_lose_the_paper():
    class Flaky(Scripted):
        def complete(self, **kw):
            raise LLMError("down")

    with pytest.raises(LLMError):
        run_memory(Flaky({}))


# ----------------------------------------------------------------------------- language


def test_detects_english_and_spanish_and_defaults_to_english_when_unsure():
    en = " ".join(t for _, t in EN_SECTIONS) * 2
    es = " ".join(t for _, t in ES_SECTIONS) * 2
    assert lang.detect_language([en]) == "en"
    assert lang.detect_language([es]) == "es"
    assert lang.detect_language([]) == "en"
    assert lang.detect_language(["12 34 56 78"]) == "en"


# ------------------------------------------------------------------------------- chunks


def test_chunks_stay_inside_pages_and_sections_and_map_back_to_the_text():
    pages = [
        "Introduction\n\n" + ("Alpha beta gamma delta. " * 120),
        "Method\n\n" + ("Epsilon zeta eta theta. " * 120),
    ]
    heads = [
        pdfx.Heading(0, 1, "Introduction", 1, 0),
        pdfx.Heading(1, 1, "Method", 2, 0),
    ]
    chunks = chunk.build_chunks(pages, heads)
    assert len(chunks) >= 4
    for c in chunks:
        assert len(c.text) <= chunk.MAX_CHARS
        assert pages[c.page_no - 1][c.char_start : c.char_end].strip() == c.text.strip()
    assert [c.ordinal for c in chunks] == list(range(1, len(chunks) + 1))
    assert {c.section_ordinal for c in chunks if c.page_no == 1} == {0}
    assert {c.section_ordinal for c in chunks if c.page_no == 2} == {1}


# -------------------------------------------------------------------------------- outline


def test_the_outline_has_the_five_story_parts_in_order():
    pages, heads = [PAGE], []
    out = outline.build_outline(pages, heads, FakeLLM(), "m")
    assert [p["part"] for p in out["arc"]] == list(outline.ARC)
    assert out["level"] in ("easy", "medium", "advanced")


def test_an_outline_missing_a_part_is_rejected():
    bad = {"arc": [{"part": "problem", "summary": "x", "headline": "h", "pages": [1]}]}
    with pytest.raises(ModelOutputError):
        outline.validate_outline(bad, 1)


def test_outline_page_numbers_outside_the_paper_are_dropped():
    arc = [{"part": p, "headline": "h", "summary": "s", "pages": [1, 99, 0]} for p in outline.ARC]
    out = outline.validate_outline({"arc": arc, "title": "T"}, page_count=3)
    assert all(p["pages"] == [1] for p in out["arc"])


def test_a_bad_first_answer_is_retried_once_but_not_in_a_dry_run():
    good = FakeLLM()
    answers = iter(
        ["not json at all", good.complete(model="m", system="", user=PAGE, stage="outline")]
    )

    class Once:
        def __init__(self):
            self.usage, self.n = UsageMeter(), 0

        def complete(self, **kw):
            self.n += 1
            return next(answers)

    llm = Once()
    assert outline.build_outline([PAGE], [], llm, "m", retry=True)["arc"]
    assert llm.n == 2
    answers = iter(["not json at all", "still not json"])
    llm = Once()
    with pytest.raises(ModelOutputError):
        outline.build_outline([PAGE], [], llm, "m", retry=False)
    assert llm.n == 1


# --------------------------------------------------------------------------- whole pipeline


@pytest.fixture
def pdf(tmp_path):
    return write_pdf(tmp_path / "p.pdf", paper_pdf("Gentle Tuning of Large Models", EN_SECTIONS))


def run(pdf, llm, **kw):
    ctx = core.Context(settings=make_settings(), llm=llm, pdf_path=pdf, **kw)
    return core.run_pipeline(core.PaperState(), ctx), ctx


def test_full_pipeline_fills_pages_sections_chunks_outline_and_memory(pdf):
    state, ctx = run(pdf, FakeLLM())
    assert len(state.pages) >= 2 and state.headings and state.chunks
    assert state.language == "en" and not state.translated
    assert state.outline and state.memory.concepts
    assert list(ctx.timings) == list(core.STAGES)


def test_pipeline_calls_the_documented_model_for_each_job(pdf):
    llm = FakeLLM()
    run(pdf, llm)
    s = make_settings()
    used = {c["stage"]: c["model"] for c in llm.calls}
    assert used["outline"] == s.model_outline and used["memory"] == s.model_glossary


def test_dry_run_makes_one_call_and_leaves_memory_empty(pdf):
    llm = FakeLLM()
    state, _ = run(pdf, llm, dry_run=True)
    assert len(llm.calls) == 1 and state.outline and not state.memory.concepts
    assert not state.chunks


def test_pipeline_skips_stages_already_done(pdf):
    first, _ = run(pdf, FakeLLM())
    llm = FakeLLM()
    done = {"extract", "language", "translate", "chunk", "outline"}
    ctx = core.Context(settings=make_settings(), llm=llm, pdf_path=pdf)
    core.run_pipeline(first, ctx, done)
    assert {c["stage"] for c in llm.calls} == {"memory", "slides", "cards", "quiz", "quiz_check"}


def test_state_survives_a_round_trip_through_json(pdf):
    state, _ = run(pdf, FakeLLM())
    again = core.state_from_dict(json.loads(json.dumps(core.state_to_dict(state))))
    assert core.state_to_dict(again) == core.state_to_dict(state)
