"""Keep explicit Portuguese percentage confirmations consistent in Norwegian."""
from __future__ import annotations

import re
from collections import Counter

_PT = ("zero um dois três quatro cinco seis sete oito nove dez onze doze treze "
       "quatorze quinze dezesseis dezessete dezoito dezenove").split()
_NB = ("null én to tre fire fem seks sju åtte ni ti elleve tolv tretten "
       "fjorten femten seksten sytten atten nitten").split()
for pt, nb in zip("vinte trinta quarenta cinquenta sessenta setenta oitenta noventa".split(),
                  "tjue tretti førti femti seksti sytti åtti nitti".split(), strict=True):
    _PT.extend([pt] + [pt + " e " + word for word in _PT[1:10]])
    _NB.extend([nb] + [nb + word for word in _NB[1:10]])
_PT.append("cem")
_NB.append("hundre")
_NB_INDEX = {word.replace("é", "e"): n for n, word in enumerate(_NB)}
_NB_INDEX.update({"ett": 1, "syv": 7, "ett hundre": 100})

# No decimal, signed or compound percentage may be mistaken for an integer.
_PREFIX = r"(?<![\w.,+−-])(?P<digits>100|[1-9]?\d)\s*%\s*\(\s*"
_PORTUGUESE = re.compile(_PREFIX + r"(?P<word>[a-zêãç]+(?:\s+e\s+[a-zêãç]+)?)\s+por\s+cento\s*\)", re.I)
_NORWEGIAN = re.compile(_PREFIX + r"(?P<word>[a-zæøåé]+(?:\s+[a-zæøåé]+)?)\s+prosent\b(?P<end>\s*\))?", re.I)


def reconcile_percentage_words(source: str, translation: str) -> str:
    """Repair only paired, unambiguous confirmations; never infer a value or change digits."""
    if "%" not in translation or "(" not in translation:
        return translation
    confirmed = Counter()
    for match in _PORTUGUESE.finditer(source):
        n = int(match["digits"])
        word = " ".join(match["word"].lower().split())
        if _PT[n] == word:
            confirmed[n] += 1
        elif word in _PT:
            raise ValueError("Originalens prosent og tallord er motstridende")
    translated = Counter(int(m["digits"]) for m in _NORWEGIAN.finditer(translation))

    def correct(match):
        n = int(match["digits"])
        word = " ".join(match["word"].lower().replace("é", "e").split())
        spoken = _NB_INDEX.get(word)
        if spoken is None or (spoken == n and match["end"]):
            return match[0]
        if confirmed[n] != translated[n]:
            if n != spoken:
                raise ValueError("Kan ikke verifisere oversatt prosent mot originalen")
            return match[0]
        # Only the word and a missing closing parenthesis are reconstructed.
        prefix = match[0][:match.start("word") - match.start()]
        return prefix + (_NB[n] if n != spoken else match["word"]) + " prosent)"

    return _NORWEGIAN.sub(correct, translation)
