"""Test helpers: a tiny PDF writer (no extra dependency) and a fake model client."""

from __future__ import annotations

import json
import re
from pathlib import Path

from paperbrief.pipeline.llm import LLMError, UsageMeter

# ------------------------------------------------------------------------------- PDF builder


def _esc(text: str) -> bytes:
    raw = text.encode("cp1252", errors="replace")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def make_pdf(pages: list[list[tuple[str, float, bool]]]) -> bytes:
    """Build a PDF. Each page is a list of lines (text, font size, bold). Top to bottom."""
    objs: list[bytes] = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(b"")  # pages, filled in below
    regular = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    bold = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
    )
    kids: list[int] = []
    for lines in pages:
        ops = [b"BT"]
        y = 740.0
        for text, size, is_bold in lines:
            font = b"/F2" if is_bold else b"/F1"
            ops.append(b"%s %d Tf 1 0 0 1 72 %d Tm (%s) Tj" % (font, int(size), int(y), _esc(text)))
            y -= size * 1.5
        ops.append(b"ET")
        stream = b"\n".join(ops)
        content = add(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        page = add(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
            b"/Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >> >>" % (content, regular, bold)
        )
        kids.append(page)
    objs[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (
        b" ".join(b"%d 0 R" % k for k in kids),
        len(kids),
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def wrap(text: str, width: int = 88) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + len(w) + 1 > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


def paper_pdf(title: str, sections: list[tuple[str, str]], *, per_page: int = 2) -> bytes:
    """A simple one-column paper: title page, then sections of wrapped body text."""
    pages: list[list[tuple[str, float, bool]]] = []
    first: list[tuple[str, float, bool]] = [(title, 18, True), ("A. Author, B. Writer", 11, False)]
    current = first
    count = 0
    for heading, body in sections:
        if count and count % per_page == 0:
            pages.append(current)
            current = []
        count += 1
        current.append((heading, 14, True))
        for line in wrap(body):
            current.append((line, 11, False))
        current.append(("", 11, False))
    pages.append(current)
    return make_pdf(pages)


def write_pdf(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


EN_SECTIONS = [
    (
        "Abstract",
        "We study how small language models can learn to follow instructions with very little "
        "supervision. Our method, called Gentle Tuning, adjusts only a tiny set of parameters "
        "and still matches full fine tuning on three benchmarks.",
    ),
    (
        "1 Introduction",
        "Large models are expensive to adapt for every new task. Gentle Tuning reduces the cost "
        "of adaptation by freezing most of the network. Earlier work relied on full fine tuning, "
        "which needs a lot of memory and often forgets earlier skills.",
    ),
    (
        "2 Method",
        "Gentle Tuning inserts small adapter matrices between the layers of a frozen network. "
        "Only the adapter matrices are trained, so the number of trainable parameters falls by "
        "ninety nine percent. The adapters are merged into the base weights after training.",
    ),
    (
        "3 Results",
        "On all three benchmarks Gentle Tuning reaches the accuracy of full fine tuning within "
        "one point. Training uses one tenth of the memory and finishes in half the time.",
    ),
    (
        "References",
        "Smith, J. Adapters for everyone. 2020. Lee, K. Frozen networks and memory. 2021.",
    ),
]

ES_SECTIONS = [
    (
        "Resumen",
        "Estudiamos como los modelos de lenguaje pequenos pueden aprender a seguir instrucciones "
        "con muy poca supervision. Nuestro metodo ajusta solo un conjunto minimo de parametros "
        "y logra resultados similares al ajuste completo en tres pruebas de referencia.",
    ),
    (
        "1 Introduccion",
        "Adaptar los modelos grandes para cada tarea nueva es muy costoso en memoria y tiempo. "
        "Los trabajos anteriores usaban el ajuste completo de todos los parametros de la red, "
        "lo cual necesita mucha memoria y suele olvidar habilidades que ya se habian aprendido.",
    ),
    (
        "2 Metodo",
        "El metodo inserta pequenas matrices entre las capas de una red congelada. Solo estas "
        "matrices se entrenan, de modo que el numero de parametros entrenables baja de forma muy "
        "grande. Despues del entrenamiento las matrices se integran en los pesos de la red.",
    ),
]


# --------------------------------------------------------------------------------- fake model


def _sentences(text: str) -> list[str]:
    body = re.sub(r"\[p\.\d+\]\s*", " ", text)
    body = re.sub(r"\s+", " ", body)
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", body) if len(s.strip()) > 40]


class FakeLLM:
    """Answers each pipeline stage with plausible data. Quotes are copied from the prompt text,
    so they pass the gate, unless `bad_quotes` is set (then they are altered)."""

    def __init__(
        self,
        *,
        bad_quotes: bool = False,
        fail_stage: str | None = None,
        quiz_flaw: str | None = None,
    ) -> None:
        self.usage = UsageMeter()
        self.calls: list[dict] = []
        self.bad_quotes = bad_quotes
        self.fail_stage = fail_stage
        # "wrong_key": every third question is written with the wrong option marked correct.
        self.quiz_flaw = quiz_flaw
        self._q = 0

    def _quote(self, sentence: str) -> str:
        """The sentence as written, or (bad_quotes) with words the paper never used."""
        if self.bad_quotes:
            return sentence[: len(sentence) // 2] + " invented words never written"
        return sentence

    def complete(
        self, *, model: str, system: str, user: str, stage: str, max_tokens: int | None = None
    ) -> str:
        self.calls.append({"model": model, "stage": stage, "user": user, "system": system})
        self.usage.add(stage, 100, 50, 0.01)
        if stage == self.fail_stage:
            raise LLMError("The language model did not answer. Please try again in a few minutes.")
        if stage == "translate":
            if user.lstrip().startswith("Source language") and "\n[" in user.split("\n", 2)[1][:2]:
                return json.dumps(["Abstract", "Introduction", "Method"])
            return "[EN] " + user.split("Text:\n", 1)[-1]
        if stage == "outline":
            return json.dumps(
                {
                    "title": "Gentle Tuning",
                    "one_line": "Adapts big models cheaply by training only small adapters.",
                    "level": "medium",
                    "arc": [
                        {
                            "part": p,
                            "headline": f"{p} headline",
                            "summary": f"About {p}.",
                            "pages": [1],
                        }
                        for p in ("problem", "background", "before", "story", "technique")
                    ],
                    "key_terms": ["adapter", "fine tuning"],
                }
            )
        if stage == "memory":
            if system.startswith("Some quotes"):
                return json.dumps({"fixed": []})
            sents = _sentences(user)
            quote = self._quote
            concepts = [
                {
                    "name": name,
                    "kind": "method",
                    "definition": f"{name} as the paper uses it.",
                    "importance": 5 - i,
                    "aliases": [],
                    "quote": quote(sents[i]),
                    "page": 1,
                }
                for i, name in enumerate(["Gentle Tuning", "Adapter", "Fine tuning"])
                if i < len(sents)
            ]
            relations = []
            if len(sents) > 3 and len(concepts) >= 2:
                relations.append(
                    {
                        "source": "Gentle Tuning",
                        "target": "Adapter",
                        "relation": "uses",
                        "description": "Gentle Tuning uses adapters.",
                        "quote": quote(sents[3]),
                        "page": 1,
                    }
                )
            return json.dumps({"concepts": concepts, "relations": relations})
        if stage == "slides":
            return self._slides(system, user)
        if stage == "cards":
            return self._cards(user)
        if stage == "quiz":
            return self._quiz(user)
        if stage == "quiz_check":
            return self._quiz_check(user)
        if stage == "localize":
            items = json.loads(user)
            return json.dumps({"items": [{"i": x["i"], "t": "[ES] " + x["t"]} for x in items]})
        return "{}"

    def _cards(self, user: str) -> str:
        found = re.findall(r"^\[([a-z]\d+)\] type: (\w+); topic: (.*)$", user, re.M)
        return json.dumps(
            {
                "cards": [
                    {
                        "id": cid,
                        "front": f"What should you remember about {topic}?",
                        "back": f"{topic} as the paper explains it, in plain words.",
                        "why": f"It helps you follow the rest of the paper ({kind}).",
                    }
                    for cid, kind, topic in found
                ]
            }
        )

    def _quiz(self, user: str) -> str:
        """Questions whose right option is a sentence of the part given (plus a number, so a
        sentence can be asked about more than once). The wrong options are made up."""
        count = int(re.search(r"Write (\d+) questions", user).group(1))  # type: ignore[union-attr]
        text = user.split("The part of the paper:\n", 1)[-1]
        sents = [x for x in _sentences(text) if len(x) <= 150] or [
            "Gentle Tuning adjusts only a tiny set of parameters."
        ]
        out = []
        for _ in range(count):
            self._q += 1
            n = self._q
            sent = sents[n % len(sents)]
            words = " ".join(f"term{n}x{j}" for j in range(6))
            right = f"{sent} ({n})"
            wrong = [f"The paper says the opposite about {words} number {n}{c}" for c in "abc"]
            answer = n % 4
            if self.quiz_flaw == "wrong_key" and n % 3 == 0:
                key = (answer + 1) % 4  # marks a wrong option as the answer
            else:
                key = answer
            options = wrong[:answer] + [right] + wrong[answer:]
            out.append(
                {
                    "q": f"Which statement about {words} does this paper support?",
                    "options": options,
                    "answer": key,
                    "explanation": f"The paper states: {sent[:100]}",
                    "topic": "Main idea",
                    "quote": sent,
                    "page": 1,
                }
            )
        return json.dumps({"questions": out})

    def _quiz_check(self, user: str) -> str:
        """Picks the option that starts with a sentence found in the source passage."""
        checks = []
        for block in user.split("\n\nQuestion ")[0:]:
            head = re.match(r"(?:Question )?(\d+):", block)
            if not head:
                continue
            passage = block.split("Source passage:", 1)[-1]
            norm = lambda t: re.sub(r"\s+", " ", t).strip()  # noqa: E731
            letter = "none"
            for m in re.finditer(r"^  ([A-D])\. (.*)$", block, re.M):
                option = re.sub(r"\s*\(\d+\)$", "", m.group(2))
                if norm(option) and norm(option) in norm(passage):
                    letter = m.group(1)
            checks.append({"id": int(head.group(1)), "answer": letter})
        return json.dumps({"checks": checks})

    def _slides(self, system: str, user: str) -> str:
        """Slides for the part named in the prompt. Claims copy sentences from the prompt text."""
        if system.startswith("Some quotes"):
            return json.dumps({"fixed": []})
        part = re.search(r"Write the slides for part: .*?\((\w+)\)", user).group(1)  # type: ignore[union-attr]
        text = user.split("The paper's text:", 1)[-1]
        sents = _sentences(text) or ["Gentle Tuning adjusts only a tiny set of parameters."]
        pick = lambda i: self._quote(sents[i % len(sents)])  # noqa: E731
        has_q1 = "[Q1]" in user

        def claim(i: int, *, by_id: bool = False) -> dict:
            if by_id and has_q1:
                return {"text": f"The paper says something about {part}.", "quote_id": 1}
            return {"text": f"The paper makes point {i} about {part}.", "quote": pick(i), "page": 1}

        slides: list[dict] = [
            {
                "kind": "text",
                "heading": f"{part.capitalize()}: the big idea",
                "body": f"A short, plain explanation for the {part} part.",
                "bullets": ["First point", "Second point"],
                "example": "Think of packing a suitcase for a short trip.",
                "claims": [claim(0, by_id=True)],
            },
            {
                "kind": "text",
                "heading": f"{part.capitalize()}: general background",
                "body": "Something a newcomer should know first.",
                "background": part == "background",
                "claims": [] if part == "background" else [claim(1)],
                "unsure": ["Not sure which year this started."] if part == "problem" else [],
            },
        ]
        flow = {
            "type": "flow",
            "caption": "How it goes, step by step.",
            "nodes": [
                {"label": "Freeze", "detail": "Keep the weights.", "icon": "lock"},
                {"label": "Add", "detail": "Small adapter matrices.", "icon": "layers"},
                {"label": "Merge", "detail": "Fold them back in.", "icon": "gear"},
            ],
        }
        scenario = {
            "type": "scenario",
            "caption": "Old way and the wish.",
            "before": {
                "label": "Old way",
                "steps": ["Copy the model", "Train everything", "Run out of memory"],
                "outcome": "Slow and costly",
                "level": 20,
                "problem_at": 2,
            },
            "after": {
                "label": "New way",
                "steps": ["Freeze the model", "Train a few weights", "Done on one GPU"],
                "outcome": "Small and cheap",
                "level": 85,
            },
            "metric": "Cost",
        }
        numbers = list(dict.fromkeys(re.findall(r"\b\d+(?:\.\d+)?\b", text)))[:3]
        if part == "before":
            slides.append(
                {
                    "kind": "text",
                    "heading": "The old way and the wish",
                    "hook": "What went wrong before?",
                    "body": "Full tuning against what people wanted.",
                    "visuals": [scenario],
                    "claims": [claim(2)],
                }
            )
        if part == "story":
            visuals: list[dict] = [
                {
                    "type": "timeline",
                    "caption": "How the idea grew.",
                    "events": [
                        {"when": "Before", "label": "Full tuning", "detail": "Everything trained."},
                        {"when": "Then", "label": "Adapters", "detail": "A few weights trained."},
                        {"when": "Now", "label": "Merged", "detail": "Folded back in."},
                    ],
                }
            ]
            if len(numbers) >= 2:
                visuals.append(
                    {
                        "type": "chart",
                        "caption": "Numbers from the paper.",
                        "shape": "bars",
                        "title": "Stated numbers",
                        "items": [{"label": f"Number {n}", "value": float(n)} for n in numbers],
                    }
                )
            slides.append(
                {
                    "kind": "quote",
                    "heading": "The key sentence",
                    "body": "This is the sentence the whole paper rests on.",
                    "visuals": visuals,
                    "claims": [claim(3)],
                }
            )
        if part == "technique":
            slides.extend(
                [
                    {
                        "kind": "text",
                        "heading": "How Gentle Tuning works",
                        "hook": "Can a model learn by changing almost nothing?",
                        "body": "Three steps.",
                        "visuals": [
                            flow,
                            {
                                "type": "anatomy",
                                "caption": "The parts.",
                                "center": "Gentle Tuning",
                                "parts": [
                                    {"label": "Frozen weights", "note": "Never change."},
                                    {"label": "Adapters", "note": "The only part trained."},
                                ],
                            },
                        ],
                        "claims": [claim(2)],
                    },
                    {
                        "kind": "text",
                        "heading": "Without and with adapters",
                        "body": "What changes.",
                        "visuals": [
                            {
                                "type": "simulator",
                                "caption": "Try the dial.",
                                "knob": {"label": "Adapter size", "low": "Tiny", "high": "Large"},
                                "meters": [
                                    {"label": "Memory used", "at_low": 10, "at_high": 90},
                                    {"label": "Quality", "at_low": 60, "at_high": 95},
                                ],
                                "readout": ["Tiny: cheap", "Large: costly"],
                            }
                        ],
                        "claims": [claim(3)],
                    },
                    {
                        "kind": "quote",
                        "heading": "The result",
                        "body": "Why it matters.",
                        "claims": [claim(1)],
                    },
                    {"kind": "text", "heading": "Takeaway", "body": "Adapt cheaply.", "claims": []},
                ]
            )
        return json.dumps({"slides": slides})
