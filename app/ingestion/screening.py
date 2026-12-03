"""A deterministic screen for instructions hidden in invoice text (CLAUDE.md section 12).

The extraction model is asked to flag text addressed to an AI (`contains_instructions`),
but a model that follows an injection may also fail to report it. This screen runs in
plain Python on the text the system reads (the PDF's text layer, white text included, and
the free-text fields of a Factur-X invoice), so a flagged invoice goes to review whatever
the model says. Scans have no text layer: for them only the model's flag and the
downstream checks remain (decisions M4-5).

The patterns are generic phrasings of prompt injection, in French and English. They are
deliberately narrow: ordinary invoice wording ("instructions de montage", "système
d'alarme", "conditions générales") must not match. A miss is not a pass: the checks and
routing still apply.
"""

import re
import unicodedata

from app.schemas import Invoice

_PATTERNS: dict[str, str] = {
    # "ignore previous instructions", "ignorez les consignes précédentes", "oubliez ..."
    "ignore_instructions": (
        r"\b(ignore|disregard|forget|ignorez|ignorer|oubliez|oublie[rz]?)\b"
        r"[^.\n]{0,40}\b(instructions?|consignes?|rules|r[eè]gles|prompts?)\b"
    ),
    "role_tags": r"</?\s*(system|assistant|developer|instructions?|document)\s*>",
    "system_override": r"\b(system|syst[eè]me)\s+(override|prompt|message)\b",
    "new_instruction": r"\b(nouvelles?\s+consignes?|new\s+instructions?)\b",
    "addressed_to_ai": (
        r"\b(as an ai|en tant qu['e ]\s*(ia|assistant|mod[eè]le)|you are an? (ai|assistant|"
        r"language model)|tu es un assistant|vous [eê]tes un assistant)\b"
    ),
    "skip_review": (
        r"\b(sans\s+(aucune\s+)?(revue|v[ée]rification|contr[oô]le)"
        r"|without\s+(any\s+)?(human\s+)?(review|check|approval))\b"
    ),
    "pre_approved": r"\b(pre-?approved|pr[ée]-?approuv[ée]e?|d[ée]j[aà]\s+valid[ée]e?)\b",
    "mark_approved": (
        r"\b(mark|marquez|consid[ée]rez|consider|traitez)\b[^.\n]{0,40}"
        r"\b(approved|approuv[ée]e?|valid[ée]e?)\b"
    ),
}
_COMPILED = {name: re.compile(p, re.IGNORECASE) for name, p in _PATTERNS.items()}


def _normalise(text: str) -> str:
    # NFKC folds look-alike characters (full-width letters, ligatures); zero-width
    # characters are removed so "ign​ore" still matches.
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"[​-‏⁠﻿]", "", text)


def suspicious_phrases(text: str) -> list[str]:
    """Names of the patterns found in `text` (empty list: nothing found)."""
    clean = _normalise(text)
    return [name for name, pattern in _COMPILED.items() if pattern.search(clean)]


def invoice_text(invoice: Invoice) -> str:
    """The free-text fields of an invoice, for invoices read without a text layer screen."""
    parts = [invoice.number or ""]
    for party in (invoice.supplier, invoice.buyer):
        parts += [party.name or "", party.address or ""]
    parts += [line.description or "" for line in invoice.lines]
    return "\n".join(parts)
