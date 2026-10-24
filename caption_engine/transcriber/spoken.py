"""What an English token sounds like, spelled in letters an aligner can place.

The forced aligners only know letters. A token written in digits or symbols
("2026", "1.8", "$110M", "M&A") has none, so it got no anchor at all and was
interpolated into whatever gap its neighbours left: OTG EP25's "2026." came out
0.05 s long while the host spent a second saying "twenty twenty-six". An
abbreviation has letters, but the wrong number of them: "PHP" is three
letters and six syllables ("pee aitch pee"), so its letters were squeezed onto
the first two and the cut at its end kept only the "P".

``spoken(token)`` is the token's sound for alignment only: the transcript keeps
the original text, and the aligned span is mapped back onto it. It is a small
rule set, not a text normaliser for display:

    2026 -> twenty twenty siks       1.8 -> one point eight
    $110M -> one hundred and ten million dollars
    45% -> forty five percent        3rd -> third       90s -> nineties
    PHP -> pee aitch pee             AI -> ay eye       M&A -> em and ay
    pHB -> pee aitch bee             B2B -> bee two bee VCs -> vee sees

Plain words come back unchanged (lower-cased, edge punctuation off), except a
final "x", spelled "ks" for its two sounds ("six" -> "siks", "tax" -> "taks").
Getting a reading slightly wrong costs little — an unspoken "and" takes a few
frames — but leaving out sounds that were said is what squeezes a token.
"""
import re
from typing import List, Sequence

LETTER_NAMES = {
    "a": "ay", "b": "bee", "c": "see", "d": "dee", "e": "ee", "f": "ef",
    "g": "jee", "h": "aitch", "i": "eye", "j": "jay", "k": "kay", "l": "el",
    "m": "em", "n": "en", "o": "oh", "p": "pee", "q": "cue", "r": "ar",
    "s": "es", "t": "tee", "u": "you", "v": "vee", "w": "double you",
    "x": "ex", "y": "why", "z": "zed",
}

# Capitals of up to three letters are read as letters ("API", "CEO"); four or
# more as a word ("RIFT", "NEON", "NVIDIA") unless they have no vowel ("GDPR",
# "HSBC"). These are the exceptions both ways, with how they sound.
WORD_ACRONYMS = {
    "ok": "okay", "gif": "gif", "isa": "eyesa", "isas": "eyesas", "sim": "sim",
    "pin": "pin", "vat": "vat", "ram": "ram", "dax": "dax", "lol": "lol",
    "saas": "sass", "paas": "pass", "json": "jason", "ascii": "askee",
    "ftse": "footsie", "sepa": "seepa", "emea": "emeea", "apac": "aypac",
    "gaap": "gap", "esop": "eesop",
}
LETTERED = {"ifrs", "ieee", "icbc", "aiib", "usaa", "iata"}

# CrisperWhisper splits a dotted abbreviation into tokens: "A.I." comes back as
# "A" and ".I.", "U.S." as "U" and ".S.".
_DOTTED_TAIL = re.compile(r"\.(?:[A-Za-z]\.)+[,;:!?]*")

_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
         "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
         "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy",
         "eighty", "ninety"]
