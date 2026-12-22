import re


def tokenize(text):
    return re.findall(r"\d+|[+\-*/()]", text)
