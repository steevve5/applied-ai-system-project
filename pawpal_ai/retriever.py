"""Retrieval over two local data sources:

1. Markdown care notes in knowledge/*.md, split into one chunk per "## " section and
   ranked with TF-IDF style keyword scoring (no external services or downloads).
2. A structured table, knowledge/care_guidelines.json, with typical minutes, priority
   and frequency per species and task category.

The agent uses both: the table gives concrete numbers for a task, and the note
sections give the reasoning it cites in the plan explanation.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"

STOPWORDS = set(
    "a an and are as at be but by can do does for from has have he her his how i if in into is it its "
    "me my of on or our she so than that the their them then there these they this to too up us was we "
    "what when which who will with you your needs need about also each".split()
)

# Words people use for a task category, so "pill" finds the medication notes.
SYNONYMS = {
    "meds": "medication medicine",
    "pill": "medication medicine",
    "pills": "medication medicine",
    "insulin": "medication medicine",
    "medicine": "medication",
    "breakfast": "feeding food meal",
    "dinner": "feeding food meal",
    "feed": "feeding food meal",
    "food": "feeding meal",
    "walk": "walks exercise",
    "run": "exercise",
    "brush": "grooming brushing",
    "brushing": "grooming",
    "bath": "grooming",
    "play": "enrichment play",
    "fetch": "enrichment play",
    "training": "enrichment training",
    "litter": "litter box scoop",
    "cage": "cage cleaning",
    "puppy": "puppies dog",
    "kitten": "cat",
    "bunny": "rabbit",
    "parrot": "bird",
}

SPECIES_ALIASES = {
    "dog": "dog", "puppy": "dog", "pup": "dog",
    "cat": "cat", "kitten": "cat",
    "rabbit": "rabbit", "bunny": "rabbit",
    "guinea pig": "guinea pig",
    "hamster": "hamster",
    "bird": "bird", "parrot": "bird", "parakeet": "bird", "budgie": "bird",
}

# Which note file covers which species, used to boost chunks about the pet in question.
SPECIES_FILES = {
    "dog": "dogs.md", "cat": "cats.md", "rabbit": "small_pets.md",
    "guinea pig": "small_pets.md", "hamster": "small_pets.md", "bird": "birds.md",
}


def normalize_species(species: str) -> str:
    """Map "puppy", "Bunny", "parrot" and so on to a species the guideline table knows."""
    return SPECIES_ALIASES.get(species.strip().lower(), species.strip().lower())


def tokenize(text: str) -> list[str]:
    """Lowercase words minus stopwords, expanded with synonyms."""
    words = [w for w in re.findall(r"[a-z]+", text.lower()) if w not in STOPWORDS and len(w) > 1]
    expanded = list(words)
    for word in words:
        expanded.extend(SYNONYMS.get(word, "").split())
    return expanded


@dataclass
class Chunk:
    """One "## " section of a note file."""

    source: str  # e.g. "dogs.md > Feeding"
    file: str
    heading: str
    text: str
    score: float = 0.0


@dataclass
class Guideline:
    """One row of care_guidelines.json."""

    species: str
    category: str
    minutes: int
    priority: str
    frequency: str
    source: str


class Retriever:
    """Searches the care notes and looks up default task settings."""

    def __init__(self, knowledge_dir: Path | str = KNOWLEDGE_DIR) -> None:
        self.knowledge_dir = Path(knowledge_dir)
        self.chunks = self._load_chunks()
        self.guidelines = self._load_guidelines()
        self._doc_freq = Counter(term for chunk in self.chunks for term in set(self._terms(chunk)))

    # --- loading ---------------------------------------------------------

    def _load_chunks(self) -> list[Chunk]:
        chunks = []
        for path in sorted(self.knowledge_dir.glob("*.md")):
            heading, lines = None, []
            for line in path.read_text(encoding="utf-8").splitlines() + ["## "]:
                if line.startswith("## "):
                    if heading and lines:
                        chunks.append(Chunk(f"{path.name} > {heading}", path.name, heading, " ".join(lines).strip()))
                    heading, lines = line[3:].strip(), []
                elif heading and line.strip():
                    lines.append(line.strip())
        if not chunks:
            raise FileNotFoundError(f"No knowledge notes found in {self.knowledge_dir}")
        return chunks

    def _load_guidelines(self) -> dict[str, dict[str, Guideline]]:
        path = self.knowledge_dir / "care_guidelines.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        table: dict[str, dict[str, Guideline]] = {}
        for species, rows in raw.items():
            if species.startswith("_"):
                continue
            table[species] = {
                category: Guideline(species, category, row["minutes"], row["priority"], row["frequency"], row["source"])
                for category, row in rows.items()
            }
        return table

    @staticmethod
    def _terms(chunk: Chunk) -> list[str]:
        # The heading counts twice: a section titled "Feeding" is about feeding.
        return tokenize(chunk.heading) * 2 + tokenize(chunk.text)

    # --- querying --------------------------------------------------------

    def search(self, query: str, species: list[str] | None = None, k: int = 4) -> list[Chunk]:
        """Return the k note sections that best match the query, most relevant first.

        Chunks from the note file for one of the given species get a boost, so a
        question about a cat's feeding finds cats.md before dogs.md.
        """
        query_terms = Counter(tokenize(query))
        if not query_terms:
            return []
        wanted_files = {SPECIES_FILES.get(normalize_species(s)) for s in (species or [])}
        total = len(self.chunks)
        results = []
        for chunk in self.chunks:
            counts = Counter(self._terms(chunk))
            score = 0.0
            for term, query_count in query_terms.items():
                if counts[term]:
                    idf = math.log((total + 1) / (self._doc_freq[term] + 0.5))
                    score += query_count * (1 + math.log(counts[term])) * idf
            if chunk.file in wanted_files:
                score *= 1.5
            elif wanted_files - {None} and chunk.file in SPECIES_FILES.values():
                score *= 0.5  # a note about a different species is a weak match
            if chunk.file == "safety.md":
                score *= 0.8  # safety notes are only for safety questions, not routine tasks
            if score > 0:
                results.append(Chunk(chunk.source, chunk.file, chunk.heading, chunk.text, round(score, 3)))
        results.sort(key=lambda chunk: chunk.score, reverse=True)
        return results[:k]

    def guideline(self, species: str, category: str) -> Guideline | None:
        """Default settings for one species and task category, or None if the table has none."""
        return self.guidelines.get(normalize_species(species), {}).get(category)

    def guidelines_for(self, species: str) -> list[Guideline]:
        """Every guideline row for a species."""
        return list(self.guidelines.get(normalize_species(species), {}).values())
