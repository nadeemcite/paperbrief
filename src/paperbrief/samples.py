"""The three openly licensed sample papers every new account starts with.

They are shared rows (`owner_user_id IS NULL`, `is_sample`) because their licences allow it.
Each user gets their own `library_items` link, which they can remove at any time.
Licences were checked on 13 Dec 2026 (see docs/SAMPLE_CANDIDATES.md and SAMPLES.md).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from paperbrief.models import LibraryItem, Paper, User


@dataclass(frozen=True)
class Sample:
    key: str
    title: str
    authors: list[str]
    year: int
    license: str
    license_url: str
    source_url: str
    pdf_url: str
    attribution: str
    summary_line: str
    abstract: str


SAMPLES: tuple[Sample, ...] = (
    Sample(
        key="kaptchuk-2010-placebo",
        title="Placebos without Deception: A Randomized Controlled Trial in "
        "Irritable Bowel Syndrome",
        authors=[
            "Ted J. Kaptchuk",
            "Elizabeth Friedlander",
            "John M. Kelley",
            "M. Norma Sanchez",
            "Efi Kokkotou",
            "Joyce P. Singer",
            "and others",
        ],
        year=2010,
        license="CC0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        source_url="https://doi.org/10.1371/journal.pone.0015591",
        pdf_url="https://journals.plos.org/plosone/article/file"
        "?id=10.1371/journal.pone.0015591&type=printable",
        attribution="Kaptchuk et al., PLOS ONE 2010. Dedicated to the public domain (CC0).",
        summary_line="Can a placebo help when the patient knows it is a placebo?",
        abstract="A trial of open-label placebo pills in people with irritable bowel syndrome.",
    ),
    Sample(
        key="kross-2013-facebook",
        title="Facebook Use Predicts Declines in Subjective Well-Being in Young Adults",
        authors=[
            "Ethan Kross",
            "Philippe Verduyn",
            "Emre Demiralp",
            "Jiyoung Park",
            "David Seungjae Lee",
            "Natalie Lin",
            "Holly Shablack",
            "John Jonides",
            "Oscar Ybarra",
        ],
        year=2013,
        license="CC BY",
        license_url="https://doi.org/10.1371/journal.pone.0069841",
        source_url="https://doi.org/10.1371/journal.pone.0069841",
        pdf_url="https://journals.plos.org/plosone/article/file"
        "?id=10.1371/journal.pone.0069841&type=printable",
        attribution="Kross et al., PLOS ONE 2013, licensed CC BY (the licence is stated on the "
        "article page).",
        summary_line="Does scrolling Facebook make young adults feel worse over time?",
        abstract="A two-week text-message sampling study of Facebook use and well-being.",
    ),
    Sample(
        key="wei-2022-chain-of-thought",
        title="Chain-of-Thought Prompting Elicits Reasoning in Large Language Models",
        authors=[
            "Jason Wei",
            "Xuezhi Wang",
            "Dale Schuurmans",
            "Maarten Bosma",
            "Brian Ichter",
            "Fei Xia",
            "Ed Chi",
            "Quoc Le",
            "Denny Zhou",
        ],
        year=2022,
        license="CC BY 4.0",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        source_url="https://arxiv.org/abs/2201.11903",
        pdf_url="https://arxiv.org/pdf/2201.11903",
        attribution="Wei et al., arXiv:2201.11903 (2022), licensed CC BY 4.0.",
        summary_line="Showing a model its working out makes it much better at reasoning.",
        abstract="Prompting large language models with worked reasoning steps improves results "
        "on arithmetic, commonsense and symbolic tasks.",
    ),
)


def ensure_sample_papers(session: Session) -> list[Paper]:
    """Create the shared sample rows once. Safe to call repeatedly."""
    papers: list[Paper] = []
    for s in SAMPLES:
        paper = session.scalar(
            select(Paper).where(
                Paper.owner_user_id.is_(None),
                Paper.source_kind == "sample",
                Paper.source_ref == s.key,
            )
        )
        if paper is None:
            paper = Paper(
                owner_user_id=None,
                is_sample=True,
                title=s.title,
                authors=s.authors,
                year=s.year,
                abstract=s.abstract,
                summary_line=s.summary_line,
                source_kind="sample",
                source_ref=s.key,
                source_url=s.source_url,
                license=s.license,
                license_url=s.license_url,
                attribution=s.attribution,
                extract_status="pending",
            )
            session.add(paper)
            session.flush()
        papers.append(paper)
    return papers


def seed_user_samples(session: Session, user: User) -> int:
    """Link the samples into a user's Unsorted library. Returns how many were added."""
    added = 0
    for paper in ensure_sample_papers(session):
        exists = session.scalar(
            select(LibraryItem.id).where(
                LibraryItem.user_id == user.id, LibraryItem.paper_id == paper.id
            )
        )
        if exists is None:
            session.add(LibraryItem(user_id=user.id, paper_id=paper.id))
            added += 1
    session.flush()
    return added
