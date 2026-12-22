"""Simple local markdown loader and citation retriever for data/schemes/."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_SCHEMES_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "schemes"
_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class SchemeDocument:
    """Parsed official scheme/registration reference document."""

    scheme_id: str
    name: str
    category: str
    official_source_url: str
    secondary_official_url: str | None
    date_checked: str
    keywords: tuple[str, ...]
    sections: dict[str, str]
    raw_body: str
    file_path: Path


def _parse_frontmatter(text: str, file_path: Path) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        raise ValueError(f"Scheme doc missing frontmatter metadata: {file_path}")
    parts = text.split("---", 2)
    if len(parts) < 3:
        raise ValueError(f"Malformed frontmatter in scheme doc: {file_path}")
    meta: dict[str, str] = {}
    for raw_line in parts[1].splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip()
    return meta, parts[2].strip()


def _parse_sections(body: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current_heading = "Overview"
    buf: list[str] = []
    for line in body.splitlines():
        if line.startswith("## "):
            if buf:
                sections[current_heading] = "\n".join(buf).strip()
            current_heading = line[3:].strip()
            buf = []
        else:
            buf.append(line)
    if buf:
        sections[current_heading] = "\n".join(buf).strip()
    return sections


def load_scheme_documents(schemes_dir: str | Path | None = None) -> dict[str, SchemeDocument]:
    """Load all official scheme Markdown docs keyed by scheme_id."""
    root = Path(schemes_dir) if schemes_dir is not None else DEFAULT_SCHEMES_DIR
    if not root.is_dir():
        raise FileNotFoundError(f"Schemes directory not found: {root}")

    docs: dict[str, SchemeDocument] = {}
    for md_path in sorted(root.glob("*.md")):
        meta, body = _parse_frontmatter(md_path.read_text(encoding="utf-8"), md_path)
        for required in ("scheme_id", "name", "category", "official_source_url", "date_checked"):
            if not meta.get(required):
                raise ValueError(f"Missing required field {required!r} in {md_path}")
        keywords = tuple(
            kw.strip().lower()
            for kw in meta.get("keywords", "").split(",")
            if kw.strip()
        )
        doc = SchemeDocument(
            scheme_id=meta["scheme_id"],
            name=meta["name"],
            category=meta["category"],
            official_source_url=meta["official_source_url"],
            secondary_official_url=meta.get("secondary_official_url") or None,
            date_checked=meta["date_checked"],
            keywords=keywords,
            sections=_parse_sections(body),
            raw_body=body,
            file_path=md_path,
        )
        docs[doc.scheme_id] = doc

    if not docs:
        raise FileNotFoundError(f"No scheme documents (*.md) found in {root}")
    return docs


def retrieve_scheme_info(
    query: str,
    *,
    schemes_dir: str | Path | None = None,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """Retrieve matching scheme sections with official URL and date_checked citations."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    if top_k <= 0:
        raise ValueError("top_k must be greater than 0")

    query_tokens = set(_TOKEN_RE.findall(query.lower()))
    docs = load_scheme_documents(schemes_dir)
    scored: list[tuple[int, dict[str, Any]]] = []

    for doc in docs.values():
        kw_tokens = set(_TOKEN_RE.findall(" ".join(doc.keywords) + " " + doc.name.lower()))
        best_section = next(iter(doc.sections), "Overview")
        best_text = doc.sections.get(best_section, "")
        best_score = len(query_tokens & kw_tokens) * 2

        for heading, text in doc.sections.items():
            sec_tokens = set(_TOKEN_RE.findall((heading + " " + text).lower()))
            overlap = len(query_tokens & sec_tokens)
            total = len(query_tokens & kw_tokens) * 2 + overlap
            if total > best_score:
                best_score = total
                best_section = heading
                best_text = text

        if best_score > 0:
            snippet = best_text.splitlines()[0][:280] if best_text else ""
            scored.append(
                (
                    best_score,
                    {
                        "scheme_id": doc.scheme_id,
                        "name": doc.name,
                        "category": doc.category,
                        "section": best_section,
                        "snippet": snippet,
                        "official_source_url": doc.official_source_url,
                        "date_checked": doc.date_checked,
                        "score": best_score,
                    },
                )
            )

    scored.sort(key=lambda item: (-item[0], item[1]["scheme_id"]))
    return [item[1] for item in scored[:top_k]]
