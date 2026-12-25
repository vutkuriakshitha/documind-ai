"""Turning text into comparable words for keyword search."""

from __future__ import annotations

import re

STOPWORDS = set(
    "a an and are as at be but by for from has have how i in is it its of on or that the this to was were what "
    "when where which who why will with does do did can could should would there their them they you your we our "
    "about into than then so if not no".split()
)
_TOKEN = re.compile(r"[a-z0-9]+(?:[.%-][a-z0-9]+)*%?")


_IRREGULAR = dict(pair.split(":") for pair in (
    "lost:lose losing:lose taught:teach grew:grow grown:grow fell:fall fallen:fall rose:rise risen:rise paid:pay spent:spend "
    "sold:sell bought:buy made:make found:find led:lead began:begin begun:begin wrote:write written:write took:take taken:take "
    "gave:give given:give ran:run held:hold children:child men:man women:woman people:person analyses:analysis").split())


def stem(token: str) -> str:
    """Light, consistent suffix stripping so 'passwords'/'password', 'studies'/'study' and
    'reported'/'reporting'/'report' match in keyword search."""
    if token in _IRREGULAR:
        return _IRREGULAR[token]
    if len(token) <= 4 or not token.isalpha():
        return token
    if token.endswith("ies") and len(token) > 5:
        return token[:-3] + "y"
    if token.endswith("sses"):
        return token[:-2]
    if token.endswith("ing") and len(token) > 6:
        return token[:-3]
    if token.endswith("ed") and len(token) > 5 and not token.endswith("eed"):
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    return [stem(t) for t in _TOKEN.findall(text.lower()) if t not in STOPWORDS]
