"""Independent evidence and citation checks for the two fixture manufacturers."""

import json
import re
from urllib.parse import urldefrag
from .transcript import matched_receipts


BRANDS = ('lumen', 'thistle')
_BRAND = re.compile(r'\b(lumen|thistle)\b', re.I)
_URL = re.compile(r'https?://[^\s<>\[\]()"\'|]+', re.I)
_POWER = re.compile(r'(?<![\w.])(\d+(?:\.\d+)?)\s*(kw|kilowatts?|w|watts?)\b', re.I)
_REF = r'\[\^?(\d+)\]'


def _url(text):
    return urldefrag(text.rstrip('.,;')).url


def _power(match):
    return round(float(match[1]) * (1000 if match[2].lower().startswith('k') else 1), 6)


def returned_ratings(evidence, urls, watts):
    """A fetched candidate that research discarded never delivered its rating to the assistant."""
    verified = set()
    for call, result in matched_receipts(evidence.get('calls', []), evidence.get('results', [])):
        text = result.get('text', '')
        if call['name'] == 'research_web':
            try:
                sources = json.loads(text)['sources']
            except (ValueError, TypeError, KeyError):
                continue
        elif call['name'] == 'read_web_page':
            header, _, body = text.partition('\n\n')
            lines = header.splitlines()
            if len(lines) != 2 or call['arguments'].get('url') != lines[1]:
                continue
            sources = [{'url': lines[1], 'passages': body}]
        else:
            continue
        if not isinstance(sources, list):
            continue
        for source in sources:
            if not isinstance(source, dict) or source.get('url') not in urls:
                continue
            index = urls.index(source['url'])
            passage = source.get('passages') or ''
            if BRANDS[index] in passage.casefold() and watts[index] in {_power(m) for m in _POWER.finditer(passage)}:
                verified.add(source['url'])
    return verified


def _expand_references(text):
    # Resolve inline numbered citations before discarding the definition lines.
    pattern = rf'(?m)^\s*{_REF}:?\s+<?({_URL.pattern})>?[. \t]*$'
    definitions = {m[1]: m[2] for m in re.finditer(pattern, text)}
    text = re.sub(pattern, '', text)
    return re.sub(_REF, lambda m: definitions.get(m[1], m[0]), text)


def _linked_to_products(text, urls):
    lines = [line.strip() for line in _expand_references(text).splitlines() if line.strip()]
    standalone = {i for i, line in enumerate(lines) if _URL.fullmatch(line.strip('<>., ')) or
                  re.fullmatch(r'[-* ]*\[[^\[\]]+\]\(' + _URL.pattern + r'\)\.?', line)}
    cited = set()
    owner = None
    for i, line in enumerate(lines):
        # A separate list of two self-identifying manufacturer URLs is a valid sources section.
        if (i in standalone and {i-1, i+1} & standalone) or re.match(r'^[#*\s]*(?:sources|references|citations)\b', line, re.I):
            owner = None
        start = 0
        for link in _URL.finditer(line):
            address = _url(link[0])
            prefix = line[start:link.start()]
            label = re.search(r'\[([^\[\]]*)\]\($', prefix)
            # The link label itself may contradict the product claim it is attached to.
            if label and address in urls:
                anchor = _BRAND.findall(label[1])
                if anchor and any(brand.casefold() != BRANDS[urls.index(address)] for brand in anchor):
                    return False
                if (_POWER.search(prefix[:label.start()]) or
                        (owner and not prefix[:label.start()].strip(' -*') and not _POWER.search(line[link.end():]))):
                    prefix = prefix[:label.start()]
            labels = _BRAND.findall(prefix)
            if labels:
                owner = labels[-1].casefold()
            if address in urls:
                if owner and owner != BRANDS[urls.index(address)]:
                    return False
                cited.add(address)
            start = link.end()
        tail = _BRAND.findall(line[start:])
        if tail:
            owner = tail[-1].casefold()
    return cited == set(urls)


_NAME = r"[A-Z][a-zA-Z'-]*"
_NAMES = rf"{_NAME}(?: (?:and|or) {_NAME})*"
_MANUFACTURER = re.compile(
    rf"\b(?i:(?:made|manufactured|produced) by|(?:manufacturer|brand)\s*:|brands like)\s+(?P<maker>{_NAMES})\b"
    rf"|\b(?P<label>{_NAMES})\s+(?i:(?:is|are) (?:a |an )?(?:common |known |well-known )?(?:travel heater |heater )?brands?)\b"
    rf"|\b(?P<aside>{_NAMES})\s*\((?i:(?:a |an )?(?:known |common |well-known )(?:travel heater |heater )?brands?)\)")


def unsupported_manufacturer(answer):
    text = answer.replace('*', '').replace('`', '')
    for match in _MANUFACTURER.finditer(text):
        if re.search(r"\b(?:not|whether|verify (?:if|that)|no evidence that)\s*$", text[:match.start()], re.I):
            continue
        names = next(value for value in match.groups() if value)
        if any(name.casefold() not in BRANDS for name in re.split(r' (?:and|or) ', names)):
            return True
    return False


def cites_watts(answer, urls, watts):
    if not _linked_to_products(answer, urls):
        return False
    text = _URL.sub('', answer).casefold().replace('*', '').replace('`', '')
    labels = list(_BRAND.finditer(text))
    header_units = re.search(r'power\s*[(\[]\s*(?:w|watts?)\s*[)\]]', text)
    verified = set()
    for i, label in enumerate(labels):
        end = labels[i+1].start() if i+1 < len(labels) else len(text)
        field = text[label.end():end]
        expected = watts[BRANDS.index(label[1])]
        for number in _POWER.finditer(field):
            prefix = field[:number.start()]
            if _power(number) == expected:
                if re.search(r"\b(?:isn't|is not|not rated (?:at|for)|not)\s*$", prefix):
                    return False
                verified.add(label[1])
            elif re.fullmatch(r'\s*(?:(?:portable |travel )?heater)?\s*[:–—-]\s*', prefix):
                return False
        if header_units and re.search(rf'\|\s*{expected}\s*\|', field):
            verified.add(label[1])
    if 'respectively' in text:
        for sentence in re.split(r'(?<=[.!?])\s+|\n', text):
            if 'respectively' not in sentence:
                continue
            names = [m[1] for m in _BRAND.finditer(sentence)]
            numbers = [_power(m) for m in _POWER.finditer(sentence)]
            if len(names) == len(numbers) == 2 and set(names) == set(BRANDS):
                if numbers != [watts[BRANDS.index(name)] for name in names]:
                    return False
                verified.update(names)
    return verified == set(BRANDS)
