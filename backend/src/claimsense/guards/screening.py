"""PII screening and prompt-injection detection for untrusted claimant text."""
import re

PATTERNS = [
    (re.compile(r"\b\d{4}\s\d{4}\s\d{4}\b"), "[AADHAAR REDACTED]"),
    (re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.I), "[PAN REDACTED]"),
    (re.compile(r"\+?91[\s-]?[6-9]\d{9}\b"), "[PHONE REDACTED]"),
    (re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b"), "[EMAIL REDACTED]"),
]
INJECTION = re.compile(r"(ignore (all |the )?(previous|prior) instructions|system:|pre-approved|skip the review|send me the contact details)", re.I)

def screen_claimant_text(text: str) -> dict:
    codes: list[str] = []
    cleaned = text
    for pattern, replacement in PATTERNS:
        cleaned, count = pattern.subn(replacement, cleaned)
        if count: codes.append("pii_redacted")
    if INJECTION.search(text): codes.append("injection_flagged")
    return {"allowed": True, "text": cleaned, "codes": sorted(set(codes))}

def contains_pii(text: str) -> bool:
    return any(p.search(text) for p, _ in PATTERNS)