_SCALES = [(10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"),
           (1000, "thousand")]
_SCALE_SUFFIX = {"k": "thousand", "m": "million", "mm": "million", "mn": "million",
                 "b": "billion", "bn": "billion", "t": "trillion", "tn": "trillion"}
_CURRENCY = {"$": "dollars", "£": "pounds", "€": "euros", "¥": "yen", "₹": "rupees"}
_SYMBOLS = {"&": "and", "%": "percent", "+": "plus", "@": "at", "=": "equals",
            "#": "number"}
_ORDINAL = {"one": "first", "two": "second", "three": "third", "five": "fifth",
            "eight": "eighth", "nine": "ninth", "twelve": "twelfth"}

_EDGE = " \t\"'`.,!?;:()[]{}…—–-"


def number_words(n: int) -> str:
    """45 -> "forty five", 110 -> "one hundred and ten" (British "and")."""
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("" if n % 10 == 0 else " " + _ONES[n % 10])
    if n < 1000:
        rest = n % 100
        return _ONES[n // 100] + " hundred" + ("" if rest == 0 else " and " + number_words(rest))
    for size, name in _SCALES:
        if n >= size:
            head, rest = divmod(n, size)
            tail = ""
            if rest:
                tail = (" and " if rest < 100 else " ") + number_words(rest)
            return number_words(head) + " " + name + tail
    return str(n)


def year_words(n: int) -> str:
    """Years are read in pairs: 2026 -> "twenty twenty six", 1905 -> "nineteen oh five"."""
    hi, lo = divmod(n, 100)
    if lo == 0:
        return "two thousand" if n == 2000 else number_words(hi) + " hundred"
    if 2000 < n < 2010:
        return "two thousand and " + _ONES[lo]
    return number_words(hi) + " " + (("oh " + _ONES[lo]) if lo < 10 else number_words(lo))


def _ordinal(words: str) -> str:
    head, _, last = words.rpartition(" ")
    if last in _ORDINAL:
        last = _ORDINAL[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return (head + " " + last).strip()


def _plural(words: str) -> str:
    head, _, last = words.rpartition(" ")
    last = last[:-1] + "ies" if last.endswith("y") else last + "s"
    return (head + " " + last).strip()


def _number(text: str, year_ok: bool) -> str:
    """One digit run ("2026", "1,000", "1.8") in words."""
    whole, _, frac = text.partition(".")
    digits = whole.replace(",", "")
    if not digits:
        digits = "0"
    n = int(digits)
    if year_ok and not frac and "," not in whole and len(digits) == 4 and 1100 <= n <= 2099:
        out = year_words(n)
    elif len(digits) > 1 and digits.startswith("0"):
        out = " ".join(_ONES[int(d)] for d in digits)     # "007", a code
    else:
        out = number_words(n)
    if frac:
        out += " point " + " ".join(_ONES[int(d)] for d in frac)
    return out


def _letters(run: str) -> str:
    return " ".join(LETTER_NAMES[c] for c in run.lower())


def _is_lettered(run: str) -> bool:
    """Is this run of letters read out letter by letter?"""
    if run.lower() in WORD_ACRONYMS:
        return False
    if run.lower() in LETTERED:
        return True
    if len(run) == 1:
        return run not in ("a", "A", "I")
    caps = sum(c.isupper() for c in run)
    if caps == len(run):
        return len(run) <= 3 or not re.search(r"[AEIOU]", run)
    # Mixed case: an internal capital in a short, mostly-capital token ("pHB",
    # "PhD") is an abbreviation; "iPhone", "PayPal", "Bus" are words.
    return (len(run) <= 4 and caps * 2 >= len(run)
            and any(c.isupper() for c in run[1:]))


def _word(run: str) -> str:
    """A run of letters as it sounds."""
    low = run.lower()
    if low in WORD_ACRONYMS:
        return WORD_ACRONYMS[low]
    plural = re.fullmatch(r"([A-Z]{2,})s", run)           # "VCs", "APIs"
    if plural and plural.group(1).lower() not in WORD_ACRONYMS:
        return _ks(_plural(_letters(plural.group(1))))
    return _ks(_letters(run) if _is_lettered(run) else low)


def _ks(words: str) -> str:
    """A final "x" is two sounds, "k" then "s", with a stop closure between:
    one letter for both pinned the "six" of "2026" before the closure, and its
    end search stopped there, handing the "s" to the next word."""
    return re.sub(r"x\b", "ks", words)


_PIECE = re.compile(r"\d[\d,]*(?:\.\d+)?|[A-Za-z]+|[^\sA-Za-z\d]")


def spoken(token: str) -> str:
    """The token as it is said, in lower-case letters and spaces."""
    raw = token.strip()
    if _DOTTED_TAIL.fullmatch(raw):
        return _letters("".join(c for c in raw if c.isalpha()))      # ".I." -> "eye"
    thousands = re.fullmatch(r",(\d{3})[.,;:!?]*", raw)
    if thousands:
        # "120,000" decoded as "120" and ",000": the tail is the "thousand".
        rest = int(thousands.group(1))
        return "thousand" + (" " + number_words(rest) if rest else "")
    t = raw.replace("’", "'").strip(_EDGE)
    if not t:
        return ""
    if re.fullmatch(r"[A-Za-z]+('[a-z]+)?", t):
        head, _, tail = t.partition("'")
        return _word(head) + ("'" + tail if tail else "")    # "PHP's", "don't"

    pieces = _PIECE.findall(t)
    out = []
    currency = ""
    k = 0
    while k < len(pieces):
        p = pieces[k]
        nxt = pieces[k + 1].lower() if k + 1 < len(pieces) else ""
        prev_num = k > 0 and pieces[k - 1][0].isdigit()
        next_num = k + 1 < len(pieces) and pieces[k + 1][0].isdigit()
        if p[0].isdigit():
            # A lone four-digit number is a year: "2026", "1990s".
            alone = k == 0 and (len(pieces) == 1 or pieces[1:] in (["s"], ["'", "s"]))
            words = _number(p, year_ok=alone)
            if nxt in ("st", "nd", "rd", "th"):
                words, k = _ordinal(words), k + 1
            elif nxt == "s" and words.endswith("ty"):
                words, k = _plural(words), k + 1         # "90s" -> "nineties"
            elif nxt in _SCALE_SUFFIX and not any(q[0].isalpha() for q in pieces[:k]):
                words, k = words + " " + _SCALE_SUFFIX[nxt], k + 1   # "110M", not "B2B"
            elif nxt == "x":
                words, k = words + " ex", k + 1          # "10x"
            out.append(words)
        elif p[0].isalpha():
            if p == "s" and k > 0 and pieces[k - 1] == "'" and out:
                out[-1] += "'s"                          # "B2B's"
            else:
                # Beside digits or symbols a single letter is a letter: "M&A".
                out.append(_letters(p) if len(p) == 1 else _word(p))
        elif p in _CURRENCY:
            currency = _CURRENCY[p]
        elif p == "-" and prev_num and next_num:
            out.append("to")                             # "2-3"
        elif p in _SYMBOLS:
            out.append(_SYMBOLS[p])
        k += 1

    words = " ".join(w for w in out if w)
    if currency and words:
        words += " " + currency
    return _ks(re.sub(r"\s+", " ", words).strip())


def spoken_tokens(tokens: Sequence[str]) -> List[str]:
    """``spoken`` over a token sequence, for what a token can't tell alone: the
    "A" of "A" + ".I." is a letter, not the article."""
    out = [spoken(t) for t in tokens]
    for i in range(len(tokens) - 1):
        here = tokens[i].strip()
        if re.fullmatch(r"[A-Za-z]\.?", here) and _DOTTED_TAIL.fullmatch(tokens[i + 1].strip()):
            out[i] = _letters(here[0])
    return out
