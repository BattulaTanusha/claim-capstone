"""Clause-aware BM25 retrieval with strict product filtering and clause IDs."""
from __future__ import annotations
import re
from pathlib import Path
from claimsense.contracts import ClauseHit
from claimsense.data import DATA_DIR

class ClauseIndex:
    def __init__(self, data_dir: Path = DATA_DIR):
        self.clauses: list[ClauseHit] = []
        for path in sorted((data_dir / "policy_wordings").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            matches = list(re.finditer(r"^##\s+([A-Z]+-\d+\.\d+)\s+(.+)$", text, re.M))
            for i, match in enumerate(matches):
                end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
                self.clauses.append(ClauseHit(clause_id=match.group(1), title=match.group(2).strip(), text=text[match.end():end].strip()))
        self._bm25 = None
        if self.clauses:
            try:
                from rank_bm25 import BM25Okapi
                self._bm25 = BM25Okapi([self._tokens(f"{c.title} {c.text}") for c in self.clauses])
            except ImportError:
                self._bm25 = None

    @staticmethod
    def _tokens(text: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", text.lower())

    def get_by_ids(self, clause_ids: list[str]) -> list[ClauseHit]:
        lookup = {clause.clause_id: clause for clause in self.clauses}
        return [lookup[cid] for cid in clause_ids if cid in lookup]

    def search_clauses(self, query: str, product: str | None = None, k: int = 5) -> list[ClauseHit]:
        terms = self._tokens(query)
        if not terms:
            return []
        if self._bm25 is not None:
            scores = self._bm25.get_scores(terms)
        else:
            query_terms = set(terms)
            scores = [len(query_terms & set(self._tokens(f"{c.title} {c.text}"))) / (len(query_terms) ** .5) for c in self.clauses]
        ranked = []
        for clause, score in zip(self.clauses, scores):
            if product and not clause.clause_id.startswith((product + "-", "GEN-")):
                continue
            if score > 0:
                ranked.append(clause.model_copy(update={"score": float(score)}))
        return sorted(ranked, key=lambda c: (-c.score, c.clause_id))[:k]


def search_clauses(query: str, product: str | None = None, k: int = 5) -> list[ClauseHit]:
    return ClauseIndex().search_clauses(query, product, k)
