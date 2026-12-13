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

    def __init__(self, *, bad_quotes: bool = False, fail_stage: str | None = None) -> None:
        self.usage = UsageMeter()
        self.calls: list[dict] = []
        self.bad_quotes = bad_quotes
        self.fail_stage = fail_stage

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
        return "{}"
