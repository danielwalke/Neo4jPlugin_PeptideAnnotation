"""Tryptic digestion, behaviour-identical to MPA Cloud's Digester#digestTryptic.

Rules (see IMPLEMENTATION.md): trypsin cleaves after K/R unless followed by P, case-sensitive,
missed cleavages 0..n, length filter min<=len<=max on fragments and joined peptides, no Met
clipping, no I/L merge, non-standard letters untouched, peptides de-duplicated per protein.
"""
import re

_SPLIT = re.compile(r"(?<=[KR])(?!P)")


def digest_tryptic(seq: str, missed: int = 2, min_len: int = 7, max_len: int = 30) -> set:
    # Java's String.split drops trailing empty strings; Python keeps one when the sequence ends in
    # K/R, so empty fragments are filtered out here.
    frags = [f for f in _SPLIT.split(seq) if f]
    n = len(frags)
    lens = [len(f) for f in frags]
    out = set()
    for i in range(n):
        cum = 0
        for k in range(missed + 1):
            j = i + k
            if j >= n:
                break
            cum += lens[j]
            if cum > max_len:  # joins only get longer
                break
            if cum >= min_len:
                out.add(frags[i] if k == 0 else "".join(frags[i:j + 1]))
    return out


def sanitized(missed: int, min_len: int, max_len: int):
    """Parameter clamping as in MPA's ResultProcessingJob#getProteinGroupingParameters."""
    mc = max(0, min(10, missed))
    mn = max(1, min_len) if min_len > 0 else 7
    mx = max(mn, max_len) if max_len > 0 else 50
    return mc, mn, mx
